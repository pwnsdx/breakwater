//! Optional edge notification for an admitted, five-slot connection.
//! A socket with peeked bytes is always level-readable. Poll an edge queue
//! instead, without changing receive-buffer or TCP low-water settings.
use crate::ingress::Ingress;
use nix::sys::epoll::{Epoll, EpollCreateFlags, EpollEvent, EpollFlags, EpollTimeout};
use std::io;
use std::net::TcpStream;
use std::os::fd::{AsFd, BorrowedFd};

pub struct Arrival {
    edge: Epoll,
    armed: bool,
    grants: usize,
    attempts: usize,
    advanced: usize,
    bytes: usize,
}

impl Arrival {
    pub fn new(remote: &TcpStream) -> io::Result<Self> {
        let edge = Epoll::new(EpollCreateFlags::EPOLL_CLOEXEC)?;
        let flags = EpollFlags::EPOLLIN | EpollFlags::EPOLLET;
        edge.add(remote, EpollEvent::new(flags, 0))?;
        Ok(Self {
            edge,
            armed: false,
            grants: 0,
            attempts: 0,
            advanced: 0,
            bytes: 0,
        })
    }

    pub fn descriptor(&self) -> Option<BorrowedFd<'_>> {
        self.armed.then(|| self.edge.0.as_fd())
    }

    fn notification(&self) -> io::Result<bool> {
        let mut events = [EpollEvent::empty()];
        Ok(self.edge.wait(&mut events, EpollTimeout::ZERO)? != 0)
    }

    pub fn before_read(&mut self) -> io::Result<()> {
        self.armed = false;
        // Drop the edge that led to the ordinary read. A concurrent arrival
        // can leave a stale edge, costing at most one unsuccessful peek.
        self.notification()?;
        Ok(())
    }

    pub fn after_read(&mut self, ingress: &Ingress) {
        self.armed = ingress.room();
        self.grants += 1;
        if self.grants == 160 {
            // A single aggregate diagnostic for the experimental build.
            eprintln!(
                "Arrival preview through 160 grants: {} attempts, {} advances, {} bytes",
                self.attempts, self.advanced, self.bytes
            );
        }
    }

    pub fn ready(
        &mut self,
        ingress: &mut Ingress,
        remote: &TcpStream,
        codec: &TcpStream,
        buf: &mut [u8],
    ) -> io::Result<()> {
        if !std::mem::take(&mut self.armed) || !self.notification()? {
            return Ok(());
        }
        self.attempts += 1;
        let n = ingress.on_arrival(remote, codec, buf)?;
        self.advanced += usize::from(n != 0);
        self.bytes += n;
        Ok(())
    }
}
