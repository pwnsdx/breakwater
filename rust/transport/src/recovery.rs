//! Fast retransmission for a single hole on a full-duplex connection.
//!
//! smoltcp 0.14 counts empty duplicate ACKs. A busy peer can instead
//! piggyback every SACK on data. Its 1 s minimum retransmission timeout
//! then outlives the return watchdog. Use a strict subset of the evidence
//! in RFC 6675 §4, IsLost. Never supply an ACK to the socket, advance a
//! timer, release read credit or generate new stream bytes here.
use super::{HEADERS, MAX_SLOT_BYTES, SEND_SLOTS};
use smoltcp::wire::{Ipv4Packet, TcpPacket};
use std::collections::VecDeque;

const MSS: u32 = MAX_SLOT_BYTES as u32;
const FRAME_BYTES: usize = 4 + HEADERS + MAX_SLOT_BYTES;

struct Segment {
    start: u32,
    frame: [u8; FRAME_BYTES],
    retried: bool,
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
            prior.retried = true; // the stack itself already retried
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
            retried: false,
        });
    }

    /// Called only for a matching tuple after the stack processes the packet.
    /// An exact flight match rules out unsent data and partial ACKs. Require
    /// a single SACK range immediately above the missing head and at least
    /// three later full segments. Leave ambiguous cases to ordinary TCP.
    pub(super) fn missing(&mut self, packet: &[u8], queued: usize) -> Option<&[u8]> {
        while self.outstanding.len() * MAX_SLOT_BYTES > queued {
            self.outstanding.pop_front();
        }
        let n = self.outstanding.len();
        if n < 4 || n * MAX_SLOT_BYTES != queued {
            return None;
        }
        let head = self.outstanding.front_mut()?;
        if head.retried {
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
        let [Some((left, right)), None, None] = tcp.options_summary().ok()?.sack_ranges else {
            return None;
        };
        let end = right.wrapping_sub(head.start);
        if left != head.start.wrapping_add(MSS) || end < 4 * MSS || end > queued as u32 {
            return None;
        }
        head.retried = true;
        Some(&head.frame)
    }
}

#[cfg(test)]
#[path = "recovery_tests.rs"]
mod tests;
