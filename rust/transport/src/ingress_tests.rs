use super::*;
use breakwater_core::controller::{EPOCH_SLOTS, Fault, PROBES};
use std::net::{Ipv4Addr, Shutdown, TcpListener};
use std::time::Duration;

fn sockets() -> (TcpStream, TcpStream) {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let writer = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    let reader = listener.accept().unwrap().0;
    reader
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    (writer, reader)
}

fn queued(reader: &TcpStream, bytes: &[u8]) {
    let mut buffer = vec![0; bytes.len()];
    let n = recv(
        reader.as_raw_fd(),
        &mut buffer,
        MsgFlags::MSG_PEEK | MsgFlags::MSG_WAITALL,
    )
    .unwrap();
    assert_eq!(n, bytes.len());
    assert_eq!(buffer, bytes);
}

fn frame(size: usize, value: u8) -> Vec<u8> {
    let mut bytes = vec![value; size];
    bytes[..2].copy_from_slice(&((size - 2) as u16).to_be_bytes());
    bytes
}

#[test]
fn split_headers_and_bodies_only_expose_complete_boundaries() {
    let data = [frame(67, 1), frame(281, 2), frame(4099, 3)].concat();
    for split in 0..=data.len() {
        let mut cursor = Frame::default();
        let ends = [67, 348, data.len()];
        assert_eq!(
            cursor.advance(&data[..split]),
            ends.into_iter().filter(|&n| n <= split).max().unwrap_or(0)
        );
        assert_eq!(cursor.advance(&data[split..]), data.len() - split);
    }
}

#[test]
fn one_credit_consumes_one_slot_even_with_two_slots_already_at_the_codec() {
    let (mut writer, mut reader) = sockets();
    let q = SLOT_BYTES;
    let mut data = (1..=5).flat_map(|i| frame(q, i)).collect::<Vec<_>>();
    data.extend(frame(73, 6));
    writer.write_all(&data).unwrap();
    queued(&reader, &data);
    let mut path = Ingress::default();
    let mut codec = vec![];
    let mut buf = [0; LOOKAHEAD];
    for i in 1..=6 {
        let admitted = i > 1;
        path.read(&mut reader, &mut codec, admitted, &mut buf)
            .unwrap();
        let taken = (i * q).min(data.len());
        let shown = (taken + if admitted { LOOKAHEAD } else { 0 }).min(data.len());
        assert_eq!(path.forwarded, shown - taken);
        assert_eq!(codec, data[..shown]);
        if taken < data.len() {
            queued(&reader, &data[taken..]);
        }
    }
    writer.shutdown(Shutdown::Write).unwrap();
    assert!(path.read(&mut reader, &mut codec, true, &mut buf).is_err());
    assert_eq!(codec, data);
}

#[test]
fn short_reads_and_an_empty_peek_do_not_block_or_replay_a_prefix() {
    let (mut writer, mut reader) = sockets();
    let mut path = Ingress::default();
    let mut codec = vec![];
    let mut buf = [0; LOOKAHEAD];
    for size in [11, SLOT_BYTES + 73, 91, 13] {
        let chunk = frame(size, size as u8);
        writer.write_all(&chunk).unwrap();
        queued(&reader, &chunk);
        path.read(&mut reader, &mut codec, true, &mut buf).unwrap();
        assert_eq!(path.forwarded, size.saturating_sub(SLOT_BYTES));
        if path.forwarded > 0 {
            path.read(&mut reader, &mut codec, true, &mut buf).unwrap();
        }
        assert_eq!(codec, chunk);
        codec.clear();
    }
}

#[test]
fn live_cursor_survives_a_split_handshake_and_a_partial_last_frame() {
    let (mut writer, mut reader) = sockets();
    let mut path = Ingress::default();
    let mut buf = [0; LOOKAHEAD];
    let q = SLOT_BYTES;
    let wire = [frame(q + 17, 1), frame(q, 2), frame(q, 3), frame(92, 4)].concat();
    // The last handshake read ended one byte into a length word.
    path.handshake(&wire[..1]);
    let mut codec = wire[..1].to_vec();
    writer.write_all(&wire[1..]).unwrap();
    queued(&reader, &wire[1..]);
    path.read(&mut reader, &mut codec, true, &mut buf).unwrap();
    // 16 bytes of the first frame, then one complete frame. The third
    // frame lacks 16 bytes in the preview and must stay entirely queued.
    assert_eq!(path.forwarded, q + 16);
    assert_eq!(codec, wire[..2 * q + 17]);
    queued(&reader, &wire[q + 1..]);
    path.read(&mut reader, &mut codec, true, &mut buf).unwrap();
    assert_eq!(codec, wire);
    assert_eq!(path.forwarded, q + 16 + 92);
    path.read(&mut reader, &mut codec, true, &mut buf).unwrap();
    path.read(&mut reader, &mut codec, true, &mut buf).unwrap();
    assert_eq!(path.forwarded, 0);
    assert_eq!(codec, wire);
}

fn controller() -> Controller {
    let samples = PROBES
        .iter()
        .map(|&n| (n, usize::from(n) - 25, 34))
        .collect::<Vec<_>>();
    Controller::measured(&samples).unwrap()
}

#[test]
fn early_authentication_preserves_requests_across_split_records_and_epochs() {
    // Feed the reference controller at consumption and the new one at decode.
    // Even when a grant spans part of a record or several, all targets agree.
    let mut base = controller();
    let mut early = controller();
    let mut path = Ingress::default();
    let mut stream = VecDeque::new();
    let (mut end, mut read, mut shown) = (0, 0, 0);
    for tick in 0..base.prefill() + 3 * EPOCH_SLOTS {
        let now = base.next_ms();
        let target = base.slot(now, 0).unwrap().unwrap();
        assert_eq!(early.slot(now, 0), Ok(Some(target)));
        let reply = usize::from(target) - 25;
        end += reply;
        stream.push_back((end, reply, true));
        if tick > base.prefill() && tick % 9 == 0 {
            for size in [1280 + FRAMING, 313, 411] {
                end += size;
                stream.push_back((end, size, false));
            }
        }
        if tick < (base.prefill() + 3) / 2 {
            continue;
        }
        read += SLOT_BYTES;
        path.consumed(&[0; SLOT_BYTES]);
        path.settle(&mut early, now).unwrap();
        let limit = read + if tick >= base.prefill() { LOOKAHEAD } else { 0 };
        path.forwarded = stream
            .iter()
            .map(|x| x.0)
            .take_while(|&n| n <= limit)
            .last()
            .unwrap_or(0)
            .saturating_sub(read);
        for &(boundary, size, cover) in &stream {
            if boundary > limit {
                break;
            }
            if boundary > shown {
                path.authenticated(&mut early, now, size, cover).unwrap();
                shown = boundary;
            }
        }
        while stream
            .front()
            .is_some_and(|&(boundary, _, _)| boundary <= read)
        {
            let (_, size, cover) = stream.pop_front().unwrap();
            base.observe(now, size, cover).unwrap();
        }
        assert_eq!(
            path.waiting.len(),
            stream.iter().filter(|(end, _, _)| *end <= shown).count()
        );
    }
}

#[test]
fn uncredited_replies_cannot_borrow_future_requests_or_extend_the_timeout() {
    let mut path = Ingress {
        forwarded: SLOT_BYTES,
        ..Ingress::default()
    };
    let mut ctrl = controller();
    ctrl.slot(0, 0).unwrap();
    path.authenticated(&mut ctrl, 1, SLOT_BYTES, true).unwrap();
    assert!(path.authenticated(&mut ctrl, 2, SLOT_BYTES, true).is_err());
    assert_eq!(ctrl.check(2), Err(Fault::Reply));

    let mut path = Ingress {
        forwarded: SLOT_BYTES,
        ..Ingress::default()
    };
    let mut ctrl = controller();
    ctrl.slot(0, 0).unwrap();
    path.authenticated(&mut ctrl, 1, SLOT_BYTES, true).unwrap();
    path.consumed(&[0; SLOT_BYTES - 1]);
    path.settle(&mut ctrl, 899).unwrap();
    assert_eq!(ctrl.check(900), Err(Fault::Timeout));
}

#[test]
fn early_data_counts_towards_both_queue_and_imbalance_limits() {
    let mut path = Ingress {
        forwarded: SLOT_BYTES,
        ..Ingress::default()
    };
    let mut ctrl = controller();
    for _ in 0..2 * MAX_WAITING {
        path.authenticated(&mut ctrl, 1, FRAMING, false).unwrap();
    }
    assert!(path.waiting.len() < MAX_WAITING);
    let mut ctrl = controller();
    let mut path = Ingress {
        forwarded: LOOKAHEAD,
        ..Ingress::default()
    };
    ctrl.observe(0, 13 * SLOT_BYTES, false).unwrap();
    path.authenticated(&mut ctrl, 1, SLOT_BYTES, false).unwrap();
    assert!(path.authenticated(&mut ctrl, 1, FRAMING, false).is_err());
    assert_eq!(ctrl.check(1), Err(Fault::Overload));
}

#[test]
fn hidden_control_bytes_cannot_pay_for_an_unread_reply() {
    let mut path = Ingress::default();
    let mut ctrl = controller();
    ctrl.slot(0, 0).unwrap();
    // The engine swallowed 64 bytes. The socket read ends 64 bytes
    // short of a full reply even though an entire slot was consumed.
    let wire = [frame(64, 1), frame(SLOT_BYTES, 2), frame(222, 3)].concat();
    path.consumed(&wire[..SLOT_BYTES]);
    path.forwarded = wire.len() - SLOT_BYTES;
    path.authenticated(&mut ctrl, 1, SLOT_BYTES, true).unwrap();
    path.authenticated(&mut ctrl, 1, 222, false).unwrap();
    assert_eq!(path.waiting[0].ahead, 64);
    path.consumed(&wire[SLOT_BYTES..SLOT_BYTES + 63]);
    path.settle(&mut ctrl, 2).unwrap();
    assert_eq!(path.waiting.len(), 2);
    path.consumed(&[2]);
    path.settle(&mut ctrl, 3).unwrap();
    assert_eq!(path.waiting.len(), 1);
    assert_eq!(path.waiting.front().unwrap().ahead, 222);
    path.consumed(&wire[SLOT_BYTES + 64..]);
    path.settle(&mut ctrl, 4).unwrap();
    assert!(path.waiting.is_empty());
    assert_eq!(ctrl.check(900), Ok(()));
}

#[cfg(feature = "arrival-preview")]
#[path = "arrival_tests.rs"]
mod arrival;
