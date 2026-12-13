//! One channel's bounded return-cover ledger. All sizes include the encrypted
//! inner record's TCP length word. The caller owns the timer and both sockets.
//! After a failed send or a controller fault the channel must be discarded.

use crate::cadence::{
    Cadence, PRIME_WRITES, RESPONSIVE_PREFILL, RESPONSIVE_WINDOW, TRAIN_MS, TRAIN_SLOTS, Timing,
    spacing,
};
use std::{collections::VecDeque, fmt};

/// Reference stream bytes per scheduled write.
pub const SLOT_BYTES: usize = 912;
/// Reference steady-state interval in milliseconds, fixed for both directions.
pub const SLOT_MS: u64 = 38;
/// Required sequence of calibration targets, in bytes. Even a peer with a
/// −63 byte offset must fit in one slot.
pub const PROBES: [u16; 6] = [849, 128, 849, 128, 849, 128];
/// Minimum number of startup writes before admitting applications.
pub const PREFILL_SLOTS: usize = 11;
/// Number of steady-state writes in one accounting epoch.
pub const EPOCH_SLOTS: usize = 120;
/// Two length bytes, 24 bytes of data-channel framing, 19 bytes of OCC.
pub const MIN_REQUEST_BYTES: usize = 45;

pub(crate) const PREFILL_MS: u64 = 14;
const CLOSING_SLOTS: usize = 3;
const MIN_RETURN: usize = 128;
const MIN_RESERVE: usize = 5;
/// Reference receive capacity, including two slots beyond the calibrated
/// flight. For other policies use [`Cadence::receive_slots`].
pub const MAX_RESERVE: usize = 11;
const MAX_PENDING: usize = 24;
// Hold up to one TCP window of standing work and eight late receipts.
const RESPONSIVE_PENDING: usize = RESPONSIVE_WINDOW + 8;
// Keep a full receive window plus room for a record crossing the read head
// and a change of keys. A byte ceiling prevents earlier stalls from building
// a permanent queue. Charge short replies against the four slots between
// this mark and the item ceiling, so even many tiny replies cannot starve it.
const RETURN_WATERMARK: usize = (RESPONSIVE_WINDOW + 4) * Cadence::Responsive.bytes();
// Leave half a window to clear pressure before stopping new device input.
const RELIEF_SERVICE: u64 = 3 * RESPONSIVE_WINDOW as u64;
const RESPONSIVE_SERVICE: u64 = (RESPONSIVE_WINDOW * 7 / 2) as u64;
pub(crate) const REPLY_TIMEOUT_MS: u64 = 900;
const MAX_IMBALANCE_SLOTS: i32 = 16;

#[derive(Debug)]
struct Pending {
    sent: u64,
    size: usize,
    // Settled wire bytes at issue. A previous burst cannot buy time for
    // later requests, nor can a peek or an unauthenticated TCP read.
    settled: u64,
    padded: u64,
    slow_ms: u64,
}

#[derive(Debug, Default)]
struct Progress {
    // Unpaid requests suppressed by the byte limit since the last
    // authenticated service. Count them only for the existing item brake.
    suppressed: usize,
    settled: u64,
    padded: u64,
    boundary_ms: Option<u64>,
    slow_ms: u64,
    last_ms: u64,
    last_reply_slots: u64,
    last_ip_ms: Option<u64>,
}

impl Progress {
    // Sample actual service at *settled* quantum boundaries. A long
    // scheduler stall cannot turn a single late record into many samples.
    fn account(&mut self, timing: Timing, now: u64, bytes: usize) {
        self.suppressed = 0;
        let before = self.settled;
        self.settled = self.settled.saturating_add(bytes as u64);
        self.last_ms = now;
        let q = timing.cadence.bytes() as u64;
        if timing.cadence == Cadence::Responsive
            && self.settled / q > before / q
            && let Some(previous) = self.boundary_ms.replace(now)
        {
            let elapsed = (now - previous).min(SLOT_MS);
            let extra = elapsed.saturating_sub(timing.period.max(timing.warm));
            self.slow_ms = self.slow_ms.saturating_add(extra);
        }
    }

    fn slots_since(&self, head: &Pending, timing: Timing) -> u64 {
        (self.settled - head.settled) / timing.cadence.bytes() as u64
    }

    fn draining(&self, head: &Pending, now_ms: u64, timing: Timing) -> bool {
        let age = now_ms - head.sent;
        // The slow-start period is the minimum time budget per unit of
        // authenticated service. Otherwise the fastest clocks can exhaust a
        // whole accounting epoch before the 900 ms watchdog even runs.
        // At most one base period plus two periods of paid slots.
        let service_ms = timing.period.max(timing.warm);
        let paid = (self.padded - head.padded).min(2 * EPOCH_SLOTS as u64);
        let served = self.slots_since(head, timing).min(3 * EPOCH_SLOTS as u64);
        // The first interval might straddle issue. Discard its maximum
        // possible contribution, even when it was actually shorter.
        let extra = SLOT_MS.saturating_sub(service_ms);
        let witnessed = (self.slow_ms - head.slow_ms)
            .saturating_sub(extra)
            .min(served.saturating_sub(1) * extra);
        age < (EPOCH_SLOTS as u64 + paid) * service_ms
            && now_ms - self.last_ms < REPLY_TIMEOUT_MS
            && age < REPLY_TIMEOUT_MS + served * service_ms + witnessed
    }
}

/// A terminal calibration, scheduling or feedback error.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Fault {
    Calibration,
    Latency,
    Clock,
    Overload,
    Reply,
    Timeout,
}

impl fmt::Display for Fault {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Calibration => "inconsistent return size calibration",
            Self::Latency => "exit delay exceeds the shaping reserve",
            Self::Clock => "invalid shaping clock",
            Self::Overload => "traffic exceeds the shaping budget",
            Self::Reply => "unexpected cover response",
            Self::Timeout => "cover responses stalled",
        })
    }
}

impl std::error::Error for Fault {}

/// One connection’s calibrated reserve, deadlines and outstanding replies.
/// Use one monotonic clock for all calls, measured from the first slot.
#[derive(Debug)]
pub struct Controller {
    training: bool,
    delta: i16,
    timing: Timing,
    reserve_slots: usize,
    window_slots: usize,
    slots: usize,
    last_ms: u64,
    due_ms: u64,
    // At most one epoch. Only authenticated OCC responses can
    // retire entries. TCP delivers complete inner records in order.
    pending: VecDeque<Pending>,
    progress: Option<Progress>,
    // Requested cover + settled IP + reserved IP - cumulative return goal.
    // Positive means we owe less cover next time.
    balance: i32,
    // A FIFO prefix of authenticated IP bytes that displaced cover before
    // consumption. They cannot earn credit again when the read reaches them.
    reserved_ip: usize,
    fault: Option<Fault>,
}

impl Controller {
    fn limits(timing: Timing) -> Result<(usize, usize), Fault> {
        let flight = (timing.bound + timing.lead).div_ceil(timing.period) as usize;
        // Two additional slots for feedback and preparation. Preserve the
        // original floors for short links and longer flights.
        let reserve = match flight {
            0..=2 => MIN_RESERVE,
            3 => 6,
            _ => (flight + 2).max(7),
        };
        if reserve > timing.cadence.receive_slots() {
            return Err(Fault::Latency);
        }
        let window = timing.bound.div_ceil(timing.period).max(2) as usize;
        Ok((reserve, window))
    }

    /// Validate every authenticated probe before admitting any workload.
    /// Calibration traffic is excluded from all epoch accounting.
    fn calibrate(cadence: Cadence, samples: &[(u16, usize, u64)]) -> Result<i16, Fault> {
        if samples.len() != PROBES.len() {
            return Err(Fault::Calibration);
        }
        let mut delta = None;
        for (expected, &(target, size, rtt)) in cadence.probes().into_iter().zip(samples) {
            if target != expected || size > cadence.bytes() {
                return Err(Fault::Calibration);
            }
            let offset = target as i16 - size as i16;
            if !(-63..=63).contains(&offset) || delta.is_some_and(|prior| prior != offset) {
                return Err(Fault::Calibration);
            }
            if rtt >= REPLY_TIMEOUT_MS {
                return Err(Fault::Latency);
            }
            delta = Some(offset);
        }
        delta.ok_or(Fault::Calibration)
    }

    /// Each sample is (requested target, complete encrypted reply size, RTT in ms).
    /// Timing and volume parameters are frozen before the first workload packet.
    pub fn measured(samples: &[(u16, usize, u64)]) -> Result<Self, Fault> {
        Self::measured_for(Cadence::Reference, samples)
    }

    /// Validate the samples against the same cadence used for the SYN and probes.
    pub fn measured_for(cadence: Cadence, samples: &[(u16, usize, u64)]) -> Result<Self, Fault> {
        let delta = Self::calibrate(cadence, samples)?;
        // Provision for the slowest observed return plus one observed
        // delay range, the encoder lead, and two scheduling boundaries.
        // This is a startup heuristic, not a guarantee of future RTT.
        // The first pair can share the last handshake round trips.
        // It still has to pass both the framing and timeout checks.
        let (low, high) = samples[2..]
            .iter()
            .fold((u64::MAX, 0), |(lo, hi), &(_, _, rtt)| {
                (lo.min(rtt), hi.max(rtt))
            });
        let jitter = high - low;
        let lead = 8 + jitter.div_ceil(8).min(6);
        // A larger receive window buys rate, never wider RTT admission.
        if high + jitter + lead > (MAX_RESERVE as u64 - 2) * SLOT_MS {
            return Err(Fault::Latency);
        }
        // The last four probes are (short,large), (short,small),
        // (full,large), (full,small). Compare matched pairs so propagation
        // delay cancels. Allow some room for headers, delayed ACKs and noise.
        // This is a conservative rate hint, never a way to relax admission.
        let floor = match cadence {
            Cadence::Reference => 0,
            Cadence::Responsive => {
                let (a, b, c, d) = (samples[2].2, samples[3].2, samples[4].2, samples[5].2);
                let up = (c.saturating_sub(a) + d.saturating_sub(b)).div_ceil(2);
                let down = (a.saturating_sub(b) + c.saturating_sub(d)).div_ceil(2);
                (up.max(down) * 5).div_ceil(4)
            }
        };
        let timing = cadence.timing(high + jitter, lead, floor);
        let (reserve, window) = Self::limits(timing)?;
        Ok(Self {
            training: false,
            delta,
            timing,
            reserve_slots: reserve,
            window_slots: window,
            slots: 0,
            last_ms: 0,
            due_ms: 0,
            pending: VecDeque::with_capacity(match cadence {
                Cadence::Reference => MAX_PENDING,
                Cadence::Responsive => RESPONSIVE_PENDING,
            }),
            progress: None,
            // Spend only one of the 27 standing requests on the larger
            // window. A further opening credit can expose small responses.
            balance: match cadence {
                Cadence::Reference => 2 * SLOT_BYTES as i32,
                Cadence::Responsive => cadence.bytes() as i32,
            },
            reserved_ip: 0,
            fault: None,
        })
    }

    /// Begin the optional spacing measurement before the first priming
    /// slot. It reuses existing cover and leaves all grants unchanged.
    pub fn begin_train(&mut self) -> bool {
        if self.cadence() != Cadence::Responsive
            || self.training
            || self.progress.is_none()
            || self.slots != 0
            || self.fault.is_some()
        {
            return false;
        }
        self.training = true;
        true
    }

    pub(crate) fn startup_ms(&self, number: usize) -> u64 {
        if self.training && number <= TRAIN_SLOTS {
            TRAIN_MS
        } else {
            self.prefill_ms()
        }
    }

    /// Supply spacing of an authenticated prefix immediately before the last
    /// startup preparation. Never use application data or unverified records.
    /// Only the steady clock and its flight estimate may change. The
    /// timestamps use the same origin as the first slot.
    pub fn confirm_train(&mut self, writes: &[u64], returns: &[u64]) -> bool {
        if !self.training || self.fault.is_some() || self.slots != RESPONSIVE_PREFILL - 1 {
            return false;
        }
        self.training = false;
        if returns.last().is_none_or(|&t| t > self.last_ms) {
            return false;
        }
        let Some(floor) = spacing(writes, returns, self.interval_ms()) else {
            return false;
        };
        let bound = self.timing.bound;
        let mut next = self
            .cadence()
            .timing(bound, self.timing.calibration_lead, floor);
        next.warm = self.timing.warm;
        let Ok((reserve, window)) = Self::limits(next) else {
            return false;
        };
        self.window_slots = window;
        self.reserve_slots = reserve;
        self.timing = next;
        true
    }

    /// Target queue depth in slots, fixed during calibration.
    pub fn reserve_slots(&self) -> usize {
        self.reserve_slots
    }

    /// Whether calibration permits an authenticated preview of queued data.
    pub fn read_ahead(&self) -> bool {
        self.cadence() == Cadence::Responsive || self.reserve_slots == MIN_RESERVE
    }

    /// Limit a non-consuming peek to authenticated accounting headroom.
    /// Include the already reserved prefix in the span. Leave two slots
    /// for the current read and a record crossing its boundary.
    pub fn preview_limit(&self) -> usize {
        let cadence = self.cadence();
        let limit = cadence.preview_bytes();
        if cadence == Cadence::Reference {
            return limit;
        }
        let free = (MAX_IMBALANCE_SLOTS - 2) * cadence.bytes() as i32 - self.balance;
        limit.min(self.reserved_ip + free.max(0) as usize)
    }

    /// Immutable policy for the lifetime of the TCP stream.
    pub fn cadence(&self) -> Cadence {
        self.timing.cadence
    }

    /// One fixed period in milliseconds for both directions after prefill.
    pub fn interval_ms(&self) -> u64 {
        self.timing.period
    }

    /// Startup interval outside the optional ten-slot spacing sample.
    pub fn prefill_ms(&self) -> u64 {
        self.timing.warm
    }

    /// Suggested TCP receive window in whole slots.
    pub fn window_slots(&self) -> usize {
        self.window_slots
    }

    /// Writes needed to build the startup reserve.
    pub fn prefill(&self) -> usize {
        // Only the reference policy alternates read grants during startup.
        match self.cadence() {
            Cadence::Reference => PREFILL_SLOTS.max(2 * self.reserve_slots() - 3),
            Cadence::Responsive => RESPONSIVE_PREFILL,
        }
    }

    pub(crate) fn grants_read(&self, number: usize) -> bool {
        match self.cadence() {
            Cadence::Reference => number >= self.prefill() || number % 2 == 1,
            Cadence::Responsive => number > PRIME_WRITES,
        }
    }

    /// Time allotted to encode a regular slot, in milliseconds.
    pub fn lead_ms(&self) -> u64 {
        self.timing.lead
    }

    /// Earliest time in milliseconds at which a new slot can be issued.
    pub fn next_ms(&self) -> u64 {
        self.due_ms
    }

    /// Opt in before the first slot when replies and application data share
    /// a paced FIFO. Keep the original deadline for the reference policy.
    pub fn enable_queue_tolerance(&mut self) {
        if self.slots == 0 && self.fault.is_none() {
            self.progress = Some(Progress::default());
        }
    }

    /// Hold new input at the queue limit in replies or served slots. The relay
    /// must keep sending and reading on the same clock while replies drain.
    pub fn backpressured(&self) -> bool {
        self.progress.as_ref().is_some_and(|p| {
            let Some(head) = self.pending.front() else {
                return false;
            };
            let service = p.slots_since(head, self.timing);
            match self.cadence() {
                Cadence::Reference => {
                    self.pending.len() >= MAX_PENDING || service >= MAX_PENDING as u64
                }
                // At the receipt cap, never request more cover. Let device
                // data share the padding only while service is current.
                // Even continuous data cannot postpone the service brake.
                Cadence::Responsive => {
                    service >= RESPONSIVE_SERVICE
                        || (self.pending.len() + p.suppressed >= RESPONSIVE_PENDING
                            && self.last_ms - p.last_ms >= 3 * self.interval_ms())
                }
            }
        })
    }

    /// The first terminal ledger error, if any. Contains no packet data.
    pub fn fault(&self) -> Option<Fault> {
        self.fault
    }

    fn pending_bytes(&self) -> usize {
        // Only requests already committed by this controller count.
        // No timer, ciphertext or preview may retire a pending receipt.
        self.pending.iter().map(|p| p.size).sum()
    }

    fn fail<T>(&mut self, reason: Fault) -> Result<T, Fault> {
        self.fault = Some(reason);
        self.due_ms = u64::MAX;
        Err(reason)
    }

    /// Advance the monotonic clock and check for stalled responses. A
    /// fault remains terminal even if a later call supplies a valid time.
    pub fn check(&mut self, now_ms: u64) -> Result<(), Fault> {
        if let Some(fault) = self.fault {
            return Err(fault);
        }
        if now_ms < self.last_ms {
            return self.fail(Fault::Clock);
        }
        self.last_ms = now_ms;
        if let Some(head) = self.pending.front()
            && now_ms - head.sent >= REPLY_TIMEOUT_MS
            && !self
                .progress
                .as_ref()
                .is_some_and(|p| p.draining(head, now_ms, self.timing))
        {
            return self.fail(Fault::Timeout);
        }
        Ok(())
    }

    fn charge(&mut self, amount: i32) -> Result<(), Fault> {
        // Each update is at most one validated record, or one slot.
        self.balance += amount;
        if self.balance.abs() > MAX_IMBALANCE_SLOTS * self.cadence().bytes() as i32 {
            return self.fail(Fault::Overload);
        }
        Ok(())
    }

    /// Validate a complete authenticated record before settling its feedback.
    /// `waiting` lists preceding validated records that have yet to settle,
    /// each as (encrypted byte count, is cover). Keep this queue bounded by
    /// the receive preview window. A later request cannot justify an early
    /// reply. Call [`Self::observe`] once in order when the read reaches it.
    pub fn check_return(
        &mut self,
        now_ms: u64,
        record_bytes: usize,
        cover: bool,
        waiting: impl Iterator<Item = (usize, bool)>,
    ) -> Result<(), Fault> {
        self.check(now_ms)?;
        if cover {
            let ahead = waiting.filter(|(_, reply)| *reply).count();
            if self.pending.get(ahead).map(|p| p.size) != Some(record_bytes) {
                return self.fail(Fault::Reply);
            }
        } else {
            let queued: usize = waiting.filter(|(_, reply)| !reply).map(|(n, _)| n).sum();
            let free = MAX_IMBALANCE_SLOTS * self.cadence().bytes() as i32 - self.balance;
            if !(26..=usize::from(u16::MAX) + 2).contains(&record_bytes)
                || queued.saturating_add(record_bytes) > free as usize + self.reserved_ip
            {
                return self.fail(Fault::Overload);
            }
        }
        Ok(())
    }

    /// Report a complete authenticated inner data record once, after
    /// determining whether it is an OCC load. A late IP record is charged
    /// in the current epoch, even if its sender was active in an earlier one.
    pub fn observe(&mut self, now_ms: u64, record_bytes: usize, cover: bool) -> Result<(), Fault> {
        self.check_return(now_ms, record_bytes, cover, std::iter::empty())?;
        if cover {
            if let (Some(head), Some(p)) = (self.pending.pop_front(), &mut self.progress) {
                p.last_reply_slots = p.slots_since(&head, self.timing);
            }
            // Already charged when the request was scheduled.
        } else {
            let reserved = record_bytes.min(self.reserved_ip);
            self.reserved_ip -= reserved;
            self.charge((record_bytes - reserved) as i32)?;
        }
        if let Some(progress) = &mut self.progress {
            if !cover {
                progress.last_ip_ms = Some(now_ms);
            }
            progress.account(self.timing, now_ms, record_bytes);
        }
        Ok(())
    }

    /// Poll one slot on a monotonic millisecond clock. `uplink_bytes` includes
    /// all encrypted bytes already occupying this slot. A due slot advances
    /// even if there is no space for a request. A returned target commits
    /// exactly one request. Early calls leave the schedule unchanged.
    pub fn slot(&mut self, now_ms: u64, uplink_bytes: usize) -> Result<Option<u16>, Fault> {
        self.schedule(now_ms, uplink_bytes, false, 0)
    }

    /// Prepare a due userspace slot with space reserved by [`crate::slots::fit`].
    /// `None` requires one-way [`crate::slots::padding`] of the same wire size.
    /// An early call is a clock error, never a padding opportunity.
    pub fn paced_slot(&mut self, now_ms: u64, uplink_bytes: usize) -> Result<Option<u16>, Fault> {
        self.paced_slot_with_preview(now_ms, uplink_bytes, 0)
    }

    /// Like [`Self::paced_slot`], with the current encrypted size of the
    /// authenticated, unconsumed IP records. This is a snapshot, not an
    /// increment. It may suppress a future request but cannot settle any
    /// record, extend a deadline or open the input gate.
    pub fn paced_slot_with_preview(
        &mut self,
        now_ms: u64,
        uplink_bytes: usize,
        preview_ip: usize,
    ) -> Result<Option<u16>, Fault> {
        self.schedule(now_ms, uplink_bytes, true, preview_ip)
    }

    fn schedule(
        &mut self,
        now_ms: u64,
        uplink_bytes: usize,
        paced: bool,
        preview_ip: usize,
    ) -> Result<Option<u16>, Fault> {
        self.check(now_ms)?;
        if now_ms < self.due_ms {
            return if paced {
                self.fail(Fault::Clock)
            } else {
                Ok(None)
            };
        }
        let quantum = self.cadence().bytes();
        let initial = self.prefill();
        if uplink_bytes > quantum || (paced && quantum - uplink_bytes < MIN_REQUEST_BYTES) {
            return self.fail(Fault::Overload);
        }
        let prefill = self.slots < initial;
        let interval = if prefill {
            self.startup_ms(self.slots + 1)
        } else {
            self.interval_ms()
        };
        // One send after a late wakeup, never a burst of missed slots.
        let Some(next) = now_ms.checked_add(interval) else {
            return self.fail(Fault::Clock);
        };
        self.due_ms = next;
        // Store only the position in the current accounting period. Never
        // reset the ledger, clock, admission state or outstanding replies.
        let left = EPOCH_SLOTS - self.slots.saturating_sub(initial);
        self.slots = if left == 1 { initial } else { self.slots + 1 };
        if quantum - uplink_bytes < MIN_REQUEST_BYTES {
            self.charge(-(quantum as i32))?;
            return Ok(None);
        }

        let target = match self.cadence() {
            Cadence::Reference => self.reference_target(now_ms, paced, prefill, left)?,
            Cadence::Responsive => self.responsive_target(paced, prefill, preview_ip)?,
        };
        let Some(bytes) = target else {
            return Ok(None);
        };
        self.pending.push_back(Pending {
            sent: now_ms,
            size: bytes,
            settled: self.progress.as_ref().map_or(0, |p| p.settled),
            padded: self.progress.as_ref().map_or(0, |p| p.padded),
            slow_ms: self.progress.as_ref().map_or(0, |p| p.slow_ms),
        });
        // Calibration bounds ensure a positive 16-bit target. One reply never
        // exceeds the full outbound quantum, even for a short request.
        Ok(Some((bytes as i16 + self.delta) as u16))
    }

    /// Keep a full window of return work, even immediately after a burst.
    /// The opening surplus and authenticated IP are the only
    /// ordinary substitutes for a request. A late *previous* receipt has
    /// no bearing on whether more bytes will arrive in the next slot.
    fn responsive_target(
        &mut self,
        paced: bool,
        prefill: bool,
        preview_ip: usize,
    ) -> Result<Option<usize>, Fault> {
        let q = self.cadence().bytes();
        let full = self.pending.len() >= RESPONSIVE_PENDING;
        if !paced || prefill || self.pending.is_empty() || self.progress.is_none() {
            // Keep at least one request outstanding for the silence check.
            return if full {
                self.fail(Fault::Timeout)
            } else {
                Ok(Some(q))
            };
        }

        // The snapshot includes the prefix we already spent. Reserving
        // bytes leaves both the TCP read head and the service clock alone.
        let available = preview_ip
            .min(self.cadence().preview_bytes())
            .saturating_sub(self.reserved_ip);
        let forecast = self.balance + available as i32;
        let pending = self.pending_bytes();
        let supplied = pending >= RETURN_WATERMARK;
        // After three windows of settled data behind the *current* head,
        // allow a single slot of debt. Only a full substitution can use
        // this allowance. Short requests still use the ordinary forecast.
        // Rechecking the same head or preview cannot renew the allowance.
        let relief = if self
            .progress
            .as_ref()
            .zip(self.pending.front())
            .is_some_and(|(progress, head)| {
                progress.slots_since(head, self.timing) >= RELIEF_SERVICE
            }) {
            q as i32
        } else {
            0
        };
        let bytes = if supplied || full || forecast + relief >= q as i32 {
            0
        } else {
            // A short request uses a whole receipt position. Keep the
            // watermark reachable even if no more replies retire. Each
            // retirement frees one position and removes at most q bytes.
            let remaining = (RESPONSIVE_PENDING - self.pending.len() - 1) * q;
            let minimum = RETURN_WATERMARK.saturating_sub(pending + remaining);
            debug_assert!(minimum <= q);
            (q as i32 - forecast).clamp(MIN_RETURN.max(minimum) as i32, q as i32) as usize
        };

        // Pay first from settled surplus, then from the unspent prefix.
        // With a full window plus four slots already committed, any rest
        // retires excess *demand*. Do not accumulate a deficit to refill
        // after every key change. This gives no credit for future IP.
        let displaced = q - bytes;
        let reserved = available.min(displaced.saturating_sub(self.balance.max(0) as usize));
        self.reserved_ip += reserved;
        debug_assert!(!full || supplied);
        if supplied
            && forecast < q as i32
            && let Some(p) = &mut self.progress
        {
            p.suppressed = (p.suppressed + 1).min(RESPONSIVE_PENDING);
        }
        let room = if supplied {
            self.balance
        } else {
            self.balance + relief
        };
        self.charge(-((displaced - reserved) as i32).min(room.max(0)))?;
        if bytes == 0 {
            self.note_padding();
            Ok(None)
        } else {
            Ok(Some(bytes))
        }
    }

    fn note_padding(&mut self) {
        if let Some(p) = &mut self.progress {
            p.padded = p.padded.saturating_add(1);
        }
    }

    fn reference_target(
        &mut self,
        now_ms: u64,
        paced: bool,
        prefill: bool,
        left: usize,
    ) -> Result<Option<usize>, Fault> {
        let quantum = SLOT_BYTES;
        let initial = self.prefill();
        // A new head can be young while the previous reply waited behind
        // a long download. Keep both samples, but only while IP records
        // are settling. Allow two reads for a spanning record and one
        // boundary for feedback. Old cover alone never triggers this.
        let delayed = paced
            && !prefill
            && self.progress.as_ref().is_some_and(|p| {
                let recent = p.last_reply_slots.max(
                    self.pending
                        .front()
                        .map_or(0, |h| p.slots_since(h, self.timing)),
                );
                recent >= MAX_RESERVE as u64
                    && p.last_ip_ms
                        .is_some_and(|t| now_ms - t <= 3 * self.interval_ms())
            });
        // Short or unused grants cannot be replayed. During verified
        // congestion allow one reserve of return debt, then reduce the
        // goal instead of generating new replies to fill past gaps.
        let budget = if delayed {
            (self.balance + (MAX_RESERVE * quantum) as i32).clamp(0, quantum as i32) as usize
        } else {
            quantum
        };
        // A mandatory minimum reply per slot would keep adding 128 bytes
        // to an already full FIFO. Spend a whole surplus slot above the
        // startup cushion, or drain a measured backlog. Always keep an
        // outstanding request so that the stall clock stays armed.
        if paced
            && !prefill
            && !self.pending.is_empty()
            && (self.balance >= (3 * quantum) as i32 || delayed)
            && self.progress.is_some()
        {
            self.note_padding();
            self.charge(-(budget as i32))?;
            return Ok(None);
        }
        // Grow past the normal bound only as fast as authenticated records
        // actually clear the head of the byte stream. Never forget a request.
        if self.pending.len() >= MAX_PENDING
            && (self.pending.len() >= EPOCH_SLOTS
                || !self.progress.as_ref().is_some_and(|p| {
                    p.slots_since(&self.pending[0], self.timing)
                        > (self.pending.len() - MAX_PENDING) as u64
                }))
        {
            return self.fail(Fault::Timeout);
        }

        let committed = self.pending.iter().map(|p| p.size).sum::<usize>();
        // After a gap, replacing every full reply with a full request can
        // keep the input gate closed forever. Without a surplus, use
        // cover already in flight above the startup reserve to meet
        // part of this slot's return goal. Neither grant an extra read nor
        // retire a receipt. The upload is still exactly one full slot.
        let goal = if delayed {
            budget.max(MIN_RETURN)
        } else if self.backpressured() && self.balance <= 0 {
            // Keep the priming cushion but leave room to reopen the gate.
            let excess = committed.saturating_sub(initial * quantum);
            quantum.saturating_sub(excess).max(MIN_RETURN)
        } else {
            quantum
        };
        let bytes = if delayed {
            MIN_RETURN
        } else if left <= CLOSING_SLOTS {
            // Allocate the still-unpaid target across the remaining slots.
            // Carry infeasible shortfalls or excess into the next epoch.
            let left = left as i32;
            let share = (left * goal as i32 - self.balance) / left;
            share.clamp(MIN_RETURN as i32, quantum as i32) as usize
        } else if prefill || committed < self.reserve_slots() * quantum {
            goal
        } else {
            // Only already authenticated bytes can displace new cover.
            (goal as i32 - self.balance).clamp(MIN_RETURN as i32, quantum as i32) as usize
        };
        self.charge(bytes as i32 - goal as i32)?;
        Ok(Some(bytes))
    }
}

#[cfg(test)]
#[path = "controller_tests.rs"]
mod tests;

#[cfg(test)]
#[path = "queued_tests.rs"]
mod queued_tests;
