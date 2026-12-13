//! Read-ahead for a single-owner TCP socket. Only the scheduled read can
//! remove bytes. A peek hands ciphertext to the same authenticating engine.
#[cfg(all(target_os = "linux", feature = "linux-io"))]
use breakwater_core::controller::SLOT_BYTES;
use breakwater_core::{
    cadence::{Cadence, MAX_PREVIEW_BYTES},
    controller::Controller,
    slots::FRAMING,
};
#[cfg(all(target_os = "linux", feature = "arrival-preview"))]
use nix::sys::socket::send;
#[cfg(all(target_os = "linux", feature = "linux-io"))]
use nix::sys::socket::{MsgFlags, recv};
use std::{collections::VecDeque, io};
#[cfg(all(target_os = "linux", feature = "linux-io"))]
use std::{
    io::{Read, Write},
    net::TcpStream,
    os::fd::AsRawFd,
};

pub(crate) const LOOKAHEAD: usize = Cadence::Reference.preview_bytes();
// One record crossing the read boundary and one more to disambiguate its end.
const MAX_WAITING: usize = 2 + LOOKAHEAD / FRAMING;

/// Follow only the two-byte TCP lengths, starting with the handshake.
/// Lengths limit speculative forwarding. Only OpenVPN can validate records.
#[derive(Clone, Copy, Default)]
enum Frame {
    #[default]
    Start,
    Length(u8),
    Body(usize),
}

impl Frame {
    /// Return the last complete boundary relative to the start of this slice.
    fn advance(&mut self, data: &[u8]) -> usize {
        self.scan(data).0
    }

    /// Also debit a full quantum at the *second length byte* of every
    /// matching frame, even when its body is incomplete or goes unreported.
    fn scan(&mut self, data: &[u8]) -> (usize, u64) {
        let (mut pos, mut complete) = (0, 0);
        let mut charged = 0;
        while pos < data.len() {
            match *self {
                Self::Start => {
                    *self = Self::Length(data[pos]);
                    pos += 1;
                }
                Self::Length(high) => {
                    let size = usize::from(u16::from_be_bytes([high, data[pos]]));
                    if size + 2 == Cadence::Responsive.bytes() {
                        charged += (size + 2) as u64;
                    }
                    *self = Self::Body(size);
                    pos += 1;
                }
                Self::Body(remaining) => {
                    let take = remaining.min(data.len() - pos);
                    pos += take;
                    if take < remaining {
                        *self = Self::Body(remaining - take);
                    } else {
                        *self = Self::Start;
                        complete = pos;
                    }
                }
            }
        }
        (complete, charged)
    }
}

struct Feedback {
    bytes: usize,
    cover: bool,
    // Upper bound on this record's end relative to the socket's read head.
    ahead: usize,
}

#[derive(Default)]
pub struct Ingress {
    frame: Frame,
    // Prefix of the kernel receive queue that is already at the codec.
    forwarded: usize,
    // Conservative byte counts for the non-consuming preview. Include the
    // entire handshake in reads, but no probes or control traffic in proofs.
    drained: u64,
    verified: u64,
    // Independent lower bound. Apart from a possible first length byte,
    // every consumed full-sized receipt must have paid a whole quantum.
    charged_full: u64,
    verified_full_cover: u64,
    // Only metadata. Never retain decrypted payloads here.
    waiting: VecDeque<Feedback>,
    // Only the scheduled path may lower upper bounds on receipt positions.
    #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
    speculative: bool,
    #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
    withheld: VecDeque<(usize, bool)>,
}

impl Ingress {
    #[cfg(feature = "userspace")]
    pub(crate) fn at_boundary(&self) -> bool {
        matches!(self.frame, Frame::Start)
    }

    pub fn handshake(&mut self, data: &[u8]) {
        self.drained = self.drained.saturating_add(data.len() as u64);
        let (_, charged) = self.frame.scan(data);
        self.charged_full = self.charged_full.saturating_add(charged);
    }

    fn consumed(&mut self, data: &[u8]) {
        self.handshake(data);
        self.forwarded = self.forwarded.saturating_sub(data.len());
        for item in &mut self.waiting {
            item.ahead = item.ahead.saturating_sub(data.len());
        }
    }

    // Bytes in the returned slice have not been forwarded by a preview.
    pub(crate) fn consume<'a>(&mut self, data: &'a [u8]) -> &'a [u8] {
        let start = self.forwarded.min(data.len());
        self.consumed(data);
        &data[start..]
    }

    fn complete(&self, data: &[u8]) -> usize {
        let mut frame = self.frame;
        frame.advance(data)
    }

    pub(crate) fn preview<'a>(&mut self, data: &'a [u8]) -> &'a [u8] {
        debug_assert!(data.len() <= MAX_PREVIEW_BYTES);
        let complete = self.complete(data);
        let start = self.forwarded.min(complete);
        self.forwarded = self.forwarded.max(complete);
        #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
        self.catch_up(complete);
        &data[start..complete]
    }

    #[cfg(all(target_os = "linux", feature = "linux-io"))]
    /// Exactly one read grant. Even a short read spends the whole grant.
    pub fn read(
        &mut self,
        remote: &mut TcpStream,
        codec: &mut impl Write,
        admitted: bool,
        buf: &mut [u8],
    ) -> io::Result<()> {
        let n = remote.read(&mut buf[..SLOT_BYTES])?;
        if n == 0 {
            return Err(io::Error::other("exit disconnected"));
        }
        codec.write_all(self.consume(&buf[..n]))?;
        if !admitted {
            return Ok(());
        }
        let available = self.peek(remote, buf)?;
        codec.write_all(self.preview(&buf[..available]))?;
        Ok(())
    }

    #[cfg(all(target_os = "linux", feature = "linux-io"))]
    fn peek(&self, remote: &TcpStream, buf: &mut [u8]) -> io::Result<usize> {
        let available = match recv(
            remote.as_raw_fd(),
            &mut buf[..LOOKAHEAD],
            MsgFlags::MSG_PEEK | MsgFlags::MSG_DONTWAIT,
        ) {
            Ok(0) => return Err(io::Error::other("exit disconnected")),
            Ok(n) => n,
            Err(nix::errno::Errno::EAGAIN) => return Ok(0),
            Err(error) => return Err(error.into()),
        };
        // A short peek must not rewind the high-water mark. Do not advance
        // the real framing cursor until a later read consumes the bytes.
        Ok(available)
    }

    #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
    pub fn room(&self) -> bool {
        !self.speculative && self.forwarded < LOOKAHEAD
    }

    /// The kernel queue and frame cursor are unchanged. The local codec
    /// must accept the entire prefix without blocking the slot clock.
    #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
    pub fn on_arrival(
        &mut self,
        remote: &TcpStream,
        codec: &TcpStream,
        buf: &mut [u8],
    ) -> io::Result<usize> {
        if !self.room() {
            return Ok(0);
        }
        let available = self.peek(remote, buf)?;
        let complete = self.complete(&buf[..available]);
        if complete <= self.forwarded {
            return Ok(0);
        }
        let fresh = &buf[self.forwarded..complete];
        match send(
            codec.as_raw_fd(),
            fresh,
            MsgFlags::MSG_DONTWAIT | MsgFlags::MSG_NOSIGNAL,
        ) {
            Ok(n) if n == fresh.len() => {
                self.forwarded = complete;
                self.speculative = true;
                Ok(n)
            }
            Ok(_) => Err(io::Error::other("partial local preview")),
            Err(nix::errno::Errno::EAGAIN) => Ok(0),
            Err(error) => Err(error.into()),
        }
    }

    // The local decoder need not emit a receipt for every frame. Treat all
    // events since the extra preview as if they arrived at this later
    // scheduled boundary, even if some were delayed ordinary receipts.
    #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
    fn catch_up(&mut self, complete: usize) {
        if self.speculative && complete >= self.forwarded {
            self.speculative = false;
            while let Some((bytes, cover)) = self.withheld.pop_front() {
                self.record(bytes, cover);
            }
        }
    }

    pub fn authenticated(
        &mut self,
        ctrl: &mut Controller,
        now: u64,
        size: usize,
        cover: bool,
    ) -> io::Result<()> {
        if self.forwarded == 0 {
            debug_assert!(self.waiting.is_empty());
            ctrl.observe(now, size, cover).map_err(io::Error::other)?;
            self.count_verified(size, cover);
            self.retire_ip(size, cover);
            return Ok(());
        }
        let pending = self.waiting.iter().map(|r| (r.bytes, r.cover));
        #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
        let pending = pending.chain(self.withheld.iter().copied());
        let limit = match ctrl.cadence() {
            Cadence::Reference => MAX_WAITING,
            Cadence::Responsive => 2 + MAX_PREVIEW_BYTES / FRAMING,
        };
        if pending.clone().count() >= limit {
            return Err(io::Error::other("exit feedback queue full"));
        }
        ctrl.check_return(now, size, cover, pending)
            .map_err(io::Error::other)?;
        #[cfg(all(target_os = "linux", feature = "arrival-preview"))]
        if self.speculative {
            // Validate immediately but don't even tighten an earlier bound
            // until the regular read and peek have reached this prefix.
            self.withheld.push_back((size, cover));
            return Ok(());
        }
        self.record(size, cover);
        self.settle(ctrl, now)
    }

    fn count_verified(&mut self, size: usize, cover: bool) {
        self.verified = self.verified.saturating_add(size as u64);
        if cover && size == Cadence::Responsive.bytes() {
            self.verified_full_cover = self.verified_full_cover.saturating_add(size as u64);
        }
    }

    // At retirement this authenticated frame lies entirely behind the
    // read head. Its header was charged and can no longer be a cover
    // receipt. Never cancel a debit for a preview or an omitted frame.
    fn retire_ip(&mut self, size: usize, cover: bool) {
        if !cover && size == Cadence::Responsive.bytes() {
            self.charged_full = self.charged_full.saturating_sub(size as u64);
        }
    }

    fn record(&mut self, size: usize, cover: bool) {
        self.count_verified(size, cover);
        // This record ends no later than the last byte sent to the codec.
        // FIFO order puts each previous end at or before the next start.
        // Internally consumed control frames can only delay settlement.
        let mut start = self.forwarded.saturating_sub(size);
        for prev in self.waiting.iter_mut().rev() {
            if prev.ahead <= start {
                break;
            }
            prev.ahead = start;
            start = start.saturating_sub(prev.bytes);
        }
        self.waiting.push_back(Feedback {
            bytes: size,
            cover,
            ahead: self.forwarded,
        });
    }

    /// No ciphertext-only peeks or pending cover replies enter this count.
    #[cfg(feature = "userspace")]
    pub(crate) fn preview_ip(&self) -> usize {
        self.waiting
            .iter()
            .filter(|r| !r.cover)
            .map(|r| r.bytes)
            .sum()
    }

    /// At least verified - drained authenticated bytes still lie beyond the
    /// read head, even if every byte removed was authenticated data. Debit
    /// *all* unsettled IP, including records that straddle the head. Only
    /// the remainder is proven cover inside the previously forwarded prefix.
    /// It occupies space but cannot consume any new IP accounting headroom.
    /// No feedback is settled here and the next read grant is unchanged.
    #[cfg(feature = "userspace")]
    pub(crate) fn preview_limit(&self, ctrl: &Controller) -> usize {
        let base = ctrl.preview_limit();
        let cap = ctrl.cadence().preview_bytes();
        if base == cap || self.forwarded == 0 {
            return base;
        }
        let proved = self
            .verified
            .saturating_sub(self.drained)
            .min(self.forwarded as u64);
        let any_size = (proved as usize).saturating_sub(self.preview_ip());
        // A rekey can add many unreported small control frames. Each
        // counted cover record has the same authenticated wire length.
        // Debit every matching header except known, retired IP frames,
        // and one more byte for a length split across two reads. This
        // proof can overlap the byte bound above, so never add the two.
        let split = u64::from(matches!(self.frame, Frame::Length(_)));
        let full = self
            .verified_full_cover
            .saturating_sub(self.charged_full)
            .saturating_sub(split)
            .min(self.forwarded as u64);
        (base + any_size.max(full as usize)).min(cap)
    }

    pub fn settle(&mut self, ctrl: &mut Controller, now: u64) -> io::Result<()> {
        while let Some(item) = self.waiting.front().filter(|r| r.ahead == 0) {
            let (bytes, cover) = (item.bytes, item.cover);
            ctrl.observe(now, bytes, cover).map_err(io::Error::other)?;
            self.waiting.pop_front();
            self.retire_ip(bytes, cover);
        }
        Ok(())
    }
}

#[cfg(all(test, target_os = "linux", feature = "linux-io"))]
#[path = "ingress_tests.rs"]
mod tests;
