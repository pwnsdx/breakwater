//! Linux Economy relay for an already connected OpenVPN or IKEv2 entry.
//! Only the launcher owns the bound exit socket and any host TUN descriptor.
#![deny(unsafe_op_in_unsafe_fn)]
#[cfg(target_os = "linux")]
mod options;
#[cfg(target_os = "linux")]
mod profile;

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
    breakwater_relay::command(
        "breakwater --authorized-cover [--whole-device] --entry NAME --exit IPV4:PORT --server-name CERT_CN\n\
        Economy is always active. --profile economy is accepted for compatibility.\n\
        Calibrates before admission.\n\
        Requires a connected OpenVPN or IKEv2 entry, a distinct permitted TCP exit and\n\
        explicit permission to use sustained MTU test traffic. Provide credentials\n\
        on two lines via a private file or pipe on stdin. Linux IPv4 only.\n\
        --whole-device requires an external supervisor to configure routing and DNS.\n\
        Keeps sending while idle. Stop with Ctrl-C. See rust/README.md.",
        options::Options::parse,
    )
}

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("breakwater requires Linux");
    std::process::exit(1);
}
