//! Standalone operator profile and device naming policy.
use crate::profile;
use breakwater_relay::{Arguments, Host, Launch, Link, Provider};
use std::{
    io,
    net::{SocketAddrV4, TcpStream},
};
use zeroize::Zeroizing;

const ENGINE: &str = "/usr/local/libexec/breakwater-openvpn";
const HANDOFF: &str = "/usr/local/sbin/breakwater";
const ENGINE_USER: &str = "breakwater";
const MARK: u32 = 0x4257_4d4b;
const BAD_ARGS: &str = "expected [--whole-device] --entry tunN|ovpnN|xfrmN|ipsecN --exit IPv4:TCP-port --server-name CERT_CN [--profile economy]";
pub(crate) fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

pub(crate) struct Options {
    whole_device: bool,
    entry: String,
    link: Link,
    exit: SocketAddrV4,
    server_name: String,
}

impl Options {
    pub(crate) fn parse(args: &[String]) -> io::Result<Self> {
        let Arguments {
            whole_device,
            entry,
            exit,
            server_name,
        } = Arguments::parse(args)?;
        let link = entry_link(&entry).ok_or_else(|| invalid(BAD_ARGS))?;
        let server_name = server_name
            .filter(|s| profile::valid_name(s))
            .ok_or_else(|| invalid(BAD_ARGS))?;
        Ok(Self {
            whole_device,
            entry,
            link,
            exit,
            server_name,
        })
    }
}

impl Provider for Options {
    type Registration = ();
    fn launch(&self) -> Launch<'_> {
        Launch {
            entry: &self.entry,
            link: self.link,
            exit: self.exit,
            engine: ENGINE,
            handoff: HANDOFF,
            user: ENGINE_USER,
            runtime: "/run",
            host: self.whole_device.then_some(Host {
                mark: MARK,
                interface: "bw0",
            }),
        }
    }

    fn profile(&self, listener: Option<u16>) -> io::Result<Zeroizing<String>> {
        profile::load(self.exit.port(), &self.server_name, listener)
    }

    fn register(&self, _: &TcpStream, _: u32) -> io::Result<()> {
        Ok(())
    }
}

fn suffix(name: &str, prefix: &str) -> Option<u32> {
    let n = name.strip_prefix(prefix)?;
    (!n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
        .then(|| n.parse().ok())
        .flatten()
}

fn entry_link(name: &str) -> Option<Link> {
    if suffix(name, "tun").is_some() {
        Some(Link::TunOrOffload)
    } else if suffix(name, "ovpn").is_some() {
        Some(Link::Offload)
    } else if suffix(name, "ipsec").is_some() {
        Some(Link::Tun)
    } else {
        suffix(name, "xfrm").filter(|id| *id != 0).map(Link::Xfrm)
    }
}

#[cfg(test)]
#[path = "options_tests.rs"]
mod tests;
