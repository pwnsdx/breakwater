//! Keep bulk TCP data from filling the queue in front of interactive flows.
//! Share a soft budget in each direction without changing the outer clock.
//! Neither a per-flow floor nor TCP flow control bounds aggregate UDP traffic.
use super::Cadence;
use smoltcp::wire::{IPV4_HEADER_LEN, IpProtocol, Ipv4Packet, TcpOption, TcpPacket, TcpSeqNumber};
use std::{collections::VecDeque, net::SocketAddrV4};

const WINDOW: u16 = 16 * 1024;
const RESPONSIVE_WINDOW: u16 = 24 * 1024;
const MAX_FLOWS: usize = 128;
const SHARED_BYTES: usize = 30 * 1024;
const MIN_SHARE: usize = 4 * 1024;
const RECENT_SLOTS: u64 = 48;

#[derive(PartialEq, Eq)]
struct Offer {
    seq: TcpSeqNumber,
    scale: Option<u8>,
}

struct Flow {
    endpoints: (SocketAddrV4, SocketAddrV4),
    local: Offer,
    peer: Option<Offer>,
    established: bool,
    // Indexed by which endpoint advertises the window. An ACK regulates
    // the sender in the opposite direction. Keep their histories separate.
    directions: [Direction; 2],
}

#[derive(Default)]
struct Direction {
    active_until: u64,
    edge: Option<TcpSeqNumber>,
}

impl Direction {
    fn limit(&mut self, tcp: &TcpPacket<&[u8]>, shift: u8, flows: usize) -> u16 {
        let target = if tcp.syn() {
            MIN_SHARE
        } else {
            (SHARED_BYTES / flows).clamp(MIN_SHARE, usize::from(RESPONSIVE_WINDOW))
        };
        let unit = 1usize << shift;
        // Never introduce a zero window even at the largest legal scale.
        let mut units = (target / unit).max(1);
        if tcp.ack() {
            let ack = tcp.ack_number();
            if let Some(edge) = self.edge {
                // RFC 9293 §3.8.6. A smaller share takes effect as ACKs
                // advance. Preserve credit already offered across wrap and
                // round up to a representable edge. Never enlarge a peer's
                // actual offer or let a stale ACK evade the per-flow cap.
                let old = edge
                    .0
                    .wrapping_sub(ack.0)
                    .clamp(0, i32::from(RESPONSIVE_WINDOW));
                units = units.max((old as usize).div_ceil(unit));
            }
            units = units.min(usize::from(tcp.window_len()));
            self.edge = Some(ack + units * unit);
        }
        units as u16
    }
}

fn unicast(endpoint: &SocketAddrV4) -> bool {
    let ip = endpoint.ip();
    endpoint.port() != 0 && !ip.is_unspecified() && !ip.is_multicast() && !ip.is_broadcast()
}

/// One generation only. Eviction restores the original window until a new
/// handshake. Neither packets nor their payloads are kept here.
#[derive(Default)]
pub(super) struct Windows {
    flows: VecDeque<Flow>,
    cadence: Cadence,
    slot: u64,
}

// Only recognize ordinary TCP options. In particular never edit a signed
// segment (MD5, TCP-AO), an unknown extension or an ambiguous scale offer.
fn options(tcp: &TcpPacket<&[u8]>) -> Result<Option<u8>, ()> {
    let mut remaining = tcp.options();
    let mut scale = None;
    let (mut mss, mut sack, mut timestamp) = (false, false, false);
    while !remaining.is_empty() {
        let (rest, option) = TcpOption::parse(remaining).map_err(|_| ())?;
        match option {
            TcpOption::EndOfList if rest.iter().all(|&b| b == 0) => break,
            TcpOption::NoOperation => {}
            // Read the on-wire offer, even if a parser normalizes shifts.
            TcpOption::WindowScale(_) if tcp.syn() && scale.is_none() && remaining[2] <= 14 => {
                scale = Some(remaining[2]);
            }
            TcpOption::MaxSegmentSize(n) if tcp.syn() && n != 0 && !mss => mss = true,
            TcpOption::SackPermitted if tcp.syn() && !sack => sack = true,
            TcpOption::SackRange(_) if !tcp.syn() && !sack => sack = true,
            TcpOption::TimeStamp { .. } if !timestamp => timestamp = true,
            _ => return Err(()),
        }
        remaining = rest;
    }
    Ok(scale)
}

impl Windows {
    pub(super) fn new(cadence: Cadence) -> Self {
        Self {
            cadence,
            ..Self::default()
        }
    }

    pub(super) fn advance(&mut self) {
        self.slot = self.slot.saturating_add(1);
    }

    pub(super) fn inbound(&mut self, packet: &mut [u8]) {
        self.apply(packet, false);
    }

    pub(super) fn outbound(&mut self, packet: &mut [u8]) {
        self.apply(packet, true);
    }

    fn apply(&mut self, packet: &mut [u8], outbound: bool) {
        if let Some((src, dst, limit)) = self.track(packet, outbound) {
            // Only a checked, option-free IPv4 header can reach this point.
            let mut tcp = TcpPacket::new_unchecked(&mut packet[IPV4_HEADER_LEN..]);
            tcp.set_window_len(limit);
            tcp.fill_checksum(&(*src.ip()).into(), &(*dst.ip()).into());
        }
    }

    fn track(
        &mut self,
        packet: &[u8],
        outbound: bool,
    ) -> Option<(SocketAddrV4, SocketAddrV4, u16)> {
        let ip = Ipv4Packet::new_checked(packet).ok()?;
        if ip.version() != 4
            || ip.next_header() != IpProtocol::Tcp
            || usize::from(ip.total_len()) != packet.len()
            || ip.frag_offset() != 0
        {
            return None;
        }
        let tcp = TcpPacket::new_checked(ip.payload()).ok()?;
        let src = SocketAddrV4::new(ip.src_addr(), tcp.src_port());
        let dst = SocketAddrV4::new(ip.dst_addr(), tcp.dst_port());
        let endpoints = if outbound { (src, dst) } else { (dst, src) };
        // Taking the entry first forgets stale offers on tuple reuse,
        // teardown, unsupported options or an inconsistent handshake.
        let prior = self
            .flows
            .iter()
            .position(|f| f.endpoints == endpoints)
            .and_then(|i| self.flows.remove(i));
        if usize::from(ip.header_len()) != IPV4_HEADER_LEN
            || ip.more_frags()
            || packet[6] & 0x80 != 0
            || !ip.verify_checksum()
            || !unicast(&src)
            || !unicast(&dst)
            || src == dst
            || ip.payload()[12] & 0x0e != 0
            || tcp.fin()
            || tcp.rst()
            || tcp.urg()
            || !tcp.verify_checksum(&ip.src_addr().into(), &ip.dst_addr().into())
            || (tcp.syn() && (tcp.psh() || !tcp.payload().is_empty()))
        {
            return None;
        }
        let offer = Offer {
            seq: tcp.seq_number(),
            scale: options(&tcp).ok()?,
        };
        let mut shift = 0;
        let mut flow = if outbound && tcp.syn() && !tcp.ack() {
            // RFC 7323: the SYN's window is always in bytes.
            if let Some(old) = prior
                && old.local.seq == offer.seq
            {
                if old.local != offer || old.established {
                    return None;
                }
                old
            } else {
                Flow {
                    endpoints,
                    local: offer,
                    peer: None,
                    established: false,
                    directions: Default::default(),
                }
            }
        } else {
            let mut flow = prior?;
            if !tcp.ack() {
                return None;
            }
            if tcp.syn() {
                if outbound
                    || tcp.ack_number() != flow.local.seq + 1
                    || (offer.scale.is_some() && flow.local.scale.is_none())
                    || flow.peer.as_ref().is_some_and(|peer| *peer != offer)
                {
                    return None;
                }
                flow.peer = Some(offer);
            } else if outbound {
                let peer = flow.peer.as_ref()?;
                if !flow.established {
                    if tcp.seq_number() != flow.local.seq + 1 || tcp.ack_number() != peer.seq + 1 {
                        return None;
                    }
                    flow.established = true;
                }
                // Each endpoint announces the scale of its own window.
                if peer.scale.is_some() {
                    shift = flow.local.scale?;
                }
            } else if !flow.established {
                // Data before the final ACK is outside the plain handshake.
                return None;
            } else if flow.local.scale.is_some() {
                shift = flow.peer.as_ref()?.scale.unwrap_or(0);
            }
            flow
        };
        if self.flows.len() == MAX_FLOWS {
            self.flows.pop_front();
        }
        let limit = match self.cadence {
            Cadence::Reference if outbound => WINDOW >> shift,
            Cadence::Reference => u16::MAX,
            Cadence::Responsive => {
                let side = usize::from(outbound);
                if tcp.syn() || !tcp.payload().is_empty() {
                    flow.directions[1 - side].active_until = self.slot.saturating_add(RECENT_SLOTS);
                }
                let others = self
                    .flows
                    .iter()
                    .filter(|f| f.directions[side].active_until > self.slot)
                    .count();
                flow.directions[side].limit(&tcp, shift, others + 1)
            }
        };
        self.flows.push_back(flow);
        (tcp.window_len() > limit).then_some((src, dst, limit))
    }
}

#[cfg(test)]
#[path = "window_tests.rs"]
mod tests;
