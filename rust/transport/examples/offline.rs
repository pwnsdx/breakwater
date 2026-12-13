//! Test driver for research/responsive/live.py. Fixed lab addresses and
//! inherited private descriptors only. No host routing or network access.
#[cfg(all(target_os = "linux", feature = "userspace"))]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    use breakwater_transport::{Cadence, Channels, Framing, Relay};
    use std::{io::ErrorKind, os::unix::net::UnixDatagram, time::Instant};

    let mut args = std::env::args().skip(1);
    let mut fd = || -> Result<i32, Box<dyn std::error::Error>> {
        let n = args.next().ok_or("missing lab socket")?.parse::<i32>()?;
        if n < 3 {
            return Err("invalid socket".into());
        }
        Ok(n)
    };
    let (entry, codec, tun, app) = (fd()?, fd()?, fd()?, fd()?);
    let seed = args.next().ok_or("missing seed")?.parse::<u64>()?;
    let cadence = match args.next().as_deref() {
        Some("reference") => Cadence::Reference,
        Some("responsive") => Cadence::Responsive,
        _ => return Err("unknown clock".into()),
    };
    let gate = UnixDatagram::bind("gate")?;
    gate.connect("parent")?;
    gate.set_nonblocking(true)?;
    let mut relay = Relay::with_cadence(
        "198.18.0.2".parse()?,
        "198.18.0.1:21194".parse()?,
        seed,
        Framing::Raw,
        cadence,
    )?;
    let start = Instant::now();
    let mut open = false;
    let mut ready = false;
    // The renewal experiment keeps one session for 15 blocks of 43.2 s.
    while start.elapsed().as_secs() < 760 {
        if !open {
            let mut message = [0; 2];
            match gate.recv(&mut message) {
                Ok(1) if message[0] == b'G' => open = true,
                Err(e) if e.kind() == ErrorKind::WouldBlock => {}
                _ => return Err("bad gate".into()),
            }
        }
        let io = Channels {
            entry,
            codec,
            tun: if open { tun } else { -1 },
            app: if ready { app } else { -1 },
        };
        if let Err(e) = relay.step(start.elapsed().as_millis() as u64, io) {
            eprintln!("Stopped ready={ready} cause={:?}", relay.controller_fault());
            return Err(e.into());
        }
        if !ready && let Some(period) = relay.interval_ms() {
            gate.send(&[u8::try_from(period)?])?;
            ready = true;
        }
    }
    Err("lab timeout".into())
}

#[cfg(not(all(target_os = "linux", feature = "userspace")))]
fn main() {
    eprintln!("The offline experiment requires Linux and the userspace feature.");
    std::process::exit(2);
}
