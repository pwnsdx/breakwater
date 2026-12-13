//! Reuse a prefix of the prefill as a packet train. Record only timings
//! of complete slots before the first read grant. The timestamps cannot
//! influence the steady clock unless the decoder authenticates every reply.
use super::{Controller, Link, Result};
use breakwater_core::cadence::{
    MAX_SLOT_BYTES as Q, MIN_TRAIN, RESPONSIVE_PREFILL, TRAIN_SLOTS as N,
};

#[derive(Default)]
pub(super) struct Train {
    writes: [u64; N],
    returns: [u64; N],
    sent: usize,
    received: usize,
    confirmed: usize,
    frozen: bool,
    previewed: bool,
    invalid: bool,
}

impl Train {
    pub(super) fn write(&mut self, now: u64, read: bool) {
        if self.sent < N {
            self.writes[self.sent] = now;
        }
        self.sent += 1;
        if read {
            self.frozen = true;
            self.invalid |= self.received < MIN_TRAIN;
        }
    }

    fn record(&mut self, now: u64, queued: usize) {
        let filled = (queued / Q).min(N);
        if filled > self.sent || filled < self.received {
            self.invalid = true;
        } else {
            self.returns[self.received..filled].fill(now);
            self.received = filled;
        }
    }

    fn aligned(buf: &[u8]) -> bool {
        let (frames, tail) = buf.as_chunks::<Q>();
        tail.is_empty()
            && (MIN_TRAIN..=N).contains(&frames.len())
            && frames
                .iter()
                .all(|s| usize::from(u16::from_be_bytes([s[0], s[1]])) == Q - 2)
    }

    pub(super) fn mark(&mut self, now: u64, link: &mut Link, buffer: &mut [u8]) -> Result<()> {
        if self.invalid || self.frozen || self.received == N {
            return Ok(());
        }
        let before = self.received;
        self.record(now, link.available());
        if self.received >= MIN_TRAIN && self.received > before {
            // A TLS control record or an unexpected frame makes the
            // sample ambiguous. A peek here cannot open the TCP window.
            let buf = &mut buffer[..self.received * Q];
            let len = link.peek(buf)?;
            self.invalid = len != buf.len() || !Self::aligned(buf);
        }
        Ok(())
    }

    pub(super) fn preview(&mut self) -> usize {
        // The first grant already removed one full slot. Never preview
        // past the end of the measured prefix during startup.
        if self.invalid || !self.frozen || self.received < MIN_TRAIN || self.previewed {
            return 0;
        }
        self.previewed = true;
        (self.received - 1) * Q
    }

    pub(super) fn authenticate(&mut self, cover: bool, bytes: usize) {
        if self.confirmed < self.received {
            self.invalid |= !cover || bytes != Q;
            self.confirmed += 1;
        }
    }

    pub(super) fn finish(&self, ctrl: &mut Controller) -> bool {
        if self.sent != RESPONSIVE_PREFILL - 1 {
            return false;
        }
        if !self.invalid && self.frozen && self.confirmed == self.received {
            ctrl.confirm_train(
                &self.writes[..self.received],
                &self.returns[..self.received],
            );
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use breakwater_core::cadence::Cadence;

    fn ready(prefix: usize) -> (Train, Controller) {
        let c = Cadence::Responsive;
        let samples = c.probes().map(|t| (t, usize::from(t), 35));
        let mut ctrl = Controller::measured_for(c, &samples).unwrap();
        ctrl.enable_queue_tolerance();
        assert!(ctrl.begin_train());
        let mut train = Train::default();
        for i in 1..RESPONSIVE_PREFILL {
            let t = ctrl.next_ms();
            ctrl.paced_slot(t, 0).unwrap().unwrap();
            train.write(ctrl.next_ms(), i > RESPONSIVE_PREFILL - 4);
            while train.received < prefix && 31 + 17 * (train.received + 1) as u64 <= ctrl.next_ms()
            {
                train.record(
                    31 + 17 * (train.received + 1) as u64,
                    (train.received + 1) * Q,
                );
            }
        }
        (train, ctrl)
    }

    #[test]
    fn only_a_full_authenticated_prefix_can_change_the_clock() {
        for (count, cover, bytes, period) in [
            (N, true, Q, 19),
            (N - 1, true, Q, 6),
            (N, false, Q, 6),
            (N, true, Q - 1, 6),
        ] {
            let (mut t, mut ctrl) = ready(N);
            // Model arrival before grant one. No other preview during priming.
            assert!(!t.invalid);
            assert_eq!(t.preview(), (N - 1) * Q);
            assert_eq!(t.preview(), 0);
            for i in 0..count {
                if i == 3 {
                    t.authenticate(cover, bytes);
                } else {
                    t.authenticate(true, Q);
                }
            }
            assert!(t.finish(&mut ctrl));
            assert_eq!(ctrl.interval_ms(), period);
        }
    }

    #[test]
    fn only_contiguous_slots_present_before_reads_contribute() {
        let mut t = Train::default();
        t.write(6, false);
        t.write(12, false);
        t.record(33, Q - 1);
        t.record(34, 2 * Q);
        assert_eq!(&t.returns[..2], &[34, 34]);
        assert_eq!(t.preview(), 0);
        assert!(!t.invalid);
        t.record(35, 3 * Q);
        assert!(t.invalid);
        let (mut t, mut c) = ready(MIN_TRAIN - 1);
        assert!(t.invalid);
        assert_eq!(t.preview(), 0);
        for _ in 0..N {
            t.authenticate(true, Q);
        }
        assert!(t.finish(&mut c));
        assert_eq!(c.interval_ms(), 6);
    }

    #[test]
    fn a_late_tail_cannot_change_the_selected_prefix_or_expand_a_preview() {
        for n in MIN_TRAIN..N {
            let (mut t, mut ctrl) = ready(n);
            assert!(t.frozen);
            assert_eq!(t.preview(), (n - 1) * Q);
            assert_eq!(t.preview(), 0);
            for _ in 0..n {
                t.authenticate(true, Q);
            }
            t.authenticate(false, Q - 2);
            assert_eq!(t.confirmed, n);
            assert!(t.finish(&mut ctrl));
            assert_eq!(ctrl.interval_ms(), 19);
        }
    }

    #[test]
    fn a_partial_or_control_record_prevents_a_spacing_measurement() {
        let mut buf = vec![0; N * Q];
        for frame in buf.as_chunks_mut::<Q>().0 {
            frame[..2].copy_from_slice(&((Q - 2) as u16).to_be_bytes());
        }
        assert!(Train::aligned(&buf));
        assert!(!Train::aligned(&buf[..buf.len() - 1]));
        buf[Q * 4 + 1] -= 1;
        assert!(!Train::aligned(&buf));
    }
}
