//! A single TCP client on the entry tunnel's IP link. There is deliberately no
//! system `connect()`, DNS lookup, IP forwarding or default physical interface.
use super::{AF_INET, Fault, Framing, Result, send};
use breakwater_core::controller::{MAX_RESERVE, SLOT_BYTES};
use smoltcp::{
    iface::{Config, Interface, SocketHandle, SocketSet},
    phy::{Device, DeviceCapabilities, Medium, RxToken, TxToken},
    socket::tcp::{Socket, SocketBuffer, State},
    time::{Duration, Instant},
    wire::{HardwareAddress, IpCidr},
};
use std::net::{Ipv4Addr, SocketAddrV4};
use std::os::fd::RawFd;

const MTU: usize = SLOT_BYTES + 40;

struct Wire<'a> {
    incoming: Option<&'a [u8]>,
    output: RawFd,
    framing: Framing,
    failed: bool,
}

struct Rx<'a>(&'a [u8]);
struct Tx<'a>(RawFd, &'a mut bool, Framing);

impl RxToken for Rx<'_> {
    fn consume<R, F: FnOnce(&[u8]) -> R>(self, f: F) -> R {
        f(self.0)
    }
}

impl TxToken for Tx<'_> {
    fn consume<R, F: FnOnce(&mut [u8]) -> R>(self, len: usize, f: F) -> R {
        let mut frame = [0; MTU + 4];
        frame[..4].copy_from_slice(&AF_INET.to_be_bytes());
        let result = f(&mut frame[4..][..len]);
        *self.1 |= send(self.0, &frame[self.2.offset()..len + 4]).is_err();
        result
    }
}

impl Device for Wire<'_> {
    type RxToken<'a>
        = Rx<'a>
    where
        Self: 'a;
    type TxToken<'a>
        = Tx<'a>
    where
        Self: 'a;

    fn receive(&mut self, _: Instant) -> Option<(Rx<'_>, Tx<'_>)> {
        Some((
            Rx(self.incoming.take()?),
            Tx(self.output, &mut self.failed, self.framing),
        ))
    }

    fn transmit(&mut self, _: Instant) -> Option<Tx<'_>> {
        (!self.failed).then_some(Tx(self.output, &mut self.failed, self.framing))
    }

    fn capabilities(&self) -> DeviceCapabilities {
        let mut caps = DeviceCapabilities::default();
        caps.medium = Medium::Ip;
        caps.max_transmission_unit = MTU;
        caps
    }
}

pub struct Link {
    pub(super) framing: Framing,
    interface: Interface,
    sockets: SocketSet<'static>,
    handle: SocketHandle,
    local: SocketAddrV4,
    peer: SocketAddrV4,
}

impl Link {
    pub fn new(local: Ipv4Addr, peer: SocketAddrV4, seed: u64) -> Result<Self> {
        // smoltcp fixes the receive capacity before the SYN. Calibration
        // happens inside this stream, so allow for the longest supported
        // flight plus window updates. The read clock still grants one slot.
        Self::with_buffers(local, peer, seed, SLOT_BYTES * MAX_RESERVE, SLOT_BYTES * 24)
    }

    fn with_buffers(
        local: Ipv4Addr,
        peer: SocketAddrV4,
        seed: u64,
        receive: usize,
        transmit: usize,
    ) -> Result<Self> {
        if peer.port() == 0
            || peer.ip().is_unspecified()
            || peer.ip().is_broadcast()
            || peer.ip().is_multicast()
            || local.is_unspecified()
            || local.is_broadcast()
            || local.is_multicast()
            || local == *peer.ip()
        {
            return Err(Fault);
        }
        let mut config = Config::new(HardwareAddress::Ip);
        config.random_seed = seed;
        let mut wire = Wire {
            incoming: None,
            output: -1,
            framing: Framing::Darwin,
            failed: false,
        };
        let mut interface = Interface::new(config, &mut wire, Instant::ZERO);
        interface.update_ip_addrs(|ips| {
            let _ = ips.push(IpCidr::new(local.into(), 32));
        });
        // Medium::Ip is point-to-point, so this route needs no ARP.
        interface
            .routes_mut()
            .add_default_ipv4_route(*peer.ip())
            .map_err(|_| Fault)?;
        let mut sockets = SocketSet::new(vec![]);
        let mut socket = Socket::new(
            SocketBuffer::new(vec![0; receive]),
            SocketBuffer::new(vec![0; transmit]),
        );
        socket.set_ack_delay(None);
        socket.set_nagle_enabled(false);
        socket.set_timeout(Some(Duration::from_secs(15)));
        let port = 49_152 + u16::try_from(seed % 16_384).map_err(|_| Fault)?;
        socket
            .connect(
                interface.context(),
                (*peer.ip(), peer.port()),
                (local, port),
            )
            .map_err(|_| Fault)?;
        let handle = sockets.add(socket);
        Ok(Self {
            framing: Framing::Darwin,
            interface,
            sockets,
            handle,
            local: SocketAddrV4::new(local, port),
            peer,
        })
    }

    // Drop unrelated IP before the stack could answer it (e.g. with a reset).
    fn matches(&self, ip: &[u8]) -> bool {
        if !breakwater_core::slots::ipv4(ip) || ip[9] != 6 || (ip[6] & 0x3f) != 0 || ip[7] != 0 {
            return false;
        }
        let offset = usize::from(ip[0] & 15) * 4;
        ip[12..16] == self.peer.ip().octets()
            && ip[16..20] == self.local.ip().octets()
            && ip.get(offset..offset + 2) == Some(self.peer.port().to_be_bytes().as_slice())
            && ip.get(offset + 2..offset + 4) == Some(self.local.port().to_be_bytes().as_slice())
    }

    pub fn poll(&mut self, now: Instant, fd: RawFd, ip: Option<&[u8]>) -> Result<()> {
        let mut wire = Wire {
            incoming: ip.filter(|p| self.matches(p)),
            output: fd,
            framing: self.framing,
            failed: false,
        };
        self.interface.poll(now, &mut wire, &mut self.sockets);
        if wire.failed || !matches!(self.socket().state(), State::SynSent | State::Established) {
            return Err(Fault);
        }
        Ok(())
    }

    fn socket(&mut self) -> &mut Socket<'static> {
        self.sockets.get_mut(self.handle)
    }

    pub fn delay(&mut self, now: Instant) -> u64 {
        self.interface
            .poll_delay(now, &self.sockets)
            .map_or(50, |duration| duration.total_millis())
    }

    pub fn space(&mut self) -> usize {
        let socket = self.socket();
        if socket.may_send() {
            socket.send_capacity() - socket.send_queue()
        } else {
            0
        }
    }

    pub fn write(&mut self, bytes: &[u8]) -> Result<()> {
        if self.space() < bytes.len() || self.socket().send_slice(bytes) != Ok(bytes.len()) {
            return Err(Fault);
        }
        Ok(())
    }

    pub(super) fn peek(&mut self, out: &mut [u8]) -> Result<usize> {
        self.socket().peek_slice(out).map_err(|_| Fault)
    }
    pub fn read(&mut self, out: &mut [u8]) -> Result<usize> {
        let socket = self.socket();
        if socket.can_recv() {
            socket.recv_slice(out).map_err(|_| Fault)
        } else {
            Ok(0)
        }
    }
}

#[cfg(any(test, feature = "test-peer"))]
impl Link {
    #[cfg(test)]
    pub fn reverse(&self) -> Self {
        Self::listen(self.peer, self.local)
    }

    pub fn listen(local: SocketAddrV4, remote: SocketAddrV4) -> Self {
        // A test server should not mirror a small client window. Otherwise
        // upload stalls can mask a regression in the client's return path.
        let mut peer = Self::with_buffers(*local.ip(), remote, 77, 60 * 1024, 60 * 1024).unwrap();
        peer.local = local;
        peer.socket().abort();
        peer.socket().listen(local.port()).unwrap();
        peer
    }

    #[cfg(feature = "test-peer")]
    pub fn awaiting_ack(&mut self) -> bool {
        self.socket().state() == State::SynReceived
    }

    pub fn accept(&mut self, now: Instant, fd: RawFd, ip: &[u8]) -> Result<()> {
        assert!(self.matches(ip));
        let mut wire = Wire {
            incoming: Some(ip),
            output: fd,
            framing: self.framing,
            failed: false,
        };
        self.interface.poll(now, &mut wire, &mut self.sockets);
        (!wire.failed).then_some(()).ok_or(Fault)
    }
}
