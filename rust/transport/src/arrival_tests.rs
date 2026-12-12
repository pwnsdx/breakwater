//! Exercise the real edge descriptor, bounded TCP peek and feedback barrier.
use super::*;
use crate::arrival::Arrival;
use nix::poll::{PollFd, PollFlags, poll};

fn signalled(watch: &Arrival, timeout_ms: u16) -> bool {
    let descriptor = watch.descriptor().expect("unarmed");
    let mut fds = [PollFd::new(descriptor, PollFlags::POLLIN)];
    poll(&mut fds, timeout_ms).unwrap() == 1
}

#[test]
fn one_edge_per_grant_even_with_an_unconsumed_prefix() {
    let (mut writer, mut remote) = sockets();
    let (mut codec, mut decoded) = sockets();
    let mut watch = Arrival::new(&remote).unwrap();
    let mut ingress = Ingress::default();
    let mut buf = [0; LOOKAHEAD];
    assert!(watch.descriptor().is_none());
    let first = frame(SLOT_BYTES, 1);
    let prefix = frame(128, 2);
    let initial = [first, prefix.clone()].concat();
    writer.write_all(&initial).unwrap();
    queued(&remote, &initial);
    watch.before_read().unwrap();
    ingress
        .read(&mut remote, &mut codec, true, &mut buf)
        .unwrap();
    watch.after_read(&ingress);
    // A level-triggered poll of the TCP socket would spin here.
    assert!(!signalled(&watch, 5));
    let more = frame(SLOT_BYTES, 3);
    writer.write_all(&more).unwrap();
    let queue = [prefix, more.clone()].concat();
    queued(&remote, &queue);
    assert!(signalled(&watch, 1000));
    watch
        .ready(&mut ingress, &remote, &codec, &mut buf)
        .unwrap();
    assert!(watch.descriptor().is_none());
    assert_eq!(ingress.forwarded, queue.len());
    queued(&remote, &queue);
    let tail = frame(222, 4);
    writer.write_all(&tail).unwrap();
    queued(&remote, &[queue.clone(), tail.clone()].concat());
    watch
        .ready(&mut ingress, &remote, &codec, &mut buf)
        .unwrap();
    assert_eq!(ingress.forwarded, queue.len());
    watch.before_read().unwrap();
    ingress
        .read(&mut remote, &mut codec, true, &mut buf)
        .unwrap();
    watch.after_read(&ingress);
    assert!(ingress.room());
    let expected = [initial, more, tail].concat();
    codec.shutdown(Shutdown::Write).unwrap();
    let mut got = Vec::new();
    decoded.read_to_end(&mut got).unwrap();
    assert_eq!(got, expected);
}

#[test]
fn fragments_and_a_full_horizon_cannot_create_new_credit() {
    let (mut writer, mut remote) = sockets();
    let (mut codec, mut decoded) = sockets();
    let mut watch = Arrival::new(&remote).unwrap();
    let mut ingress = Ingress::default();
    let mut buf = [0; LOOKAHEAD];
    let wire = [
        frame(SLOT_BYTES, 1),
        frame(SLOT_BYTES, 2),
        frame(SLOT_BYTES, 3),
    ]
    .concat();
    watch.after_read(&ingress);
    writer.write_all(&wire[..1]).unwrap();
    assert!(signalled(&watch, 1000));
    watch
        .ready(&mut ingress, &remote, &codec, &mut buf)
        .unwrap();
    assert!(!ingress.speculative);
    assert!(watch.descriptor().is_none());
    writer.write_all(&wire[1..]).unwrap();
    queued(&remote, &wire);
    watch.before_read().unwrap();
    ingress
        .read(&mut remote, &mut codec, true, &mut buf)
        .unwrap();
    watch.after_read(&ingress);
    assert_eq!(ingress.forwarded, LOOKAHEAD);
    assert!(watch.descriptor().is_none());
    queued(&remote, &wire[SLOT_BYTES..]);
    codec.shutdown(Shutdown::Write).unwrap();
    let mut got = Vec::new();
    decoded.read_to_end(&mut got).unwrap();
    assert_eq!(got, wire);
}

#[test]
fn silent_suffix_defers_receipts_to_the_regular_peek_boundary() {
    let (mut writer, mut remote) = sockets();
    let (mut codec, _peer) = sockets();
    let mut ingress = Ingress::default();
    let mut ctrl = controller();
    let mut buf = [0; LOOKAHEAD];
    let early = [frame(SLOT_BYTES, 1), frame(SLOT_BYTES, 2)].concat();
    writer.write_all(&early).unwrap();
    queued(&remote, &early);
    assert_eq!(
        ingress.on_arrival(&remote, &codec, &mut buf).unwrap(),
        LOOKAHEAD
    );
    for _ in 0..2 {
        ingress
            .authenticated(&mut ctrl, 1, SLOT_BYTES, false)
            .unwrap();
    }
    assert!(ingress.waiting.is_empty());
    assert_eq!(ingress.withheld.len(), 2);
    let control = frame(112, 3);
    writer.write_all(&control).unwrap();
    queued(&remote, &[early, control].concat());
    for (tick, expected) in [(1, vec![112, 1024]), (2, vec![112]), (3, vec![])] {
        ingress
            .read(&mut remote, &mut codec, true, &mut buf)
            .unwrap();
        ingress.settle(&mut ctrl, tick * 38).unwrap();
        assert_eq!(
            ingress.waiting.iter().map(|r| r.ahead).collect::<Vec<_>>(),
            expected
        );
        assert!(ingress.withheld.is_empty());
        assert!(!ingress.speculative);
    }
}

#[test]
fn withheld_receipts_cannot_shorten_an_older_bound_or_borrow_a_later_request() {
    let mut ctrl = controller();
    let mut ingress = Ingress {
        forwarded: 300,
        ..Ingress::default()
    };
    ingress.authenticated(&mut ctrl, 1, 100, false).unwrap();
    ingress.forwarded = 400;
    ingress.speculative = true;
    ingress.authenticated(&mut ctrl, 2, 200, false).unwrap();
    ingress.authenticated(&mut ctrl, 3, 100, false).unwrap();
    ingress.catch_up(399);
    assert_eq!(ingress.waiting[0].ahead, 300);
    assert_eq!(ingress.withheld.len(), 2);
    assert!(!ingress.room());
    ingress.catch_up(400);
    assert_eq!(ingress.waiting[0].ahead, 100);
    assert_eq!(ingress.waiting[1].ahead, 300);
    assert!(ingress.withheld.is_empty());

    ctrl.slot(4, 0).unwrap();
    ingress.speculative = true;
    ingress.forwarded += SLOT_BYTES;
    ingress
        .authenticated(&mut ctrl, 5, SLOT_BYTES, true)
        .unwrap();
    assert!(
        ingress
            .authenticated(&mut ctrl, 6, SLOT_BYTES, true)
            .is_err()
    );
    assert_eq!(ctrl.check(7), Err(Fault::Reply));
}

#[test]
fn one_shared_feedback_limit_and_unchanged_reply_deadline() {
    let mut ingress = Ingress {
        forwarded: LOOKAHEAD,
        ..Ingress::default()
    };
    let mut ctrl = controller();
    ingress.authenticated(&mut ctrl, 0, FRAMING, false).unwrap();
    ingress.speculative = true;
    for _ in 1..MAX_WAITING {
        ingress.authenticated(&mut ctrl, 0, FRAMING, false).unwrap();
    }
    assert!(ingress.authenticated(&mut ctrl, 0, FRAMING, false).is_err());

    let mut ctrl = controller();
    ctrl.slot(0, 0).unwrap();
    let mut ingress = Ingress {
        forwarded: SLOT_BYTES,
        speculative: true,
        ..Ingress::default()
    };
    ingress
        .authenticated(&mut ctrl, 1, SLOT_BYTES, true)
        .unwrap();
    ingress.settle(&mut ctrl, 899).unwrap();
    assert_eq!(ctrl.check(900), Err(Fault::Timeout));
}

#[test]
fn same_controller_targets_for_a_fixed_stream_across_three_epochs() {
    // Serve an identical scripted byte stream on two real TCP sockets.
    // The test decoder reports visible records as soon as they are complete.
    // It never reports the silent frames appended after an early peek.
    let (mut base_writer, mut base_rx) = sockets();
    let (mut early_writer, mut early_rx) = sockets();
    base_writer.set_nodelay(true).unwrap();
    early_writer.set_nodelay(true).unwrap();
    let (mut early_codec, mut decoder) = sockets();
    early_codec.set_nodelay(true).unwrap();
    let (mut base, mut early) = (Ingress::default(), Ingress::default());
    let (mut base_ctrl, mut early_ctrl) = (controller(), controller());
    let mut base_codec = vec![];
    let mut wire = vec![];
    let mut observed = vec![];
    let mut scratch = [0; LOOKAHEAD];
    let (mut consumed, mut extra) = (0, 0);
    for i in 0..base_ctrl.prefill() + 3 * EPOCH_SLOTS {
        let t = base_ctrl.next_ms();
        let reply = base_ctrl.slot(t, 0).unwrap().unwrap();
        assert_eq!(early_ctrl.slot(t, 0), Ok(Some(reply)));
        let reply = usize::from(reply) - 25;
        let mut batch = frame(reply, 1);
        observed.push((wire.len() + reply, reply, true));
        if i % 23 == 7 {
            let n = 113 + i % 179;
            batch.extend(frame(n, 2));
            observed.push((wire.len() + batch.len(), n, false));
        }
        let admitted = i >= base_ctrl.prefill();
        let shown = consumed + early.forwarded;
        early_writer.write_all(&batch).unwrap();
        base_writer.write_all(&batch).unwrap();
        wire.extend(batch);
        if admitted {
            queued(&early_rx, &wire[consumed..]);
            extra += usize::from(
                early
                    .on_arrival(&early_rx, &early_codec, &mut scratch)
                    .unwrap()
                    > 0,
            );
        }
        let ahead = consumed + early.forwarded;
        for &(end, bytes, cover) in &observed {
            if shown < end && end <= ahead {
                early
                    .authenticated(&mut early_ctrl, t + 1, bytes, cover)
                    .unwrap();
            }
        }
        if i % 61 == 6 {
            let silent = frame(43, 3);
            early_writer.write_all(&silent).unwrap();
            base_writer.write_all(&silent).unwrap();
            wire.extend(silent);
        }
        queued(&early_rx, &wire[consumed..]);
        queued(&base_rx, &wire[consumed..]);
        base.read(&mut base_rx, &mut base_codec, admitted, &mut scratch)
            .unwrap();
        early
            .read(&mut early_rx, &mut early_codec, admitted, &mut scratch)
            .unwrap();
        consumed = wire.len().min(consumed + SLOT_BYTES);
        base.settle(&mut base_ctrl, t + 2).unwrap();
        early.settle(&mut early_ctrl, t + 2).unwrap();
        assert_eq!(base_codec.len(), consumed + early.forwarded);
        for &(end, bytes, cover) in &observed {
            if shown < end && end <= base_codec.len() {
                base.authenticated(&mut base_ctrl, t + 2, bytes, cover)
                    .unwrap();
                if end > ahead {
                    early
                        .authenticated(&mut early_ctrl, t + 2, bytes, cover)
                        .unwrap();
                }
            }
        }
        let mut decoded = vec![0; base_codec.len() - shown];
        decoder.read_exact(&mut decoded).unwrap();
        assert_eq!(decoded, base_codec[shown..]);
        assert!(early.withheld.is_empty());
        let meta = |p: &Ingress| {
            p.waiting
                .iter()
                .map(|r| (r.bytes, r.cover, r.ahead))
                .collect::<Vec<_>>()
        };
        assert_eq!(meta(&base), meta(&early));
    }
    assert!(extra > 0);
}
