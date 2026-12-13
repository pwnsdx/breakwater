//! Backpressure on the private stream into the authenticating decoder.
//! This is not a second receive window. Hold only the unsent tail of one
//! read (plus its preview), never a second grant or a second copy on success.
use super::{Cadence, Fault, RawFd, Result, received};
use std::collections::VecDeque;

pub(super) struct Decoder {
    pending: VecDeque<u8>,
    capacity: usize,
}

fn write(fd: RawFd, bytes: &[u8]) -> Result<usize> {
    // SAFETY: send borrows the live slice for this nonblocking call only.
    let n = unsafe { libc::send(fd, bytes.as_ptr().cast(), bytes.len(), libc::MSG_DONTWAIT) };
    Ok(received(n)?.unwrap_or(0))
}

impl Decoder {
    pub(super) fn new(cadence: Cadence) -> Self {
        Self {
            pending: VecDeque::new(),
            // The handshake may read the entire TCP window. After admission
            // the maximum input is one quantum plus the non-consuming preview.
            capacity: cadence.receive_slots() * cadence.bytes(),
        }
    }

    pub(super) fn capacity(&self) -> usize {
        self.capacity
    }

    pub(super) fn waiting(&self) -> bool {
        !self.pending.is_empty()
    }

    pub(super) fn push(&mut self, fd: RawFd, bytes: &[u8]) -> Result<()> {
        if bytes.is_empty() || bytes.len() > self.capacity - self.pending.len() {
            return Err(Fault);
        }
        let offset = if self.waiting() { 0 } else { write(fd, bytes)? };
        self.pending.extend(&bytes[offset..]);
        Ok(())
    }

    pub(super) fn flush(&mut self, fd: RawFd) -> Result<bool> {
        if self.waiting() {
            let n = write(fd, self.pending.make_contiguous())?;
            self.pending.drain(..n);
        }
        Ok(!self.waiting())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::{fd::AsRawFd, unix::net::UnixStream};

    #[test]
    fn full_local_stream_retains_one_bounded_suffix_in_order() {
        let (codec, local) = UnixStream::pair().unwrap();
        codec.set_nonblocking(true).unwrap();
        local.set_nonblocking(true).unwrap();
        let fd = codec.as_raw_fd();
        let mut decoder = Decoder::new(Cadence::Responsive);
        let mut filled = 0;
        let mut buf = [0; 4096];
        loop {
            let n = write(fd, &buf).unwrap();
            if n == 0 {
                break;
            }
            filled += n;
            assert!(filled < 16 * 1024 * 1024);
        }
        let q = Cadence::Responsive.bytes();
        let extra = Cadence::Responsive.preview_bytes();
        let expected = [vec![0; filled], vec![7; q], vec![19; extra]].concat();
        decoder.push(fd, &[7; 1152]).unwrap();
        decoder.push(fd, &vec![19; extra]).unwrap();
        assert!(!decoder.flush(fd).unwrap());
        assert_eq!(decoder.pending.len(), q + extra);
        assert!(decoder.push(fd, &vec![0; decoder.capacity()]).is_err());
        let mut seen = Vec::new();
        for _ in 0..64 {
            while let Some(n) = super::super::receive(local.as_raw_fd(), &mut buf).unwrap() {
                seen.extend_from_slice(&buf[..n]);
            }
            if !decoder.waiting() {
                break;
            }
            decoder.flush(fd).unwrap();
        }
        assert!(!decoder.waiting());
        assert_eq!(seen.len(), expected.len());
        assert_eq!(seen, expected);
    }
}
