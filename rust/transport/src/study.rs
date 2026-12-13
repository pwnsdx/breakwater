//! Virtual IP link. Only timing and signed packet sizes reach observers.
//! Codec model preserves lengths and ordering, with no crypto or live endpoints.
use super::*;
use breakwater_core::cadence::MAX_PREVIEW_BYTES;
use smoltcp::wire::{IpProtocol, Ipv4Address, Ipv4Packet, UdpPacket};
use std::io::Write;
use std::os::unix::io::AsRawFd;

#[derive(Default)]
struct Stream(VecDeque<u8>);
impl Stream {
    fn push(&mut self, p: &[u8]) {
        let n = FRAMING + p.len();
        self.0.extend(((n - 2) as u16).to_be_bytes());
        self.0.extend([0; FRAMING - 2]);
        self.0.extend(p);
    }
    fn next(&mut self) -> Option<Vec<u8>> {
        let n = 2 + usize::from(u16::from_be_bytes([*self.0.front()?, *self.0.get(1)?]));
        if self.0.len() < n {
            return None;
        }
        self.0.drain(..FRAMING);
        Some(self.0.drain(..n - FRAMING).collect())
    }
}
fn app(bytes: usize, at: u64, down: bool) -> Vec<u8> {
    let mut p = frame((bytes + 28) as u16);
    let endpoints = [
        Ipv4Address::new(192, 0, 2, 55),
        Ipv4Address::new(198, 51, 100, 8),
    ];
    let src = endpoints[usize::from(down)];
    let dst = endpoints[usize::from(!down)];
    let mut ip = Ipv4Packet::new_unchecked(&mut p[4..]);
    ip.set_src_addr(src);
    ip.set_dst_addr(dst);
    ip.set_next_header(IpProtocol::Udp);
    ip.set_hop_limit(64);
    ip.fill_checksum();
    let mut udp = UdpPacket::new_unchecked(ip.payload_mut());
    udp.set_src_port(if down { 4000 } else { 42_000 });
    udp.set_dst_port(if down { 42_000 } else { 4000 });
    udp.set_len((bytes + 8) as u16);
    udp.payload_mut()[..8].copy_from_slice(&at.to_be_bytes());
    udp.fill_checksum(&src.into(), &dst.into());
    p
}
fn latency(p: &[u8], now: u64) -> u64 {
    now - u64::from_be_bytes(p[28..36].try_into().unwrap())
}
struct Path {
    flight: VecDeque<(u64, Vec<u8>)>,
    side: u64,
    seed: u64,
    typical: u64,
    peer_fd: RawFd,
}
impl Path {
    fn collect(&mut self, t: u64, mut observe: impl FnMut(usize, u64)) {
        let mut raw = [0; 1600];
        while let Some(n) = receive(self.peer_fd, &mut raw).unwrap() {
            let ip = raw[4..n].to_vec();
            // Jitter is a deterministic function of time and block, independent
            // of the number of packets for this arm. Preserve FIFO delivery.
            let mut x = (t + self.seed * 177 + self.side * 395).wrapping_mul(0x9E3779B97F4A7C15);
            x ^= x >> 31;
            let arrival = (t + self.typical + x % 4).max(self.flight.back().map_or(0, |f| f.0));
            observe(ip.len(), arrival);
            self.flight.push_back((arrival, ip));
        }
    }
    fn deliver(&mut self, t: u64, to: &mut Link) -> Result<()> {
        while self.flight.front().is_some_and(|(due, _)| *due <= t) {
            to.accept(
                Instant::from_millis(t as i64),
                self.peer_fd,
                &self.flight.pop_front().unwrap().1,
            )?;
        }
        Ok(())
    }
}
fn run(
    block: u64,
    one_way: u64,
    events: &mut VecDeque<(u64, i32)>,
    cadence: Cadence,
    out: &mut String,
) -> Result<()> {
    // Use the upper round trip for all six authenticated calibration
    // samples. Initial setup and real path discovery are outside this model.
    let rtt = 2 * one_way + 6;
    let quantum = cadence.bytes();
    let total = events.len();
    let mut c = Link::with_cadence(
        "10.0.0.2".parse().unwrap(),
        "192.0.2.1:443".parse().unwrap(),
        1000 + block,
        cadence,
    )?;
    let mut p = c.reverse();
    let (a1, b1) = datagrams();
    let (entry, exit) = (a1.as_raw_fd(), b1.as_raw_fd());
    let mut up = Path {
        flight: VecDeque::new(),
        side: 0,
        seed: block,
        typical: one_way,
        peer_fd: exit,
    };
    let mut down = Path {
        flight: VecDeque::new(),
        side: 1,
        seed: block,
        typical: one_way,
        peer_fd: entry,
    };
    let (a, b) = datagrams();
    let (tun, engine) = (a.as_raw_fd(), b.as_raw_fd());
    c.poll(Instant::ZERO, entry, None)?;
    let mut initial = [0; 1600];
    for fd in [exit, entry, exit] {
        let receiver = if fd == exit { &mut p } else { &mut c };
        let n = receive(fd, &mut initial)?.ok_or(Fault)?;
        receiver.accept(Instant::ZERO, fd, &initial[4..n])?;
    }
    let mut shape = calibrate_for(cadence, rtt, 0)?;
    // The local fixture injects the six decoded answers directly. Charge
    // their encrypted length plus a modeled 2 KiB control exchange to the
    // read cursor. None of those bytes may prove queued cover.
    let handshake = 2048 + cadence.probes().map(usize::from).iter().sum::<usize>();
    let mut framing = vec![0; handshake];
    framing[..2].copy_from_slice(&((handshake - 2) as u16).to_be_bytes());
    shape.ingress.handshake(&framing);
    let period = shape.controller.interval_ms();
    out.push_str(&format!("C {quantum} {period}\n"));
    let start = 1800 + (block * 37) % 109;
    let end = start + 10800;
    let mut reading = Stream::default();
    let mut uploaded = Stream::default();
    let mut queue = Stream::default();
    let mut buf = [0u8; MAX_PREVIEW_BYTES + 100];
    let mut expected_up = VecDeque::new();
    let mut expected_down = VecDeque::new();
    let mut last = None;
    let mut n_app = 0;
    for t in 0..end + 2000 {
        let now = Instant::from_millis(t as i64);
        up.deliver(t, &mut p)?;
        down.deliver(t, &mut c)?;
        let n = p.read(&mut buf)?;
        uploaded.0.extend(&buf[..n]);
        while let Some(plain) = uploaded.next() {
            if ipv4(&plain) {
                assert_eq!(expected_up.pop_front().unwrap(), plain);
                out.push_str(&format!("D {} -{}\n", t - start, latency(&plain, t)));
                n_app += 1;
            } else if !receipt(&plain) {
                assert_eq!(plain[16], 2);
                let target = u16::from_be_bytes([plain[17], plain[18]]);
                queue.push(&load(target as usize));
            }
        }
        while events.front().is_some_and(|(at, _)| at + start <= t) {
            let (_, n) = events.pop_front().unwrap();
            let pkt = app(n.unsigned_abs() as usize, t, n > 0);
            if n > 0 {
                expected_down.push_back(pkt[4..].to_vec());
                queue.push(&pkt[4..]);
            } else {
                expected_up.push_back(pkt[4..].to_vec());
                shape.queue(Framing::Darwin, &pkt)?;
            }
        }
        if !queue.0.is_empty() {
            let room = p.space().min(queue.0.len());
            if room > 0 {
                p.write(&queue.0.make_contiguous()[..room])?;
                queue.0.drain(..room);
            }
        }
        loop {
            if t >= shape.schedule.deadline() {
                let admitted = shape.admitted;
                let ready = c.ready_for_slot(&shape.controller);
                shape.tick_ready(t + shape.start, tun, ready, |slot| {
                    assert_eq!(slot.len(), quantum);
                    if let Some(prev) = last
                        && admitted
                    {
                        assert_eq!(t - prev, period);
                    }
                    last = Some(t);
                    c.write(slot)
                })?;
                while let Some(n) = receive(engine, &mut buf)? {
                    // Encode uplink into the exact framed byte stream.
                    let mut rec = Stream::default();
                    rec.push(&buf[..n]);
                    shape.stream.extend(rec.0);
                }
            }
            c.poll(now, entry, None)?;
            if shape.grant {
                let n = c.read(&mut buf[..quantum])?;
                if n > 0 {
                    shape.grant = false;
                    reading.0.extend(shape.ingress.consume(&buf[..n]));
                    if shape.controller.read_ahead() && shape.admitted {
                        let n =
                            c.peek(&mut buf[..shape.ingress.preview_limit(&shape.controller)])?;
                        reading.0.extend(shape.ingress.preview(&buf[..n]));
                    }
                    shape
                        .ingress
                        .settle(&mut shape.controller, t)
                        .map_err(|_| Fault)?;
                    while let Some(plain) = reading.next() {
                        let mut raw = vec![0; 4];
                        raw.extend(&plain);
                        shape.observe(t + shape.start, Framing::Darwin, -1, &mut raw)?;
                        if ipv4(&plain) {
                            assert_eq!(expected_down.pop_front().unwrap(), plain);
                            out.push_str(&format!("D {} {}\n", t - start, latency(&plain, t)));
                            n_app += 1;
                        }
                    }
                }
            }
            if shape.schedule.deadline() > t {
                break;
            }
        }
        p.poll(now, exit, None)?;
        up.collect(t, |len, _| {
            if (start..end).contains(&t) {
                out.push_str(&format!("P {} -{}\n", t - start, len));
            }
        });
        down.collect(t, |len, arrival| {
            if (start..end).contains(&arrival) {
                out.push_str(&format!("P {} {}\n", arrival - start, len));
            }
        });
        if t >= end && n_app == total {
            break;
        }
    }
    if n_app != total || !events.is_empty() || !expected_up.is_empty() || !expected_down.is_empty()
    {
        return Err(Fault);
    }
    Ok(())
}
#[test]
#[ignore = "run python3 research/responsive/replay.py from the repository root"]
fn study_paths() {
    let base = std::env::var("BREAKWATER_STUDY").unwrap();
    let input = std::fs::read_to_string(format!("{base}/plans")).unwrap();
    for (name, cadence) in [
        ("reference", Cadence::Reference),
        ("responsive", Cadence::Responsive),
    ] {
        let mut f =
            std::io::BufWriter::new(std::fs::File::create(format!("{base}/{name}.txt")).unwrap());
        for line in input.lines() {
            let mut ns = line.split_whitespace().map(|n| n.parse::<i32>().unwrap());
            let k = ns.next().unwrap();
            let remote = ns.next().unwrap();
            let mut events = VecDeque::new();
            while let Some(t) = ns.next() {
                events.push_back((t as u64, ns.next().unwrap()));
            }
            let mut out = String::new();
            let r = run(k as u64, remote as u64, &mut events, cadence, &mut out);
            writeln!(f, "B {k} {}\n{}", u8::from(r.is_ok()), out.trim_end()).unwrap();
        }
        f.flush().unwrap();
    }
}
