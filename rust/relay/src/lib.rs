//! Shared Linux data path for a separate, authenticated OpenVPN TCP exit.
//!
//! The application supplies a trusted [Provider]. The library checks executable
//! paths, binds the exit to the specified entry, authenticates the local codec,
//! calibrates, and drives the portable Economy controller. It never manages the
//! entry tunnel, host firewall, DNS, or provider credentials at rest.
//!
//! Invoke [command] from a single-threaded Linux executable. The same program
//! must be installed as the fixed handoff executable used by the local codec.
//! Both namespace setup and privilege changes affect the current process.
#![cfg(target_os = "linux")]
#![deny(unsafe_op_in_unsafe_fn)]

mod arguments;
#[cfg(feature = "arrival-preview")]
use breakwater_transport::arrival;
mod device;
pub use arguments::Arguments;
use breakwater_transport::ingress;
mod launch;
mod management;
mod relay;

use breakwater_core::{controller, schedule, slots};
pub use launch::trusted;
use std::{
    env, io,
    net::{Ipv4Addr, SocketAddrV4, TcpStream},
};
use zeroize::Zeroizing;

/// Linux link kinds accepted for an established entry. The current kernel
/// link must match both the name and this constraint before connecting.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Link {
    Tun,
    Offload,
    TunOrOffload,
    Xfrm(u32),
}

/// A supervisor owns routes, DNS and firewall policy in host mode. Its
/// firewall must restrict the marked stream to the selected entry and exit.
#[derive(Clone, Copy, Debug)]
pub struct Host {
    pub interface: &'static str,
    pub mark: u32,
}

/// Configuration selected by the embedding program. All static names are
/// installation constants, never arbitrary command-line overrides.
pub struct Launch<'a> {
    pub entry: &'a str,
    pub link: Link,
    pub exit: SocketAddrV4,
    pub engine: &'static str,
    pub handoff: &'static str,
    pub user: &'static str,
    pub runtime: &'static str,
    /// Use a fresh private network namespace when absent.
    pub host: Option<Host>,
}

/// Provider-specific policy for one dial. Only implement this in trusted
/// code. An implementation must validate the entry and authorize the exit
/// before returning a launch plan. Never accept arbitrary OpenVPN directives.
pub trait Provider {
    /// An RAII guard held until the stream ends. Use `()` for no registration.
    type Registration;

    fn launch(&self) -> Launch<'_>;

    /// Render a fixed client profile with server identity checks. The sole
    /// remote must be 127.0.0.1 on the chosen exit port. In host mode route
    /// it through the authenticated loopback SOCKS port supplied here.
    fn profile(&self, proxy_port: Option<u16>) -> io::Result<Zeroizing<String>>;

    /// Called once on the bound TCP socket before the exit codec is started.
    fn register(&self, stream: &TcpStream, group: u32) -> io::Result<Self::Registration>;

    /// Additional login policy. The relay always enforces field safety.
    fn valid_login(_username: &str, _password: &str) -> bool {
        true
    }

    /// The local address authenticated by the exit. Default to private IPv4.
    fn valid_address(ip: Ipv4Addr) -> bool {
        ip.is_private()
    }
}

/// Run the launcher and its unprivileged descriptor handoff. The normal
/// invocation requires explicit permission for sustained diagnostic traffic.
/// A failure is terminal. Do not retry with an unprotected transport.
pub fn command<P: Provider>(help: &str, parse: fn(&[String]) -> io::Result<P>) -> io::Result<()> {
    if env::var_os("TUNTAP_SOCKET_FD").is_some() {
        return launch::handoff();
    }
    let args = env::args().skip(1).collect::<Vec<_>>();
    match args.first().map(String::as_str) {
        Some("--license") => {
            print!("{}", include_str!("../LICENSE"));
            Ok(())
        }
        Some("--help" | "-h") => {
            println!("{help}");
            Ok(())
        }
        Some("--authorized-cover") => relay::run(launch::start(&parse(&args[1..])?)?),
        _ => Err(io::Error::other(
            "requires --authorized-cover and operator permission for continuous diagnostic traffic",
        )),
    }
}
