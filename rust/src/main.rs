//! Linux Economy relay for an already connected OpenVPN or IKEv2 entry.
//! Only the launcher owns the bound exit socket and any host TUN descriptor.
#![deny(unsafe_op_in_unsafe_fn)]
#[cfg(all(target_os = "linux", feature = "arrival-preview"))]
mod arrival;
mod controller;
#[cfg(target_os = "linux")]
mod device;
#[cfg(target_os = "linux")]
mod ingress;
#[cfg(target_os = "linux")]
mod launch;
#[cfg(target_os = "linux")]
mod relay;
mod schedule;
mod slots;

#[cfg(target_os = "linux")]
fn main() -> std::process::ExitCode {
    match run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("breakwater: {error}");
            std::process::ExitCode::FAILURE
        }
    }
}

#[cfg(target_os = "linux")]
fn run() -> std::io::Result<()> {
    use std::{env, io};
    if env::var_os("TUNTAP_SOCKET_FD").is_some() {
        return launch::handoff();
    }
    let mut args = env::args().skip(1).collect::<Vec<_>>();
    if matches!(args.first().map(String::as_str), Some("--help" | "-h")) {
        println!(
            "breakwater --authorized-cover [--whole-device] --entry NAME --exit IPV4:PORT --server-name CERT_CN\n\
        Economy is always active. --profile economy is accepted for compatibility.\n\
        Calibrates before admission.\n\
        Requires a connected OpenVPN or IKEv2 entry, a distinct permitted TCP exit and\n\
        explicit permission to use sustained MTU test traffic. Provide credentials\n\
        on two lines via a private file or pipe on stdin. Linux IPv4 only.\n\
        --whole-device requires an external supervisor to configure routing and DNS.\n\
        Keeps sending while idle. Stop with Ctrl-C. See rust/README.md."
        );
        return Ok(());
    }
    if args.first().map(String::as_str) != Some("--authorized-cover") {
        return Err(io::Error::other(
            "requires --authorized-cover and operator permission for continuous diagnostic traffic",
        ));
    }
    args.remove(0);
    relay::run(launch::start(&args)?)
}

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("breakwater requires Linux");
    std::process::exit(1);
}
