//! Portable Economy traffic scheduling. The caller supplies authenticated
//! observations, a monotonic millisecond clock and all network I/O.
//!
//! 1. Collect [calibration replies](controller::PROBES) and construct one
//!    [controller](controller::Controller::measured) per connection.
//! 2. Drive a [schedule](schedule::Schedule) with the same clock. Prepare a
//!    [slot](slots::fit) when requested and transmit only at write events.
//! 3. Report authenticated replies in order. Discard the connection on any
//!    controller fault or failed transmission.
#![forbid(unsafe_code)]

pub mod cadence;
pub mod controller;
pub mod schedule;
pub mod slots;

#[cfg(any(test, feature = "test-vectors"))]
pub mod test_vectors;
