//! Two smoltcp endpoints over a lossless, delayed IP link. A byte FIFO alone
//! would miss the time it takes a newly advertised TCP window to reach the peer.
use super::*;
use breakwater_core::controller::EPOCH_SLOTS;
use std::os::{fd::AsRawFd, unix::net::UnixDatagram};

#[derive(Default)]
struct Flight(VecDeque<(u64, Vec<u8>)>);

impl Flight {
    fn collect(&mut self, fd: RawFd, arrival: u64) {
        let mut frame = [0; 2048];
        while let Some(n) = receive(fd, &mut frame).unwrap() {
            self.0.push_back((arrival, frame[4..n].to_vec()));
        }
    }

    fn deliver(&mut self, link: &mut Link, fd: RawFd, now: u64) {
        // Drain a delayed burst in order at up to one datagram per ms.
        if self.0.front().is_some_and(|(due, _)| *due <= now) {
            let (_, ip) = self.0.pop_front().unwrap();
            link.accept(Instant::from_millis(now as i64), fd, &ip)
                .unwrap();
        }
    }
}

fn exercise(rtt: u64, pause_ms: u64, cadence: Cadence) -> (bool, u64) {
    let (a, b) = UnixDatagram::pair().unwrap();
    let (entry, exit) = (a.as_raw_fd(), b.as_raw_fd());
    let mut client = Link::with_cadence(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        88,
        cadence,
    )
    .unwrap();
    let mut peer = client.reverse();
    let (mut uplink, mut downlink) = (Flight::default(), Flight::default());
    // Complete just the handshake before starting the calibrated clock.
    client.poll(Instant::ZERO, entry, None).unwrap();
    uplink.collect(exit, 0);
    uplink.deliver(&mut peer, exit, 0);
    downlink.collect(entry, 0);
    downlink.deliver(&mut client, entry, 0);
    uplink.collect(exit, 0);
    uplink.deliver(&mut peer, exit, 0);

    let mut ctrl =
        Controller::measured_for(cadence, &cadence.probes().map(|n| (n, usize::from(n), rtt)))
            .unwrap();
    let interval = ctrl.interval_ms();
    let quantum = cadence.bytes();
    ctrl.enable_queue_tolerance();
    let mut clock = Schedule::new();
    let mut slot = vec![0; quantum];
    let mut grant = false;
    let mut requests = VecDeque::new();
    let mut replies = VecDeque::new();
    let mut buffer = vec![0; quantum];
    let (mut sent, mut requested, mut received, mut echoes) = (0usize, 0usize, 0, 0);
    let mut last_write = 0;
    let mut skipped = 0;
    let mut waiting = VecDeque::new();
    let mut held = false;
    let writes = ctrl.prefill() + 4 * EPOCH_SLOTS;
    let duration = ctrl.prefill() as u64 * ctrl.prefill_ms() + 4 * EPOCH_SLOTS as u64 * interval;
    for ms in 0..=duration + pause_ms {
        let now = Instant::from_millis(ms as i64);
        uplink.deliver(&mut peer, exit, ms);
        // Model the codec with a length and a marker. A zero length is
        // one-way padding. It consumes a slot without producing a receipt.
        let n = peer.read(&mut buffer).unwrap();
        requests.extend(&buffer[..n]);
        while requests.len() >= quantum {
            let size = u16::from_be_bytes([requests[0], requests[1]]);
            let echo = requests[2];
            requests.drain(..quantum);
            let mut reply = vec![0; quantum];
            reply[..2].copy_from_slice(&size.to_be_bytes());
            if size != 0 {
                peer.write(&reply[..usize::from(size)]).unwrap();
            }
            if echo != 0 {
                reply[..3].copy_from_slice(&[0, 128, echo]);
                peer.write(&reply[..128]).unwrap();
            }
        }
        peer.poll(now, exit, None).unwrap();
        downlink.collect(entry, ms + rtt / 2);
        if !(2_000..2_000 + pause_ms).contains(&ms) {
            downlink.deliver(&mut client, entry, ms);
        }

        ctrl.check(ms).unwrap();
        loop {
            while let Some(event) = clock.tick_ready(ms, &ctrl, true, client.ready_for_slot(&ctrl))
            {
                match event {
                    Event::Prepare => {
                        held |= ctrl.backpressured();
                        if let Some(n) = sent
                            .checked_sub(ctrl.prefill())
                            .filter(|n| n % EPOCH_SLOTS == 0)
                        {
                            waiting.push_back(1 + (n / EPOCH_SLOTS) as u8);
                        }
                        let echo = if ctrl.backpressured() {
                            0
                        } else {
                            waiting.pop_front().unwrap_or(0)
                        };
                        let used = if echo == 0 { 0 } else { 128 };
                        let target = match cadence {
                            Cadence::Reference => ctrl.slot(ms, used).unwrap().unwrap(),
                            Cadence::Responsive => ctrl.paced_slot(ms, used).unwrap().unwrap_or(0),
                        };
                        requested += usize::from(target != 0);
                        slot[..2].copy_from_slice(&target.to_be_bytes());
                        slot[2] = echo;
                    }
                    Event::Transmit { read, .. } => {
                        if sent >= ctrl.prefill() {
                            let gap = ms - last_write;
                            assert!(gap >= interval && gap.is_multiple_of(interval));
                            skipped += gap / interval - 1;
                        }
                        last_write = ms;
                        ctrl.check(ms).unwrap();
                        client.write(&slot).unwrap();
                        sent += 1;
                        grant |= read;
                        if sent >= ctrl.prefill() {
                            break;
                        }
                    }
                }
            }
            client.poll(now, entry, None).unwrap();
            if grant {
                let n = client.read(&mut buffer).unwrap();
                grant = n == 0;
                replies.extend(&buffer[..n]);
                while replies.len() >= 3 {
                    let size = usize::from(u16::from_be_bytes([replies[0], replies[1]]));
                    if replies.len() < size {
                        break;
                    }
                    let echo = replies[2];
                    ctrl.observe(ms, size, echo == 0).unwrap();
                    if echo == 0 {
                        received += 1;
                    } else {
                        echoes += 1;
                        assert_eq!((size, echo), (128, echoes));
                    }
                    replies.drain(..size);
                }
            }
            // A zero-delay preparation runs in a fresh step, after servicing
            // the grant. Never enqueue another echo after the last write.
            if sent == writes || clock.deadline() > ms {
                break;
            }
        }
        uplink.collect(exit, ms + rtt - rtt / 2);
        if sent == writes {
            break;
        }
    }
    assert_eq!(sent, writes);
    assert_eq!(echoes, 4);
    assert!(waiting.is_empty());
    assert!(!ctrl.backpressured());
    assert!(requested - received <= ctrl.prefill() + 3);
    (held, skipped)
}

#[test]
fn mobile_round_trips_keep_the_paced_return_path_open() {
    // 334 ms plus the 8 ms encoder lead fills the longest admitted flight.
    for rtt in [170, 300, 330, 334] {
        assert_eq!(exercise(rtt, 0, Cadence::Reference), (false, 0));
    }
}

#[test]
fn a_brief_downlink_pause_cannot_leave_only_cover_flowing() {
    // The path recovers before the stall timeout. Fresh application
    // requests must resume too, even if the outstanding count reached 24.
    assert_eq!(exercise(300, 450, Cadence::Reference), (true, 0));
}

#[test]
fn responsive_windows_admit_the_full_range_and_reopen_after_pressure() {
    for rtt in [1, 35, 57, 72, 104, 144, 200, 248, 334] {
        assert_eq!(exercise(rtt, 0, Cadence::Responsive), (false, 0));
    }
    // The soft transmit ceiling pauses us *before* all 24 receipt slots
    // are used. A brief stall fits, a longer one skips whole periods.
    assert_eq!(exercise(35, 12, Cadence::Responsive), (false, 0));
    let (held, skipped) = exercise(35, 80, Cadence::Responsive);
    assert!(!held && skipped > 0);
    for rtt in [35, 95, 180, 300] {
        let (held, skipped) = exercise(rtt, 780, Cadence::Responsive);
        assert!(!held && skipped > 0);
    }
}
