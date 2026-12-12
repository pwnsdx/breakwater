//! An ordered, lossless exit. A finite download can put a valid reply behind
//! several reads even though each grant is consuming authenticated traffic.
use super::{Controller, EPOCH_SLOTS, Fault, PREFILL_MS, PROBES, SLOT_BYTES, SLOT_MS};
use crate::{
    schedule::{Event, Schedule},
    slots::{FRAMING, fit, request},
};
use std::collections::VecDeque;

const BURST: usize = 22;
const PERIODS: usize = 3;
const OFFSET: usize = 25;

struct Record {
    arrival: u64,
    end: usize,
    bytes: usize,
    cover: bool,
}

#[derive(Default)]
struct Stream {
    fifo: VecDeque<Record>,
    end: usize,
    consumed: usize,
    data: usize,
    replies: usize,
}

impl Stream {
    fn append(&mut self, arrival: u64, bytes: usize, cover: bool) {
        self.end += bytes;
        self.fifo.push_back(Record {
            arrival,
            end: self.end,
            bytes,
            cover,
        });
    }

    fn grant(&mut self, now: u64, ctrl: &mut Controller) -> Result<(), Fault> {
        // A short read spends the grant. A split record waits for its last byte.
        let Some(last) = self.fifo.iter().rev().find(|r| r.arrival <= now) else {
            return Ok(());
        };
        self.consumed = last.end.min(self.consumed + SLOT_BYTES);
        while let Some(record) = self.fifo.front().filter(|r| r.end <= self.consumed) {
            // Simulate the authenticated decoder reporting each record once.
            ctrl.observe(now, record.bytes, record.cover)?;
            if record.cover {
                self.replies += 1;
            } else {
                self.data += 1;
            }
            self.fifo.pop_front();
        }
        Ok(())
    }
}

fn replay(rtt: u64, tolerate_queue: bool) -> Result<bool, (Fault, usize, u64, usize)> {
    let samples = PROBES.map(|n| (n, usize::from(n) - OFFSET, rtt));
    let mut ctrl = Controller::measured(&samples).unwrap();
    if tolerate_queue {
        ctrl.enable_queue_tolerance();
    }
    let mut schedule = Schedule::new();
    let mut stream = Stream::default();
    let prefill = ctrl.prefill();
    let admitted_at = prefill as u64 * PREFILL_MS;
    let writes = prefill + PERIODS * EPOCH_SLOTS;
    let mut packets = VecDeque::new();
    let mut saw_pressure = false;
    let at =
        |time: u64, sent, data| move |fault| (fault, sent, time.saturating_sub(admitted_at), data);

    for n in 1..=writes {
        let steady = n.saturating_sub(prefill);
        let prepare = schedule.deadline();
        assert_eq!(schedule.tick(prepare, &ctrl, true), Some(Event::Prepare));
        saw_pressure |= ctrl.backpressured();
        if (1..=BURST).contains(&steady) {
            assert!(!ctrl.backpressured());
            packets.extend([vec![0; 96], vec![0; 96]]);
        }
        let (count, fill) = fit(0, &packets).unwrap();
        let target = ctrl
            .slot(prepare, SLOT_BYTES - fill)
            .map_err(at(prepare, steady.saturating_sub(1), stream.data))?
            .unwrap();
        let load = request(&mut [0; SLOT_BYTES], fill, target).len() + FRAMING;
        let up: usize = packets.drain(..count).map(|p| p.len() + FRAMING).sum();
        assert_eq!(load + up, SLOT_BYTES);
        assert!(packets.is_empty());

        let write = n.min(prefill) as u64 * PREFILL_MS + steady as u64 * SLOT_MS;
        let read = n % 2 == 1 || n >= prefill;
        assert_eq!(schedule.deadline(), write);
        assert_eq!(
            schedule.tick(write, &ctrl, true),
            Some(Event::Transmit {
                read,
                admit: n == prefill
            })
        );
        let failed = at(write, steady, stream.data);
        ctrl.check(write).map_err(failed)?;
        stream.append(write + rtt, usize::from(target) - OFFSET, true);
        for _ in 0..count {
            stream.append(write + rtt, 500 + FRAMING, false);
        }
        if read {
            stream.grant(write, &mut ctrl).map_err(failed)?;
        }
    }

    assert!(!ctrl.backpressured());
    // No unscheduled drain. Only normal cover still in flight may remain.
    assert_eq!(stream.data, BURST * 2);
    assert_eq!(stream.replies + stream.fifo.len(), writes);
    assert!(stream.fifo.len() <= prefill);
    assert!(
        ctrl.pending
            .iter()
            .map(|p| p.size)
            .eq(stream.fifo.iter().map(|r| r.bytes))
    );
    Ok(saw_pressure)
}

#[test]
fn a_finite_fifo_burst_can_outlive_the_original_reply_deadline() {
    // First reply lands exactly on a prefill grant. After 22 active writes
    // and 24 idle ones, every application record has already been delivered.
    assert_eq!(replay(84, false), Err((Fault::Timeout, 46, 1778, 44)));
    // The short path stays below the pressure threshold. Both longer
    // paths briefly withhold new input and then release it.
    for (rtt, pressure) in [(56, false), (84, true), (140, true)] {
        assert_eq!(replay(rtt, true), Ok(pressure), "RTT {rtt} ms");
    }
}
