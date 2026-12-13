//! Single-owner TCP over an entry tunnel. The caller supplies four private
//! descriptors and a monotonic clock. The relay never opens a physical socket.
//! Only authenticated exit records may be submitted on the TUN channel.
//! After any error retire the generation and discard all four channels.
use crate::ingress::Ingress;
#[path = "codec.rs"]
mod codec;
#[path = "queue.rs"]
mod queue;
#[path = "tcp.rs"]
mod tcp;
#[path = "train.rs"]
mod train;
#[path = "window.rs"]
mod window;

#[cfg(feature = "test-peer")]
pub mod test_peer {
    pub use super::tcp::Link;
    pub use smoltcp::time::Instant;
}

pub use breakwater_core::cadence::Cadence;
#[cfg(test)]
use breakwater_core::controller::{PROBES, SLOT_BYTES};
use breakwater_core::{
    cadence::MAX_SLOT_BYTES,
    controller::{Controller, Fault as ControllerFault},
    schedule::{Event, Schedule},
    slots::{FRAMING, fit_for, ipv4, padding, receipt, request},
};
use smoltcp::time::Instant;
use std::{collections::VecDeque, net::SocketAddrV4, os::fd::RawFd};
use tcp::Link;

/// Terminal failure. Retire both tunnels before retrying.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Fault;

impl std::fmt::Display for Fault {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Breakwater channel failed")
    }
}
impl std::error::Error for Fault {}
type Result<T> = std::result::Result<T, Fault>;

const DRAIN: usize = 64;
const FRAME: usize = 65_535 + 4;
const AF_INET: u32 = 2;

/// Packet format used by the entry and application descriptors.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Framing {
    /// Four-byte network-order AF_INET followed by one IPv4 packet.
    Darwin,
    /// Bare IPv4, e.g. a Linux or Android TUN without packet information.
    Raw,
}

impl Framing {
    fn offset(self) -> usize {
        match self {
            Self::Raw => 4,
            Self::Darwin => 0,
        }
    }
    fn packet(self, frame: &[u8]) -> Option<&[u8]> {
        let ip = match self {
            Self::Raw => frame,
            Self::Darwin => frame.strip_prefix(&AF_INET.to_be_bytes())?,
        };
        ipv4(ip).then_some(ip)
    }
}

const MAX_PENDING: usize = 48;
const STREAM_SLOTS: usize = 6;

// Datagram boundaries are atomic. A short write ends this generation.
// Only the private byte stream to the decoder can have a pending suffix.
fn send(fd: RawFd, bytes: &[u8]) -> Result<()> {
    // SAFETY: send borrows the slice only for this nonblocking call.
    let n = unsafe { libc::send(fd, bytes.as_ptr().cast(), bytes.len(), libc::MSG_DONTWAIT) };
    (usize::try_from(n) == Ok(bytes.len()))
        .then_some(())
        .ok_or(Fault)
}

fn receive(fd: RawFd, bytes: &mut [u8]) -> Result<Option<usize>> {
    // SAFETY: recv writes at most the length of the exclusive slice.
    let n = unsafe {
        libc::recv(
            fd,
            bytes.as_mut_ptr().cast(),
            bytes.len(),
            libc::MSG_DONTWAIT,
        )
    };
    received(n)
}
fn received(n: isize) -> Result<Option<usize>> {
    if n < 0 && std::io::Error::last_os_error().kind() == std::io::ErrorKind::WouldBlock {
        return Ok(None);
    }
    if n <= 0 {
        return Err(Fault);
    }
    Ok(Some(usize::try_from(n).map_err(|_| Fault)?))
}

#[derive(Clone, Copy)]
/// Borrowed descriptors. Keep them live and exclusively owned during each step.
/// Use nonblocking descriptors. On Apple set SO_NOSIGPIPE on the stream.
pub struct Channels {
    /// Private datagram socket for entry IP packets.
    pub entry: RawFd,
    /// Connected local byte stream to the exit codec.
    pub codec: RawFd,
    /// Authenticated raw datagram socket from the codec, or -1 during startup.
    pub tun: RawFd,
    /// Device descriptor, or -1 while waiting for device settings.
    pub app: RawFd,
}

// Unlike a socket pair, a raw system TUN requires read/write. Reject a
// blocking device before touching it so the single owner cannot hang.
fn nonblocking(fd: RawFd) -> Result<()> {
    // SAFETY: F_GETFL takes only the file descriptor.
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
    (flags >= 0 && flags & libc::O_NONBLOCK != 0)
        .then_some(())
        .ok_or(Fault)
}
fn device_read(fd: RawFd, out: &mut [u8]) -> Result<Option<usize>> {
    nonblocking(fd)?;
    // SAFETY: read has exclusive access to the entire output slice.
    let n = unsafe { libc::read(fd, out.as_mut_ptr().cast(), out.len()) };
    received(n)
}
fn device_write(fd: RawFd, packet: &[u8]) -> Result<()> {
    nonblocking(fd)?;
    // SAFETY: write only borrows the packet for this call.
    let n = unsafe { libc::write(fd, packet.as_ptr().cast(), packet.len()) };
    (usize::try_from(n) == Ok(packet.len()))
        .then_some(())
        .ok_or(Fault)
}

impl Channels {
    fn wait(self, delay: u64, read_codec: bool, write_codec: bool) -> Result<()> {
        // App arrivals cannot advance a slot. Sample the device on the
        // existing timer and transport wakes instead of waking for every IP.
        let inputs = [
            self.entry,
            if read_codec || write_codec {
                self.codec
            } else {
                -1
            },
            self.tun,
        ];
        let mut fds = inputs.map(|fd| libc::pollfd {
            fd,
            events: libc::POLLIN,
            revents: 0,
        });
        fds[1].events =
            if read_codec { libc::POLLIN } else { 0 } | if write_codec { libc::POLLOUT } else { 0 };
        let ms = i32::try_from(delay.min(50)).map_err(|_| Fault)?;
        // SAFETY: all three pollfd records are live until poll returns.
        let n = unsafe { libc::poll(fds.as_mut_ptr(), 3, ms) };
        if (n < 0 && std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted)
            || fds
                .iter()
                .any(|fd| fd.revents & (libc::POLLHUP | libc::POLLERR | libc::POLLNVAL) != 0)
        {
            return Err(Fault);
        }
        Ok(())
    }
}

#[derive(Default)]
struct Calibration {
    cadence: Cadence,
    ingress: Ingress,
    samples: Vec<(u16, usize, u64)>,
    sent: Option<u64>,
    fault: Option<ControllerFault>,
}

impl Calibration {
    fn probe(&mut self, now: u64, tun: RawFd) -> Result<()> {
        if let Some(sent) = self.sent {
            if now.saturating_sub(sent) >= 2000 {
                self.fault = Some(ControllerFault::Timeout);
                return Err(Fault);
            }
            return Ok(());
        }
        let target = *self.cadence.probes().get(self.samples.len()).ok_or(Fault)?;
        let size = self.cadence.probe_bytes(self.samples.len());
        send(tun, request(&mut [0; MAX_SLOT_BYTES], size, target))?;
        self.sent = Some(now);
        Ok(())
    }

    fn observe(&mut self, now: u64, packet: &[u8]) -> Result<Option<Shaper>> {
        if !receipt(packet) {
            return Ok(None);
        }
        let rtt = now
            .checked_sub(self.sent.take().ok_or(Fault)?)
            .ok_or(Fault)?;
        let probes = self.cadence.probes();
        self.samples.push((
            *probes.get(self.samples.len()).ok_or(Fault)?,
            packet.len() + FRAMING,
            rtt,
        ));
        if self.samples.len() != probes.len() {
            return Ok(None);
        }
        let mut controller =
            Controller::measured_for(self.cadence, &self.samples).map_err(|cause| {
                self.fault = Some(cause);
                Fault
            })?;
        controller.enable_queue_tolerance();
        Ok(Some(Shaper {
            train: None,
            ingress: std::mem::take(&mut self.ingress),
            controller,
            start: now,
            schedule: Schedule::new(),
            stream: VecDeque::with_capacity(STREAM_SLOTS * self.cadence.bytes()),
            packets: VecDeque::new(),
            windows: window::Windows::new(self.cadence),
            expected: 0,
            grant: false,
            admitted: false,
        }))
    }
}

struct Shaper {
    train: Option<train::Train>,
    ingress: Ingress,
    controller: Controller,
    start: u64,
    schedule: Schedule,
    stream: VecDeque<u8>,
    packets: VecDeque<Vec<u8>>,
    windows: window::Windows,
    expected: usize,
    grant: bool,
    admitted: bool,
}

impl Shaper {
    fn stream_room(&self) -> usize {
        STREAM_SLOTS * self.controller.cadence().bytes() - self.stream.len()
    }

    fn queue(&mut self, framing: Framing, frame: &[u8]) -> Result<()> {
        // A system TUN may still have a datagram from the previous MTU.
        // Discard it locally like a malformed frame, never send it unshaped.
        if self.admitted
            && let Some(ip) = framing.packet(frame)
            && ip.len() <= 1280
        {
            if self.packets.len() >= MAX_PENDING {
                return Err(Fault);
            }
            let mut ip = ip.to_vec();
            self.windows.outbound(&mut ip);
            self.packets.push_back(ip);
        }
        Ok(())
    }

    fn observe(&mut self, now: u64, framing: Framing, app: RawFd, frame: &mut [u8]) -> Result<()> {
        let packet = &frame[4..];
        let cover = receipt(packet);
        self.ingress
            .authenticated(
                &mut self.controller,
                now - self.start,
                packet.len() + FRAMING,
                cover,
            )
            .map_err(|_| Fault)?;
        if let Some(train) = &mut self.train {
            train.authenticate(cover, packet.len() + FRAMING);
        }
        if self.admitted && !cover && ipv4(packet) && app >= 0 {
            self.windows.inbound(&mut frame[4..]);
            if framing == Framing::Raw {
                return device_write(app, &frame[4..]);
            }
            frame[..4].copy_from_slice(&AF_INET.to_be_bytes());
            send(app, frame)?;
        }
        Ok(())
    }

    fn prepare(&mut self, elapsed: u64, tun: RawFd) -> Result<()> {
        if self
            .train
            .as_ref()
            .is_some_and(|train| train.finish(&mut self.controller))
        {
            self.train = None;
        }
        self.windows.advance();
        let carry = self.stream.len();
        // While old replies drain, finish any already encoded record but
        // leave new packets queued. Cover still occupies every wire slot.
        let empty = VecDeque::new();
        let cadence = self.controller.cadence();
        let input = if self.controller.backpressured() {
            &empty
        } else {
            if cadence == Cadence::Responsive {
                queue::share(&mut self.packets, carry, cadence.bytes());
            }
            &self.packets
        };
        let (count, fill) = fit_for(cadence, carry, input).map_err(|_| Fault)?;
        let target = self
            .controller
            .paced_slot_with_preview(elapsed, cadence.bytes() - fill, self.ingress.preview_ip())
            .map_err(|_| Fault)?;
        let mut buf = [0; MAX_SLOT_BYTES];
        send(
            tun,
            match target {
                Some(size) => request(&mut buf, fill, size),
                None => padding(&mut buf, fill),
            },
        )?;
        self.expected = carry + fill;
        for packet in self.packets.drain(..count) {
            self.expected += packet.len() + FRAMING;
            send(tun, &packet)?;
        }
        Ok(())
    }

    #[cfg(test)]
    fn tick(&mut self, now: u64, tun: RawFd, write: impl FnMut(&[u8]) -> Result<()>) -> Result<()> {
        self.tick_ready(now, tun, true, write)
    }

    fn tick_ready(
        &mut self,
        now: u64,
        tun: RawFd,
        writable: bool,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<()> {
        let elapsed = now.checked_sub(self.start).ok_or(Fault)?;
        // A stopped transmit queue must never stop the receipt clock.
        self.controller.check(elapsed).map_err(|_| Fault)?;
        while let Some(event) = self.schedule.tick_ready(
            elapsed,
            &self.controller,
            self.stream.len() >= self.expected,
            writable,
        ) {
            match event {
                Event::Prepare => self.prepare(elapsed, tun)?,
                Event::Transmit { read, admit } => {
                    let quantum = self.controller.cadence().bytes();
                    if self.expected < quantum || self.stream.len() < self.expected {
                        return Err(Fault);
                    }
                    write(&self.stream.make_contiguous()[..quantum])?;
                    if let Some(train) = &mut self.train {
                        train.write(elapsed, read);
                    }
                    self.stream.drain(..quantum);
                    self.expected = 0;
                    self.grant |= read;
                    self.admitted |= admit;
                    // At the fastest rates the next preparation is due
                    // immediately. First service this read and recompute
                    // free transmit space. Never reuse the previous check.
                    if self.admitted {
                        break;
                    }
                }
            }
        }
        Ok(())
    }
}

/// A single generation. Only one owner may drive it.
pub struct Relay {
    failed: bool,
    endpoints: Option<(RawFd, RawFd)>,
    device: Option<RawFd>,
    link: Link,
    buffer: Vec<u8>,
    decoder: codec::Decoder,
    calibration: Calibration,
    shaper: Option<Shaper>,
    last: u64,
    tun: Option<RawFd>,
}

impl Relay {
    /// Use a fresh, unpredictable seed for each connection. Address selection
    /// and authorization of the exit belong to the caller.
    pub fn new(
        local: std::net::Ipv4Addr,
        peer: SocketAddrV4,
        seed: u64,
        framing: Framing,
    ) -> Result<Self> {
        Self::with_cadence(local, peer, seed, framing, Cadence::Reference)
    }

    /// Select the clock family before the TCP handshake. A responsive relay
    /// fixes the interval during calibration and never switches on demand.
    pub fn with_cadence(
        local: std::net::Ipv4Addr,
        peer: SocketAddrV4,
        seed: u64,
        framing: Framing,
        cadence: Cadence,
    ) -> Result<Self> {
        let mut link = Link::with_cadence(local, peer, seed, cadence)?;
        link.framing = framing;
        Ok(Self {
            link,
            failed: false,
            endpoints: None,
            device: None,
            buffer: vec![0; FRAME],
            decoder: codec::Decoder::new(cadence),
            calibration: Calibration {
                cadence,
                ..Calibration::default()
            },
            shaper: None,
            last: 0,
            tun: None,
        })
    }

    /// True only after calibration and the last successful prefill write.
    pub fn admitted(&self) -> bool {
        !self.failed && self.shaper.as_ref().is_some_and(|s| s.admitted)
    }

    /// Fixed steady-state interval of a live, admitted session. This
    /// reports the selected clock, never a measured application rate.
    pub fn interval_ms(&self) -> Option<u64> {
        self.shaper
            .as_ref()
            .filter(|s| s.admitted && !self.failed)
            .map(|s| s.controller.interval_ms())
    }

    /// Distinguish a failed controller check from channel failures without
    /// exporting packet contents, endpoints or timing history.
    pub fn controller_fault(&self) -> Option<ControllerFault> {
        self.shaper
            .as_ref()
            .and_then(|s| s.controller.fault())
            .or(self.calibration.fault)
    }

    fn codec_output(&mut self, codec: RawFd) -> Result<()> {
        for _ in 0..DRAIN {
            let room = self
                .shaper
                .as_ref()
                .map_or_else(|| self.link.space(), Shaper::stream_room);
            if room == 0 {
                break;
            }
            let Some(n) = receive(codec, &mut self.buffer[..room])? else {
                break;
            };
            if let Some(shape) = self.shaper.as_mut() {
                shape.stream.extend(&self.buffer[..n]);
            } else {
                self.link.write(&self.buffer[..n])?;
            }
        }
        Ok(())
    }

    fn codec_input(&mut self, codec: RawFd) -> Result<()> {
        // A partial local write owns its original grant. Do not remove
        // or preview any more bytes until that suffix has been delivered.
        if !self.decoder.flush(codec)? {
            return Ok(());
        }
        if self.shaper.as_ref().is_some_and(|s| !s.grant) {
            return Ok(());
        }
        let limit = if let Some(shape) = &self.shaper {
            shape.controller.cadence().bytes()
        } else {
            self.decoder.capacity()
        };
        let n = self.link.read(&mut self.buffer[..limit])?;
        if n != 0 {
            let Some(shape) = self.shaper.as_mut() else {
                self.calibration.ingress.handshake(&self.buffer[..n]);
                return self.decoder.push(codec, &self.buffer[..n]);
            };
            shape.grant = false;
            if !shape.controller.read_ahead() {
                return self.decoder.push(codec, &self.buffer[..n]);
            }
            // Only the scheduled read removes bytes and opens the window.
            // A preview never sends an incomplete record to the decoder.
            let new = shape.ingress.consume(&self.buffer[..n]);
            if !new.is_empty() {
                self.decoder.push(codec, new)?;
            }
            let preview = if shape.admitted {
                shape.ingress.preview_limit(&shape.controller)
            } else {
                shape
                    .train
                    .as_mut()
                    .map_or(0, train::Train::preview)
                    .min(shape.controller.preview_limit())
            };
            if preview != 0 {
                let ready = self.link.peek(&mut self.buffer[..preview])?;
                let extra = shape.ingress.preview(&self.buffer[..ready]);
                if !extra.is_empty() {
                    self.decoder.push(codec, extra)?;
                }
            }
            shape
                .ingress
                .settle(&mut shape.controller, self.last - shape.start)
                .map_err(|_| Fault)?;
        }
        Ok(())
    }

    fn decoded(&mut self, now: u64, io: Channels) -> Result<()> {
        if io.tun < 0 {
            return if self.tun.is_none() && now < 45_000 {
                Ok(())
            } else {
                Err(Fault)
            };
        }
        if *self.tun.get_or_insert(io.tun) != io.tun {
            return Err(Fault);
        }
        if self.shaper.is_none() {
            self.calibration.probe(now, io.tun)?;
        }
        for _ in 0..DRAIN {
            let Some(n) = receive(io.tun, &mut self.buffer[4..])? else {
                break;
            };
            if let Some(shape) = self.shaper.as_mut() {
                shape.observe(now, self.link.framing, io.app, &mut self.buffer[..n + 4])?;
            } else {
                self.shaper = self.calibration.observe(now, &self.buffer[4..n + 4])?;
                if let Some(shape) = self.shaper.as_mut() {
                    if shape.ingress.at_boundary() && shape.controller.begin_train() {
                        shape.train = Some(train::Train::default());
                    }
                } else {
                    self.calibration.probe(now, io.tun)?;
                }
            }
        }
        Ok(())
    }

    /// Advance the relay with elapsed milliseconds, sleeping at most 50 ms.
    /// The caller may attach the device after admission. Once attached it
    /// cannot disappear or change within this generation.
    pub fn step(&mut self, now: u64, io: Channels) -> Result<()> {
        if self.failed {
            return Err(Fault);
        }
        let result = self.advance(now, io);
        self.failed = result.is_err();
        result
    }

    fn advance(&mut self, now: u64, io: Channels) -> Result<()> {
        if io.entry < 0 || io.codec < 0 || io.app < -1 || io.tun < -1 {
            return Err(Fault);
        }
        let endpoints = (io.entry, io.codec);
        if *self.endpoints.get_or_insert(endpoints) != endpoints {
            return Err(Fault);
        }
        let fds = [io.entry, io.codec, io.tun, io.app];
        if fds
            .iter()
            .enumerate()
            .any(|(i, fd)| *fd >= 0 && fds[..i].contains(fd))
        {
            return Err(Fault);
        }
        if (io.app >= 0 || self.device.is_some()) && *self.device.get_or_insert(io.app) != io.app {
            return Err(Fault);
        }
        if now < self.last || now > i64::MAX.unsigned_abs() / 2_000 {
            return Err(Fault);
        }
        self.last = now;
        let time = Instant::from_millis(i64::try_from(now).map_err(|_| Fault)?);
        for _ in 0..DRAIN {
            let Some(n) = receive(io.entry, &mut self.buffer)? else {
                break;
            };
            if let Some(ip) = self.link.framing.packet(&self.buffer[..n]) {
                self.link.poll(time, io.entry, Some(ip))?;
            }
        }
        if let Some(shape) = self.shaper.as_mut()
            && let Some(train) = &mut shape.train
        {
            train.mark(now - shape.start, &mut self.link, &mut self.buffer)?;
        }
        self.codec_output(io.codec)?;
        self.codec_input(io.codec)?;
        self.decoded(now, io)?;
        let admitted = self.admitted();
        let mut delay = 50;
        if let Some(shape) = self.shaper.as_mut() {
            if admitted && io.app >= 0 {
                for _ in 0..DRAIN {
                    // Backpressure stays at the device while the bounded
                    // queue drains. Never spend an extra slot on a burst.
                    if shape.packets.len() == MAX_PENDING {
                        break;
                    }
                    let received = match self.link.framing {
                        Framing::Raw => device_read(io.app, &mut self.buffer)?,
                        Framing::Darwin => receive(io.app, &mut self.buffer)?,
                    };
                    let Some(n) = received else {
                        break;
                    };
                    shape.queue(self.link.framing, &self.buffer[..n])?;
                }
            }
            // Only this owner enqueues bytes after calibration. A full
            // write reserved at preparation cannot be displaced by the codec.
            let writable = self.link.ready_for_slot(&shape.controller);
            shape.tick_ready(now, io.tun, writable, |slot| self.link.write(slot))?;
            if shape.admitted != admitted {
                delay = 0;
            }
            delay = delay.min(shape.schedule.deadline().saturating_sub(now - shape.start));
        }
        self.link.poll(time, io.entry, None)?;
        // A new grant can release data already in the TCP receive window.
        self.codec_input(io.codec)?;
        let read_codec = self
            .shaper
            .as_ref()
            .map_or_else(|| self.link.space() != 0, |s| s.stream_room() != 0);
        io.wait(
            delay.min(self.link.delay(time)),
            read_codec,
            self.decoder.waiting(),
        )
    }
}

#[cfg(test)]
#[path = "tests.rs"]
mod tests;

#[cfg(test)]
#[path = "mobile_tests.rs"]
mod mobile_tests;
