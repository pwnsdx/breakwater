//! Shared regression checks for consumers of the portable Economy controller.
//! Enable the `test-vectors` feature on a dev-dependency to run these checks.

use crate::{
    controller::{Controller, PROBES, SLOT_BYTES},
    schedule::{Event, Schedule},
    slots::{FRAMING, fit},
};
use std::collections::VecDeque;
use std::fmt::Write as _;

// One row per transmission. The columns are preparation and transmission
// time in ms, packet count, request wire size, requested target and grants.
fn trace(rtt: u64) -> String {
    let samples = PROBES.map(|n| (n, usize::from(n) - 25, rtt));
    let mut ctrl = Controller::measured(&samples).unwrap();
    let mut clock = Schedule::new();
    let mut replies = VecDeque::new();
    let mut packets = VecDeque::new();
    let mut carry = 0;
    let mut rows = String::new();
    // Start with an idle prefill. The first large record crosses a slot.
    for index in 0..ctrl.prefill() + 10 {
        let steady = index.checked_sub(ctrl.prefill());
        match steady {
            Some(0) => packets.extend([vec![0; 1280], vec![0; 111]]),
            Some(4) => packets.extend([vec![0; 60], vec![0; 173]]),
            _ => {}
        }
        let prepare = clock.deadline();
        assert_eq!(clock.tick(prepare, &ctrl, true), Some(Event::Prepare));
        let (count, fill) = fit(carry, &packets).unwrap();
        let target = ctrl.slot(prepare, SLOT_BYTES - fill).unwrap().unwrap();
        replies.push_back(usize::from(target) - 25);
        carry += fill;
        for packet in packets.drain(..count) {
            carry += packet.len() + FRAMING;
        }
        carry -= SLOT_BYTES;

        // A missed encoder deadline may defer exactly one regular write.
        if steady == Some(3) {
            assert_eq!(clock.tick(clock.deadline(), &ctrl, false), None);
        }
        let transmit = clock.deadline();
        let Some(Event::Transmit { read, admit }) = clock.tick(transmit, &ctrl, true) else {
            panic!("expected a transmission at {transmit} ms");
        };
        ctrl.check(transmit).unwrap();
        // Alternate authenticated data and return cover on a pair of reads.
        if read {
            match steady {
                Some(1) => ctrl.observe(transmit, 128, false).unwrap(),
                Some(2) => ctrl.observe(transmit, 517, false).unwrap(),
                _ => ctrl
                    .observe(transmit, replies.pop_front().unwrap(), true)
                    .unwrap(),
            }
        }
        let grants = match (read, admit) {
            (true, true) => "read+admit",
            (true, false) => "read",
            (false, false) => "-",
            (false, true) => panic!("admission without a read"),
        };
        writeln!(
            rows,
            "{prepare} {transmit} {count} {fill} {target} {grants}"
        )
        .unwrap();
    }
    rows
}

/// Check calibration, cover targets, slot boundaries, grants and admission
/// against deterministic traces from the original standalone relay (4aeb65c).
/// All inputs are synthetic. No network, runtime clock or randomness is used.
///
/// # Panics
///
/// Panics if either the short-path or long-path decisions change.
pub fn assert_economy() {
    assert_eq!(trace(35), include_str!("economy-35ms.txt"));
    assert_eq!(trace(202), include_str!("economy-202ms.txt"));
}

#[test]
fn original_economy_decisions() {
    assert_economy();
}
