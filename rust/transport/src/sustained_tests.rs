//! Asymmetric download over an ordered exit stream. A synthetic codec preserves
//! the wire length of every record, including the two-byte TCP length word.
use super::*;
use breakwater_core::controller::EPOCH_SLOTS;
use smoltcp::wire::{IpProtocol, Ipv4Address, Ipv4Packet, TcpPacket, TcpSeqNumber, UdpPacket};

const MTU: usize = 1280;
const MSS: usize = MTU - 40;
const REQUEST: usize = 256;
const PERIODS: usize = 40;
const DATAGRAMS: usize = 2_800;

#[derive(Clone, Copy)]
enum Download {
    GrowingWindow,
    FixedRate,
}

fn record(packet: &[u8]) -> Vec<u8> {
    let mut bytes = vec![0; FRAMING];
    bytes[..2].copy_from_slice(&((packet.len() + FRAMING - 2) as u16).to_be_bytes());
    bytes.extend_from_slice(packet);
    bytes
}

#[derive(Default)]
struct Codec(VecDeque<u8>);
impl Codec {
    fn next(&mut self) -> Option<Vec<u8>> {
        let n = 2 + usize::from(u16::from_be_bytes([*self.0.front()?, *self.0.get(1)?]));
        if self.0.len() < n {
            return None;
        }
        self.0.drain(..FRAMING);
        Some(self.0.drain(..n - FRAMING).collect())
    }
}

// One application connection with window scaling and small independent
// UDP queries. A zero sequence number marks a SYN in this fixture.
fn packet(download: bool, size: usize, stream: Option<(usize, usize)>) -> Vec<u8> {
    let mut bytes = frame(size as u16);
    let mut ip = Ipv4Packet::new_unchecked(&mut bytes[4..]);
    let (a, b) = (
        Ipv4Address::new(10, 0, 0, 2),
        Ipv4Address::new(192, 0, 2, 1),
    );
    let (src, dst) = if download { (b, a) } else { (a, b) };
    ip.set_src_addr(src);
    ip.set_dst_addr(dst);
    ip.set_next_header(if stream.is_none() {
        IpProtocol::Udp
    } else {
        IpProtocol::Tcp
    });
    ip.set_hop_limit(64);
    ip.fill_checksum();
    let ports = |server| {
        if download {
            (server, 49152)
        } else {
            (49152, server)
        }
    };
    if let Some((seq, ack)) = stream {
        let syn = seq == 0;
        let mut tcp = TcpPacket::new_unchecked(ip.payload_mut());
        let (source, dest) = ports(443);
        tcp.set_src_port(source);
        tcp.set_dst_port(dest);
        tcp.set_syn(syn);
        tcp.set_ack(ack != 0);
        tcp.set_seq_number(TcpSeqNumber(seq as i32));
        tcp.set_ack_number(TcpSeqNumber(ack as i32));
        tcp.set_header_len(if syn { 24 } else { 20 });
        if syn {
            tcp.options_mut().copy_from_slice(&[3, 3, 3, 0]);
        }
        tcp.set_window_len(u16::MAX);
        tcp.fill_checksum(&src.into(), &dst.into());
    } else {
        let mut udp = UdpPacket::new_unchecked(ip.payload_mut());
        let (src, dst) = ports(if matches!(size, 64 | 180) { 53 } else { 4900 });
        udp.set_src_port(src);
        udp.set_dst_port(dst);
        udp.set_len((size - 20) as u16);
    }
    bytes
}

#[derive(Default)]
struct Sender {
    sent: usize,
    scale: u8,
    streaming: bool,
}

impl Sender {
    fn request(&mut self, p: &[u8], mut answer: impl FnMut(&[u8])) {
        if receipt(p) {
            return;
        }
        if !ipv4(p) {
            assert_eq!(p[16], 2);
            return answer(&load(usize::from(u16::from_be_bytes([p[17], p[18]]))));
        }
        let ip = Ipv4Packet::new_checked(p).unwrap();
        assert!(ip.verify_checksum());
        if ip.next_header() == IpProtocol::Udp {
            if UdpPacket::new_checked(ip.payload()).unwrap().dst_port() == 4900 {
                self.streaming = true;
                return;
            }
            return answer(&packet(true, 180, None)[4..]);
        }
        let tcp = TcpPacket::new_checked(ip.payload()).unwrap();
        assert!(tcp.verify_checksum(&ip.src_addr().into(), &ip.dst_addr().into()));
        if tcp.syn() {
            self.scale = tcp.options_summary().unwrap().window_scale.unwrap_or(0);
            return answer(&packet(true, 44, Some((0, 1)))[4..]);
        }
        // Model an initial ten-segment flight, increasing it by one for
        // each four acknowledged segments, up to 128 or the advertised limit.
        let acked = (tcp.ack_number().0 as usize - 1) / MSS;
        let allowed = (usize::from(tcp.window_len()) << self.scale) / MSS;
        let flight = (10 + acked / 4).min(128).min(allowed);

        while self.sent < acked + flight {
            let frame = packet(true, MTU, Some((1 + self.sent * MSS, 1 + REQUEST)));
            answer(&frame[4..]);
            self.sent += 1;
        }
    }

    fn send_slot(&mut self, writes: usize, upload: &mut Codec, mut answer: impl FnMut(&[u8])) {
        while let Some(p) = upload.next() {
            self.request(&p, &mut answer);
        }
        // One finite request starts a steady flow of two full-size
        // datagrams per three slots, independent of application ACKs.
        if self.streaming && self.sent < DATAGRAMS && !writes.is_multiple_of(3) {
            let mut datagram = packet(true, MTU, None);
            datagram[32..36].copy_from_slice(&(self.sent as u32).to_be_bytes());
            answer(&datagram[4..]);
            self.sent += 1;
        }
    }
}

#[derive(Default)]
struct Downlink {
    delayed: VecDeque<(u64, Vec<u8>)>,
    buffered: VecDeque<u8>,
    codec: Codec,
    consumed: usize,
}

impl Downlink {
    fn grant(&mut self, shape: &mut Shaper, t: u64) {
        while self.delayed.front().is_some_and(|(at, _)| *at <= t) {
            self.buffered.extend(self.delayed.pop_front().unwrap().1);
        }
        if !shape.grant || self.buffered.is_empty() {
            return;
        }
        shape.grant = false;
        let cadence = shape.controller.cadence();
        let n = cadence.bytes().min(self.buffered.len());
        self.consumed += n;
        let bytes = self.buffered.drain(..n).collect::<Vec<_>>();
        self.codec.0.extend(shape.ingress.consume(&bytes));
        if shape.admitted && shape.controller.read_ahead() {
            let ahead = shape
                .ingress
                .preview_limit(&shape.controller)
                .min(self.buffered.len());
            self.codec.0.extend(
                shape
                    .ingress
                    .preview(&self.buffered.make_contiguous()[..ahead]),
            );
        }
        shape.ingress.settle(&mut shape.controller, t).unwrap();
    }
}

fn exercise(mode: Download, rtt: u64, cadence: Cadence) {
    let (tun, engine) = datagrams();
    let (app, system) = datagrams();
    let mut shape = calibrate_for(cadence, rtt, 0).unwrap();
    let interval = shape.controller.interval_ms();
    let mut upload = Codec::default();
    let mut down = Downlink::default();
    let mut requests = VecDeque::new();
    // Retain application writes on the device side when the relay stops
    // sampling the socket at its packet limit.
    let mut device = VecDeque::<Vec<u8>>::new();
    let mut sender = Sender::default();
    let (mut writes, mut replies, mut data, mut slowest) = (0, 0, 0, 0);
    let prefill = shape.controller.prefill();
    let mut last_write = 0;
    while writes < prefill + PERIODS * EPOCH_SLOTS {
        let t = shape.schedule.deadline();
        let now = shape.start + t;
        let mut wrote = false;
        while shape.packets.len() < MAX_PENDING {
            let Some(frame) = device.pop_front() else {
                break;
            };
            shape.queue(Framing::Darwin, &frame).unwrap();
        }
        shape
            .tick(now, tun.as_raw_fd(), |slot| {
                assert_eq!(slot.len(), cadence.bytes());
                if writes >= prefill {
                    assert_eq!(t - last_write, interval);
                }
                last_write = t;
                writes += 1;
                wrote = true;
                upload.0.extend(slot);
                Ok(())
            })
            .unwrap_or_else(|_| {
                panic!(
                    "at {t} ms, {data} segments, {replies} DNS replies, worst {slowest} ms: {:?}",
                    shape.controller.fault()
                )
            });
        let mut buf = [0; 1600];
        while let Some(n) = receive(engine.as_raw_fd(), &mut buf).unwrap() {
            shape.stream.extend(record(&buf[..n]));
        }
        if !wrote {
            continue;
        }
        sender.send_slot(writes, &mut upload, |plain| {
            down.delayed.push_back((t + rtt, record(plain)))
        });
        down.grant(&mut shape, t);
        while let Some(p) = down.codec.next() {
            let mut raw = vec![0; 4];
            raw.extend(&p);
            shape
                .observe(now, Framing::Darwin, app.as_raw_fd(), &mut raw)
                .unwrap_or_else(|_| {
                    panic!("at {t} ms, {data} segments: {:?}", shape.controller.fault())
                });
            let delivery = receive(system.as_raw_fd(), &mut buf).unwrap();
            if receipt(&p) {
                assert_eq!(delivery, None);
                continue;
            }
            let n = delivery.unwrap();
            let ip = Framing::Darwin.packet(&buf[..n]).unwrap();
            if cadence == Cadence::Responsive && p[9] == 6 {
                // Only the receive window and its checksum may change.
                assert_eq!(ip[..34], p[..34]);
                assert_eq!(ip[38..], p[38..]);
                let delivered = Ipv4Packet::new_checked(ip).unwrap();
                let tcp = TcpPacket::new_checked(delivered.payload()).unwrap();
                assert!(
                    tcp.verify_checksum(&delivered.src_addr().into(), &delivered.dst_addr().into())
                );
                assert_eq!(tcp.window_len(), if tcp.syn() { 4096 } else { 3072 });
            } else {
                assert_eq!(ip, p);
            }
            match ip.len() {
                44 => device.push_back(packet(false, 40 + REQUEST, Some((1, 1)))),
                MTU if matches!(mode, Download::FixedRate) => {
                    assert_eq!(&ip[28..32], &(data as u32).to_be_bytes());
                    data += 1;
                }
                MTU => {
                    let segment = TcpPacket::new_checked(&ip[20..]).unwrap();
                    assert_eq!(segment.seq_number().0 as usize, 1 + data * MSS);
                    data += 1;
                    if data.is_multiple_of(2) {
                        let ack = packet(false, 40, Some((1 + REQUEST, 1 + data * MSS)));
                        device.push_back(ack);
                    }
                }
                180 => {
                    replies += 1;
                    slowest = slowest.max(t - requests.pop_front().unwrap());
                }
                _ => panic!("unexpected application packet"),
            }
        }
        if shape.admitted {
            let since = writes - prefill;
            if since == 60 {
                let start = match mode {
                    Download::GrowingWindow => packet(false, 44, Some((0, 0))),
                    Download::FixedRate => packet(false, 96, None),
                };
                device.push_back(start);
            }
            // Repeat one query per period, with a burst of four every fifth period.
            if since.is_multiple_of(EPOCH_SLOTS) && since / EPOCH_SLOTS < PERIODS {
                let spike = since > 0 && since.is_multiple_of(5 * EPOCH_SLOTS);
                for _ in 0..if spike { 4 } else { 1 } {
                    requests.push_back(t);
                    device.push_back(packet(false, 64, None));
                }
            }
        }
    }
    eprintln!("rtt={rtt}ms, data={data}, queries={replies}, slowest={slowest}ms");
    // Include prefill only in the upper bound. An implementation which
    // simply stops filling the return link cannot pass these workloads.
    let steady = PERIODS * EPOCH_SLOTS * cadence.bytes();
    assert!(down.consumed >= steady * 99 / 100);
    let warm_reads = match cadence {
        Cadence::Reference => prefill.div_ceil(2),
        Cadence::Responsive => 4,
    };
    assert!(down.consumed <= steady + warm_reads * cadence.bytes());
    match mode {
        Download::GrowingWindow => assert!(data > 3000),
        Download::FixedRate => assert_eq!(data, DATAGRAMS),
    }
    assert!(requests.is_empty());
    assert_eq!(replies, PERIODS + 3 * ((PERIODS - 1) / 5));
    assert!(slowest < 2_000, "slowest small request took {slowest} ms");
}

#[test]
fn sustained_download_and_small_requests_share_one_clock() {
    for rtt in [35, 160, 320] {
        exercise(Download::GrowingWindow, rtt, Cadence::Reference);
    }
}

#[test]
fn sustained_datagrams_can_fill_the_return_path_without_mandatory_extra_cover() {
    // At 871 wire bytes per slot the data fit the read budget, but a
    // further 128 bytes of mandatory replies per slot would not.
    for rtt in [35, 160, 320] {
        exercise(Download::FixedRate, rtt, Cadence::Reference);
    }
}

#[test]
fn responsive_downloads_and_datagrams_keep_their_grants_across_all_clocks() {
    for rtt in [
        1, 35, 72, 73, 96, 97, 120, 121, 148, 149, 174, 175, 200, 201, 239, 240, 278, 279, 330,
        331, 334,
    ] {
        for mode in [Download::GrowingWindow, Download::FixedRate] {
            exercise(mode, rtt, Cadence::Responsive);
        }
    }
}
