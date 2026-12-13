//! Pick a clock from authenticated calibration traffic, before any workload.
//! The policy also determines the MSS that must be offered before calibration.
use crate::controller::{MAX_RESERVE, PREFILL_MS, PROBES, SLOT_BYTES, SLOT_MS};

/// Largest stream write. With ordinary IPv4 and TCP headers this is a
/// 1,192-byte packet, leaving 88 bytes under 1,280 for an entry envelope.
pub const MAX_SLOT_BYTES: usize = 1_152;
pub(crate) const RESPONSIVE_WINDOW: usize = 24;
/// The consumed grant and the preview together fit in one receive window.
pub const MAX_PREVIEW_BYTES: usize = (RESPONSIVE_WINDOW - 1) * MAX_SLOT_BYTES;
// Spend the two-slot initial surplus and still leave a window plus one
// boundary of return work. This count does not depend on application load.
pub(crate) const PRIME_WRITES: usize = RESPONSIVE_WINDOW + 3;
/// Prime the stream, then issue four regular read grants before admission.
pub const RESPONSIVE_PREFILL: usize = PRIME_WRITES + 4;
/// Number of existing priming writes used for a spacing measurement.
pub const TRAIN_SLOTS: usize = 10;
/// A shorter authenticated prefix is allowed only as a rate brake.
pub const MIN_TRAIN: usize = 6;
pub(crate) const TRAIN_MS: u64 = 6;

/// A session chooses once. No timing choice uses application demand.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Cadence {
    /// The published fixed-rate schedule and its original calibration.
    #[default]
    Reference,
    /// Larger slots and one of a bounded set of fixed intervals.
    Responsive,
}

impl Cadence {
    /// Bytes in one write or read grant, including TCP record lengths.
    pub const fn bytes(self) -> usize {
        match self {
            Self::Reference => SLOT_BYTES,
            Self::Responsive => MAX_SLOT_BYTES,
        }
    }

    /// TCP receive capacity in slots, fixed before the SYN.
    pub const fn receive_slots(self) -> usize {
        match self {
            Self::Reference => MAX_RESERVE,
            Self::Responsive => RESPONSIVE_WINDOW,
        }
    }

    /// Each large target must still fit with the worst accepted framing offset.
    pub const fn probes(self) -> [u16; 6] {
        let large = (self.bytes() - 63) as u16;
        match self {
            Self::Reference => PROBES,
            Self::Responsive => [large, 128, large, 128, large, 128],
        }
    }

    /// Full encrypted request size, independent of the requested return size.
    /// After two warm-up requests, cross two request sizes with two targets.
    pub const fn probe_bytes(self, index: usize) -> usize {
        match (self, index) {
            (Self::Responsive, 2 | 3) => 128,
            _ => self.bytes(),
        }
    }

    /// Maximum non-consuming preview on an eligible session.
    pub const fn preview_bytes(self) -> usize {
        match self {
            Self::Reference => 2 * SLOT_BYTES,
            Self::Responsive => MAX_PREVIEW_BYTES,
        }
    }

    pub(crate) fn timing(self, bound: u64, lead: u64, floor: u64) -> Timing {
        let prepare = |period: u64| {
            if self == Self::Responsive && period <= 10 {
                // Hand the next slot to the encoder just after the previous
                // write. A separate 1 ms timer here accumulates wakeup lag.
                period
            } else {
                lead.min(period - 1)
            }
        };
        let period = match self {
            Self::Reference => SLOT_MS,
            // Leave three slots for feedback and window updates at the
            // faster rates. The original RTT admission limit still applies.
            Self::Responsive => [TRAIN_MS, 8, 10, 12, 14, 16, 19, 22, 26, 32]
                .into_iter()
                .find(|&t| t >= floor && bound + prepare(t) <= (RESPONSIVE_WINDOW as u64 - 3) * t)
                .unwrap_or(SLOT_MS),
        };
        Timing {
            cadence: self,
            bound,
            calibration_lead: lead,
            period,
            lead: prepare(period),
            // Even the slowest warm-up finishes inside 810 ms, with
            // time for the first authenticated receipt before the watchdog.
            warm: match self {
                Self::Reference => PREFILL_MS,
                Self::Responsive => period.clamp(PREFILL_MS, 810 / RESPONSIVE_PREFILL as u64),
            },
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Timing {
    pub cadence: Cadence,
    pub bound: u64,
    pub calibration_lead: u64,
    pub period: u64,
    pub lead: u64,
    pub warm: u64,
}

/// Upper median of packet dispersion across pairs at least three slots
/// apart. Limit the estimate by the spacing of the actual writes.
/// All marks are monotonic milliseconds relative to this generation.
pub(crate) fn spacing(writes: &[u64], returns: &[u64], initial: u64) -> Option<u64> {
    let n = writes.len();
    if !(MIN_TRAIN..=TRAIN_SLOTS).contains(&n) || returns.len() != n {
        return None;
    }
    const PAIRS: usize = (TRAIN_SLOTS - 3) * (TRAIN_SLOTS - 2) / 2;
    let mut slopes = [0; PAIRS];
    let mut count = 0;
    let mut short = 0;
    for i in 0..n {
        if returns[i] < writes[i]
            || (i > 0
                && (writes[i] < writes[i - 1].checked_add(TRAIN_MS)?
                    || returns[i] < returns[i - 1]))
        {
            return None;
        }
        for j in i + 3..n {
            let gap = writes[j]
                .checked_sub(writes[i])?
                .max(returns[j].checked_sub(returns[i])?);
            let steps = (j - i) as u64;
            slopes[count] = gap.div_ceil(steps);
            count += 1;
            short += usize::from(gap <= 5 * TRAIN_MS * steps / 4);
        }
    }
    // At 6 ms a single millisecond of local wake-up lag is common.
    // Give that tier limited slack only with independent probe support.
    if initial == TRAIN_MS && n == TRAIN_SLOTS && short > PAIRS / 2 {
        return Some(TRAIN_MS);
    }
    slopes[..count].sort_unstable();
    let floor = if n == TRAIN_SLOTS {
        TRAIN_MS + 1
    } else {
        initial
    };
    Some(slopes[count / 2].max(floor))
}
