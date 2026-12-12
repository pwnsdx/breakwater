//! Separate the encoder deadline from the instant we commit a TCP write.
//! The delay between them is chosen once, before the workload starts.

use crate::controller::{Controller, PREFILL_MS, SLOT_MS};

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
    // True only while a late regular transmission waits one more period.
    deferred: bool,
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
            deferred: false,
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
        if now < self.due {
            return None;
        }
        let event = self.next;
        let delay = match event {
            Event::Prepare => {
                let number = self.sent + 1;
                self.next = Event::Transmit {
                    // Seed faster than we read. Only an actual write can
                    // grant credit, and there is no bank of unused reads.
                    read: number >= ctrl.prefill() || number % 2 == 1,
                    admit: number == ctrl.prefill(),
                };
                if number <= ctrl.prefill() {
                    PREFILL_MS
                } else {
                    ctrl.lead_ms()
                }
            }
            Event::Transmit { .. } => {
                // A short preparation lead can be missed under CPU pressure.
                // Skip exactly one wire opportunity. Do not prepare more
                // data, grant read credit or transmit a partial slot. The
                // second deadline is final, even if encoding is still late.
                if !encoded && !self.deferred && self.sent >= ctrl.prefill() {
                    self.due = now.saturating_add(SLOT_MS);
                    self.deferred = true;
                    return None;
                }
                self.deferred = false;
                // Only the startup count matters. Stay admitted indefinitely.
                self.sent = (self.sent + 1).min(ctrl.prefill());
                self.next = Event::Prepare;
                if self.sent < ctrl.prefill() {
                    0
                } else {
                    SLOT_MS - ctrl.lead_ms()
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
    use crate::controller::PROBES;

    fn calibrated(rtt: u64) -> Controller {
        let samples = PROBES
            .iter()
            .map(|&n| (n, usize::from(n) - 25, rtt))
            .collect::<Vec<_>>();
        Controller::measured(&samples).unwrap()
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
