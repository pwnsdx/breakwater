use super::super::{Cadence, Link};
use super::*;
use smoltcp::wire::{IpProtocol, Ipv4Address, TcpSeqNumber};
use std::os::{fd::AsRawFd, unix::net::UnixDatagram};

fn packet(start: u32, body: usize) -> Vec<u8> {
    let len = HEADERS + body;
    let mut buffer = vec![0; len];
    let mut ip = Ipv4Packet::new_unchecked(&mut buffer[..]);
    let src = Ipv4Address::new(192, 0, 2, 1);
    let dst = Ipv4Address::new(192, 0, 2, 2);
    ip.set_version(4);
    ip.set_header_len(20);
    ip.set_total_len(len as u16);
    ip.set_src_addr(src);
    ip.set_dst_addr(dst);
    ip.set_next_header(IpProtocol::Tcp);
    ip.set_hop_limit(64);
    ip.fill_checksum();
    let mut p = TcpPacket::new_unchecked(ip.payload_mut());
    p.set_header_len(20);
    p.set_src_port(443);
    p.set_dst_port(49152);
    p.set_seq_number(TcpSeqNumber(start as i32));
    p.set_ack(true);
    p.fill_checksum(&src.into(), &dst.into());
    buffer
}

fn at(ms: u64) -> Instant {
    Instant::from_millis(ms as i64)
}

#[test]
fn the_oldest_gap_sets_one_deadline_for_wrapped_data_and_pure_acks() {
    let mut q = Resequencer {
        next: Some(u32::MAX - 3),
        ..Default::default()
    };
    let later = packet(12, 40);
    let ack = packet(4, 0);
    assert!(q.hold(at(5), &later));
    assert!(q.hold(at(7), &ack));
    assert_eq!(q.remaining(at(7)), Some(WAIT_MS - 2));
    assert!(q.pop(at(7)).is_none());
    q.delivered(&packet(u32::MAX - 3, 8), 8);
    assert_eq!(q.pop(at(7)).unwrap().as_ref(), ack);
    assert!(q.pop(at(7)).is_none());
    assert_eq!(q.remaining(at(5 + WAIT_MS)), Some(0));
    assert_eq!(q.pop(at(5 + WAIT_MS)).unwrap().as_ref(), later);
    assert_eq!(q.remaining(at(7 + WAIT_MS)), None);
    assert!(!q.hold(at(7 + WAIT_MS), &packet(52, 1)));
    q.delivered(&packet(4, 8), 8);
    assert!(q.hold(at(8 + WAIT_MS), &packet(52, 1)));
}

#[test]
fn delivery_does_not_wait_on_disallowed_or_ambiguous_frames() {
    let mut q = Resequencer {
        next: Some(12),
        ..Default::default()
    };
    let mut bad = packet(15, 1);
    bad[HEADERS] ^= 1;
    for ip in [
        packet(12, 1),
        packet(11, 10),
        packet((LIMIT * MAX_SLOT_BYTES) as u32 + 13, 10),
        packet(13, MAX_SLOT_BYTES + 1),
        bad,
    ] {
        assert!(!q.hold(at(0), &ip));
    }
    assert!(q.held.is_empty());
    assert_eq!(q.remaining(at(0)), None);
    for i in 0..LIMIT {
        assert!(q.hold(at(0), &packet(13 + i as u32, 1)));
    }
    assert!(!q.hold(at(0), &packet(13 + LIMIT as u32, 1)));
    for i in 0..LIMIT {
        assert_eq!(q.pop(at(0)).unwrap().as_ref(), packet(13 + i as u32, 1));
    }
    assert!(q.pop(at(0)).is_none());
}

// Two actual endpoints, only local datagrams. Receive B before A. B carries
// an ACK for an intervening upload, so delivering B first can cause smoltcp
// to discard A even though both are intact and neither was lost.
#[test]
fn reversed_segments_with_advancing_acks_need_no_retransmission() {
    reversed_pair(false);
}

#[test]
fn a_real_gap_wakes_the_owner_and_returns_to_native_tcp_recovery() {
    reversed_pair(true);
}

fn reversed_pair(expire: bool) {
    let (a, b) = UnixDatagram::pair().unwrap();
    let (entry, exit) = (a.as_raw_fd(), b.as_raw_fd());
    let mut client = Link::with_cadence(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        711,
        Cadence::Responsive,
    )
    .unwrap();
    let mut peer = client.reverse();
    let take = |socket: &UnixDatagram| {
        let mut buf = [0; 1600];
        let n = socket.recv(&mut buf).unwrap();
        buf[4..n].to_vec()
    };
    for socket in [&a, &b] {
        socket.set_nonblocking(true).unwrap();
    }
    client.poll(at(0), entry, None).unwrap();
    peer.accept(at(0), exit, &take(&b)).unwrap();
    client.poll(at(0), entry, Some(&take(&a))).unwrap();
    peer.accept(at(0), exit, &take(&b)).unwrap();

    let segment = [17; MAX_SLOT_BYTES];
    peer.write(&segment).unwrap();
    peer.poll(at(1), exit, None).unwrap();
    let first = take(&a);
    client.write(&segment).unwrap();
    client.poll(at(2), entry, None).unwrap();
    peer.write(&[33; MAX_SLOT_BYTES]).unwrap();
    peer.accept(at(3), exit, &take(&b)).unwrap();
    peer.poll(at(3), exit, None).unwrap();
    let mut later = take(&a);
    let ack_number = |p: &[u8]| TcpPacket::new_checked(&p[20..]).unwrap().ack_number();
    if later.len() == HEADERS {
        client.poll(at(4), entry, Some(&later)).unwrap();
        later = take(&a);
    }
    assert_eq!(ack_number(&later), ack_number(&first) + MAX_SLOT_BYTES);
    client.poll(at(4), entry, Some(&later)).unwrap();
    let mut out = [0; 2 * MAX_SLOT_BYTES];
    assert_eq!(client.read(&mut out).unwrap(), 0);
    let delay = client.delay(at(4));
    if expire {
        assert!(delay <= WAIT_MS);
        assert_eq!(client.sequence.remaining(at(4)), Some(WAIT_MS));
        client.poll(at(4 + WAIT_MS - 1), entry, None).unwrap();
        assert_eq!(client.delay(at(4 + WAIT_MS - 1)), 1);
        client.poll(at(4 + WAIT_MS), entry, None).unwrap();
        assert_eq!(client.sequence.remaining(at(4 + WAIT_MS)), None);
        assert_eq!(client.read(&mut out).unwrap(), 0);
        // The native stack signals the hole. No bytes or grants were invented.
        let response = take(&b);
        let ack = TcpPacket::new_checked(&response[20..]).unwrap();
        assert!(ack.ack() && ack.payload().is_empty());
        assert_eq!(
            ack.ack_number(),
            TcpPacket::new_checked(&first[20..]).unwrap().seq_number()
        );
        return;
    }
    client.poll(at(5), entry, Some(&first)).unwrap();
    assert_eq!(client.read(&mut out).unwrap(), out.len());
    assert!(delay <= WAIT_MS);
    assert_eq!(out[..MAX_SLOT_BYTES], segment);
    assert_eq!(out[MAX_SLOT_BYTES..], [33; MAX_SLOT_BYTES]);
    assert_eq!(client.read(&mut out).unwrap(), 0);
}
