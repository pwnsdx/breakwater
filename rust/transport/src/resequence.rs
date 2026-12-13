//! Briefly restore wire order before smoltcp sees a newer cumulative ACK.
//! Each held segment stays within the peer's existing flight. No packet
//! edits, local ACKs, stream credit, authenticated service or extra reads.
use super::{HEADERS, MAX_SLOT_BYTES};
use smoltcp::{
    time::{Duration, Instant},
    wire::{Ipv4Packet, TcpPacket},
};
use std::collections::VecDeque;

// At most 7,152 bytes for one gap. Cover one 32 ms inversion at a
// 6 ms cadence, with an absolute deadline independent of later arrivals.
const LIMIT: usize = 6;
const WAIT_MS: u64 = 32;

#[derive(Default)]
pub(super) struct Resequencer {
    next: Option<u32>,
    deadline: Option<Instant>,
    held: VecDeque<(u32, Box<[u8]>)>,
    bypass: bool,
}

impl Resequencer {
    // The TCP stack owns the cursor. Initialize after the stack accepted a
    // SYN-ACK and advance only by newly contiguous bytes it actually queued.
    pub(super) fn delivered(&mut self, packet: &[u8], added: usize) {
        if let Some(head) = self.next {
            if added > 0 {
                self.next = Some(head.wrapping_add(added as u32));
                self.bypass = false;
            }
        } else if let Ok(ip) = Ipv4Packet::new_checked(packet)
            && let Ok(tcp) = TcpPacket::new_checked(ip.payload())
            && tcp.syn()
            && tcp.ack()
        {
            self.next = Some((tcp.seq_number().0 as u32).wrapping_add(1 + added as u32));
        }
    }

    pub(super) fn remaining(&self, now: Instant) -> Option<u64> {
        self.deadline.map(|t| {
            if t <= now {
                0
            } else {
                (t - now).total_millis()
            }
        })
    }

    pub(super) fn hold(&mut self, now: Instant, packet: &[u8]) -> bool {
        let Some(head) = self.next else {
            return false;
        };
        if self.bypass
            || packet.len() < HEADERS
            || packet.len() > HEADERS + MAX_SLOT_BYTES
            || packet[0] != 0x45
        {
            return false;
        }
        let Ok(ip) = Ipv4Packet::new_checked(packet) else {
            return false;
        };
        let Ok(tcp) = TcpPacket::new_checked(ip.payload()) else {
            return false;
        };
        let seq = tcp.seq_number().0 as u32;
        let delta = seq.wrapping_sub(head);
        if delta == 0
            || delta > (LIMIT * MAX_SLOT_BYTES) as u32
            || !tcp.ack()
            || tcp.syn()
            || tcp.fin()
            || tcp.rst()
            || tcp.urg()
        {
            return false;
        }
        if !ip.verify_checksum()
            || !tcp.verify_checksum(&ip.src_addr().into(), &ip.dst_addr().into())
        {
            return false;
        }
        if self.held.len() == LIMIT {
            self.bypass = true;
            return false;
        }
        // Sort even pure ACKs by sequence. A pure ACK can carry newer
        // transmit progress and make smoltcp 0.14 discard the missing data.
        let i = self
            .held
            .partition_point(|(n, _)| n.wrapping_sub(head) <= delta);
        self.held.insert(i, (seq, packet.into()));
        self.deadline
            .get_or_insert(now + Duration::from_millis(WAIT_MS));
        true
    }

    pub(super) fn pop(&mut self, now: Instant) -> Option<Box<[u8]>> {
        let (start, _) = self.held.front()?;
        if self.deadline.is_some_and(|t| t <= now) {
            self.bypass = true;
        }
        if !self.bypass && start.wrapping_sub(self.next?) as i32 > 0 {
            return None;
        }
        let (_, packet) = self.held.pop_front()?;
        if self.held.is_empty() {
            self.deadline = None;
        }
        Some(packet)
    }
}

#[cfg(test)]
#[path = "resequence_tests.rs"]
mod tests;
