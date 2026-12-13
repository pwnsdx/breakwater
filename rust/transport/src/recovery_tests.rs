use super::*;
use smoltcp::wire::{IpProtocol, Ipv4Address, TcpSeqNumber};

fn frame(seq: u32) -> Vec<u8> {
    let mut f = vec![0; FRAME_BYTES];
    f[4] = 0x45;
    f[13] = 6;
    let mut tcp = TcpPacket::new_unchecked(&mut f[24..]);
    tcp.set_header_len(20);
    tcp.set_seq_number(TcpSeqNumber(seq as i32));
    tcp.set_ack(true);
    tcp.payload_mut().fill(seq as u8);
    f
}

fn feedback(ack: u32, left: u32, right: u32, window: u16) -> Vec<u8> {
    // A data-bearing ACK with a single SACK block, as seen on a busy stream.
    let mut bytes = vec![0; 20 + 32 + 140];
    let size = bytes.len() as u16;
    let src = Ipv4Address::new(192, 0, 2, 1);
    let dst = Ipv4Address::new(192, 0, 2, 2);
    let mut ip = Ipv4Packet::new_unchecked(&mut bytes[..]);
    ip.set_version(4);
    ip.set_header_len(20);
    ip.set_src_addr(src);
    ip.set_dst_addr(dst);
    ip.set_total_len(size);
    ip.set_next_header(IpProtocol::Tcp);
    ip.set_hop_limit(64);
    ip.fill_checksum();
    let mut tcp = TcpPacket::new_unchecked(ip.payload_mut());
    tcp.set_header_len(32);
    tcp.set_ack(true);
    tcp.set_ack_number(TcpSeqNumber(ack as i32));
    tcp.set_window_len(window);
    tcp.options_mut()[..4].copy_from_slice(&[1, 1, 5, 10]);
    tcp.options_mut()[4..8].copy_from_slice(&left.to_be_bytes());
    tcp.options_mut()[8..].copy_from_slice(&right.to_be_bytes());
    tcp.fill_checksum(&src.into(), &dst.into());
    bytes
}

fn flight(head: u32, count: u32) -> Recovery {
    let mut r = Recovery::default();
    for i in 0..count {
        r.sent(&frame(head.wrapping_add(i * MSS)));
    }
    r
}

#[test]
fn only_one_exact_retransmission_per_hole_even_across_sequence_wrap() {
    for head in [41, u32::MAX - 513] {
        let mut r = flight(head, 6);
        let sack = feedback(
            head,
            head.wrapping_add(MSS),
            head.wrapping_add(4 * MSS),
            2000,
        );
        let queued = 6 * MAX_SLOT_BYTES;
        assert_eq!(r.missing(&sack, queued), Some(frame(head).as_slice()));
        assert!(r.missing(&sack, queued).is_none());
        assert!(r.missing(&sack, 0).is_none());
        assert!(r.outstanding.is_empty());

        let mut r = flight(head, 6);
        r.sent(&frame(head));
        assert!(r.missing(&sack, queued).is_none());
    }
}

#[test]
fn a_fixed_report_can_only_advance_one_head_per_cumulative_ack() {
    for head in [41, u32::MAX - 513, u32::MAX - 2 * MSS] {
        for width in 2..=SEND_SLOTS as u32 - 3 {
            let mut r = flight(head, width + 3);
            let left = head.wrapping_add(width * MSS);
            let right = left.wrapping_add(3 * MSS);
            for position in 0..width {
                let expected = head.wrapping_add(position * MSS);
                let queued = (width + 3 - position) as usize * MAX_SLOT_BYTES;
                let packet = feedback(expected, left, right, 2000);
                let stale = feedback(expected.wrapping_sub(MSS), left, right, 2000);
                assert!(r.missing(&stale, queued).is_none());
                assert_eq!(r.missing(&packet, queued), Some(frame(expected).as_slice()));
                assert!(r.missing(&packet, queued).is_none());
                assert_eq!(r.outstanding.len() * MAX_SLOT_BYTES, queued);
            }
            assert!(r.missing(&feedback(left, left, right, 2000), 0).is_none());
        }
    }
}

#[test]
fn longer_gaps_must_be_aligned_and_within_the_exact_flight() {
    let head = u32::MAX - 17;
    let mut r = flight(head, 8);
    let queued = 8 * MAX_SLOT_BYTES;
    for (begin, end) in [
        (0, 3 * MSS),
        (MSS + 1, 5 * MSS),
        (2 * MSS, 5 * MSS + 1),
        (2 * MSS, 5 * MSS - 1),
        (3 * MSS, 2 * MSS),
        (4 * MSS, 9 * MSS),
        (6 * MSS, 8 * MSS),
        (u32::MAX, 7 * MSS),
    ] {
        let packet = feedback(head, head.wrapping_add(begin), head.wrapping_add(end), 2000);
        assert!(r.missing(&packet, queued).is_none());
    }
    let packet = feedback(
        head,
        head.wrapping_add(4 * MSS),
        head.wrapping_add(7 * MSS),
        2000,
    );
    assert!(r.missing(&packet, queued + 1).is_none());
    r.sent(&frame(head));
    assert!(r.missing(&packet, queued).is_none());
}

#[test]
fn incomplete_or_inconsistent_evidence_leaves_recovery_to_tcp() {
    let mut r = flight(0, 5);
    let queued = 5 * MAX_SLOT_BYTES;
    let valid = feedback(0, MSS, 4 * MSS, 2000);
    for bad in [
        feedback(0, MSS, 4 * MSS - 1, 2000),
        feedback(0, MSS, 5 * MSS + 1, 2000),
        feedback(0, 2 * MSS, 5 * MSS - 1, 2000),
        feedback(1, MSS, 4 * MSS, 2000),
        feedback(0, MSS, 4 * MSS, 0),
    ] {
        assert!(r.missing(&bad, queued).is_none());
    }
    for byte in [10, 36, 44, 80] {
        let mut bad = valid.clone();
        bad[byte] ^= 1;
        assert!(r.missing(&bad, queued).is_none());
    }
    assert!(r.missing(&valid, queued + 1).is_none());
    assert!(r.missing(&valid, queued - 1).is_none());
    assert!(r.missing(&valid, queued).is_none());
    let mut r = flight(0, 5);
    r.sent(&frame(5 * MSS)[..100]);
    assert!(r.missing(&valid, queued).is_none());
    assert_eq!(flight(9, 300).outstanding.len(), SEND_SLOTS);
}

#[test]
fn growth_requires_new_unique_evidence_at_all_ack_frontiers() {
    let mut r = flight(0, 10);
    for (ack, end, repair) in [
        (0, 7, Some(0)),
        (0, 7, None),
        (0, 8, Some(1)),
        (0, 9, Some(2)),
        (0, 9, None),
        (1, 8, None),
        (1, 9, None),
        (1, 10, Some(3)),
        (1, 10, None),
        (3, 10, None),
    ] {
        let packet = feedback(ack * MSS, 4 * MSS, end * MSS, 2000);
        assert_eq!(
            r.missing(&packet, (10 - ack) as usize * MAX_SLOT_BYTES),
            repair.map(|i| frame(i * MSS)).as_deref()
        );
    }
}

fn take(socket: &std::os::unix::net::UnixDatagram) -> Vec<u8> {
    let mut buf = [0; 1600];
    let n = socket.recv(&mut buf).unwrap();
    buf[4..n].to_vec()
}

fn connection() -> (
    std::os::unix::net::UnixDatagram,
    std::os::unix::net::UnixDatagram,
    super::super::Link,
    super::super::Link,
) {
    use super::super::{Cadence, Link};
    use smoltcp::time::Instant;
    use std::os::{fd::AsRawFd, unix::net::UnixDatagram};

    let (a, b) = UnixDatagram::pair().unwrap();
    let (entry, exit) = (a.as_raw_fd(), b.as_raw_fd());
    let mut client = Link::with_cadence(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        712,
        Cadence::Responsive,
    )
    .unwrap();
    let mut peer = client.reverse();
    for socket in [&a, &b] {
        socket.set_nonblocking(true).unwrap();
    }
    let at = |t: i64| Instant::from_millis(t);
    client.poll(at(0), entry, None).unwrap();
    peer.accept(at(0), exit, &take(&b)).unwrap();
    client.poll(at(0), entry, Some(&take(&a))).unwrap();
    peer.accept(at(0), exit, &take(&b)).unwrap();
    (a, b, client, peer)
}

#[test]
fn a_busy_stream_recovers_several_missing_segments_with_one_feedback_per_head() {
    use smoltcp::time::Instant;
    use std::os::fd::AsRawFd;
    let (a, b, mut client, mut peer) = connection();
    let (entry, exit) = (a.as_raw_fd(), b.as_raw_fd());
    let at = |t: i64| Instant::from_millis(t);

    let mut original = Vec::new();
    let mut expected = Vec::new();
    for i in 1..=6 {
        let body = [i; MAX_SLOT_BYTES];
        expected.extend(body);
        client.write(&body).unwrap();
        client.poll(at(i.into()), entry, None).unwrap();
        original.push(take(&b));
    }
    // Lose the first three packets. Deliver only the last SACK of
    // this run to rule out the stack's native duplicate ACK trigger.
    let mut reply = Vec::new();
    for p in &original[3..] {
        peer.accept(at(10), exit, p).unwrap();
        reply = take(&a);
    }
    for (i, p) in original[..3].iter().enumerate() {
        let now = at(11 + i as i64);
        client.poll(now, entry, Some(&reply)).unwrap();
        assert_eq!(take(&b), *p);
        assert!(b.recv(&mut [0; 1600]).is_err());
        assert_eq!(client.socket().send_queue(), (6 - i) * MAX_SLOT_BYTES);
        assert_eq!(peer.available(), i * MAX_SLOT_BYTES);
        peer.accept(now, exit, p).unwrap();
        reply = take(&a);
    }
    client.poll(at(14), entry, Some(&reply)).unwrap();
    assert_eq!(client.socket().send_queue(), 0);
    let mut received = vec![0; expected.len()];
    assert_eq!(peer.read(&mut received).unwrap(), expected.len());
    assert_eq!(received, expected);
    assert_eq!(peer.available(), 0);
}

fn feedback_for_ranges(ack: u32, blocks: &[(u32, u32)]) -> Vec<u8> {
    assert!((1..=4).contains(&blocks.len()));
    let mut packet = feedback(ack, 0, 0, 2000);
    let mut ip = Ipv4Packet::new_checked(&mut packet[..]).unwrap();
    let (src, dst) = (ip.src_addr().into(), ip.dst_addr().into());
    let mut tcp = TcpPacket::new_checked(ip.payload_mut()).unwrap();
    tcp.set_header_len(24 + 8 * blocks.len() as u8);
    tcp.options_mut()[3] = 2 + 8 * blocks.len() as u8;
    for (&(lo, hi), chunk) in blocks
        .iter()
        .zip(tcp.options_mut()[4..].as_chunks_mut::<8>().0)
    {
        chunk[..4].copy_from_slice(&ack.wrapping_add(lo * MSS).to_be_bytes());
        chunk[4..].copy_from_slice(&ack.wrapping_add(hi * MSS).to_be_bytes());
    }
    tcp.fill_checksum(&src, &dst);
    assert!(tcp.verify_checksum(&src, &dst));
    packet
}

#[test]
fn separate_ranges_must_give_distinct_aligned_evidence_in_the_actual_flight() {
    for ack in [333, u32::MAX - 2 * MSS - 111] {
        let q = 10 * MAX_SLOT_BYTES;
        let mut r = flight(ack, 10);
        let invalid: &[&[(u32, u32)]] = &[
            &[(1, 2), (3, 4)],                  // fewer than three
            &[(1, 3), (2, 4)],                  // overlap
            &[(2, 5), (1, 2)],                  // adjacent
            &[(1, 2), (1, 2), (3, 5)],          // duplicate
            &[(1, 2), (3, 8), (9, 8)],          // reversed
            &[(1, 4), (5, 6), (7, 8), (9, 11)], // fourth outside flight
            &[(2, 3), (4, 5), (6, 7), (0, 1)],  // fourth contradicts ACK
            &[(1, 2), (3, 4), (5, 6), (5, 6)],  // truncated parser hides duplicate
        ];
        for v in invalid {
            let frame = feedback_for_ranges(ack, v);
            assert!(r.missing(&frame, q).is_none());
        }
        let packet = feedback_for_ranges(ack, &[(9, 10), (7, 8), (5, 6), (3, 4)]);
        assert_eq!(r.missing(&packet, q), Some(frame(ack).as_slice()));
        assert!(r.missing(&packet, q).is_none());
        // A reordered block list and a larger but incompatible report add no evidence.
        for v in [
            &[(7, 8), (5, 6), (3, 4), (9, 10)][..],
            &[(3, 6), (7, 9)],
            &[(2, 6), (7, 8), (9, 10)],
        ] {
            assert!(r.missing(&feedback_for_ranges(ack, v), q).is_none());
        }
        let second = feedback_for_ranges(ack, &[(9, 10), (7, 8), (3, 6)]);
        assert_eq!(
            r.missing(&second, q),
            Some(frame(ack.wrapping_add(MSS)).as_slice())
        );
        assert!(r.missing(&second, q).is_none());
        let next = ack.wrapping_add(MSS);
        let moved = feedback_for_ranges(next, &[(2, 5), (6, 7), (8, 9)]);
        assert!(r.missing(&moved, q - MAX_SLOT_BYTES).is_none());
        let third = feedback_for_ranges(next, &[(2, 7), (8, 9)]);
        assert_eq!(
            r.missing(&third, q - MAX_SLOT_BYTES),
            Some(frame(ack.wrapping_add(2 * MSS)).as_slice())
        );
        assert!(
            r.missing(&feedback_for_ranges(next, &[(2, 9)]), q - MAX_SLOT_BYTES)
                .is_none()
        );
    }
}

#[test]
fn a_native_retry_blocks_advancement_and_stale_sack_options_do_not_combine() {
    let n = 12;
    let mut r = flight(0, n);
    let q = n as usize * MAX_SLOT_BYTES;
    let first = feedback_for_ranges(0, &[(4, 7)]);
    assert!(r.missing(&first, q).is_some());
    r.sent(&frame(MSS));
    assert!(r.missing(&feedback_for_ranges(0, &[(4, 9)]), q).is_none());
    let repeated = TcpPacket::new_unchecked(&first[20..]);
    let opts = repeated.options();
    assert!(evidence(&[opts, opts].concat(), 0, n * MSS).is_none());
    let empty = feedback(0, MSS, 2 * MSS - 1, 2000);
    let tcp = TcpPacket::new_unchecked(&empty[20..]);
    assert!(evidence(&[tcp.options(), opts].concat(), 0, n * MSS).is_none());
    assert!(evidence(&opts[..11], 0, n * MSS).is_none());
    assert!(evidence(&[&[0][..], opts].concat(), 0, n * MSS).is_none());
}

#[test]
fn all_small_ack_maps_match_exactly_the_covered_segments() {
    let head = u32::MAX - 3545;
    for expected in (0u32..1 << 10).step_by(2) {
        let mut v = Vec::new();
        for j in 1..10 {
            if expected & (1 << j) == 0 {
                continue;
            }
            if expected & (1 << (j - 1)) == 0 {
                v.push((j, j + 1));
            } else {
                v.last_mut().unwrap().1 += 1;
            }
        }
        if !(1..=4).contains(&v.len()) {
            continue;
        }
        for _ in 0..v.len() {
            let packet = feedback_for_ranges(head, &v);
            let tcp = TcpPacket::new_unchecked(&packet[20..]);
            assert_eq!(
                evidence(tcp.options(), head, 10 * MSS),
                (expected.count_ones() >= 3).then_some(expected)
            );
            v.rotate_left(1);
        }
    }
}

#[test]
fn selective_feedback_never_opens_space_and_never_batches_missing_frames() {
    use super::super::{Cadence, Controller};
    use smoltcp::time::Instant;
    use std::os::fd::AsRawFd;

    let (a, b, mut client, mut peer) = connection();
    let (entry, exit) = (a.as_raw_fd(), b.as_raw_fd());
    let at = |t: i64| Instant::from_millis(t);
    let cadence = Cadence::Responsive;
    let measured = |rtt| {
        Controller::measured_for(cadence, &cadence.probes().map(|n| (n, usize::from(n), rtt)))
            .unwrap()
    };
    let short = measured(18);
    let long = measured(105);
    assert!(short.reserve_slots() < 16 && long.reserve_slots() > 16);
    let mut original = Vec::new();
    for i in 0..16 {
        assert!(client.ready_for_slot(&short));
        client.write(&[i + 1; MAX_SLOT_BYTES]).unwrap();
        client.poll(at(1 + i as i64), entry, None).unwrap();
        original.push(take(&b));
    }
    assert!(client.ready_for_slot(&long)); // larger calibrated flight
    assert!(!client.ready_for_slot(&short));
    let mut repairs = Vec::new();
    for (i, p) in original[12..].iter().enumerate() {
        let now = at(20 + i as i64);
        peer.accept(now, exit, p).unwrap();
        let reply = take(&a);
        if i >= 2 {
            // withhold the first two ACKs so TCP does not fast-retransmit
            client.poll(now, entry, Some(&reply)).unwrap();
            assert!(!client.ready_for_slot(&short));
            assert_eq!(client.socket().send_queue(), 16 * MAX_SLOT_BYTES);
            repairs.push(take(&b));
            assert!(b.recv(&mut [0; 1600]).is_err());
        }
    }
    assert_eq!(repairs, original[..2]);
    peer.accept(at(25), exit, &repairs[0]).unwrap();
    client.poll(at(25), entry, Some(&take(&a))).unwrap();
    assert!(client.ready_for_slot(&short));
    assert_eq!(client.socket().send_queue(), 15 * MAX_SLOT_BYTES);
    assert!(b.recv(&mut [0; 1600]).is_err()); // second repair already sent
}
