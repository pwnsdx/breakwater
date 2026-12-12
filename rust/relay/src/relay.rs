//! Single-owner I/O. Only complete slots leave the bridge once calibrated.
use crate::{
    controller::{Controller, PROBES, SLOT_BYTES, SLOT_MS},
    device,
    ingress::Ingress,
    launch::Session,
    schedule::{Event, Schedule},
    slots::{FRAMING, fit, ipv4, receipt, request},
};
use nix::poll::{PollFd, PollFlags, poll};
use std::{
    collections::VecDeque,
    fs::File,
    io::{self, Read, Write},
    net::{Ipv4Addr, TcpStream},
    os::{fd::AsFd, unix::net::UnixDatagram},
    time::{Duration, Instant},
};
const MAX_PACKETS: usize = 48;
const IDLE_WAIT: u16 = 25;
const IO_TIMEOUT: Duration = Duration::from_millis(400);

fn wait(fds: &mut [PollFd<'_>], delay: u16) -> io::Result<()> {
    poll(fds, delay)?;
    for fd in fds {
        if fd
            .revents()
            .unwrap_or(PollFlags::empty())
            .intersects(PollFlags::POLLNVAL | PollFlags::POLLERR | PollFlags::POLLHUP)
        {
            return Err(io::Error::other("shaping channel closed"));
        }
    }
    Ok(())
}

fn stream_read(stream: &mut TcpStream, buf: &mut [u8]) -> io::Result<usize> {
    let n = stream.read(buf)?;
    if n == 0 {
        return Err(io::Error::other("exit disconnected"));
    }
    Ok(n)
}

fn check_child(session: &mut Session<impl Sized>) -> io::Result<()> {
    if let Some(status) = session.child.try_wait()? {
        return Err(io::Error::other(format!("exit client exited ({status})")));
    }
    Ok(())
}

/// Only one outstanding probe. Measure the path including the local codec.
/// No workload traffic until every authenticated reply has been checked.
fn establish(
    session: &mut Session<impl Sized>,
    ingress: &mut Ingress,
) -> io::Result<(UnixDatagram, Ipv4Addr, Controller)> {
    for stream in [&session.local, &session.remote] {
        stream.set_nonblocking(false)?;
        stream.set_nodelay(true)?;
        stream.set_read_timeout(Some(IO_TIMEOUT))?;
        stream.set_write_timeout(Some(IO_TIMEOUT))?;
    }
    let mut device = None;
    let probes = PROBES;
    let mut measured = Vec::with_capacity(probes.len());
    let mut sent = Instant::now();
    let mut timeout = Instant::now() + Duration::from_secs(30);
    let mut buf = [0; 8192];
    let mut padding = [0; SLOT_BYTES];
    loop {
        check_child(session)?;
        if Instant::now() >= timeout {
            return Err(io::Error::other(
                "exit handshake or authenticated cover calibration timed out",
            ));
        }
        if device.is_none()
            && let Some((tun, ip)) = session.take_device()?
        {
            tun.set_write_timeout(Some(IO_TIMEOUT))?;
            tun.set_read_timeout(Some(IO_TIMEOUT))?;
            sent = Instant::now();
            tun.send(request(&mut padding, SLOT_BYTES, probes[0]))?;
            device = Some((tun, ip));
            timeout = sent + Duration::from_secs(2);
        }

        let mut fds = vec![
            PollFd::new(session.local.as_fd(), PollFlags::POLLIN),
            PollFd::new(session.remote.as_fd(), PollFlags::POLLIN),
        ];
        if let Some((tun, _)) = &device {
            fds.push(PollFd::new(tun.as_fd(), PollFlags::POLLIN));
        }
        wait(&mut fds, IDLE_WAIT)?;
        let local = fds[0].any().unwrap_or(false);
        let remote = fds[1].any().unwrap_or(false);
        let read_device = fds.get(2).is_some_and(|fd| fd.any().unwrap_or(false));
        drop(fds);
        if local {
            let n = stream_read(&mut session.local, &mut buf)?;
            session.remote.write_all(&buf[..n])?;
        }
        if remote {
            let n = stream_read(&mut session.remote, &mut buf)?;
            ingress.handshake(&buf[..n]);
            session.local.write_all(&buf[..n])?;
        }
        if read_device && let Some((tun, _)) = &device {
            let n = tun.recv(&mut buf)?;
            if !receipt(&buf[..n]) {
                continue;
            }
            let rtt = sent.elapsed().as_millis() as u64;
            measured.push((probes[measured.len()], n + FRAMING, rtt));
            if measured.len() == probes.len() {
                let delays = measured.iter().map(|&(_, _, rtt)| rtt).collect::<Vec<_>>();
                eprintln!("Calibration round trips (ms) {delays:?}");
                let ctrl = Controller::measured(&measured).map_err(io::Error::other)?;
                let (tun, ip) = device.unwrap();
                return Ok((tun, ip, ctrl));
            }
            sent = Instant::now();
            tun.send(request(&mut padding, SLOT_BYTES, probes[measured.len()]))?;
            timeout = sent + Duration::from_secs(2);
        }
    }
}

struct Pump {
    controller: Controller,
    ingress: Ingress,
    stream: VecDeque<u8>,
    packets: VecDeque<Vec<u8>>,
    kernel: Option<File>,
    // Wait for the engine to return the whole scheduled amount before
    // issuing another batch, even when a real record straddles slots.
    expected: usize,
}

impl Pump {
    // When the fixed-rate encoder falls behind, leave additional traffic
    // in the bounded TUN queue. A full application queue must not interfere
    // with receipt handling or cause a faster clock. Errors and hangups
    // are still polled even with no events requested.
    fn workload_interest(&self) -> PollFlags {
        if self.packets.len() < MAX_PACKETS {
            PollFlags::POLLIN
        } else {
            PollFlags::empty()
        }
    }

    fn transmit(&mut self, now: u64, remote: &mut impl Write) -> io::Result<()> {
        self.controller.check(now).map_err(io::Error::other)?;
        let quantum = SLOT_BYTES;
        if self.stream.len() < self.expected || self.expected < quantum {
            return Err(io::Error::other(
                "exit encoder missed its transmission deadline",
            ));
        }
        remote.write_all(&self.stream.make_contiguous()[..quantum])?;
        self.stream.drain(..quantum);
        self.expected = 0;
        Ok(())
    }

    fn issue(&mut self, now: u64, tun: &UnixDatagram) -> io::Result<()> {
        let quantum = SLOT_BYTES;
        let carry = self.stream.len();
        let (count, fill) = fit(carry, &self.packets)?;
        let target = self
            .controller
            .slot(now, quantum - fill)
            .map_err(io::Error::other)?
            .ok_or_else(|| io::Error::other("unscheduled exit transmission"))?;
        let mut storage = [0; SLOT_BYTES];
        tun.send(request(&mut storage, fill, target))?;
        self.expected = carry + fill;
        for packet in self.packets.drain(..count) {
            self.expected += packet.len() + FRAMING;
            tun.send(&packet)?;
        }
        Ok(())
    }

    fn receive_exit(&mut self, now: u64, packet: &[u8]) -> io::Result<()> {
        let cover = receipt(packet);
        self.ingress
            .authenticated(&mut self.controller, now, packet.len() + FRAMING, cover)?;
        if !cover
            && ipv4(packet)
            && let Some(kernel) = self.kernel.as_mut()
            && kernel.write(packet)? != packet.len()
        {
            return Err(io::Error::other("partial workload delivery"));
        }
        Ok(())
    }
}

pub fn run(mut session: Session<impl Sized>) -> io::Result<()> {
    let mut ingress = Ingress::default();
    let (tun, address, controller) = establish(&mut session, &mut ingress)?;
    crate::launch::tune_calibrated_window(&session.remote, &controller)?;
    let read_ahead = controller.read_ahead();
    eprintln!("Buffered read-ahead enabled after admission: {read_ahead}");
    #[cfg(feature = "arrival-preview")]
    let mut arrival = read_ahead
        .then(|| crate::arrival::Arrival::new(&session.remote))
        .transpose()?;
    let quantum = SLOT_BYTES;
    let max_stream = 6 * quantum;
    eprintln!("Exit calibrated. Shaping period {SLOT_MS} ms");
    eprintln!(
        "Profile economy, {} bytes per slot, {} ms encoder lead, {} reserve slots, {} prefill slots, {} window slots",
        quantum,
        controller.lead_ms(),
        controller.reserve_slots(),
        controller.prefill(),
        controller.window_slots()
    );
    let mut pump = Pump {
        controller,
        ingress,
        stream: VecDeque::with_capacity(max_stream),
        packets: VecDeque::with_capacity(MAX_PACKETS),
        kernel: None,
        expected: 0,
    };
    let mut buf = [0; 8192];
    let start = Instant::now();
    let elapsed = || start.elapsed().as_millis() as u64;
    // A single clock for both directions. Each tick grants at most one
    // quantum of credit. Never accumulate unused credit across a stall.
    let mut can_read = false;
    let mut schedule = Schedule::new();
    loop {
        check_child(&mut session)?;
        let now = elapsed();
        let until = schedule.deadline();
        #[cfg(feature = "arrival-preview")]
        let edge = arrival
            .as_ref()
            .filter(|_| !can_read && pump.kernel.is_some())
            .and_then(crate::arrival::Arrival::descriptor);
        let mut fds = [
            PollFd::new(session.local.as_fd(), PollFlags::POLLIN),
            PollFd::new(
                session.remote.as_fd(),
                if can_read {
                    PollFlags::POLLIN
                } else {
                    PollFlags::empty()
                },
            ),
            PollFd::new(tun.as_fd(), PollFlags::POLLIN),
            // The fourth entry participates only after admission.
            PollFd::new(
                pump.kernel
                    .as_ref()
                    .map_or_else(|| tun.as_fd(), AsFd::as_fd),
                pump.workload_interest(),
            ),
            #[cfg(feature = "arrival-preview")]
            PollFd::new(edge.unwrap_or_else(|| tun.as_fd()), PollFlags::POLLIN),
        ];
        let count = if pump.kernel.is_some() { 4 } else { 3 };
        #[cfg(feature = "arrival-preview")]
        let count = if edge.is_some() { 5 } else { count };
        wait(&mut fds[..count], until.saturating_sub(now) as u16)?;
        let local = fds[0].any().unwrap_or(false);
        let remote = fds[1].any().unwrap_or(false);
        let device = fds[2].any().unwrap_or(false);
        let workload = fds[3].any().unwrap_or(false);
        #[cfg(feature = "arrival-preview")]
        let notify = count == 5 && fds[4].any().unwrap_or(false);
        if local {
            let n = stream_read(&mut session.local, &mut buf)?;
            if pump.stream.len() + n > max_stream {
                return Err(io::Error::other("exit stream queue full"));
            }
            pump.stream.extend(&buf[..n]);
        }
        if remote {
            if read_ahead {
                #[cfg(feature = "arrival-preview")]
                if let Some(watch) = &mut arrival {
                    watch.before_read()?;
                }
                pump.ingress.read(
                    &mut session.remote,
                    &mut session.local,
                    pump.kernel.is_some(),
                    &mut buf,
                )?;
                pump.ingress.settle(&mut pump.controller, elapsed())?;
                #[cfg(feature = "arrival-preview")]
                if pump.kernel.is_some()
                    && let Some(watch) = &mut arrival
                {
                    watch.after_read(&pump.ingress);
                }
            } else {
                let n = stream_read(&mut session.remote, &mut buf[..quantum])?;
                session.local.write_all(&buf[..n])?;
            }
            can_read = false;
        }
        if device {
            let n = tun.recv(&mut buf)?;
            pump.receive_exit(elapsed(), &buf[..n])?;
        }
        if workload && let Some(kernel) = &mut pump.kernel {
            let n = kernel.read(&mut buf)?;
            if ipv4(&buf[..n]) {
                debug_assert!(pump.packets.len() < MAX_PACKETS);
                pump.packets.push_back(buf[..n].to_vec());
            }
        }
        // Prioritize ready codec and application events, then any slot
        // deadline. Never spend an edge while a granted read is possible.
        #[cfg(feature = "arrival-preview")]
        if notify
            && elapsed() < until
            && let Some(watch) = &mut arrival
        {
            watch.ready(&mut pump.ingress, &session.remote, &session.local, &mut buf)?;
        }
        let now = elapsed();
        // Prefill can prepare the next slot at the instant
        // of transmission. A later wake-up never grants an extra send.
        while let Some(event) =
            schedule.tick(now, &pump.controller, pump.stream.len() >= pump.expected)
        {
            match event {
                Event::Prepare => {
                    debug_assert!(now >= pump.controller.next_ms());
                    pump.issue(now, &tun)?;
                }
                Event::Transmit { read, admit } => {
                    pump.transmit(now, &mut session.remote)?;
                    can_read |= read;
                    if admit {
                        if let Some(host) = session.host_tun.take() {
                            pump.kernel = Some(host);
                            // The supervisor brings up this interface. A closed
                            // readiness pipe must fail the entire launch.
                            writeln!(io::stdout().lock(), "READY {address}")?;
                        } else {
                            pump.kernel = Some(device::isolated(address)?);
                            println!("READY {} {address}", std::process::id());
                        }
                    }
                }
            }
        }
    }
}

// The encoder can finish a record beyond a slot boundary. Never send
// an early prefix, even if it is already one complete quantum long.
#[cfg(test)]
mod tests {
    use super::*;

    fn pump() -> Pump {
        let samples = PROBES
            .iter()
            .map(|&n| (n, usize::from(n) - 25, 34))
            .collect::<Vec<_>>();
        let controller = Controller::measured(&samples).unwrap();
        Pump {
            controller,
            ingress: Ingress::default(),
            stream: VecDeque::new(),
            packets: VecDeque::new(),
            kernel: None,
            expected: 0,
        }
    }

    #[test]
    fn upload_backpressure_resumes_only_after_the_encoder_makes_space() {
        let mut pump = pump();
        let (tun, peer) = UnixDatagram::pair().unwrap();
        pump.packets = VecDeque::from(vec![vec![0; 1280]; MAX_PACKETS]);
        let poll_workload = |pump: &Pump| {
            let mut fds = [PollFd::new(tun.as_fd(), pump.workload_interest())];
            wait(&mut fds, 0).unwrap();
            fds[0].any().unwrap()
        };
        peer.send(&[7; 20]).unwrap();
        assert!(!poll_workload(&pump));
        pump.issue(0, &tun).unwrap();
        assert_eq!(pump.packets.len(), MAX_PACKETS - 1);
        assert!(poll_workload(&pump));
        let mut buf = [0; 20];
        assert_eq!(tun.recv(&mut buf).unwrap(), 20);
        assert_eq!(buf, [7; 20]);
        assert_eq!(pump.expected, 1280 + FRAMING + 45);
    }

    #[test]
    fn encoder_deadline_requires_the_last_record_and_a_live_channel() {
        let mut pump = pump();
        let q = SLOT_BYTES;
        let (tun, peer) = UnixDatagram::pair().unwrap();
        pump.packets.push_back(vec![0; 1280]);
        pump.issue(0, &tun).unwrap();
        let mut buf = [0; 2048];
        let request = peer.recv(&mut buf).unwrap();
        assert_eq!(request + FRAMING, 45);
        assert_eq!(peer.recv(&mut buf).unwrap(), 1280);
        let span = 45 + 1280 + FRAMING;
        assert_eq!(pump.expected, span);
        let mut wire = vec![];
        pump.stream.resize(q, 1);
        assert!(pump.transmit(14, &mut wire).is_err());
        assert!(wire.is_empty());
        pump.stream.resize(span, 2);
        pump.transmit(14, &mut wire).unwrap();
        assert_eq!(wire, vec![1; q]);
        assert_eq!(pump.stream.len(), span - q);
        pump.issue(14, &tun).unwrap();
        let second = peer.recv(&mut buf).unwrap();
        assert_eq!(second + FRAMING + span - q, q);
        pump.stream.resize(q, 3);
        // Simulate a process suspended past the oldest reply timeout.
        assert!(pump.transmit(1000, &mut wire).is_err());
        assert_eq!(wire.len(), q);
    }
}
