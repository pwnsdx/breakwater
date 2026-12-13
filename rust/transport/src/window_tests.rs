use super::*;
use smoltcp::wire::TCP_HEADER_LEN;
use std::net::Ipv4Addr;

const CLIENT: Ipv4Addr = Ipv4Addr::new(192, 0, 2, 1);
const SERVER: Ipv4Addr = Ipv4Addr::new(198, 51, 100, 2);
const SYN: u8 = 2;
const ACK: u8 = 16;
const PORT: u16 = 12345;
const SCALE: &[u8] = &[1, 3, 3, 7];

fn segment(port: u16, flags: u8, window: u16, opts: &[u8]) -> Vec<u8> {
    let reply = flags == SYN | ACK;
    let (src, dst, sport, dport) = if reply {
        (SERVER, CLIENT, 443, port)
    } else {
        (CLIENT, SERVER, port, 443)
    };
    let size = IPV4_HEADER_LEN + TCP_HEADER_LEN + opts.len();
    let mut bytes = vec![0; size];
    let mut ip = Ipv4Packet::new_unchecked(&mut bytes[..]);
    ip.set_version(4);
    ip.set_header_len(IPV4_HEADER_LEN as u8);
    ip.set_total_len(size as u16);
    ip.set_hop_limit(64);
    ip.set_next_header(IpProtocol::Tcp);
    ip.set_src_addr(src);
    ip.set_dst_addr(dst);
    ip.fill_checksum();
    ip.payload_mut()[13] = flags;
    let mut tcp = TcpPacket::new_unchecked(ip.payload_mut());
    tcp.set_src_port(sport);
    tcp.set_dst_port(dport);
    // The local initial sequence wraps to zero on the third handshake packet.
    tcp.set_seq_number(TcpSeqNumber(if reply {
        42
    } else if flags == SYN {
        -1
    } else {
        0
    }));
    tcp.set_ack_number(TcpSeqNumber(if flags & SYN == 0 { 43 } else { 0 }));
    tcp.set_header_len((TCP_HEADER_LEN + opts.len()) as u8);
    tcp.options_mut().copy_from_slice(opts);
    tcp.set_window_len(window);
    tcp.fill_checksum(&src.into(), &dst.into());
    bytes
}

fn check(windows: &mut Windows, mut original: Vec<u8>, limit: u16) {
    let mut observed = original.clone();
    windows.outbound(&mut observed);
    let mut tcp = TcpPacket::new_unchecked(&mut original[IPV4_HEADER_LEN..]);
    if limit < tcp.window_len() {
        tcp.set_window_len(limit);
        tcp.fill_checksum(&CLIENT.into(), &SERVER.into());
    }
    assert_eq!(observed, original);
}

fn handshake(local: &[u8], peer: &[u8]) -> Windows {
    let mut windows = Windows::default();
    check(&mut windows, segment(PORT, SYN, 65535, local), WINDOW);
    windows.inbound(&mut segment(PORT, SYN | ACK, 123, peer));
    windows
}

fn join(windows: &mut Windows, port: u16) {
    check(windows, segment(port, SYN, 65535, SCALE), 4096);
    let mut reply = segment(port, SYN | ACK, 65535, &[1, 3, 3, 5]);
    windows.inbound(&mut reply);
    let tcp = TcpPacket::new_checked(&reply[20..]).unwrap();
    assert_eq!(tcp.window_len(), 4096);
    assert!(tcp.verify_checksum(&SERVER.into(), &CLIENT.into()));
}

fn upload_ack(port: u16, ack: i32) -> Vec<u8> {
    let mut p = segment(port, ACK, 65535, &[]);
    let mut tcp = TcpPacket::new_unchecked(&mut p[20..]);
    tcp.set_ack_number(TcpSeqNumber(ack));
    tcp.fill_checksum(&CLIENT.into(), &SERVER.into());
    p
}

#[test]
fn shared_windows_keep_the_edge_until_ack_progress_then_release_idle_shares() {
    let mut windows = Windows::new(Cadence::Responsive);
    join(&mut windows, PORT);
    check(&mut windows, upload_ack(PORT, 43), 192);
    join(&mut windows, PORT + 1);
    check(&mut windows, upload_ack(PORT + 1, 43), 120);
    // Both connections now want 15 KiB. No artificial shrink, including
    // a one-byte ACK, whose new edge must round up to a 128-byte unit.
    for (advance, limit) in [(0, 192), (1, 192), (129, 191), (9216, 121), (9344, 120)] {
        check(&mut windows, upload_ack(PORT, 43 + advance), limit);
    }
    let mut reply = segment(PORT, SYN | ACK, 65535, &[]);
    let mut tcp = TcpPacket::new_unchecked(&mut reply[20..]);
    tcp.set_syn(false);
    tcp.fill_checksum(&SERVER.into(), &CLIENT.into());
    windows.inbound(&mut reply);
    let tcp = TcpPacket::new_checked(&reply[20..]).unwrap();
    assert_eq!(tcp.window_len(), 480); // peer scale 5, independent of local scale 7
    assert!(tcp.verify_checksum(&SERVER.into(), &CLIENT.into()));
    for _ in 0..RECENT_SLOTS {
        windows.advance();
    }
    check(&mut windows, upload_ack(PORT, 43 + 9344), 192);
}

#[test]
fn shares_never_enlarge_zero_or_small_windows_even_at_extreme_scales_and_wrap() {
    let mut state = Direction::default();
    for (ack, shift, offered, expected) in [
        (-512, 0, 65000, 4096),
        (512, 0, 1200, 1200),
        (712, 0, 0, 0),
        (712, 14, 64000, 1),
        (713, 14, 0, 0),
    ] {
        let mut p = upload_ack(PORT, ack);
        TcpPacket::new_unchecked(&mut p[20..]).set_window_len(offered);
        let tcp = TcpPacket::new_checked(&p[20..]).unwrap();
        assert_eq!(state.limit(&tcp, shift, MAX_FLOWS), expected);
    }
}

#[test]
fn scales_only_after_matching_syn_ack_using_the_local_shift() {
    let mut windows = handshake(&[2, 4, 4, 216, 4, 2, 3, 3, 7, 1, 1, 0], &[3, 3, 3, 0]);
    for window in [65535, 0, 1, 127, 128, 129] {
        check(&mut windows, segment(PORT, ACK, window, &[]), 128);
    }
    let mut packet = segment(
        PORT,
        ACK | 8,
        32000,
        &[1, 1, 8, 10, 0, 0, 0, 42, 0, 0, 0, 1],
    );
    packet.extend_from_slice(b"odd payload");
    let len = packet.len();
    let mut ip = Ipv4Packet::new_unchecked(&mut packet[..]);
    ip.set_total_len(len as u16);
    ip.fill_checksum();
    TcpPacket::new_unchecked(ip.payload_mut()).fill_checksum(&CLIENT.into(), &SERVER.into());
    check(&mut windows, packet, 128);
}

#[test]
fn timestamps_sack_and_padded_options_preserve_negotiated_scale() {
    let syn = [
        2, 4, 4, 216, 1, 3, 3, 6, 1, 1, 8, 10, 0, 0, 0, 42, 0, 0, 0, 0, 4, 2, 0, 0,
    ];
    let mut windows = handshake(&syn, SCALE);
    windows.inbound(&mut segment(PORT, SYN | ACK, 123, SCALE));
    check(&mut windows, segment(PORT, ACK, 65535, &syn[8..20]), 256);
    let ack = [
        1, 1, 8, 10, 0, 0, 0, 43, 0, 0, 0, 1, 1, 1, 5, 10, 0, 0, 0, 64, 0, 0, 1, 0,
    ];
    check(&mut windows, segment(PORT, ACK, 65535, &ack), 256);
}

#[test]
fn absent_scale_and_largest_scale_never_zero_or_enlarge_a_window() {
    for (local, peer, limit) in [
        (&[][..], &[][..], WINDOW),
        (SCALE, &[], WINDOW),
        (&[3, 3, 14, 0], SCALE, 1),
    ] {
        let mut windows = handshake(local, peer);
        for n in [0, 1, 24000] {
            check(&mut windows, segment(PORT, ACK, n, &[]), limit);
        }
    }
    check(
        &mut Windows::default(),
        segment(PORT, SYN, 8000, SCALE),
        8000,
    );
}

#[test]
fn midstream_and_ambiguous_connections_pass_unchanged() {
    let mut windows = Windows::default();
    windows.inbound(&mut segment(PORT, SYN | ACK, 65535, SCALE));
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    check(&mut windows, segment(PORT, SYN, 65535, SCALE), WINDOW);
    windows.inbound(&mut segment(PORT + 1, SYN | ACK, 65535, SCALE));
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    let mut windows = handshake(SCALE, SCALE);
    windows.inbound(&mut segment(PORT, SYN | ACK, 65535, &[]));
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    let mut windows = handshake(&[], SCALE);
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    let mut windows = handshake(SCALE, &[3, 3, 255, 0]);
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    for flags in [1 | ACK, 4] {
        let mut windows = handshake(SCALE, SCALE);
        check(&mut windows, segment(PORT, flags, 65535, &[]), 65535);
        check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    }
}

#[test]
fn tuple_reuse_invalidates_the_previous_scale() {
    let mut windows = handshake(SCALE, SCALE);
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 128);
    let mut new_syn = segment(PORT, SYN, 65535, &[]);
    let mut tcp = TcpPacket::new_unchecked(&mut new_syn[IPV4_HEADER_LEN..]);
    tcp.set_seq_number(TcpSeqNumber(800));
    tcp.fill_checksum(&CLIENT.into(), &SERVER.into());
    check(&mut windows, new_syn, WINDOW);
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
}

#[test]
fn reject_bad_sequence_numbers_on_either_handshake_ack() {
    for flags in [SYN | ACK, ACK] {
        let mut windows = Windows::default();
        check(&mut windows, segment(PORT, SYN, 65535, SCALE), WINDOW);
        let mut packet = segment(PORT, flags, 65535, &[]);
        let mut tcp = TcpPacket::new_unchecked(&mut packet[IPV4_HEADER_LEN..]);
        tcp.set_ack_number(TcpSeqNumber(99));
        if flags == ACK {
            windows.inbound(&mut segment(PORT, SYN | ACK, 65535, SCALE));
            tcp.fill_checksum(&CLIENT.into(), &SERVER.into());
            check(&mut windows, packet, 65535);
        } else {
            tcp.fill_checksum(&SERVER.into(), &CLIENT.into());
            windows.inbound(&mut packet);
        }
        check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
    }
}

#[test]
fn malformed_signed_fragmented_or_bad_checksum_packets_are_never_rewritten() {
    for opts in [
        &[3, 3, 15, 0][..],
        &[3, 3, 6, 3, 3, 6, 0, 0],
        &[3, 5, 1, 0],
        &[0, 3, 3, 3],
        &[29, 4, 0, 0],
        &[19, 18, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    ] {
        check(
            &mut Windows::default(),
            segment(PORT, SYN, 65535, opts),
            65535,
        );
        check(
            &mut handshake(SCALE, SCALE),
            segment(PORT, ACK, 65535, opts),
            65535,
        );
    }
    for offset in [10, IPV4_HEADER_LEN + 16] {
        let mut packet = segment(PORT, ACK, 65535, &[]);
        packet[offset] ^= 1;
        check(&mut handshake(SCALE, SCALE), packet, 65535);
    }
    for first in [true, false] {
        let mut packet = segment(PORT, ACK, 65535, &[]);
        let mut ip = Ipv4Packet::new_unchecked(&mut packet[..]);
        ip.set_more_frags(first);
        ip.set_frag_offset(if first { 0 } else { 8 });
        ip.fill_checksum();
        check(&mut handshake(SCALE, SCALE), packet, 65535);
    }
}

#[test]
fn eviction_forgets_scale_and_never_grows_the_flow_table() {
    let mut windows = handshake(SCALE, SCALE);
    for i in 1..=MAX_FLOWS {
        windows.outbound(&mut segment(PORT + i as u16, SYN, 65535, SCALE));
    }
    assert_eq!(windows.flows.len(), MAX_FLOWS);
    check(&mut windows, segment(PORT, ACK, 65535, &[]), 65535);
}
