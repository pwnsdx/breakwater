//! Two independent TCP endpoints over an in-memory entry tunnel. No physical
//! sockets, routing changes, account credentials or network access.
#[path = "study.rs"]
mod study;
#[path = "sustained_tests.rs"]
mod sustained_tests;

use super::*;
use std::os::{
    fd::AsRawFd,
    unix::net::{UnixDatagram, UnixStream},
};
use std::time::Duration;

fn datagrams() -> (UnixDatagram, UnixDatagram) {
    let (a, b) = UnixDatagram::pair().unwrap();
    b.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
    (a, b)
}

fn relay(framing: Framing) -> Relay {
    Relay::new(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        88,
        framing,
    )
    .unwrap()
}

fn frame(len: u16) -> Vec<u8> {
    let mut frame = vec![0; usize::from(len) + 4];
    frame[..4].copy_from_slice(&AF_INET.to_be_bytes());
    frame[4] = 0x45;
    frame[6..8].copy_from_slice(&len.to_be_bytes());
    frame
}

#[test]
fn the_only_tcp_path_is_the_entry_and_the_app_waits() {
    let (entry, network) = datagrams();
    let (codec, local) = UnixStream::pair().unwrap();
    let (app, system) = datagrams();
    let mut client = relay(Framing::Darwin);
    let mut peer = client.link.reverse();
    let mut buf = [0; 2048];
    let mut step = |at| {
        client
            .step(
                at,
                Channels {
                    entry: entry.as_raw_fd(),
                    codec: codec.as_raw_fd(),
                    tun: -1,
                    app: app.as_raw_fd(),
                },
            )
            .map(|()| i32::from(client.admitted()))
            .unwrap_or(-1)
    };
    // App input is never processed during negotiation. An unrelated IP packet
    // must not elicit a TCP reset or be forwarded to the local codec.
    system.send(&frame(600)).unwrap();
    network.send(&frame(32)).unwrap();
    send(local.as_raw_fd(), b"hello").unwrap();
    assert_eq!(step(0), 0);
    let len = network.recv(&mut buf).unwrap();
    assert!(Framing::Darwin.packet(&buf[..len]).is_some());
    assert_eq!(&buf[16..24], &[10, 0, 0, 2, 192, 0, 2, 1]);
    assert_eq!(buf[17 + 20] & 2, 2);
    peer.accept(Instant::from_millis(1), network.as_raw_fd(), &buf[4..len])
        .unwrap();
    assert_eq!(step(2), 0);
    for _ in 0..2 {
        let len = network.recv(&mut buf).unwrap();
        peer.accept(Instant::from_millis(3), network.as_raw_fd(), &buf[4..len])
            .unwrap();
    }
    assert_eq!(peer.read(&mut buf), Ok(5));
    assert_eq!(&buf[..5], b"hello");
    peer.write(b"authenticated").unwrap();
    peer.poll(Instant::from_millis(4), network.as_raw_fd(), None)
        .unwrap();
    assert_eq!(step(5), 0);
    assert_eq!(receive(local.as_raw_fd(), &mut buf), Ok(Some(13)));
    assert_eq!(&buf[..13], b"authenticated");
    assert_eq!(receive(app.as_raw_fd(), &mut buf), Ok(Some(604)));
    assert_eq!(step(1), -1);
    assert_eq!(step(6), -1);
}

fn load(size: usize) -> Vec<u8> {
    let mut reply = request(&mut [0; MAX_SLOT_BYTES], size, 128).to_vec();
    reply[16] = 3;
    reply
}

fn calibrate(delay: u64, wrong_size: usize) -> Result<Shaper> {
    calibrate_for(Cadence::Reference, delay, wrong_size)
}

fn calibrate_for(cadence: Cadence, delay: u64, wrong_size: usize) -> Result<Shaper> {
    let (tun, engine) = datagrams();
    let mut calibration = Calibration {
        cadence,
        ..Calibration::default()
    };
    let mut measured = None;
    let mut now = 0;
    for (number, target) in cadence.probes().into_iter().enumerate() {
        calibration.probe(now, tun.as_raw_fd())?;
        let mut request = [0; MAX_SLOT_BYTES];
        assert_eq!(
            engine.recv(&mut request).unwrap() + FRAMING,
            cadence.probe_bytes(number)
        );
        assert_eq!(&request[17..19], &target.to_be_bytes());
        now += delay;
        let size = usize::from(target) + if number == 1 { wrong_size } else { 0 };
        measured = calibration.observe(now, &load(size))?;
        assert_eq!(measured.is_some(), number + 1 == PROBES.len());
    }
    measured.ok_or(Fault)
}

#[test]
fn clock_is_only_reported_during_an_admitted_session() {
    let mut client = relay(Framing::Darwin);
    assert_eq!(client.interval_ms(), None);
    client.shaper = Some(calibrate_for(Cadence::Responsive, 42, 0).unwrap());
    assert_eq!(client.interval_ms(), None);
    client.shaper.as_mut().unwrap().admitted = true;
    assert_eq!(client.interval_ms(), Some(6));
    client.failed = true;
    assert_eq!(client.interval_ms(), None);
}

fn prepared(shape: &mut Shaper, tun: RawFd, engine: &UnixDatagram) -> u64 {
    let at = shape.schedule.deadline() + shape.start;
    shape.tick(at, tun, |_| panic!("early write")).unwrap();
    let mut buf = [0; SLOT_BYTES];
    let len = engine.recv(&mut buf).unwrap();
    assert_eq!(buf[16], 2);
    shape.stream.extend(vec![1; len + FRAMING]);
    shape.schedule.deadline() + shape.start
}

#[test]
fn prefill_admits_once_then_a_long_record_spans_two_slots() {
    let (tun, engine) = datagrams();
    let (app, system) = datagrams();
    let mut shape = calibrate(30, 0).unwrap();
    let ip = frame(1280);
    let mut packet = vec![0; 1500];
    shape.queue(Framing::Darwin, &ip).unwrap();
    assert!(shape.packets.is_empty());
    let mut now = prepared(&mut shape, tun.as_raw_fd(), &engine);
    for slot in 1..=shape.controller.prefill() {
        let mut transmitted = 0;
        shape
            .tick(now, tun.as_raw_fd(), |slot| {
                transmitted += slot.len();
                Ok(())
            })
            .unwrap();
        assert_eq!(transmitted, SLOT_BYTES);
        assert_eq!(shape.admitted, slot == shape.controller.prefill());
        let mut reply = vec![0; 4];
        reply.extend(load(SLOT_BYTES));
        shape
            .observe(now, Framing::Darwin, app.as_raw_fd(), &mut reply)
            .unwrap();
        assert_eq!(receive(system.as_raw_fd(), &mut packet), Ok(None));
        if !shape.admitted {
            // The next prefill preparation coincides with the write.
            let n = engine.recv(&mut packet).unwrap();
            shape.stream.extend(vec![1; n + FRAMING]);
            now = shape.schedule.deadline() + shape.start;
        }
    }
    shape.queue(Framing::Darwin, &ip).unwrap();
    now = prepared(&mut shape, tun.as_raw_fd(), &engine);
    let n = engine.recv(&mut packet).unwrap();
    assert_eq!(&packet[..n], &ip[4..]);
    shape.stream.extend(vec![2; n + FRAMING]);
    shape
        .tick(now, tun.as_raw_fd(), |slot| {
            assert_eq!(slot.len(), SLOT_BYTES);
            assert_eq!(slot[0], 1);
            assert_eq!(slot[SLOT_BYTES - 1], 2);
            Ok(())
        })
        .unwrap();
    let carry = shape.stream.len();
    assert!(carry > 0);
    now = prepared(&mut shape, tun.as_raw_fd(), &engine);
    shape
        .tick(now, tun.as_raw_fd(), |slot| {
            assert_eq!(&slot[..carry], &vec![2; carry]);
            assert_eq!(&slot[carry..], &vec![1; SLOT_BYTES - carry]);
            Ok(())
        })
        .unwrap();
    shape
        .observe(now, Framing::Darwin, app.as_raw_fd(), &mut ip.clone())
        .unwrap();
    let n = system.recv(&mut packet).unwrap();
    assert_eq!(&packet[..n], ip);
}

#[test]
fn rejects_bad_calibration_invalid_peers_stalls_and_missed_writes() {
    for peer in [
        "0.0.0.0:443",
        "224.1.1.1:443",
        "10.0.0.2:443",
        "192.0.2.1:0",
    ] {
        assert!(
            Relay::new(
                "10.0.0.2".parse().unwrap(),
                peer.parse().unwrap(),
                1,
                Framing::Raw
            )
            .is_err()
        );
    }
    assert!(calibrate(30, 1).is_err());
    assert!(calibrate(900, 0).is_err());
    let (tun, engine) = datagrams();
    for truncated in [true, false] {
        let mut shape = calibrate(30, 0).unwrap();
        let now = prepared(&mut shape, tun.as_raw_fd(), &engine);
        if truncated {
            shape.stream.pop_back();
        }
        assert!(
            shape
                .tick(now, tun.as_raw_fd(), |_| {
                    assert!(!truncated);
                    Err(Fault)
                })
                .is_err()
        );
        assert!(!shape.admitted && !shape.grant);
    }
    let mut calibration = Calibration::default();
    calibration.probe(5, tun.as_raw_fd()).unwrap();
    assert!(calibration.probe(2005, tun.as_raw_fd()).is_err());
    assert_eq!(calibration.fault, Some(ControllerFault::Timeout));
}

#[test]
fn oversize_device_packets_are_discarded_without_losing_the_following_packet() {
    for framing in [Framing::Raw, Framing::Darwin] {
        let mut shape = calibrate(30, 0).unwrap();
        shape.admitted = true;
        for len in [1500, 1281, 1280] {
            shape
                .queue(framing, &frame(len)[framing.offset()..])
                .unwrap();
        }
        assert_eq!(shape.packets.len(), 1);
        assert_eq!(shape.packets[0], &frame(1280)[4..]);
    }
}

#[test]
fn a_deep_return_queue_holds_new_input_but_keeps_writing_full_slots() {
    let (tun, engine) = datagrams();
    let mut shape = calibrate(30, 0).unwrap();
    shape.admitted = true;
    let pending = &mut shape.controller;
    let mut replies = VecDeque::new();
    for _ in 0..24 {
        let at = pending.next_ms();
        let target = pending.slot(at, 0).unwrap().unwrap();
        replies.push_back(usize::from(target));
    }
    assert!(pending.backpressured());
    pending
        .observe(pending.next_ms(), SLOT_BYTES, false)
        .unwrap();
    let packet = frame(180);
    shape.queue(Framing::Darwin, &packet).unwrap();
    let mut buf = [0; 1500];
    let carry = 150;
    shape.stream.extend(vec![1; carry]);
    shape
        .prepare(shape.controller.next_ms(), tun.as_raw_fd())
        .unwrap();
    let n = engine.recv(&mut buf).unwrap();
    assert_eq!(n + FRAMING + carry, SLOT_BYTES);
    assert_eq!(shape.expected, SLOT_BYTES);
    assert_eq!(shape.packets.len(), 1);
    assert_eq!(receive(engine.as_raw_fd(), &mut buf), Ok(None));
    for _ in 0..2 {
        let ctrl = &mut shape.controller;
        ctrl.observe(ctrl.next_ms(), replies.pop_front().unwrap(), true)
            .unwrap();
    }
    assert!(!shape.controller.backpressured());
    shape.stream.clear();
    shape
        .prepare(shape.controller.next_ms(), tun.as_raw_fd())
        .unwrap();
    let n = engine.recv(&mut buf).unwrap();
    let m = engine.recv(&mut buf).unwrap();
    assert_eq!(n + m + 2 * FRAMING, SLOT_BYTES);
    assert_eq!(&buf[..m], &packet[4..]);
    assert!(shape.packets.is_empty());
}

#[test]
fn raw_ipv4_for_both_sides_and_no_acceptance_of_darwin_frames() {
    let (entry, network) = datagrams();
    let (codec, _engine) = UnixStream::pair().unwrap();
    let (app, system) = datagrams();
    let mut client = relay(Framing::Raw);
    let mut io = Channels {
        entry: entry.as_raw_fd(),
        codec: codec.as_raw_fd(),
        tun: -1,
        app: -1,
    };
    client.step(0, io).unwrap();
    let mut buf = [0; 2048];
    let len = network.recv(&mut buf).unwrap();
    assert!(ipv4(&buf[..len]));
    assert_eq!(&buf[12..20], &[10, 0, 0, 2, 192, 0, 2, 1]);
    assert!(Framing::Darwin.packet(&buf[..len]).is_none());
    io.app = app.as_raw_fd();
    client.step(1, io).unwrap();
    assert!(client.step(2, Channels { app: -1, ..io }).is_err());
    assert!(client.step(3, io).is_err());
    let mut shape = calibrate(30, 0).unwrap();
    shape.admitted = true;
    let mut packet = frame(410);
    assert!(device_read(io.app, &mut buf).is_err());
    app.set_nonblocking(true).unwrap();
    system.send(&packet[4..]).unwrap();
    let n = device_read(io.app, &mut buf).unwrap().unwrap();
    shape.queue(Framing::Raw, &packet).unwrap();
    assert!(shape.packets.is_empty());
    shape.queue(Framing::Raw, &buf[..n]).unwrap();
    assert_eq!(shape.packets[0], packet[4..]);
    shape
        .observe(shape.start, Framing::Raw, io.app, &mut packet)
        .unwrap();
    let len = system.recv(&mut buf).unwrap();
    assert_eq!(&buf[..len], &packet[4..]);
}

#[test]
fn queue_memory_is_bounded_even_when_the_device_is_faster_than_the_exit() {
    let mut shape = calibrate(30, 0).unwrap();
    shape.admitted = true;
    for _ in 0..MAX_PENDING {
        shape.queue(Framing::Darwin, &frame(1280)).unwrap();
    }
    assert!(shape.queue(Framing::Darwin, &frame(1280)).is_err());
    assert_eq!(shape.packets.len(), MAX_PENDING);
}

// Complete records in a real smoltcp window. Only one quantum may
// leave per grant, even when the decoder works ahead.
#[test]
fn only_complete_authenticated_waiting_ip_contributes_to_the_forecast() {
    let mut shape = calibrate_for(Cadence::Responsive, 30, 0).unwrap();
    let ctrl = &mut shape.controller;
    let q = ctrl.cadence().bytes();
    let mut data = vec![0; 2 * q];
    for msg in data.chunks_mut(q) {
        msg[..2].copy_from_slice(&((q - 2) as u16).to_be_bytes());
    }
    let input = &mut shape.ingress;
    ctrl.paced_slot(0, 0).unwrap().unwrap();
    let base = ctrl.preview_limit();
    assert_eq!(input.preview(&data[..2 * q - 1]).len(), q);
    assert_eq!(input.preview_ip(), 0);
    assert_eq!(input.preview_limit(ctrl), base);
    input.authenticated(ctrl, 1, q, true).unwrap();
    assert_eq!(input.preview_ip(), 0);
    assert_eq!(input.preview_limit(ctrl), base + q);
    assert_eq!(input.preview(&data).len(), q);
    assert_eq!(input.preview_ip(), 0);
    input.authenticated(ctrl, 2, q, false).unwrap();
    assert_eq!(input.preview_ip(), q);
    assert_eq!(input.preview_limit(ctrl), base + q);
    assert!(input.preview(&data).is_empty());
    assert_eq!(input.preview_ip(), q);
    assert!(input.consume(&data[..q]).is_empty());
    assert_eq!(input.preview_limit(ctrl), base);
    input.settle(ctrl, 3).unwrap();
    assert_eq!(input.preview_ip(), q);
    assert!(input.consume(&data[q..]).is_empty());
    input.settle(ctrl, 4).unwrap();
    assert_eq!(input.preview_ip(), 0);
}

#[test]
fn omitted_controls_and_partial_reads_never_overstate_resident_cover() {
    let q = Cadence::Responsive.bytes();
    let frame = |n: usize| {
        let mut bytes = vec![0; n];
        bytes[..2].copy_from_slice(&((n - 2) as u16).to_be_bytes());
        bytes
    };
    for ignored in [0, 89, q, 5 * q] {
        for cover_first in [true, false] {
            let mut shape = calibrate_for(Cadence::Responsive, 30, 0).unwrap();
            let ctrl = &mut shape.controller;
            let input = &mut shape.ingress;
            if ignored > 0 {
                input.handshake(&frame(ignored));
            }
            let packets = [cover_first, !cover_first, true, false];
            for _ in 0..2 {
                ctrl.paced_slot(ctrl.next_ms(), 0).unwrap().unwrap();
            }
            let data = frame(q).repeat(packets.len());
            assert_eq!(input.preview(&data), data);
            for cover in packets {
                input.authenticated(ctrl, ctrl.next_ms(), q, cover).unwrap();
            }
            for cursor in 0..=data.len() {
                let extra = input.preview_limit(ctrl) - ctrl.preview_limit();
                let resident = packets
                    .iter()
                    .enumerate()
                    .filter(|(_, c)| **c)
                    .map(|(i, _)| ((i + 1) * q).saturating_sub(cursor).min(q))
                    .sum::<usize>();
                assert!(extra <= resident);
                if cursor == 0 {
                    // A control exactly one quantum long must also be
                    // debited by the full-length proof.
                    assert_eq!(extra, if ignored == q { q } else { 2 * q });
                }
                if cursor < data.len() {
                    assert!(input.consume(&data[cursor..=cursor]).is_empty());
                    input.settle(ctrl, ctrl.next_ms()).unwrap();
                }
            }
        }
    }
}

#[test]
fn delayed_feedback_stays_below_the_exact_authenticated_cover_suffix() {
    // The test knows the actual frame offsets. The relay sees a length
    // prefix on TCP and a separate, possibly delayed stream of feedback
    // with an arbitrary number of omitted control records.
    let mut seed = 0x4a19_eee3_u32;
    let mut draw = |n: usize| {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed >> 8) as usize % n
    };
    for _ in 0..256 {
        let mut shape = calibrate_for(Cadence::Responsive, 30, 0).unwrap();
        let ctrl = &mut shape.controller;
        let input = &mut shape.ingress;
        let q = ctrl.cadence().bytes();
        let mut data = Vec::new();
        let mut records = Vec::new();
        for _ in 0..5 {
            ctrl.paced_slot(ctrl.next_ms(), 0).unwrap().unwrap();
            let ip = if draw(2) == 0 { q } else { 46 + draw(q) };
            let control = if draw(3) == 0 { q } else { 3 + draw(2 * q) };
            let mut frames = [(q, Some(true)), (ip, Some(false)), (control, None)];
            frames.rotate_left(draw(3));
            for (size, kind) in frames {
                data.extend_from_slice(&((size - 2) as u16).to_be_bytes());
                data.resize(data.len() + size - 2, 0);
                if let Some(cover) = kind {
                    records.push((data.len(), size, cover));
                }
            }
        }
        let (mut cursor, mut passed, mut reported) = (0, 0, 0);
        while cursor < data.len() {
            let end = (cursor + 1 + draw(q)).min(data.len());
            let unread = input.consume(&data[cursor..end]);
            assert_eq!(unread.len(), end.saturating_sub(passed));
            passed = passed.max(end);
            cursor = end;
            input.settle(ctrl, ctrl.next_ms()).unwrap();

            let extent = draw(input.preview_limit(ctrl) + 1);
            let limit = (cursor + extent).min(data.len());
            passed += input.preview(&data[cursor..limit]).len();
            assert!(passed <= data.len());
            while let Some(&(end, size, cover)) = records.get(reported) {
                if end > passed || (cursor != data.len() && draw(3) == 0) {
                    break;
                }
                input
                    .authenticated(ctrl, ctrl.next_ms(), size, cover)
                    .unwrap();
                reported += 1;
            }
            let exact = records[..reported]
                .iter()
                .filter(|(_, _, cover)| *cover)
                .map(|&(end, n, _)| end.saturating_sub(cursor).min(n))
                .sum::<usize>();
            let extra = input.preview_limit(ctrl) - ctrl.preview_limit();
            assert!(extra <= exact);
        }
        assert_eq!(reported, records.len());
        assert_eq!(input.preview_ip(), 0);
        assert_eq!(input.preview_limit(ctrl), ctrl.preview_limit());
    }
}

#[test]
fn repeated_short_controls_and_split_lengths_keep_only_verified_cover_visible() {
    let mut shape = calibrate_for(Cadence::Responsive, 30, 0).unwrap();
    let ctrl = &mut shape.controller;
    let input = &mut shape.ingress;
    let q = ctrl.cadence().bytes();
    let frame = |size: usize| {
        let mut bytes = vec![0; size];
        bytes[..2].copy_from_slice(&((size - 2) as u16).to_be_bytes());
        bytes
    };
    for _ in 0..3 {
        ctrl.paced_slot(ctrl.next_ms(), 0).unwrap().unwrap();
    }
    // Omitted records can be much larger than the forwarded prefix.
    for byte in frame(517).repeat(100) {
        input.handshake(&[byte]);
    }
    let data = [frame(q), frame(48), frame(q), frame(q), frame(q)].concat();
    let base = ctrl.preview_limit();
    for end in 1..=data.len() {
        input.preview(&data[..end]);
        assert_eq!(input.preview_limit(ctrl), base);
    }
    for (size, cover) in [(q, true), (48, false), (q, false), (q, true), (q, true)] {
        input
            .authenticated(ctrl, ctrl.next_ms(), size, cover)
            .unwrap();
    }
    assert_eq!(input.preview_limit(ctrl), base + 3 * q);
    assert_eq!(input.preview_ip(), q + 48);
    let mut start = 0;
    for (end, extension) in [
        (1, 3 * q - 1),
        (2, 2 * q),
        (q, 2 * q),
        (q + 1, 2 * q - 1),
        (q + 2, 2 * q),
        (q + 48, 2 * q),
        (q + 50, q),
        (2 * q + 47, q),
        // Retiring the full-size IP record accounts for one header.
        // Only the two authenticated cover records remain.
        (2 * q + 48, 2 * q),
        (2 * q + 49, 2 * q - 1),
        (2 * q + 50, q),
        (data.len(), 0),
    ] {
        assert!(input.consume(&data[start..end]).is_empty());
        input.settle(ctrl, ctrl.next_ms()).unwrap();
        assert_eq!(input.preview_limit(ctrl) - ctrl.preview_limit(), extension);
        start = end;
    }
    assert_eq!(input.preview_ip(), 0);
}

#[test]
fn settled_full_size_ip_only_cancels_its_own_debit() {
    let mut shape = calibrate_for(Cadence::Responsive, 30, 0).unwrap();
    let ctrl = &mut shape.controller;
    let input = &mut shape.ingress;
    let q = ctrl.cadence().bytes();
    let frame = |n: usize| {
        let mut bytes = vec![0; n];
        bytes[..2].copy_from_slice(&((n - 2) as u16).to_be_bytes());
        bytes
    };
    for _ in 0..3 {
        ctrl.paced_slot(ctrl.next_ms(), 0).unwrap().unwrap();
    }

    // Hide the generic byte bound behind omitted key exchanges. An
    // unknown full-sized record must still cost a complete debit.
    input.handshake(&frame(600).repeat(100));
    input.handshake(&frame(q));
    let packet = frame(q);
    for _ in 0..4 {
        assert_eq!(input.consume(&packet), packet);
        input.authenticated(ctrl, ctrl.next_ms(), q, false).unwrap();
    }
    let incoming = packet.repeat(3);
    assert_eq!(input.preview(&incoming), incoming);
    let base = ctrl.preview_limit();
    for n in 1_usize..=3 {
        input.authenticated(ctrl, ctrl.next_ms(), q, true).unwrap();
        assert_eq!(input.preview_limit(ctrl), base + (n - 1) * q);
    }
    assert!(input.consume(&incoming).is_empty());
    input.settle(ctrl, ctrl.next_ms()).unwrap();
    assert_eq!(input.preview_limit(ctrl), ctrl.preview_limit());
}

#[test]
fn a_full_preview_cannot_extend_the_silence_deadline() {
    let mut shape = calibrate_for(Cadence::Responsive, 30, 0).unwrap();
    let ctrl = &mut shape.controller;
    let input = &mut shape.ingress;
    let q = ctrl.cadence().bytes();
    let mut bytes = vec![0; q];
    bytes[..2].copy_from_slice(&((q - 2) as u16).to_be_bytes());
    for _ in 0..12 {
        ctrl.paced_slot(ctrl.next_ms(), 0).unwrap().unwrap();
    }
    input.preview(&bytes.repeat(12));
    for _ in 0..12 {
        input.authenticated(ctrl, ctrl.next_ms(), q, true).unwrap();
    }
    assert_eq!(input.preview_limit(ctrl), ctrl.cadence().preview_bytes());
    assert!(ctrl.check(899).is_ok());
    assert_eq!(ctrl.check(900), Err(ControllerFault::Timeout));
}

fn buffered_client(
    cadence: Cadence,
    count: usize,
    mut arrived: impl FnMut(&mut Relay, usize),
) -> (Relay, UnixStream, UnixStream, Vec<u8>) {
    let (entry, network) = datagrams();
    let (codec, local) = UnixStream::pair().unwrap();
    codec.set_nonblocking(true).unwrap();
    let mut client = Relay::with_cadence(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        88,
        Framing::Darwin,
        cadence,
    )
    .unwrap();
    let mut peer = client.link.reverse();
    let q = cadence.bytes();
    let mut buf = vec![0; count * q];
    client
        .link
        .poll(Instant::ZERO, entry.as_raw_fd(), None)
        .unwrap();
    let n = network.recv(&mut buf).unwrap();
    peer.accept(Instant::from_millis(1), network.as_raw_fd(), &buf[4..n])
        .unwrap();
    let n = entry.recv(&mut buf).unwrap();
    client
        .link
        .poll(Instant::from_millis(2), entry.as_raw_fd(), Some(&buf[4..n]))
        .unwrap();
    let n = network.recv(&mut buf).unwrap();
    peer.accept(Instant::from_millis(3), network.as_raw_fd(), &buf[4..n])
        .unwrap();
    let mut data = vec![0; count * q];
    for (i, frame) in data.chunks_mut(q).enumerate() {
        frame[..2].copy_from_slice(&((q - 2) as u16).to_be_bytes());
        frame[2..].fill(i as u8 + 1);
    }
    // Fill TCP, without depending on the host's datagram queue depth.
    for (i, chunk) in data.chunks(q).enumerate() {
        let now = Instant::from_millis(4 + i as i64);
        peer.write(chunk).unwrap();
        peer.poll(now, network.as_raw_fd(), None).unwrap();
        let Some(n) = receive(entry.as_raw_fd(), &mut buf).unwrap() else {
            panic!("missing TCP segment")
        };
        client
            .link
            .poll(now, entry.as_raw_fd(), Some(&buf[4..n]))
            .unwrap();
        arrived(&mut client, i + 1);
        while let Some(n) = receive(network.as_raw_fd(), &mut buf).unwrap() {
            peer.accept(now, network.as_raw_fd(), &buf[4..n]).unwrap();
        }
    }

    (client, codec, local, data)
}

#[test]
fn priming_marks_do_not_advance_the_tcp_window_or_cause_duplicate_delivery() {
    use breakwater_core::cadence::{RESPONSIVE_PREFILL, TRAIN_SLOTS};
    for authenticated in [TRAIN_SLOTS - 1, TRAIN_SLOTS] {
        let c = Cadence::Responsive;
        let q = c.bytes();
        let mut shape = calibrate_for(c, 36, 0).unwrap();
        assert!(shape.controller.begin_train());
        let mut sample = train::Train::default();
        for _ in 1..=RESPONSIVE_PREFILL - 4 {
            shape
                .controller
                .paced_slot(shape.controller.next_ms(), 0)
                .unwrap();
            sample.write(shape.controller.next_ms(), false);
            assert!(!shape.grant);
            assert!(!shape.admitted);
        }
        let mut buf = vec![0; 12 * q];
        let (mut client, codec, local, data) = buffered_client(c, 12, |client, n| {
            sample
                .mark(38 + 17 * n as u64, &mut client.link, &mut buf)
                .unwrap();
            assert_eq!(client.link.available(), n * q);
        });
        shape.train = Some(sample);
        client.shaper = Some(shape);
        let mut decoded = Vec::new();
        for grant in 1..=3 {
            let shape = client.shaper.as_mut().unwrap();
            shape
                .controller
                .paced_slot(shape.controller.next_ms(), 0)
                .unwrap();
            shape
                .train
                .as_mut()
                .unwrap()
                .write(shape.controller.next_ms(), true);
            shape.grant = true;
            client.last = shape.start + shape.controller.next_ms();
            for _ in 0..16 {
                client.codec_input(codec.as_raw_fd()).unwrap();
                while let Some(n) = receive(local.as_raw_fd(), &mut buf).unwrap() {
                    decoded.extend_from_slice(&buf[..n]);
                }
                if !client.decoder.waiting() {
                    break;
                }
            }
            assert_eq!(decoded, data[..TRAIN_SLOTS * q]);
            assert_eq!(client.link.available(), (12 - grant) * q);
            let shape = client.shaper.as_mut().unwrap();
            if grant == 1 {
                let mut reply = vec![0; 4];
                reply.extend(load(q));
                for _ in 0..authenticated {
                    shape
                        .observe(client.last, Framing::Darwin, -1, &mut reply)
                        .unwrap();
                }
            }
            assert!(!shape.admitted);
            assert_eq!(shape.controller.interval_ms(), 6);
        }
        let shape = client.shaper.as_mut().unwrap();
        let (tun, _engine) = datagrams();
        shape
            .prepare(client.last - shape.start, tun.as_raw_fd())
            .unwrap();
        assert!(shape.train.is_none());
        assert_eq!(
            shape.controller.interval_ms(),
            if authenticated == TRAIN_SLOTS { 19 } else { 6 }
        );
        assert_eq!(client.interval_ms(), None);
    }
}

#[test]
fn preview_never_reopens_a_window_early_or_decodes_a_record_twice() {
    for (cadence, delay, count, lookahead) in [
        (Cadence::Reference, 30, 3, 2),
        (Cadence::Reference, 180, 3, 0),
        // With the initial one-slot surplus, thirteen slots of preview
        // fit before the guard for a record crossing the read head.
        (Cadence::Responsive, 30, 22, 13),
        (Cadence::Responsive, 334, 22, 13),
    ] {
        let q = cadence.bytes();
        let mut buf = vec![0; count * q];
        let (mut client, codec, local, data) = buffered_client(cadence, count, |_, _| {});
        let mut shape = calibrate_for(cadence, delay, 0).unwrap();
        shape.admitted = true;
        let interval = shape.controller.interval_ms();
        client.last = shape.start;
        client.shaper = Some(shape);
        let mut seen = Vec::new();
        for grant in 1..=count {
            client.shaper.as_mut().unwrap().grant = true;
            for _ in 0..16 {
                client.codec_input(codec.as_raw_fd()).unwrap();
                client.codec_input(codec.as_raw_fd()).unwrap();
                while let Some(n) = receive(local.as_raw_fd(), &mut buf).unwrap() {
                    seen.extend_from_slice(&buf[..n]);
                }
                if !client.decoder.waiting() {
                    break;
                }
            }
            assert!(!client.decoder.waiting());
            assert_eq!(seen, data[..count.min(grant + lookahead) * q]);
            let left = client.link.peek(&mut buf).unwrap();
            assert_eq!(&buf[..left], &data[grant * q..]);
            client.last += interval;
        }
    }
}
