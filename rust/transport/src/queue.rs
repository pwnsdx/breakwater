//! Let a short packet share an upload slot with the oldest packet.
//! Never read an application payload, create a slot or move a flow past itself.
use breakwater_core::{controller::MIN_REQUEST_BYTES, slots::FRAMING};
use std::collections::VecDeque;

const SHORT: usize = 256;

// Consider only ordinary IPv4 flows. Keep fragments, options and unknown
// protocols as ordering barriers. Group ICMP by endpoints without reading
// the message. The queue already checked the declared IPv4 lengths.
fn flow(ip: &[u8]) -> Option<(u8, &[u8])> {
    if ip.len() < 28 || ip[0] != 0x45 || ip[6] & !0x40 != 0 || ip[7] != 0 {
        return None;
    }
    let end = match ip[9] {
        1 => 20,
        6 if ip.len() >= 40 => 24,
        17 => 24,
        _ => return None,
    };
    Some((ip[9], &ip[12..end]))
}

pub(super) fn share(packets: &mut VecDeque<Vec<u8>>, carry: usize, quantum: usize) {
    let room = quantum.saturating_sub(carry + MIN_REQUEST_BYTES);
    if room <= FRAMING || packets.front().is_none_or(|ip| ip.len() <= SHORT) {
        return;
    }
    let Some(index) = packets.iter().position(|ip| ip.len() <= SHORT) else {
        return;
    };
    let next = &packets[index];
    // fit_for starts the old head in this very slot, even if it then spills.
    // A stream of short arrivals cannot exclude it.
    if next.len() + FRAMING >= room {
        return;
    }
    let Some(key) = flow(next) else {
        return;
    };
    if packets
        .iter()
        .take(index)
        .all(|ip| flow(ip).is_some_and(|prior| prior != key))
    {
        packets.make_contiguous()[..=index].rotate_right(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use breakwater_core::{cadence::Cadence, slots::fit_for};

    fn packet(protocol: u8, port: u16, len: usize) -> Vec<u8> {
        let mut p = vec![0; len];
        p[0] = 0x45;
        p[2..4].copy_from_slice(&(len as u16).to_be_bytes());
        p[6] = 0x40;
        p[9] = protocol;
        p[12] = 10;
        p[16] = 192;
        p[20..22].copy_from_slice(&port.to_be_bytes());
        p
    }

    #[test]
    fn a_short_flow_shares_a_slot_only_when_the_head_also_starts() {
        let policy = Cadence::Responsive;
        let quantum = policy.bytes();
        let large = packet(6, 123, 1280);
        for short in [packet(6, 124, 52), packet(17, 123, 64), packet(1, 0, 256)] {
            for carry in 0..=quantum + 100 {
                let mut queue = VecDeque::from([large.clone(), large.clone(), short.clone()]);
                share(&mut queue, carry, quantum);
                let (count, _) = fit_for(policy, carry, &queue).unwrap();
                if carry + MIN_REQUEST_BYTES + FRAMING + short.len() < quantum {
                    assert_eq!(queue[0], short);
                    assert_eq!(queue[1], large);
                    assert!(count >= 2);
                } else {
                    assert_eq!(queue[0], large);
                    assert_eq!(queue[2], short);
                }
            }
        }
    }

    #[test]
    fn no_reordering_across_a_matching_flow_or_an_ambiguous_packet() {
        let short = packet(6, 123, 60);
        let mut barriers = vec![packet(6, 123, 600), packet(50, 124, 1280)];
        for (byte, value) in [(0, 0x46), (6, 0x20), (7, 1), (6, 0x80)] {
            let mut p = packet(6, 124, 600);
            p[byte] = value;
            barriers.push(p);
        }
        for barrier in barriers {
            let mut queue = VecDeque::from([packet(17, 123, 512), barrier, short.clone()]);
            let saved = queue.clone();
            share(&mut queue, 0, Cadence::Responsive.bytes());
            assert_eq!(queue, saved);
        }
    }
}
