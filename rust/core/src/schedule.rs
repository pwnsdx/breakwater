//! Separate the encoder deadline from the instant we commit a TCP write.
//! The delay between them is chosen once, before the workload starts.

use crate::{
    cadence::Cadence,
    controller::{Controller, REPLY_TIMEOUT_MS, SLOT_MS},
};

// Bound encoder stalls independently of application data. A retry
// cannot extend the receipt watchdog.
const ENCODER_GRACE_MS: u64 = REPLY_TIMEOUT_MS / 3;

/// One event due on the monotonic slot clock.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Event {
    /// Construct the next encrypted slot before its write deadline.
    Prepare,
    /// Write one complete slot. Only apply the flags after a successful write.
    Transmit {
        /// Grant one read of the exit stream.
        read: bool,
        /// Allow application traffic after the final startup write.
        admit: bool,
    },
}

/// Per-connection deadlines and grants for a calibrated [`Controller`].
pub struct Schedule {
    due: u64,
    next: Event,
    sent: usize,
    // Absolute limit for a late encoder. No credit for missed writes.
    retry_until: Option<u64>,
}

impl Default for Schedule {
    fn default() -> Self {
        Self::new()
    }
}

impl Schedule {
    /// Start with a preparation event at time zero.
    pub fn new() -> Self {
        Self {
            due: 0,
            next: Event::Prepare,
            sent: 0,
            retry_until: None,
        }
    }

    /// Time of the next event in milliseconds from the first slot.
    pub fn deadline(&self) -> u64 {
        self.due
    }

    /// Alternate one preparation and one write. Rebase after a late wake
    /// instead of compressing the following slot or replaying missed writes.
    /// The caller must discard the session if it cannot complete an event.
    pub fn tick(&mut self, now: u64, ctrl: &Controller, encoded: bool) -> Option<Event> {
        self.tick_ready(now, ctrl, encoded, true)
    }

    /// As [`Self::tick`], but a full local TCP queue may pause a regular
    /// preparation before it commits a request. One owner must reserve room
    /// for the entire write until transmit. Keep checking [`Controller::check`]
    /// while blocked. Already prepared writes retain their normal deadline.
    pub fn tick_ready(
        &mut self,
        now: u64,
        ctrl: &Controller,
        encoded: bool,
        writable: bool,
    ) -> Option<Event> {
        if now < self.due {
            return None;
        }
        if !writable && self.next == Event::Prepare && self.sent >= ctrl.prefill() {
            self.due = now.saturating_add(ctrl.interval_ms());
            return None;
        }
        let event = self.next;
        let delay = match event {
            Event::Prepare => {
                let number = self.sent + 1;
                self.next = Event::Transmit {
                    // Seed faster than we read. Only an actual write can
                    // grant credit, and there is no bank of unused reads.
                    read: ctrl.grants_read(number),
                    admit: number == ctrl.prefill(),
                };
                if number <= ctrl.prefill() {
                    ctrl.startup_ms(number)
                } else {
                    ctrl.lead_ms()
                }
            }
            Event::Transmit { .. } => {
                // Retry a late encoder in whole periods. Never prepare more
                // data, grant a read or send a partial slot while waiting.
                let warm = self.sent < ctrl.prefill();
                if !encoded && (!warm || ctrl.cadence() == Cadence::Responsive) {
                    let grace = match ctrl.cadence() {
                        Cadence::Reference => SLOT_MS,
                        Cadence::Responsive => ENCODER_GRACE_MS,
                    };
                    let period = if warm {
                        ctrl.startup_ms(self.sent + 1)
                    } else {
                        ctrl.interval_ms()
                    };
                    let limit = *self.retry_until.get_or_insert(now.saturating_add(grace));
                    if let Some(next) = now.checked_add(period)
                        && next <= limit
                    {
                        self.due = next;
                        return None;
                    }
                }
                self.retry_until = None;
                // Only the startup count matters. Stay admitted indefinitely.
                self.sent = (self.sent + 1).min(ctrl.prefill());
                self.next = Event::Prepare;
                if self.sent < ctrl.prefill() {
                    0
                } else {
                    ctrl.interval_ms() - ctrl.lead_ms()
                }
            }
        };
        self.due = now.saturating_add(delay);
        Some(event)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::controller::{PREFILL_MS, PROBES};

    fn calibrated(rtt: u64) -> Controller {
        let samples = PROBES
            .iter()
            .map(|&n| (n, usize::from(n) - 25, rtt))
            .collect::<Vec<_>>();
        Controller::measured(&samples).unwrap()
    }

    #[test]
    fn prime_once_then_keep_one_grant_per_successful_write_at_every_rate() {
        for rtt in [1, 121, 161, 201, 245, 287, 331] {
            let c = Cadence::Responsive;
            let samples = c.probes().map(|n| (n, usize::from(n), rtt));
            let ctrl = Controller::measured_for(c, &samples).unwrap();
            let mut s = Schedule::new();
            let mut previous = 0;
            for n in 1..=300 {
                assert_eq!(s.tick(s.deadline(), &ctrl, true), Some(Event::Prepare));
                let period = if n <= 31 {
                    ctrl.prefill_ms()
                } else {
                    ctrl.interval_ms()
                };
                assert_eq!(s.deadline(), previous + period);
                previous = s.deadline();
                assert_eq!(
                    s.tick(previous, &ctrl, true),
                    Some(Event::Transmit {
                        read: n > 27,
                        admit: n == 31,
                    })
                );
            }
            let period = ctrl.interval_ms();
            for _ in 0..8 {
                let due = s.deadline();
                assert_eq!(s.tick_ready(due, &ctrl, true, false), None);
                assert_eq!(s.deadline(), due + period);
            }
            assert_eq!(s.tick(s.deadline(), &ctrl, false), Some(Event::Prepare));
            let start = s.deadline();
            for n in 1..=ENCODER_GRACE_MS / period {
                assert_eq!(s.tick(s.deadline(), &ctrl, false), None);
                assert_eq!(s.deadline(), start + n * period);
            }
            // A missing frame is now terminal in the writer. There is no
            // extra prepare event, partial transmission or catch-up credit.
            assert_eq!(
                s.tick(s.deadline(), &ctrl, false),
                Some(Event::Transmit {
                    read: true,
                    admit: false
                })
            );
            assert_eq!(
                s.deadline() + ctrl.lead_ms(),
                start + (ENCODER_GRACE_MS / period + 1) * period
            );
        }
    }

    #[test]
    fn one_write_per_period_and_one_admission_even_with_extra_prefill() {
        for rtt in [35, 202] {
            let mut ctrl = calibrated(rtt);
            let mut clock = Schedule::new();
            let mut last = 0;
            for n in 1..=ctrl.prefill() + 240 {
                let warm = n <= ctrl.prefill();
                let interval = if warm { PREFILL_MS } else { SLOT_MS };
                let lead = if warm { PREFILL_MS } else { ctrl.lead_ms() };
                let write = last + interval;
                let prepare = write - lead;
                assert_eq!(clock.deadline(), prepare);
                assert_eq!(clock.tick(prepare, &ctrl, true), Some(Event::Prepare));
                let target = ctrl.slot(prepare, 0).unwrap().unwrap();
                assert_eq!(clock.tick(write - 1, &ctrl, true), None);
                assert_eq!(
                    clock.tick(write, &ctrl, true),
                    Some(Event::Transmit {
                        read: !warm || n % 2 == 1,
                        admit: n == ctrl.prefill(),
                    })
                );
                ctrl.observe(write, usize::from(target) - 25, true).unwrap();
                last = write;
            }
        }
    }

    #[test]
    fn responsive_encoder_waits_whole_periods_and_never_issues_early_credit() {
        let c = Cadence::Responsive;
        for rtt in [35, 185, 334] {
            let samples = c.probes().map(|n| (n, usize::from(n), rtt));
            let ctrl = Controller::measured_for(c, &samples).unwrap();
            for warm in [true, false] {
                let mut clock = Schedule::new();
                if !warm {
                    for _ in 0..ctrl.prefill() * 2 {
                        clock.tick(clock.deadline(), &ctrl, true).unwrap();
                    }
                    for _ in 0..10 {
                        let due = clock.deadline();
                        assert_eq!(clock.tick_ready(due, &ctrl, true, false), None);
                        assert_eq!(clock.deadline(), due + ctrl.interval_ms());
                    }
                }
                assert_eq!(
                    clock.tick(clock.deadline(), &ctrl, false),
                    Some(Event::Prepare)
                );
                let first = clock.deadline();
                let step = if warm {
                    ctrl.prefill_ms()
                } else {
                    ctrl.interval_ms()
                };
                let skips = ENCODER_GRACE_MS / step;
                for i in 1..=skips {
                    assert_eq!(clock.tick(clock.deadline(), &ctrl, false), None);
                    assert_eq!(clock.deadline(), first + i * step);
                    assert_eq!(clock.tick(clock.deadline() - 1, &ctrl, true), None);
                }
                // This is the final attempt. The caller must fail if the
                // slot is still missing, without spending the grant.
                assert_eq!(
                    clock.tick(clock.deadline(), &ctrl, false),
                    Some(Event::Transmit {
                        read: !warm,
                        admit: false
                    })
                );
            }
        }
    }

    #[test]
    fn late_preparation_can_skip_only_one_full_slot_without_granting_credit() {
        let ctrl = calibrated(40);
        let mut clock = Schedule::new();
        for _ in 0..ctrl.prefill() * 2 + 1 {
            clock.tick(clock.deadline(), &ctrl, true).unwrap();
        }
        let deadline = clock.deadline();
        assert_eq!(clock.tick(deadline, &ctrl, false), None);
        assert_eq!(clock.deadline(), deadline + SLOT_MS);
        assert_eq!(clock.tick(deadline + 1, &ctrl, true), None);
        assert_eq!(
            clock.tick(clock.deadline(), &ctrl, false),
            Some(Event::Transmit {
                read: true,
                admit: false
            })
        );
    }

    #[test]
    fn delayed_encoder_or_write_does_not_cause_a_catch_up_burst() {
        let ctrl = calibrated(40);
        let mut clock = Schedule::new();
        for _ in 0..ctrl.prefill() * 2 {
            clock.tick(clock.deadline(), &ctrl, true).unwrap();
        }
        assert_eq!(clock.tick(800, &ctrl, true), Some(Event::Prepare));
        assert_eq!(clock.deadline(), 800 + ctrl.lead_ms());
        assert_eq!(clock.tick(800, &ctrl, true), None);
        assert_eq!(
            clock.tick(1_000, &ctrl, true),
            Some(Event::Transmit {
                read: true,
                admit: false
            })
        );
        assert_eq!(clock.tick(1_000, &ctrl, true), None);
        assert_eq!(
            clock.tick(clock.deadline(), &ctrl, true),
            Some(Event::Prepare)
        );
        assert_eq!(clock.deadline(), 1_000 + SLOT_MS);
    }
}
