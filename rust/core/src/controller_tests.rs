use super::*;
const MAX_QUEUED_MS: u64 = EPOCH_SLOTS as u64 * SLOT_MS;

fn samples(rtt_ms: u64) -> Vec<(u16, usize, u64)> {
    PROBES
        .iter()
        .map(|&target| (target, usize::from(target) - 25, rtt_ms))
        .collect()
}

fn controller() -> Controller {
    Controller::measured(&samples(30)).unwrap()
}

fn responsive(rtt: u64) -> Controller {
    let c = Cadence::Responsive;
    let samples = c.probes().map(|n| (n, usize::from(n) - 25, rtt));
    Controller::measured_for(c, &samples).unwrap()
}

fn primed() -> Controller {
    let mut c = responsive(35);
    c.enable_queue_tolerance();
    for _ in 0..c.prefill() {
        let t = c.next_ms();
        c.paced_slot(t, 0).unwrap().unwrap();
        c.observe(t, c.cadence().bytes(), true).unwrap();
    }
    c
}

#[test]
fn forecast_is_a_snapshot_and_never_credits_the_ledger_or_the_watchdog() {
    let mut c = primed();
    let q = c.cadence().bytes();
    let head_time = c.next_ms();
    c.paced_slot(head_time, 0).unwrap().unwrap();
    let before = c.progress.as_ref().unwrap().settled;
    assert_eq!(c.balance, q as i32);
    // Spend the opening surplus first. The same snapshot still
    // contains exactly one slot of usable credit afterwards.
    assert_eq!(c.paced_slot_with_preview(c.next_ms(), 0, q), Ok(None));
    assert_eq!(c.reserved_ip, 0);
    assert_eq!(c.paced_slot_with_preview(c.next_ms(), 0, q), Ok(None));
    assert_eq!(c.pending.len(), 1);
    assert_eq!(c.reserved_ip, q);
    assert_eq!(c.balance, 0);
    // Presenting the same queued bytes again cannot spend them twice.
    assert!(
        c.paced_slot_with_preview(c.next_ms(), 0, q)
            .unwrap()
            .is_some()
    );
    assert_eq!(c.reserved_ip, q);
    assert_eq!(c.balance, 0);
    assert_eq!(c.progress.as_ref().unwrap().settled, before);
    c.observe(c.next_ms(), q, false).unwrap();
    assert_eq!(c.reserved_ip, 0);
    assert_eq!(c.balance, 0);
    assert_eq!(c.progress.as_ref().unwrap().settled, before + q as u64);

    let mut c = primed();
    let head_time = c.next_ms();
    c.paced_slot(head_time, 0).unwrap().unwrap();
    // Even the largest snapshot cannot refresh the clock or invent receipts.
    let seen = c.progress.as_ref().unwrap().last_ms;
    for _ in 0..6 {
        assert_eq!(
            c.paced_slot_with_preview(c.next_ms(), 0, usize::MAX),
            Ok(None)
        );
    }
    assert_eq!(c.pending.len(), 1);
    assert_eq!(c.progress.as_ref().unwrap().last_ms, seen);
    assert_eq!(c.check(head_time + REPLY_TIMEOUT_MS), Err(Fault::Timeout));
}

#[test]
fn stale_delay_cannot_empty_the_return_reserve_after_a_burst() {
    let mut c = primed();
    let q = c.cadence().bytes();
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    c.observe(c.next_ms(), 378, false).unwrap();
    c.progress.as_mut().unwrap().last_reply_slots = 60;
    // One full slot, then 378 bytes. Stop as soon as the surplus is gone.
    for expected in [None, Some(q - 378), Some(q), Some(q)] {
        let target = c.paced_slot(c.next_ms(), 0).unwrap();
        assert_eq!(target.map(|n| n as usize - 25), expected);
    }
    assert_eq!((c.balance, c.reserved_ip), (0, 0));
}

#[test]
fn reservations_follow_ip_bytes_across_cover_and_half_consumed_records() {
    let mut c = primed();
    let q = c.cadence().bytes();
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(None));
    // Forecast an IP record ending on either side of one cover receipt.
    let target = c.paced_slot_with_preview(c.next_ms(), 0, 875).unwrap();
    assert_eq!(target, Some((q - 875 + 25) as u16));
    assert_eq!((c.balance, c.reserved_ip), (0, 875));
    c.observe(c.next_ms(), 450, false).unwrap();
    c.observe(c.next_ms(), q, true).unwrap();
    assert_eq!((c.balance, c.reserved_ip), (0, 425));
    let target = c.paced_slot_with_preview(c.next_ms(), 0, 425).unwrap();
    assert_eq!(target, Some((q + 25) as u16));
    c.observe(c.next_ms(), 425, false).unwrap();
    assert_eq!((c.balance, c.reserved_ip), (0, 0));
}

#[test]
fn a_long_preview_spends_only_authenticated_bytes_and_preserves_the_imbalance_limit() {
    let mut c = primed();
    let q = c.cadence().bytes();
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    assert_eq!(c.preview_limit(), 13 * q);
    for _ in 0..24 {
        let peek = c.preview_limit();
        assert_eq!(c.paced_slot_with_preview(c.next_ms(), 0, peek), Ok(None));
        assert_eq!(
            c.progress.as_ref().unwrap().last_ms,
            (c.prefill() as u64 - 1) * 14
        );
    }
    assert_eq!(c.reserved_ip, 23 * q);
    assert_eq!(c.preview_limit(), 23 * q);
    assert_eq!(c.balance, 0);
    // Filling the entire validated prefix again creates no more credit.
    assert_eq!(
        c.paced_slot_with_preview(c.next_ms(), 0, 23 * q),
        Ok(Some((q + 25) as u16))
    );
    for _ in 0..23 {
        c.observe(c.next_ms(), q, false).unwrap();
        assert_eq!(c.balance, 0);
    }
    assert_eq!(c.reserved_ip, 0);
    c.observe(c.next_ms(), 16 * q, false).unwrap();
    assert_eq!(c.preview_limit(), 0);
    assert_eq!(c.observe(c.next_ms(), 26, false), Err(Fault::Overload));
}

#[test]
fn full_receipt_queue_allows_fresh_service_but_never_an_extra_request() {
    let mut c = primed();
    let q = c.cadence().bytes();
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(None));
    // Spend all four slots of slack on eight half-sized replies.
    for i in 1..RESPONSIVE_PENDING {
        if i <= 8 {
            c.observe(c.next_ms(), q / 2, false).unwrap();
        }
        c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    }
    assert_eq!(c.pending.len(), RESPONSIVE_PENDING);
    assert_eq!(c.pending_bytes(), RETURN_WATERMARK);
    let now = c.next_ms();
    c.observe(now, q, false).unwrap();
    for slot in 0..5 {
        let t = now + slot * c.interval_ms();
        c.check(t).unwrap();
        assert_eq!(c.backpressured(), slot >= 3);
        assert_eq!(c.paced_slot(t, 0), Ok(None));
        assert_eq!(c.pending.len(), RESPONSIVE_PENDING);
        assert_eq!(c.balance, 0);
    }
    c.observe(c.next_ms(), q, true).unwrap();
    assert!(!c.backpressured());
    assert!(c.paced_slot(c.next_ms(), 0).unwrap().is_some());
}

#[test]
fn short_replies_spend_only_the_displaced_part_of_a_verified_prefix() {
    let mut c = primed();
    let q = c.cadence().bytes();
    let next = |c: &mut Controller, preview| {
        c.paced_slot_with_preview(c.next_ms(), 0, preview)
            .unwrap()
            .map(|wire| usize::from(wire) - 25)
    };
    assert_eq!(next(&mut c, 0), Some(q));
    assert_eq!(next(&mut c, 0), None);
    for _ in 0..7 {
        c.observe(c.next_ms(), q / 2, false).unwrap();
        assert_eq!(next(&mut c, 0), Some(q / 2));
    }

    // Half a quantum of slack remains. A smaller request would make
    // 28 quanta unreachable in 32 positions even with full replies.
    let preview = 3 * q / 4;
    assert_eq!(next(&mut c, preview), Some(q / 2));
    assert_eq!(c.reserved_ip, q / 2);
    assert_eq!(next(&mut c, preview), Some(q));
    assert_eq!(c.reserved_ip, q / 2);
    c.observe(c.next_ms(), preview, false).unwrap();
    assert_eq!(c.reserved_ip, 0);
    assert_eq!(c.balance, (q / 4) as i32);

    // A full receipt frees no fractional room. A half receipt frees
    // exactly half a quantum and exposes the remaining verified credit.
    c.observe(c.next_ms(), q, true).unwrap();
    assert_eq!(next(&mut c, 0), Some(q));
    c.observe(c.next_ms(), q / 2, true).unwrap();
    assert_eq!(next(&mut c, 0), Some(3 * q / 4));
    assert_eq!(c.balance, 0);
}

#[test]
fn pressure_can_borrow_one_slot_only_after_three_settled_windows() {
    let mut c = primed();
    let q = c.cadence().bytes();
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(None));
    for i in 1..=72 {
        let now = c.next_ms();
        assert_eq!(c.paced_slot_with_preview(now, 0, q), Ok(None));
        assert_eq!(c.reserved_ip, q);
        c.observe(now, q, false).unwrap();
        assert_eq!(c.balance, 0);
        if i == 71 {
            assert!(c.paced_slot(c.next_ms(), 0).unwrap().is_some());
        }
    }

    assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(None));
    for _ in 0..5 {
        assert!(c.paced_slot(c.next_ms(), 0).unwrap().is_some());
        assert_eq!(c.balance, -(q as i32));
    }
    // A real reply retires the head but cannot pay the advance twice.
    c.observe(c.next_ms(), q, true).unwrap();
    assert_eq!(c.balance, -(q as i32));
    c.observe(c.next_ms(), q, false).unwrap();
    assert_eq!(c.balance, 0);
    assert!(c.paced_slot(c.next_ms(), 0).unwrap().is_some());
}

#[test]
fn reservations_and_retirements_conserve_unspent_credit() {
    // Exercise the arithmetic in research/responsive/ledger.py through
    // the real controller. This is a deterministic sequence of legal
    // ledger operations. It makes no claim about attainable network RTTs.
    let mut c = primed();
    let q = c.cadence().bytes();
    let max = MAX_IMBALANCE_SLOTS * q as i32;
    let mut waiting = VecDeque::<usize>::new();
    let mut bytes = 0;
    let mut seed = 894713_u32;
    let mut sample = |limit: usize| {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed >> 8) as usize % limit
    };
    let credit = |c: &Controller, a: usize| c.balance + (a - c.reserved_ip) as i32;
    let (mut reservations, mut partial, mut suppressed) = (0, 0, 0);
    for step in 0..50_000 {
        let now = c.next_ms();
        let limit = c.preview_limit();
        // Alternate idle intervals with sustained and bursty input.
        let additions = match step % 257 {
            0..80 => 0,
            80..175 => 1,
            _ => sample(6),
        };
        for _ in 0..additions {
            let size = 54 + sample(1253);
            if bytes + size > limit {
                break;
            }
            c.check_return(now, size, false, waiting.iter().map(|&n| (n, false)))
                .unwrap();
            bytes += size;
            waiting.push_back(size);
        }
        let pending = c.pending_bytes();
        let before = credit(&c, bytes);
        let reserved = c.reserved_ip;
        c.paced_slot_with_preview(now, 0, bytes).unwrap();
        let displaced = q - (c.pending_bytes() - pending);
        let spent = before - credit(&c, bytes);
        assert!(c.reserved_ip <= bytes && bytes <= c.cadence().preview_bytes());
        assert!(spent >= 0 && spent <= displaced as i32);
        if pending < RETURN_WATERMARK {
            assert_eq!(spent, displaced as i32);
        } else {
            suppressed += usize::from(spent < displaced as i32);
        }
        reservations += usize::from(c.reserved_ip > reserved);
        assert!(!c.pending.is_empty() && c.pending.len() <= RESPONSIVE_PENDING);
        let room = RESPONSIVE_PENDING - c.pending.len();
        assert!(c.pending_bytes() + room * q >= RETURN_WATERMARK);
        assert!(c.balance >= -(q as i32) && credit(&c, bytes) <= max);

        // A prefix reservation may end halfway through a record.
        let stable = credit(&c, bytes);
        for _ in 0..sample(5) {
            let Some(size) = waiting.pop_front() else {
                break;
            };
            partial += usize::from(c.reserved_ip > 0 && c.reserved_ip < size);
            c.observe(now, size, false).unwrap();
            bytes -= size;
            assert_eq!(credit(&c, bytes), stable);
        }
        // A short service pause during each quiet phase fills the
        // watermark, with no change to the silence watchdog.
        if step % 257 >= 38
            && (step % 2 == 0 || sample(4) == 0)
            && let Some(head) = c.pending.front()
        {
            c.observe(now, head.size, true).unwrap();
            assert_eq!(credit(&c, bytes), stable);
        }
    }
    assert!(
        reservations > 100 && partial > 100 && suppressed > 100,
        "reservations={reservations} partial={partial} suppressed={suppressed}"
    );
}

#[test]
fn mixed_returns_never_run_out_of_receipt_positions_before_bytes() {
    let mut c = primed();
    let q = c.cadence().bytes();
    let mut seed = 314159_u32;
    let mut draw = |bound: usize| {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed >> 8) as usize % bound
    };
    let mut short = 0;
    let mut filled = 0;
    for i in 0..20_000 {
        let now = c.next_ms();
        // Exercise both quiescence and the near-slot 1,078-byte records
        // of the load study, interleaved with shorter IP and cover.
        if i % 47 < 28 {
            let size = if i % 5 == 0 { 1078 } else { 26 + draw(q - 25) };
            c.observe(now, size, false).unwrap();
        }
        if !c.pending.is_empty() && (i % 47 >= 28 || draw(4) == 0) {
            let size = c.pending.front().unwrap().size;
            c.observe(now, size, true).unwrap();
        }
        let issued = c.paced_slot(now, 0).unwrap();
        if let Some(target) = issued {
            let size = usize::from(target) - 25;
            assert!((MIN_RETURN..=q).contains(&size));
            short += usize::from(size < q);
        }
        let bytes = c.pending_bytes();
        let slots = RESPONSIVE_PENDING - c.pending.len();
        assert!(bytes + slots * q >= RETURN_WATERMARK);
        assert!(bytes < RETURN_WATERMARK + q);
        assert!(c.balance >= -(q as i32));
        filled += usize::from(slots == 0);
    }
    assert!(short > 100 && filled > 100);
}

#[test]
fn repeated_control_traffic_cannot_build_unbounded_demand_or_hide_silence() {
    let mut c = primed();
    let q = c.cadence().bytes();
    // One opening credit leaves 26 full requests. A missed grant leaves 27.
    for _ in 0..RESPONSIVE_WINDOW + 4 {
        c.paced_slot(c.next_ms(), 0).unwrap();
    }
    assert_eq!(c.pending.len(), RESPONSIVE_WINDOW + 3);
    assert_eq!(c.balance, 0);
    for _ in 0..60 {
        // A control record displaces two read grants. The second one
        // leaves enough outstanding work to suppress another request.
        c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
        assert!(c.pending_bytes() >= RETURN_WATERMARK);
        let last = c.progress.as_ref().unwrap().last_ms;
        assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(None));
        assert_eq!(c.progress.as_ref().unwrap().last_ms, last);
        assert_eq!(c.balance, 0);
        assert_eq!(c.reserved_ip, 0);
        for _ in 0..12 {
            c.observe(c.next_ms(), q, true).unwrap();
            assert!(!c.backpressured());
            c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
        }
        c.observe(c.next_ms(), q, true).unwrap();
        assert_eq!(c.pending.len(), RESPONSIVE_WINDOW + 3);
        assert!(c.pending_bytes() < RETURN_WATERMARK);
    }
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    let last = c.progress.as_ref().unwrap().last_ms;
    for i in 0..20 {
        let now = c.next_ms();
        c.check(now).unwrap();
        assert_eq!(
            c.backpressured(),
            i >= RESPONSIVE_PENDING - (RESPONSIVE_WINDOW + 4)
        );
        assert_eq!(c.paced_slot(now, 0), Ok(None));
    }
    assert_eq!(c.check(last + REPLY_TIMEOUT_MS), Err(Fault::Timeout));
}

#[test]
fn supplied_window_still_spends_available_ip_once() {
    let mut c = primed();
    let q = c.cadence().bytes();
    for _ in 0..RESPONSIVE_WINDOW + 5 {
        c.paced_slot(c.next_ms(), 0).unwrap();
    }
    assert!(c.pending_bytes() >= RETURN_WATERMARK);
    c.observe(c.next_ms(), 200, false).unwrap();
    assert_eq!(c.paced_slot_with_preview(c.next_ms(), 0, 700), Ok(None));
    assert_eq!((c.reserved_ip, c.balance), (700, 0));
    assert_eq!(c.paced_slot_with_preview(c.next_ms(), 0, 700), Ok(None));
    assert_eq!((c.reserved_ip, c.balance), (700, 0));
    c.observe(c.next_ms(), 700, false).unwrap();
    c.observe(c.next_ms(), q, true).unwrap();
    assert_eq!((c.reserved_ip, c.balance), (0, 0));
    assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(Some(q as u16 + 25)));
}

#[test]
fn clock_is_chosen_once_with_the_same_rtt_admission_as_the_reference() {
    for rtt in 0..=334 {
        let c = responsive(rtt);
        assert_eq!(c.cadence().receive_slots(), 24);
        let interval = match rtt {
            0..=120 => 6,
            121..=160 => 8,
            161..=200 => 10,
            201..=244 => 12,
            245..=286 => 14,
            287..=328 => 16,
            _ => 19,
        };
        assert_eq!(c.interval_ms(), interval);
        assert_eq!(c.prefill_ms(), interval.max(14));
        assert!(c.reserve_slots() < c.cadence().receive_slots());
        assert_eq!(c.lead_ms(), if interval <= 10 { interval } else { 8 });
    }
    let fast = Cadence::Responsive;
    for peak in 0..=350 {
        for range in [0, 1, 7, 8, 9, 19, 51, 125, peak] {
            if range > peak {
                continue;
            }
            let run = |cadence: Cadence| {
                let mut s = cadence.probes().map(|n| (n, usize::from(n), peak));
                s[0].2 = 899;
                s[3].2 -= range;
                Controller::measured_for(cadence, &s)
            };
            let a = run(Cadence::Reference);
            let b = run(fast);
            assert_eq!(a.err(), b.as_ref().err().copied());
            if let Ok(c) = b {
                assert!(peak + range + c.lead_ms() <= 21 * c.interval_ms());
                assert!(c.prefill() < RESPONSIVE_PENDING);
                assert!(c.prefill() as u64 * c.prefill_ms() < REPLY_TIMEOUT_MS);
            }
        }
    }
}

#[test]
fn timing_train_reuses_the_existing_primer_and_can_only_select_once() {
    use crate::schedule::{Event, Schedule};
    let mut reference = controller();
    reference.enable_queue_tolerance();
    assert!(!reference.begin_train());
    let mut c = responsive(36);
    assert!(!c.begin_train());
    c.enable_queue_tolerance();
    assert!(c.begin_train());
    assert!(!c.begin_train());
    let mut s = Schedule::new();
    let writes = std::array::from_fn::<_, TRAIN_SLOTS, _>(|i| (i + 1) as u64 * TRAIN_MS);
    let replies = std::array::from_fn::<_, TRAIN_SLOTS, _>(|i| 42 + i as u64 * 18);
    for n in 1..=RESPONSIVE_PREFILL {
        let now = s.deadline();
        c.check(now).unwrap();
        assert_eq!(s.tick(now, &c, true), Some(Event::Prepare));
        let period = if n <= TRAIN_SLOTS { TRAIN_MS } else { 14 };
        assert_eq!(s.deadline(), now + period);
        assert_eq!(c.interval_ms(), TRAIN_MS);
        assert_eq!(c.confirm_train(&writes, &replies), n == RESPONSIVE_PREFILL);
        assert!(c.paced_slot(now, 0).unwrap().is_some());
        assert_eq!(c.next_ms(), now + period);
        assert_eq!(
            s.tick(s.deadline(), &c, true),
            Some(Event::Transmit {
                read: n > PRIME_WRITES,
                admit: n == RESPONSIVE_PREFILL
            })
        );
        if n > PRIME_WRITES {
            c.observe(now + period, c.cadence().bytes(), true).unwrap();
        }
    }
    assert_eq!(c.pending.len(), PRIME_WRITES);
    assert_eq!(c.interval_ms(), 19);
    assert_eq!(c.prefill_ms(), 14);
    assert_eq!(c.window_slots(), 2);
    assert!(!c.begin_train());
    assert!(!c.confirm_train(&writes, &writes));
    let regular = c.next_ms();
    assert_eq!(s.deadline(), regular + 19 - c.lead_ms());
    assert_eq!(s.tick(s.deadline(), &c, true), Some(Event::Prepare));
    assert_eq!(s.deadline(), regular + 19);
}

#[test]
fn compressed_receipts_and_a_single_delayed_sample_cannot_set_the_clock() {
    let marks = |start, gap| std::array::from_fn::<_, TRAIN_SLOTS, _>(|i| start + gap * i as u64);
    let writes = marks(6, 6);
    let mut rx = marks(102, 7);
    assert_eq!(spacing(&writes, &rx, 6), Some(6));
    assert_eq!(spacing(&writes, &rx, 8), Some(7));
    rx[9] = 355;
    assert_eq!(spacing(&writes, &rx, 6), Some(6));
    assert_eq!(spacing(&marks(6, 12), &marks(170, 0), 6), Some(12));
    assert_eq!(spacing(&writes, &marks(35, 8), 6), Some(8));
    assert_eq!(spacing(&writes, &marks(5, 9), 6), None);
    assert_eq!(spacing(&marks(6, 5), &rx, 6), None);
    assert_eq!(spacing(&[u64::MAX; 10], &[u64::MAX; 10], 6), None);
    rx[4] = rx[3] - 1;
    assert_eq!(spacing(&writes, &rx, 6), None);
}

#[test]
fn delayed_prefix_is_a_brake_never_an_accelerator() {
    let tx = [0, 7, 15, 23, 31, 38, 44, 50];
    let rx = [207, 225, 244, 260, 277, 294, 312, 331];
    for n in 6..=8 {
        assert!(spacing(&tx[..n], &rx[..n], 12).unwrap() >= 17);
        assert_eq!(spacing(&tx[..n], &rx[..n], 26), Some(26));
        assert_eq!(spacing(&tx[..n], &rx[..n - 1], 12), None);
    }
    assert_eq!(spacing(&tx[..5], &rx[..5], 12), None);
    assert_eq!(spacing(&[], &[], 6), None);
    assert_eq!(spacing(&[0; 11], &[0; 11], 6), None);
}

#[test]
fn invalid_or_late_train_keeps_the_six_probe_clock() {
    let mut c = responsive(176);
    c.enable_queue_tolerance();
    assert!(c.begin_train());
    for _ in 1..RESPONSIVE_PREFILL {
        c.paced_slot(c.next_ms(), 0).unwrap();
    }
    let w = std::array::from_fn::<_, TRAIN_SLOTS, _>(|i| (i + 1) as u64 * 6);
    assert!(!c.confirm_train(&w, &[u64::MAX; TRAIN_SLOTS]));
    assert!(!c.confirm_train(&w, &w.map(|t| t * 5 + 12)));
    c.paced_slot(c.next_ms(), 0).unwrap();
    assert!(!c.begin_train());
    assert_eq!(c.interval_ms(), 10);
    assert_eq!(c.check(REPLY_TIMEOUT_MS), Err(Fault::Timeout));
    assert!(!c.confirm_train(&w, &w));
}

#[test]
fn slow_service_requires_fresh_whole_quanta_and_still_has_two_deadlines() {
    let mut c = primed();
    let q = c.cadence().bytes();
    let start = c.next_ms();
    c.paced_slot(start, 0).unwrap().unwrap();
    // At 31 ms per quantum, 53 fully served slots take longer than the
    // old drain deadline of 900 + 53 * 14 = 1642 ms.
    for i in 1..=53 {
        let t = start + i * 31;
        c.observe(t, q, false).unwrap();
        assert_eq!(c.paced_slot(t, 0), Ok(None));
    }
    // Let the link catch up so that the silence check, not the age
    // limit, is the first deadline to fire.
    for i in 1..=20 {
        let t = start + 53 * 31 + i * c.interval_ms();
        c.observe(t, q, false).unwrap();
        assert_eq!(c.paced_slot(t, 0), Ok(None));
    }
    let last = start + 53 * 31 + 20 * c.interval_ms();
    assert_eq!(c.check(last + 899), Ok(()));
    assert_eq!(c.check(last + 900), Err(Fault::Timeout));
    assert_eq!(c.observe(last + 900, q, true), Err(Fault::Timeout));
    let mut c = primed();
    let start = c.next_ms();
    c.paced_slot(start, 0).unwrap().unwrap();
    // Now let continuous real traffic outlast the one-epoch budget plus
    // one period of paid padding for each of the 97 successful writes.
    for i in 1..=97 {
        let t = start + i * 31;
        c.observe(t, q, false).unwrap();
        c.paced_slot(t, 0).unwrap();
    }
    let limit = start + (EPOCH_SLOTS as u64 + 97) * c.prefill_ms();
    assert_eq!(c.check(limit - 1), Ok(()));
    assert_eq!(c.check(limit), Err(Fault::Timeout));
}

#[test]
fn service_before_issue_and_a_partial_quantum_cannot_buy_time() {
    let mut c = primed();
    let q = c.cadence().bytes();
    let start = c.next_ms();
    c.paced_slot(start, 0).unwrap().unwrap();
    c.observe(start + 800, q - 1, false).unwrap();
    assert_eq!(c.check(start + 899), Ok(()));
    assert_eq!(c.check(start + 900), Err(Fault::Timeout));

    let mut c = primed();
    let start = c.next_ms();
    c.paced_slot(start, 0).unwrap().unwrap();
    c.observe(start + 800, q, false).unwrap();
    assert_eq!(c.check(start + 913), Ok(()));
    assert_eq!(c.check(start + 914), Err(Fault::Timeout));
}

#[test]
fn size_pairs_measure_both_directions_before_the_clock_is_frozen() {
    let c = Cadence::Responsive;
    assert_eq!(
        std::array::from_fn(|i| c.probe_bytes(i)),
        [1152, 1152, 128, 128, 1152, 1152]
    );
    for (up, down, period) in [
        (0, 0, 6),
        (0, 4, 6),
        (8, 0, 10),
        (0, 8, 10),
        (8, 8, 10),
        (5, 12, 16),
        (12, 5, 16),
        (16, 8, 22),
        (32, 0, 38),
    ] {
        let mut s = c.probes().map(|n| (n, usize::from(n) - 25, 30));
        s[0].2 = 874;
        s[2].2 += down;
        s[4].2 += up + down;
        s[5].2 += up;
        let mut ctrl = Controller::measured_for(c, &s).unwrap();
        assert_eq!(ctrl.interval_ms(), period);
        for i in 0..=2 * EPOCH_SLOTS {
            let now = ctrl.next_ms();
            let target = ctrl.paced_slot(now, (i % 7) * 142).unwrap().unwrap();
            ctrl.observe(now, usize::from(target) - 25, true).unwrap();
            assert_eq!(ctrl.interval_ms(), period);
        }
    }
}

#[test]
fn a_profile_cannot_change_mid_probe_or_accept_a_drifting_offset() {
    let fast = Cadence::Responsive;
    assert_eq!(
        Controller::measured_for(fast, &samples(42)).err(),
        Some(Fault::Calibration)
    );
    for offset in [-64i32, -63, 0, 63, 64] {
        let mut s = fast
            .probes()
            .map(|n| (n, (i32::from(n) - offset) as usize, 97));
        assert_eq!(
            Controller::measured_for(fast, &s).is_ok(),
            offset.abs() <= 63
        );
        s[5].1 += 1;
        assert_eq!(
            Controller::measured_for(fast, &s).err(),
            Some(Fault::Calibration)
        );
    }
}

#[test]
fn a_primed_window_has_a_hard_receipt_cap_and_no_extra_time_for_silence() {
    let mut c = responsive(35);
    c.enable_queue_tolerance();
    for _ in 0..c.prefill() {
        c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    }
    assert!(!c.backpressured());
    assert_eq!(c.pending.len(), RESPONSIVE_PREFILL);
    for i in 0..40 {
        assert_eq!(c.paced_slot(c.next_ms(), 0), Ok(None));
        assert_eq!(c.pending.len(), RESPONSIVE_PREFILL);
        // The single opening credit buys one slot. Without a grant the
        // next suppression already reaches the virtual receipt limit.
        assert_eq!(c.backpressured(), i >= 1);
    }
    assert_eq!(c.check(899), Ok(()));
    assert_eq!(c.check(900), Err(Fault::Timeout));
    assert_eq!(
        c.observe(900, c.cadence().bytes(), true),
        Err(Fault::Timeout)
    );

    let mut c = responsive(35);
    let q = c.cadence().bytes();
    c.enable_queue_tolerance();
    for _ in 0..c.prefill() {
        let t = c.next_ms();
        c.paced_slot(t, 0).unwrap().unwrap();
        c.observe(t, q, true).unwrap();
    }
    c.paced_slot(c.next_ms(), 0).unwrap().unwrap();
    for number in 1..=90 {
        let now = c.next_ms();
        c.observe(now, q, false).unwrap();
        assert_eq!(c.backpressured(), number >= 84);
        assert_eq!(c.paced_slot(now, 0), Ok(None));
        assert_eq!(c.pending.len(), 1);
        assert_eq!(c.interval_ms(), 6);
    }
    let size = c.pending[0].size;
    c.observe(c.next_ms(), size, true).unwrap();
    assert!(!c.backpressured());
}

fn queued() -> Controller {
    let mut c = controller();
    c.enable_queue_tolerance();
    c
}

// Keep one receipt behind a full-rate download. No other request should
// enter the FIFO, even across accounting boundaries.
fn download(slots: usize) -> (Controller, u64) {
    let mut c = queued();
    for _ in 0..c.prefill() {
        let now = c.next_ms();
        let reply = c.paced_slot(now, 0).unwrap().unwrap() as usize - 25;
        c.observe(now, reply, true).unwrap();
    }
    let first = c.next_ms();
    assert!(c.paced_slot(first, 0).unwrap().is_some());
    for n in 1..=slots {
        let now = c.next_ms();
        assert_eq!(now, first + n as u64 * SLOT_MS);
        c.observe(now, SLOT_BYTES, false).unwrap();
        assert_eq!(c.backpressured(), n >= MAX_PENDING);
        assert_eq!(c.paced_slot(now, 0), Ok(None));
        assert_eq!(c.pending.len(), 1);
        assert_eq!(c.pending.front().unwrap().sent, first);
    }
    (c, first)
}

#[test]
fn padding_preserves_a_live_receipt_and_does_not_grant_credit_to_its_successor() {
    let (mut c, _) = download(EPOCH_SLOTS + 1);
    let now = c.next_ms();
    let oldest = c.pending.front().unwrap().size;
    c.observe(now, oldest, true).unwrap();
    assert!(!c.backpressured());
    assert_eq!(c.paced_slot(now, 0), Ok(Some(MIN_RETURN as u16 + 25)));
    assert_eq!(c.check(now + REPLY_TIMEOUT_MS), Err(Fault::Timeout));

    let (mut c, _) = download(EPOCH_SLOTS + 1);
    let oldest = c.pending.front().unwrap().size;
    assert_eq!(c.observe(c.next_ms(), oldest - 1, true), Err(Fault::Reply));
    assert_eq!(c.paced_slot(c.next_ms(), 0), Err(Fault::Reply));
}

#[test]
fn padding_never_excuses_silence_or_unbounded_service() {
    let (mut c, _) = download(EPOCH_SLOTS + 1);
    let expiry = c.last_ms + REPLY_TIMEOUT_MS;
    assert_eq!(c.check(expiry - 1), Ok(()));
    assert_eq!(c.check(expiry), Err(Fault::Timeout));

    let (mut c, first) = download(3 * EPOCH_SLOTS - 1);
    assert_eq!(c.check(first + 3 * MAX_QUEUED_MS - 1), Ok(()));
    assert_eq!(c.check(first + 3 * MAX_QUEUED_MS), Err(Fault::Timeout));
}

#[test]
fn early_or_overfilled_writes_are_never_padding() {
    let mut c = queued();
    assert!(c.paced_slot(0, 0).unwrap().is_some());
    assert_eq!(c.paced_slot(1, 0), Err(Fault::Clock));
    assert_eq!(queued().paced_slot(0, SLOT_BYTES), Err(Fault::Overload));
}

#[test]
fn service_time_requires_settled_whole_slots_and_never_excuses_a_stall() {
    for (bytes, deadline) in [(0, 900), (911, 900), (912, 938), (1824, 976)] {
        let mut c = queued();
        issue(&mut c);
        if bytes != 0 {
            c.observe(300, bytes, false).unwrap();
        }
        assert_eq!(c.check(deadline - 1), Ok(()));
        assert_eq!(c.check(deadline), Err(Fault::Timeout));
        assert_eq!(c.observe(deadline, SLOT_BYTES, true), Err(Fault::Timeout));
        assert_eq!(c.fault(), Some(Fault::Timeout));
    }

    // A validated but unsettled preview cannot inflate the service budget.
    let mut c = queued();
    issue(&mut c);
    c.check_return(850, SLOT_BYTES, false, std::iter::empty())
        .unwrap();
    assert_eq!(c.check(900), Err(Fault::Timeout));
    // Idle time is still capped even when a large record just cleared.
    let mut c = queued();
    issue(&mut c);
    c.observe(10, SLOT_BYTES * 2, false).unwrap();
    assert_eq!(c.check(910), Err(Fault::Timeout));
}

#[test]
fn progress_is_local_to_each_request_and_cannot_release_an_unmatched_reply() {
    let mut c = queued();
    let first = issue(&mut c);
    c.observe(1, SLOT_BYTES * 2, false).unwrap();
    c.observe(2, first, true).unwrap();
    let issued = c.next_ms();
    issue(&mut c);
    assert_eq!(c.check(issued + REPLY_TIMEOUT_MS), Err(Fault::Timeout));

    let mut c = queued();
    let first = issue(&mut c);
    c.observe(850, SLOT_BYTES, false).unwrap();
    assert_eq!(c.observe(920, first - 1, true), Err(Fault::Reply));
    assert_eq!(c.check(921), Err(Fault::Reply));
}

#[test]
fn a_busy_stream_is_still_bounded_by_one_period() {
    let mut c = queued();
    for _ in 0..MAX_PENDING {
        issue(&mut c);
    }
    assert!(c.backpressured());
    assert_eq!(c.slot(c.next_ms(), 0), Err(Fault::Timeout));

    let mut c = queued();
    for _ in 0..EPOCH_SLOTS {
        let now = c.next_ms();
        issue(&mut c);
        // A busy application cannot indefinitely mask a missing response.
        c.observe(now, SLOT_BYTES - MIN_RETURN, false).unwrap();
    }
    assert_eq!(c.pending.len(), EPOCH_SLOTS);
    assert_eq!(c.slot(c.next_ms(), 0), Err(Fault::Timeout));
}

#[test]
fn pressure_reuses_only_committed_cover_above_prefill() {
    let mut c = queued();
    for _ in 0..MAX_PENDING {
        issue(&mut c);
    }
    let floor = c.prefill() * SLOT_BYTES;
    let mut shortened = false;
    let mut full = false;
    // One full slot of authenticated service per tick, with one tick
    // of data in the stream before the cover at the head of the queue.
    c.observe(c.next_ms(), SLOT_BYTES, false).unwrap();
    for _ in 0..PREFILL_SLOTS * 2 {
        let now = c.next_ms();
        let committed: usize = c.pending.iter().map(|p| p.size).sum();
        let balanced = c.balance == 0;
        let oldest = c.pending.front().unwrap().size;
        let next = issue(&mut c);
        assert_eq!(c.pending.len(), MAX_PENDING + 1);
        if balanced {
            assert_eq!(c.balance, 0);
            assert!(SLOT_BYTES - next <= committed.saturating_sub(floor));
            shortened |= next < SLOT_BYTES;
            full |= shortened && next == SLOT_BYTES;
        }
        c.observe(now, oldest, true).unwrap();
    }
    assert!(shortened && full);
}

#[test]
fn a_missing_receipt_expires_at_the_absolute_age_even_with_continuous_service() {
    let mut c = queued();
    for _ in 0..c.prefill() {
        let now = c.next_ms();
        let reply = issue(&mut c);
        c.observe(now, reply, true).unwrap();
    }
    let start = c.next_ms();
    for _ in 0..EPOCH_SLOTS {
        let now = c.next_ms();
        issue(&mut c);
        c.observe(now, SLOT_BYTES - MIN_RETURN, false).unwrap();
    }
    // Check just the clock, without attempting to append another request.
    assert_eq!(c.check(start + MAX_QUEUED_MS - 1), Ok(()));
    assert_eq!(c.check(start + MAX_QUEUED_MS), Err(Fault::Timeout));
}

// Test peer uses the 25-byte calibration difference seen in the fixture.
fn issue(ctrl: &mut Controller) -> usize {
    let target = ctrl.slot(ctrl.next_ms(), 0).unwrap().unwrap();
    let returned = usize::from(target) - 25;
    assert!((MIN_RETURN..=SLOT_BYTES).contains(&returned));
    returned
}

fn immediate(ctrl: &mut Controller) -> usize {
    let now = ctrl.next_ms();
    let size = issue(ctrl);
    ctrl.observe(now, size, true).unwrap();
    size
}

#[test]
fn calibration_requires_the_complete_probe_sequence_and_one_bounded_offset() {
    let good = samples(31);
    for i in 0..good.len() {
        for bad in [
            (good[i].0, good[i].1 + 1, 31),
            (good[i].0, usize::MAX, 31),
            (0, 0, 31),
            (u16::MAX, usize::from(u16::MAX), 31),
            good[(i + 1) % good.len()],
        ] {
            let mut records = good.clone();
            records[i] = bad;
            assert_eq!(
                Controller::measured(&records).unwrap_err(),
                Fault::Calibration
            );
        }
        assert_eq!(
            Controller::measured(&good[..i]).unwrap_err(),
            Fault::Calibration
        );
    }
    let mut extra = good.clone();
    extra.push(good[0]);
    assert_eq!(
        Controller::measured(&extra).unwrap_err(),
        Fault::Calibration
    );
    for delta in [-64i16, -63, 0, 63, 64] {
        let adjusted: Vec<_> = good
            .iter()
            .map(|&(n, _, ms)| (n, (n as i16 - delta) as usize, ms))
            .collect();
        let calibrated = Controller::measured(&adjusted);
        if delta.abs() > 63 {
            assert_eq!(calibrated.unwrap_err(), Fault::Calibration);
        } else {
            let mut ctrl = calibrated.unwrap();
            assert_eq!(
                ctrl.slot(0, 0),
                Ok(Some((SLOT_BYTES as i16 + delta) as u16))
            );
            ctrl.observe(10, SLOT_BYTES, true).unwrap();
        }
    }
}

#[test]
fn economy_schedule_is_fixed_before_the_workload() {
    assert_eq!(SLOT_BYTES, 912);
    assert_eq!(SLOT_MS, 38);
    assert_eq!(PROBES, [849, 128, 849, 128, 849, 128]);
    let mut ctrl = Controller::measured(&samples(40)).unwrap();
    assert_eq!(ctrl.lead_ms(), 8);
    assert_eq!(ctrl.reserve_slots(), MIN_RESERVE);
    assert_eq!(ctrl.window_slots(), 2);
    assert_eq!(ctrl.prefill(), PREFILL_SLOTS);
    assert_eq!(ctrl.slot(0, SLOT_BYTES + 1), Err(Fault::Overload));
}

#[test]
fn short_paths_keep_the_startup_cushion_and_drain_only_after_admission() {
    // At constant RTT the encoder lead is 8 ms. The two shorter
    // reserves end at 76 and 114 ms of total estimated flight.
    for (rtt, reserve, prefill) in [
        (0, 5, 11),
        (68, 5, 11),
        (69, 6, 11),
        (106, 6, 11),
        (107, 7, 11),
        (182, 7, 11),
        (183, 8, 13),
        (334, 11, 19),
    ] {
        let mut ctrl = Controller::measured(&samples(rtt)).unwrap();
        assert_eq!((ctrl.reserve_slots(), ctrl.prefill()), (reserve, prefill));
        assert_eq!(ctrl.read_ahead(), rtt <= 68);
        for _ in 0..prefill {
            assert_eq!(issue(&mut ctrl), SLOT_BYTES);
        }
        assert_eq!(issue(&mut ctrl), MIN_RETURN);
        assert_eq!(ctrl.read_ahead(), rtt <= 68);
    }
    let mut jitter = samples(40);
    jitter[4].2 = 56;
    let ctrl = Controller::measured(&jitter).unwrap();
    assert_eq!(ctrl.reserve_slots(), 6);
    assert!(!ctrl.read_ahead());
}

#[test]
fn deep_queue_only_spends_the_remaining_budget_once() {
    let mut ctrl = controller();
    for _ in 0..ctrl.prefill() {
        issue(&mut ctrl);
    }
    // Two slots of startup headroom permit two minimum replies and
    // one partial reduction. Then only delivered data frees more space.
    assert_eq!(issue(&mut ctrl), MIN_RETURN);
    assert_eq!(issue(&mut ctrl), MIN_RETURN);
    assert_eq!(issue(&mut ctrl), SLOT_BYTES - 2 * MIN_RETURN);
    assert_eq!(ctrl.balance, 0);
    assert_eq!(issue(&mut ctrl), SLOT_BYTES);
    ctrl.observe(ctrl.next_ms(), 87, false).unwrap();
    assert_eq!(issue(&mut ctrl), SLOT_BYTES - 87);
    assert_eq!(issue(&mut ctrl), SLOT_BYTES);
    assert_eq!(ctrl.balance, 0);
}

#[test]
fn delay_and_jitter_raise_the_reserve_with_a_hard_upper_bound() {
    let mut high = samples(181);
    high[4].2 = 204;
    let mut ctrl = Controller::measured(&high).unwrap();
    assert_eq!(ctrl.lead_ms(), 11);
    assert_eq!(ctrl.reserve_slots(), 9);
    assert_eq!(ctrl.prefill(), 15);
    for _ in 0..15 {
        assert_eq!(issue(&mut ctrl), SLOT_BYTES);
    }
    assert_eq!(ctrl.next_ms(), 15 * PREFILL_MS);
    assert_eq!(issue(&mut ctrl), MIN_RETURN);
    assert_eq!(ctrl.next_ms(), 15 * PREFILL_MS + SLOT_MS);
    for _ in 0..7 {
        ctrl.observe(ctrl.next_ms(), SLOT_BYTES, true).unwrap();
    }
    assert_eq!(issue(&mut ctrl), SLOT_BYTES);

    let mut jitter = samples(60);
    jitter[2].2 = 134;
    let c = Controller::measured(&jitter).unwrap();
    assert_eq!(c.lead_ms(), 14);
    assert_eq!(c.reserve_slots(), 8);
    assert_eq!(c.prefill(), 13);
    assert_eq!(c.window_slots(), 6);

    let max = Controller::measured(&samples(334)).unwrap();
    assert_eq!(max.reserve_slots(), 11);
    assert_eq!(max.prefill(), 19);
    assert_eq!(max.window_slots(), 9);
    for rtt in [335, 900, u64::MAX] {
        assert_eq!(
            Controller::measured(&samples(rtt)).unwrap_err(),
            Fault::Latency
        );
    }
    let mut unstable = samples(8);
    unstable[5].2 = 200;
    assert_eq!(Controller::measured(&unstable).unwrap_err(), Fault::Latency);
}

#[test]
fn economy_uses_its_own_slot_size_for_limits_and_substitution() {
    let mut ctrl = Controller::measured(&samples(0)).unwrap();
    assert_eq!(ctrl.slot(0, 912), Ok(None));
    assert_eq!(ctrl.slot(14, 912 - 44), Ok(None));
    assert_eq!(ctrl.slot(28, 912 - 45), Ok(Some(937)));
    ctrl.observe(30, 912, true).unwrap();
    assert_eq!(ctrl.observe(31, 16 * 912, false), Ok(()));
    assert_eq!(ctrl.observe(32, 26, false), Err(Fault::Overload));
}

#[test]
fn polls_and_late_wakeups_never_create_extra_transmissions() {
    let mut ctrl = controller();
    assert_eq!(ctrl.next_ms(), 0);
    for i in 0..PREFILL_SLOTS {
        assert_eq!(ctrl.next_ms(), i as u64 * 14);
        assert_eq!(immediate(&mut ctrl), SLOT_BYTES);
        assert_eq!(ctrl.slot(ctrl.next_ms() - 1, 0), Ok(None));
    }
    assert_eq!(ctrl.next_ms(), PREFILL_SLOTS as u64 * PREFILL_MS);
    assert_eq!(ctrl.slot(10_000, 0), Ok(Some(937)));
    assert_eq!(ctrl.next_ms(), 10_038);
    assert_eq!(ctrl.slot(10_000, 0), Ok(None));
    assert_eq!(ctrl.slot(10_037, 0), Ok(None));
    assert_eq!(ctrl.slot(10_038, 0), Ok(Some(937)));
    assert_eq!(ctrl.observe(10_037, SLOT_BYTES, true), Err(Fault::Clock));
    assert_eq!(ctrl.slot(10_076, 0), Err(Fault::Clock));
    assert_eq!(controller().slot(u64::MAX, 0), Err(Fault::Clock));
}

#[test]
fn only_authenticated_cover_releases_the_reserve() {
    let mut ctrl = controller();
    for _ in 0..PREFILL_SLOTS {
        assert_eq!(issue(&mut ctrl), SLOT_BYTES);
    }
    assert_eq!(issue(&mut ctrl), 128);
    for _ in MIN_RESERVE..PREFILL_SLOTS {
        ctrl.observe(ctrl.next_ms(), SLOT_BYTES, true).unwrap();
    }
    // A real record the size of a pending reply leaves the reserve intact.
    ctrl.observe(ctrl.next_ms(), SLOT_BYTES, false).unwrap();
    assert_eq!(issue(&mut ctrl), 128);
    ctrl.observe(ctrl.next_ms(), SLOT_BYTES, true).unwrap();
    assert_eq!(issue(&mut ctrl), SLOT_BYTES);
}

#[test]
fn real_uploads_replace_cover_and_do_not_create_phantom_replies() {
    let mut ctrl = controller();
    assert_eq!(ctrl.slot(0, SLOT_BYTES), Ok(None));
    assert_eq!(ctrl.slot(14, SLOT_BYTES - 44), Ok(None));
    assert_eq!(ctrl.slot(28, SLOT_BYTES - 45), Ok(Some(937)));
    assert_eq!(ctrl.next_ms(), 42);
    ctrl.observe(35, SLOT_BYTES, true).unwrap();
    assert_eq!(ctrl.observe(38, SLOT_BYTES, true), Err(Fault::Reply));
    assert_eq!(ctrl.next_ms(), u64::MAX);
    assert_eq!(ctrl.slot(42, 0), Err(Fault::Reply));
    assert_eq!(controller().slot(0, SLOT_BYTES + 1), Err(Fault::Overload));
}

#[test]
fn missing_reordered_or_malformed_responses_stop_the_channel() {
    let mut ctrl = controller();
    for _ in 0..MAX_PENDING {
        issue(&mut ctrl);
    }
    assert_eq!(ctrl.slot(ctrl.next_ms(), 0), Err(Fault::Timeout));
    assert_eq!(ctrl.observe(800, SLOT_BYTES, true), Err(Fault::Timeout));

    let mut ctrl = controller();
    issue(&mut ctrl);
    ctrl.observe(899, 80, false).unwrap();
    assert_eq!(ctrl.check(900), Err(Fault::Timeout));
    assert_eq!(ctrl.slot(900, 0), Err(Fault::Timeout));
    assert_eq!(ctrl.observe(901, SLOT_BYTES, true), Err(Fault::Timeout));

    let mut ctrl = controller();
    issue(&mut ctrl);
    assert_eq!(ctrl.observe(15, 128, true), Err(Fault::Reply));
    assert_eq!(ctrl.observe(16, SLOT_BYTES, true), Err(Fault::Reply));
    assert_eq!(
        controller().observe(0, usize::MAX, false),
        Err(Fault::Overload)
    );
    assert_eq!(controller().observe(0, usize::MAX, true), Err(Fault::Reply));
}

#[test]
fn closing_settles_the_budget_and_carries_late_records_without_an_extra_slot() {
    let mut ctrl = controller();
    let mut total = 0;
    for _ in 0..PREFILL_SLOTS + EPOCH_SLOTS - CLOSING_SLOTS {
        total += immediate(&mut ctrl);
    }
    // A small incoming record during closing changes subsequent allocations.
    total += immediate(&mut ctrl);
    ctrl.observe(ctrl.next_ms(), 74, false).unwrap();
    total += 74;
    total += immediate(&mut ctrl) + immediate(&mut ctrl);
    assert_eq!(total, (PREFILL_SLOTS - 2 + 120) * SLOT_BYTES);

    // Reproduce the 74-byte overshoot in the original experiment. It
    // cannot be hidden on the final drain, but costs no additional slot.
    ctrl.observe(ctrl.next_ms(), 74, false).unwrap();
    total += 74;
    for _ in 0..EPOCH_SLOTS {
        total += immediate(&mut ctrl);
    }
    assert_eq!(total, (PREFILL_SLOTS - 2 + 240) * SLOT_BYTES);
    assert_eq!(
        ctrl.next_ms(),
        PREFILL_SLOTS as u64 * PREFILL_MS + 240 * SLOT_MS
    );
}

#[test]
fn modest_bursts_can_drain_but_persistent_imbalance_faults() {
    let mut ctrl = controller();
    for _ in 0..PREFILL_SLOTS {
        issue(&mut ctrl);
    }
    ctrl.observe(ctrl.next_ms(), 8 * SLOT_BYTES, false).unwrap();
    for _ in 0..10 {
        assert_eq!(issue(&mut ctrl), 128);
    }
    assert!(ctrl.balance < 2 * SLOT_BYTES as i32);
    assert_eq!(
        ctrl.observe(ctrl.next_ms(), 17 * SLOT_BYTES, false),
        Err(Fault::Overload)
    );
    assert_eq!(ctrl.slot(ctrl.next_ms(), 0), Err(Fault::Overload));

    let mut ctrl = controller();
    for _ in 0..18 {
        assert_eq!(ctrl.slot(ctrl.next_ms(), SLOT_BYTES), Ok(None));
    }
    assert_eq!(ctrl.slot(ctrl.next_ms(), SLOT_BYTES), Err(Fault::Overload));
}

#[test]
fn a_day_on_the_virtual_clock_never_restarts_prefill_or_forgets_debt() {
    let mut ctrl = controller();
    let mut clock = crate::schedule::Schedule::new();
    let mut admissions = 0;
    for _ in 0..PREFILL_SLOTS + 19_000 * EPOCH_SLOTS {
        let prepare = clock.deadline();
        assert_eq!(
            clock.tick(prepare, &ctrl, true),
            Some(crate::schedule::Event::Prepare)
        );
        let target = ctrl.slot(prepare, 0).unwrap().unwrap();
        let write = clock.deadline();
        let Some(crate::schedule::Event::Transmit { admit, read }) = clock.tick(write, &ctrl, true)
        else {
            panic!()
        };
        admissions += usize::from(admit);
        assert!(admissions == 0 || read);
        ctrl.observe(write, usize::from(target) - 25, true).unwrap();
    }
    assert!(clock.deadline() > 86_400_000);
    assert_eq!(admissions, 1);
    assert_eq!(ctrl.slots, PREFILL_SLOTS);
    assert!(ctrl.pending.is_empty());
    assert_eq!(ctrl.balance, 0);
}

#[test]
fn rollover_preserves_inflight_credit_and_the_original_timeout() {
    let mut ctrl = controller();
    for _ in 0..PREFILL_SLOTS + EPOCH_SLOTS - 1 {
        immediate(&mut ctrl);
    }
    let at = ctrl.next_ms();
    issue(&mut ctrl);
    ctrl.observe(at, 128, false).unwrap();
    assert_eq!(ctrl.slots, ctrl.prefill());
    issue(&mut ctrl);
    assert_eq!(ctrl.balance, 128);
    assert_eq!(ctrl.pending.len(), 2);
    assert_eq!(ctrl.check(at + REPLY_TIMEOUT_MS), Err(Fault::Timeout));
}

#[test]
fn three_active_epochs_and_a_quiet_epoch_settle_across_reserves() {
    // The local fixture's UDP payloads plus 54 bytes of framing. Give the
    // simulated TCP receiver one quantum per tick after building a backlog.
    // Deliver complete records only, even when a read splits one or spans many.
    let mut burst: [&[usize]; 12] = [&[]; 12];
    burst[0] = &[1254, 1227, 806];
    let steady: [&[usize]; 4] = [&[167], &[431], &[545], &[]];
    let idle: [&[usize]; 1] = [&[]];

    for rtt in [30, 80, 162, 202, 240, 262, 334] {
        for pattern in [&idle[..], &steady, &burst] {
            let ctrl = Controller::measured(&samples(rtt)).unwrap();
            simulate(ctrl, pattern);
        }
    }
}

fn simulate(mut ctrl: Controller, pattern: &[&[usize]]) {
    let prefill = ctrl.prefill();
    let quantum = SLOT_BYTES;
    let mut stream = VecDeque::new();
    let mut written = 0;
    let mut read = 0;
    for i in 0..prefill + 4 * EPOCH_SLOTS {
        let time = ctrl.next_ms();
        let cover = issue(&mut ctrl);
        written += cover;
        stream.push_back((written, cover, true));
        let slot = i.saturating_sub(prefill) % EPOCH_SLOTS;
        if i < prefill + 3 * EPOCH_SLOTS && (12..108).contains(&slot) {
            for &size in pattern[(slot - 12) % pattern.len()] {
                written += size;
                stream.push_back((written, size, false));
            }
        }
        // Model the longer startup queue even for a shorter running reserve.
        if i >= (prefill + 3) / 2 {
            read += quantum;
            assert!(read <= written);
            while stream.front().is_some_and(|&(end, _, _)| end <= read) {
                let (_, size, cover) = stream.pop_front().unwrap();
                ctrl.observe(time, size, cover).unwrap();
            }
        }
        if slot + 1 == EPOCH_SLOTS {
            let epoch = (i - prefill) / EPOCH_SLOTS;
            let target = (prefill - 2 + (epoch + 1) * 120) * quantum;
            // Only complete IP records have been charged. A deeper reserve
            // can hold late records past the three closing transmissions.
            let unseen: usize = stream
                .iter()
                .filter(|(_, _, cover)| !cover)
                .map(|(_, size, _)| size)
                .sum();
            assert_eq!(
                written - unseen,
                target.checked_add_signed(ctrl.balance as isize).unwrap()
            );
            assert!(written.abs_diff(target) <= 2 * quantum);
            if prefill == PREFILL_SLOTS || epoch == 3 {
                assert_eq!(written, target);
                assert_eq!(ctrl.balance, 0);
            }
        }
    }
}

#[test]
fn session_rate_is_stable_and_never_uses_an_extra_slot() {
    for rtt in [0, 40, 145, 300, 334] {
        let mut c = Controller::measured(&samples(rtt)).unwrap();
        for _ in 0..c.prefill() {
            immediate(&mut c);
        }
        for _ in 0..10 {
            let at = c.next_ms();
            immediate(&mut c);
            assert_eq!(c.next_ms() - at, SLOT_MS);
        }
    }
}

#[test]
fn handshake_delay_never_inflates_the_frozen_window_or_bypasses_checks() {
    let mut measurements = samples(160);
    measurements[0].2 = 321;
    measurements[1].2 = 369;
    let ctrl = Controller::measured(&measurements).unwrap();
    assert_eq!(ctrl.lead_ms(), 8);
    assert_eq!(ctrl.window_slots(), 5);
    measurements[1].2 = 901;
    assert_eq!(
        Controller::measured(&measurements).unwrap_err(),
        Fault::Latency
    );
}
