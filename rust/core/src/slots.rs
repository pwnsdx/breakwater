//! The inner data channel is uncompressed P_DATA_V2 with AEAD.
//! A record costs 2 bytes TCP length, 4 opcode/peer id, 4 packet id and 16 tag.
use crate::{
    cadence::{Cadence, MAX_SLOT_BYTES},
    controller::MIN_REQUEST_BYTES,
};
use std::io::{self, ErrorKind};

/// Wire overhead per encrypted record, including the TCP length word.
pub const FRAMING: usize = 26;
const MAGIC: [u8; 16] = [
    0x28, 0x7f, 0x34, 0x6b, 0xd4, 0xef, 0x7a, 0x81, 0x2d, 0x56, 0xb8, 0xd3, 0xaf, 0xc5, 0x45, 0x9c,
];
const REQUEST: u8 = 2;
const LOAD: u8 = 3;

/// Encode the plaintext request whose framed size will be `wire_len`.
/// Use the [`fit`] result for the size and the controller's issued target.
///
/// # Panics
///
/// Panics if the request cannot fit between [`MIN_REQUEST_BYTES`] and
/// [`MAX_SLOT_BYTES`] inclusive or exceeds the supplied storage.
pub fn request(storage: &mut [u8], wire_len: usize, target: u16) -> &[u8] {
    let out = control(storage, wire_len, REQUEST);
    out[17..19].copy_from_slice(&target.to_be_bytes());
    out
}

/// Pad a paid slot with an OCC_MTU_LOAD. The peer consumes the load
/// locally without queuing a reply. Same size range as [`request`].
pub fn padding(storage: &mut [u8], wire_len: usize) -> &[u8] {
    control(storage, wire_len, LOAD)
}

fn control(storage: &mut [u8], wire_len: usize, opcode: u8) -> &mut [u8] {
    assert!((MIN_REQUEST_BYTES..=MAX_SLOT_BYTES.min(storage.len())).contains(&wire_len));
    let out = &mut storage[..wire_len - FRAMING];
    out.fill(0);
    out[..16].copy_from_slice(&MAGIC);
    out[16] = opcode;
    out
}

/// Identify an OCC load in already authenticated plaintext.
pub fn receipt(packet: &[u8]) -> bool {
    packet.starts_with(&MAGIC) && packet.get(16) == Some(&LOAD)
}

/// Check the declared IPv4 header and packet lengths before delivery.
pub fn ipv4(packet: &[u8]) -> bool {
    if packet.len() < 20 || packet[0] >> 4 != 4 {
        return false;
    }
    let header = usize::from(packet[0] & 15) * 4;
    (20..=packet.len()).contains(&header)
        && usize::from(u16::from_be_bytes([packet[2], packet[3]])) == packet.len()
}

/// Return the number of queued IP packets to encode and the wire size to
/// allocate to the preceding request, including its [`FRAMING`].
///
/// An encrypted TCP record may cross a slot boundary. Reserve at least
/// 45 bytes for one return request. If the last IP packet overlaps the
/// boundary, its excess occupies the *next* slot and displaces new input.
/// The full control packet is sent first so it need not wait behind new IP.
pub fn fit(
    carry: usize,
    packets: &std::collections::VecDeque<Vec<u8>>,
) -> io::Result<(usize, usize)> {
    fit_for(Cadence::Reference, carry, packets)
}

/// As [`fit`], using the immutable cadence of this generation.
pub fn fit_for(
    cadence: Cadence,
    carry: usize,
    packets: &std::collections::VecDeque<Vec<u8>>,
) -> io::Result<(usize, usize)> {
    let quantum = cadence.bytes();
    if carry > quantum * 3 {
        return Err(io::Error::new(
            ErrorKind::InvalidData,
            "exit stream lost slot alignment",
        ));
    }
    let mut used = carry;
    let mut count = 0;
    for ip in packets {
        if used >= quantum - MIN_REQUEST_BYTES {
            break;
        }
        used += ip.len() + FRAMING;
        count += 1;
    }
    Ok((count, quantum.saturating_sub(used).max(MIN_REQUEST_BYTES)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::controller::SLOT_BYTES;
    use std::collections::VecDeque;

    #[test]
    fn short_and_spanning_records_use_every_byte_once() {
        let quantum = SLOT_BYTES;
        let mut pending = VecDeque::from([vec![0; 1280], vec![0; 113]]);
        let (n, len) = fit(0, &pending).unwrap();
        assert_eq!((n, len), (1, 45));
        pending.pop_front();
        let spill = 1280 + FRAMING + len - quantum;
        let (n, len) = fit(spill, &pending).unwrap();
        assert_eq!(n, 1);
        assert_eq!(spill + 113 + FRAMING + len, quantum);
        assert_eq!(fit(quantum, &pending).unwrap(), (0, 45));
        assert!(fit(3 * quantum + 1, &pending).is_err());
        assert_eq!(fit(0, &VecDeque::new()).unwrap(), (0, quantum));
        assert!(fit(usize::MAX, &pending).is_err());
    }

    #[test]
    fn ip_and_control_do_not_cross() {
        let mut scratch = [0xff; SLOT_BYTES];
        let bytes = request(&mut scratch, SLOT_BYTES, 937);
        assert_eq!(bytes.len(), SLOT_BYTES - FRAMING);
        assert_eq!(&bytes[17..19], &937u16.to_be_bytes());
        assert!(!ipv4(bytes));
        assert!(!receipt(bytes));
        scratch[16] = LOAD;
        assert!(receipt(&scratch));
        assert!(!receipt(&scratch[..16]));
        let mut ip = [0; 20];
        ip[0] = 0x45;
        ip[3] = 20;
        assert!(ipv4(&ip));
        ip[0] = 0x46;
        assert!(!ipv4(&ip));
    }

    #[test]
    fn one_way_load_has_the_same_wire_size_without_a_request_target() {
        let mut scratch = [0xff; SLOT_BYTES];
        for size in MIN_REQUEST_BYTES..=SLOT_BYTES {
            let bytes = padding(&mut scratch, size);
            assert_eq!(bytes.len() + FRAMING, size);
            assert!(receipt(bytes));
            assert!(!ipv4(bytes));
            assert!(bytes[17..].iter().all(|&b| b == 0));
        }
    }

    #[test]
    fn minimum_request_matches_the_openvpn_occ_wire_format() {
        let mut buf = [0; SLOT_BYTES];
        let request = request(&mut buf, 45, 849);
        assert_eq!(
            request,
            b"\x28\x7f\x34\x6b\xd4\xef\x7a\x81\x2d\x56\xb8\xd3\xaf\xc5\x45\x9c\x02\x03\x51"
        );
        assert!(receipt(
            b"\x28\x7f\x34\x6b\xd4\xef\x7a\x81\x2d\x56\xb8\xd3\xaf\xc5\x45\x9c\x03"
        ));
    }
}
