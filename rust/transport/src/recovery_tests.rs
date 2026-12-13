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
fn incomplete_or_inconsistent_evidence_leaves_recovery_to_tcp() {
    let mut r = flight(0, 5);
    let queued = 5 * MAX_SLOT_BYTES;
    let valid = feedback(0, MSS, 4 * MSS, 2000);
    for bad in [
        feedback(0, MSS, 4 * MSS - 1, 2000),
        feedback(0, MSS, 5 * MSS + 1, 2000),
        feedback(0, 2 * MSS, 5 * MSS, 2000),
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
