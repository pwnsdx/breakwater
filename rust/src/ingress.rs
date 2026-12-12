//! Read-ahead for a single-owner TCP socket. Only the scheduled read can
//! remove bytes. A peek hands ciphertext to the same authenticating engine.
use crate::{
    controller::{Controller, SLOT_BYTES},
    slots::FRAMING,
};
#[cfg(feature = "arrival-preview")]
use nix::sys::socket::send;
use nix::sys::socket::{MsgFlags, recv};
use std::{
    collections::VecDeque,
    io::{self, Read, Write},
    net::TcpStream,
    os::fd::AsRawFd,
};

const LOOKAHEAD: usize = 2 * SLOT_BYTES;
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
        let (mut pos, mut complete) = (0, 0);
        while pos < data.len() {
            match *self {
                Self::Start => {
                    *self = Self::Length(data[pos]);
                    pos += 1;
                }
                Self::Length(high) => {
                    *self = Self::Body(usize::from(u16::from_be_bytes([high, data[pos]])));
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
        complete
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
    // Only metadata. Never retain decrypted payloads here.
    waiting: VecDeque<Feedback>,
    // Only the scheduled path may lower upper bounds on receipt positions.
    #[cfg(feature = "arrival-preview")]
    speculative: bool,
    #[cfg(feature = "arrival-preview")]
    withheld: VecDeque<(usize, bool)>,
}

impl Ingress {
    pub fn handshake(&mut self, data: &[u8]) {
        self.frame.advance(data);
    }

    fn consumed(&mut self, data: &[u8]) {
        self.frame.advance(data);
        self.forwarded = self.forwarded.saturating_sub(data.len());
        for item in &mut self.waiting {
            item.ahead = item.ahead.saturating_sub(data.len());
        }
    }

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
        codec.write_all(&buf[n.min(self.forwarded)..n])?;
        self.consumed(&buf[..n]);
        if !admitted {
            return Ok(());
        }
        let complete = self.peek(remote, buf)?;
        if complete > self.forwarded {
            codec.write_all(&buf[self.forwarded..complete])?;
            self.forwarded = complete;
        }
        #[cfg(feature = "arrival-preview")]
        self.catch_up(complete);
        Ok(())
    }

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
        let mut preview = self.frame;
        Ok(preview.advance(&buf[..available]))
    }

    #[cfg(feature = "arrival-preview")]
    pub fn room(&self) -> bool {
        !self.speculative && self.forwarded < LOOKAHEAD
    }

    /// The kernel queue and frame cursor are unchanged. The local codec
    /// must accept the entire prefix without blocking the slot clock.
    #[cfg(feature = "arrival-preview")]
    pub fn on_arrival(
        &mut self,
        remote: &TcpStream,
        codec: &TcpStream,
        buf: &mut [u8],
    ) -> io::Result<usize> {
        if !self.room() {
            return Ok(0);
        }
        let complete = self.peek(remote, buf)?;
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
    #[cfg(feature = "arrival-preview")]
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
            return ctrl.observe(now, size, cover).map_err(io::Error::other);
        }
        let pending = self.waiting.iter().map(|r| (r.bytes, r.cover));
        #[cfg(feature = "arrival-preview")]
        let pending = pending.chain(self.withheld.iter().copied());
        if pending.clone().count() >= MAX_WAITING {
            return Err(io::Error::other("exit feedback queue full"));
        }
        ctrl.check_return(now, size, cover, pending)
            .map_err(io::Error::other)?;
        #[cfg(feature = "arrival-preview")]
        if self.speculative {
            // Validate immediately but don't even tighten an earlier bound
            // until the regular read and peek have reached this prefix.
            self.withheld.push_back((size, cover));
            return Ok(());
        }
        self.record(size, cover);
        self.settle(ctrl, now)
    }

    fn record(&mut self, size: usize, cover: bool) {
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

    pub fn settle(&mut self, ctrl: &mut Controller, now: u64) -> io::Result<()> {
        while let Some(item) = self.waiting.front().filter(|r| r.ahead == 0) {
            ctrl.observe(now, item.bytes, item.cover)
                .map_err(io::Error::other)?;
            self.waiting.pop_front();
        }
        Ok(())
    }
}

#[cfg(test)]
#[path = "ingress_tests.rs"]
mod tests;
