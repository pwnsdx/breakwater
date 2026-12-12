//! Strict flag parsing shared by the launchers. Provider policy must
//! still check entry eligibility, exit authorization and certificate identity.
use crate::launch::invalid;
use std::{io, net::SocketAddrV4};

const BAD_ARGS: &str = "expected [--whole-device] --entry NAME --exit IPv4:TCP-port [--server-name CERT_CN] [--profile economy]";

pub struct Arguments {
    pub whole_device: bool,
    pub entry: String,
    pub exit: SocketAddrV4,
    pub server_name: Option<String>,
}

impl Arguments {
    pub fn parse(args: &[String]) -> io::Result<Self> {
        let whole_device = args.first().is_some_and(|arg| arg == "--whole-device");
        let args = &args[usize::from(whole_device)..];
        let (mut entry, mut exit) = (None, None);
        let mut name = None;
        let mut alias_seen = false;
        for pair in args.chunks(2) {
            let [key, value] = pair else {
                return Err(invalid(BAD_ARGS));
            };
            match key.as_str() {
                "--server-name" if name.is_none() => name = Some(value.clone()),
                "--entry" if entry.is_none() => entry = Some(value.clone()),
                "--profile" if !alias_seen => {
                    if value != "economy" {
                        return Err(invalid("only --profile economy is supported"));
                    }
                    alias_seen = true;
                }
                "--exit" if exit.is_none() => {
                    exit = Some(
                        value
                            .parse::<SocketAddrV4>()
                            .map_err(|_| invalid(BAD_ARGS))?,
                    );
                }
                _ => return Err(invalid(BAD_ARGS)),
            }
        }
        let entry = entry.ok_or_else(|| invalid(BAD_ARGS))?;
        let exit = exit.ok_or_else(|| invalid(BAD_ARGS))?;
        let addr = exit.ip();
        if entry.is_empty()
            || entry.len() >= libc::IFNAMSIZ
            || !entry
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
            || exit.port() == 0
            || addr.octets()[0] == 0
            || addr.octets()[0] >= 224
            || addr.is_loopback()
            || addr.is_link_local()
        {
            return Err(invalid(BAD_ARGS));
        }
        Ok(Self {
            whole_device,
            server_name: name,
            entry,
            exit,
        })
    }
}
