//! Deterministic upper bound from the production slot packer. This models
//! neither delivery nor network latency. Each full queue is replenished as
//! soon as a packet is dequeued, with no codec stalls or other control data.
use breakwater_core::{
    controller::{MIN_REQUEST_BYTES, SLOT_BYTES, SLOT_MS},
    slots::{FRAMING, fit},
};
use std::collections::VecDeque;

const PERIODS: usize = 120_000;

fn main() {
    println!("ipv4_bytes,first_record_slots,completed_records,ip_kbps,udp_payload_kbps");
    let single = SLOT_BYTES - MIN_REQUEST_BYTES - FRAMING;
    for ip in [64, 256, 512, single, single + 1, 1200, 1280] {
        let mut queue = VecDeque::from(vec![vec![0; ip]; 48]);
        let mut carry = 0;
        let mut pending = VecDeque::new();
        let mut encoded = 0;
        let mut completed = 0;
        let mut first = None;
        for period in 1..=PERIODS {
            let (count, control) = fit(carry, &queue).unwrap();
            assert!(control >= MIN_REQUEST_BYTES);
            encoded += control;
            for _ in 0..count {
                let packet = queue.pop_front().unwrap();
                encoded += packet.len() + FRAMING;
                pending.push_back(encoded);
                queue.push_back(packet);
            }
            let sent = period * SLOT_BYTES;
            carry = encoded.checked_sub(sent).unwrap();
            assert!(carry <= ip + FRAMING);
            while pending.front().is_some_and(|end| *end <= sent) {
                pending.pop_front();
                completed += 1;
                first.get_or_insert(period);
            }
        }
        let rate = |bytes| (completed * bytes * 8) as f64 / (PERIODS as u64 * SLOT_MS) as f64;
        println!(
            "{ip},{},{completed},{:.3},{:.3}",
            first.unwrap(),
            rate(ip),
            rate(ip - 28)
        );
    }
}
