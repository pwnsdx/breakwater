//! Deterministic upper bound from the production slot packer. This models
//! neither delivery nor network latency. Each full queue is replenished as
//! soon as a packet is dequeued, with no codec stalls or other control data.
use breakwater_core::{
    cadence::Cadence,
    controller::{MIN_REQUEST_BYTES, SLOT_MS},
    slots::{FRAMING, fit_for},
};
use std::collections::VecDeque;

const PERIODS: usize = 120_000;

fn main() {
    let cadence = match std::env::args().nth(1).as_deref() {
        None => Cadence::Reference,
        Some("--responsive") => Cadence::Responsive,
        _ => panic!("usage: capacity [--responsive]"),
    };
    let (prefix, periods): (&str, &[u64]) = match cadence {
        Cadence::Reference => ("", &[SLOT_MS]),
        Cadence::Responsive => ("period_ms,", &[6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38]),
    };
    println!("{prefix}ipv4_bytes,first_record_slots,completed_records,ip_kbps,udp_payload_kbps");
    let quantum = cadence.bytes();
    let available = quantum - MIN_REQUEST_BYTES;
    let single = available - FRAMING;
    for ip in [64, 256, 512, single, single + 1, 1200, 1280] {
        let mut queue = VecDeque::from(vec![vec![0; ip]; 48]);
        let mut carry = 0;
        let mut pending = VecDeque::new();
        let mut encoded = 0;
        let mut completed = 0;
        let mut first = None;
        for period in 1..=PERIODS {
            let (count, control) = fit_for(cadence, carry, &queue).unwrap();
            assert_eq!(control, MIN_REQUEST_BYTES);
            encoded += control;
            for _ in 0..count {
                let packet = queue.pop_front().unwrap();
                encoded += packet.len() + FRAMING;
                pending.push_back(encoded);
                queue.push_back(packet);
            }
            let sent = period * quantum;
            carry = encoded.checked_sub(sent).unwrap();
            assert!(carry <= ip + FRAMING);
            while pending.front().is_some_and(|end| *end <= sent) {
                let end = pending.pop_front().unwrap();
                // With a full queue, record i (starting at zero) starts
                // encoding at preparation 1 + floor(i * record / available).
                // Include every control that precedes it in the byte stream.
                let record = ip + FRAMING;
                let preparation = 1 + completed * record / available;
                let position = (completed + 1) * record + preparation * MIN_REQUEST_BYTES;
                assert_eq!(end, position);
                assert_eq!(period, position.div_ceil(quantum));
                completed += 1;
                first.get_or_insert(period);
            }
        }
        for &ms in periods {
            let rate = |bytes| (completed * bytes * 8) as f64 / (PERIODS as u64 * ms) as f64;
            if cadence == Cadence::Responsive {
                print!("{ms},");
            }
            println!(
                "{ip},{},{completed},{:.3},{:.3}",
                first.unwrap(),
                rate(ip),
                rate(ip - 28)
            );
        }
    }
}
