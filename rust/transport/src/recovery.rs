//! Recover missing full-sized segments on a full-duplex connection.
//!
//! smoltcp 0.14 counts empty duplicate ACKs. A busy peer can instead
//! piggyback every SACK on data. Its 1 s minimum retransmission timeout
//! then outlives the return watchdog. Use a strict subset of the evidence
//! in RFC 6675 §4, IsLost. Never supply an ACK to the socket, advance a
//! timer, release read credit or generate new stream bytes here.
use super::{HEADERS, MAX_SLOT_BYTES, SEND_SLOTS};
use smoltcp::wire::{Ipv4Packet, TcpOption, TcpPacket};
use std::collections::VecDeque;

const MSS: u32 = MAX_SLOT_BYTES as u32;
const FRAME_BYTES: usize = 4 + HEADERS + MAX_SLOT_BYTES;

// One bit per transmitted segment, relative to the cumulative ACK.
// TCP can report four ranges in any order. smoltcp keeps three, so use
// its framing checks and read all the edges of the validated option.
const _: () = assert!(SEND_SLOTS < u32::BITS as usize);
fn evidence(mut options: &[u8], ack: u32, queued: u32) -> Option<u32> {
    let mut mask = 0u32;
    while !options.is_empty() {
        let (rest, option) = TcpOption::parse(options).ok()?;
        match option {
            TcpOption::EndOfList => break,
            TcpOption::SackRange(_) => {
                if mask != 0 {
                    return None; // two different SACK options
                }
                let bytes = &options[2..options.len() - rest.len()];
                for pair in bytes.as_chunks::<8>().0 {
                    let lo = u32::from_be_bytes(pair[..4].try_into().ok()?).wrapping_sub(ack);
                    let hi = u32::from_be_bytes(pair[4..].try_into().ok()?).wrapping_sub(ack);
                    if lo == 0
                        || !lo.is_multiple_of(MSS)
                        || lo >= hi
                        || hi > queued
                        || hi > SEND_SLOTS as u32 * MSS
                        || (!hi.is_multiple_of(MSS) && !(bytes.len() == 8 && lo == MSS))
                    {
                        return None;
                    }
                    // Received blocks must be strictly separate. Duplicates,
                    // overlap, a DSACK below ACK and partial gaps stay with TCP.
                    let block = (1u32 << (hi / MSS)) - (1u32 << (lo / MSS));
                    if block == 0 || mask & (block | (block << 1) | (block >> 1)) != 0 {
                        return None;
                    }
                    mask |= block;
                }
            }
            _ => {}
        }
        options = rest;
    }
    (mask.count_ones() >= 3).then_some(mask)
}

#[derive(Clone, Copy)]
enum Attempt {
    Fresh,
    Early(u32),
    Tcp,
}

struct Segment {
    start: u32,
    frame: [u8; FRAME_BYTES],
    attempt: Attempt,
}

pub(super) struct Recovery {
    outstanding: VecDeque<Segment>,
}

impl Default for Recovery {
    fn default() -> Self {
        Self {
            outstanding: VecDeque::with_capacity(SEND_SLOTS),
        }
    }
}

impl Recovery {
    /// Only observe frames emitted by the current connection's own TCP
    /// sender. Keep an unbroken run of complete, equal-sized data segments.
    pub(super) fn sent(&mut self, frame: &[u8]) {
        let ip = &frame[4..];
        if ip.len() < HEADERS || ip[0] != 0x45 || ip[9] != 6 {
            return;
        }
        let tcp = TcpPacket::new_unchecked(&ip[20..]);
        if tcp.payload().is_empty() {
            return;
        }
        if frame.len() != FRAME_BYTES
            || tcp.payload().len() != MAX_SLOT_BYTES
            || !tcp.ack()
            || tcp.syn()
            || tcp.fin()
            || tcp.rst()
        {
            self.outstanding.clear();
            return;
        }
        let start = tcp.seq_number().0 as u32;
        if let Some(prior) = self.outstanding.iter_mut().find(|p| p.start == start) {
            prior.attempt = Attempt::Tcp; // the stack itself already retried
            return;
        }
        if self
            .outstanding
            .back()
            .is_some_and(|s| s.start.wrapping_add(MSS) != start)
        {
            self.outstanding.clear();
        }
        if self.outstanding.len() == SEND_SLOTS {
            self.outstanding.pop_front();
        }
        self.outstanding.push_back(Segment {
            start,
            frame: frame.try_into().expect("checked full frame"),
            attempt: Attempt::Fresh,
        });
    }

    /// Called only for a matching tuple after the stack processes the packet.
    /// An exact flight match rules out unsent data and partial ACKs. Require
    /// three selectively acknowledged segments above the gap. Each additional
    /// candidate needs a new ACK frontier or a strict increase in evidence.
    pub(super) fn missing(&mut self, packet: &[u8], queued: usize) -> Option<&[u8]> {
        while self.outstanding.len() * MAX_SLOT_BYTES > queued {
            self.outstanding.pop_front();
        }
        let n = self.outstanding.len();
        if n < 4 || n * MAX_SLOT_BYTES != queued {
            return None;
        }
        let head = self.outstanding.front()?;
        if matches!(head.attempt, Attempt::Tcp) {
            return None;
        }
        let ip = Ipv4Packet::new_checked(packet).ok()?;
        let tcp = TcpPacket::new_checked(ip.payload()).ok()?;
        if tcp.header_len() == 20
            || !tcp.ack()
            || tcp.syn()
            || tcp.fin()
            || tcp.urg()
            || tcp.rst()
            || tcp.window_len() == 0
            || tcp.ack_number().0 as u32 != head.start
            || !ip.verify_checksum()
            || !tcp.verify_checksum(&ip.src_addr().into(), &ip.dst_addr().into())
        {
            return None;
        }
        let mask = evidence(tcp.options(), head.start, queued as u32)?;
        let gap = mask.trailing_zeros() as usize;
        let mut next = 0;
        for segment in self.outstanding.iter().take(gap) {
            match segment.attempt {
                Attempt::Fresh => break,
                // Avoid spending evidence twice, even if an old ACK is
                // repeated after the head moves. The nearest reported
                // block must still describe the same contiguous gap.
                Attempt::Early(old)
                    if {
                        let current = mask >> next;
                        current != old
                            && current & old == old
                            && current.trailing_zeros() == old.trailing_zeros()
                    } =>
                {
                    next += 1
                }
                _ => return None,
            }
        }
        if next == gap {
            return None;
        }
        for (i, segment) in self.outstanding.iter_mut().take(next + 1).enumerate() {
            segment.attempt = Attempt::Early(mask >> i);
        }
        Some(&self.outstanding[next].frame)
    }
}

#[cfg(test)]
#[path = "recovery_tests.rs"]
mod tests;
