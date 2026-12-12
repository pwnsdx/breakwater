//! Two smoltcp endpoints over a lossless, delayed IP link. A byte FIFO alone
//! would miss the time it takes a newly advertised TCP window to reach the peer.
use super::*;
use breakwater_core::controller::{EPOCH_SLOTS, SLOT_MS};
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

fn exercise(rtt: u64, pause_ms: u64) {
    let (a, b) = UnixDatagram::pair().unwrap();
    let (entry, exit) = (a.as_raw_fd(), b.as_raw_fd());
    let mut client = Link::new(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        88,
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

    let mut ctrl = Controller::measured(&PROBES.map(|n| (n, usize::from(n), rtt))).unwrap();
    ctrl.enable_queue_tolerance();
    let mut clock = Schedule::new();
    let mut slot = [0; SLOT_BYTES];
    let mut grant = false;
    let mut requests = VecDeque::new();
    let mut replies = VecDeque::new();
    let mut buffer = [0; SLOT_BYTES];
    let (mut sent, mut received, mut echoes) = (0usize, 0, 0);
    let mut last_write = 0;
    let mut held = false;
    let writes = ctrl.prefill() + 4 * EPOCH_SLOTS;
    for ms in 0..writes as u64 * SLOT_MS {
        let now = Instant::from_millis(ms as i64);
        uplink.deliver(&mut peer, exit, ms);
        // Model the codec with a length and a marker. Each complete request
        // produces one cover record and, once per period, a small echo.
        let n = peer.read(&mut buffer).unwrap();
        requests.extend(&buffer[..n]);
        while requests.len() >= SLOT_BYTES {
            let size = u16::from_be_bytes([requests[0], requests[1]]);
            let echo = requests[2];
            requests.drain(..SLOT_BYTES);
            let mut reply = [0; SLOT_BYTES];
            reply[..2].copy_from_slice(&size.to_be_bytes());
            peer.write(&reply[..usize::from(size)]).unwrap();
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

        while let Some(event) = clock.tick(ms, &ctrl, true) {
            match event {
                Event::Prepare => {
                    held |= ctrl.backpressured();
                    let echo = sent
                        .checked_sub(ctrl.prefill())
                        .filter(|_| !ctrl.backpressured())
                        .filter(|n| n % EPOCH_SLOTS == 0)
                        .map_or(0, |n| 1 + (n / EPOCH_SLOTS) as u8);
                    let target = ctrl
                        .slot(ms, if echo == 0 { 0 } else { 128 })
                        .unwrap()
                        .unwrap();
                    slot[..2].copy_from_slice(&target.to_be_bytes());
                    slot[2] = echo;
                }
                Event::Transmit { read, .. } => {
                    if sent >= ctrl.prefill() {
                        assert_eq!(ms - last_write, SLOT_MS);
                    }
                    last_write = ms;
                    ctrl.check(ms).unwrap();
                    client.write(&slot).unwrap();
                    sent += 1;
                    grant |= read;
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
        uplink.collect(exit, ms + rtt - rtt / 2);
        if sent == writes {
            break;
        }
    }
    assert_eq!(sent, writes);
    assert_eq!(echoes, 4);
    assert_eq!(held, pause_ms != 0);
    assert!(!ctrl.backpressured());
    assert!(sent - received <= ctrl.prefill() + 3);
}

#[test]
fn mobile_round_trips_keep_the_paced_return_path_open() {
    // 334 ms plus the 8 ms encoder lead fills the longest admitted flight.
    for rtt in [170, 300, 330, 334] {
        exercise(rtt, 0);
    }
}

#[test]
fn a_brief_downlink_pause_cannot_leave_only_cover_flowing() {
    // The path recovers before the stall timeout. Fresh application
    // requests must resume too, even if the outstanding count reached 24.
    exercise(300, 450);
}
