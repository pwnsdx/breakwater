//! One accounting path for buffered return records. The default userspace
//! adapter owns a TCP socket over a packet tunnel. Linux launchers can opt
//! into the kernel TCP adapter independently.
#![cfg(unix)]
#[cfg(all(target_os = "linux", feature = "arrival-preview"))]
pub mod arrival;
pub mod ingress;
#[cfg(feature = "userspace")]
mod userspace;
#[cfg(feature = "userspace")]
pub use userspace::*;
