//! An exclusive, nonpersistent TUN. Only the standalone namespace mode sets
//! an address and route here. An external supervisor owns host network policy.
use std::{
    fs::{File, OpenOptions},
    io,
    net::Ipv4Addr,
    os::{fd::AsRawFd, unix::fs::OpenOptionsExt},
    process::Command,
};

fn ip(args: &[&str]) -> io::Result<()> {
    let output = Command::new(crate::launch::ip_tool()?)
        .env_clear()
        .args(args)
        .output()?;
    if !output.status.success() {
        return Err(io::Error::other(
            "cannot configure isolated shaping interface",
        ));
    }
    Ok(())
}

fn create(name: &str) -> io::Result<File> {
    if name.is_empty()
        || name.len() >= libc::IFNAMSIZ
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
    {
        return Err(io::Error::other("invalid TUN interface name"));
    }
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
        .open("/dev/net/tun")?;
    // SAFETY: ifreq is an integer/byte C struct with a union for parameters.
    // Its name is zero-terminated and the flags member is set before ioctl.
    let mut req: libc::ifreq = unsafe { std::mem::zeroed() };
    for (out, ch) in req.ifr_name.iter_mut().zip(name.bytes()) {
        *out = ch as libc::c_char;
    }
    req.ifr_ifru.ifru_flags =
        (libc::IFF_TUN | libc::IFF_NO_PI | libc::IFF_TUN_EXCL) as libc::c_short;
    // SAFETY: a valid, writable ifreq lives until the synchronous ioctl returns.
    if unsafe { libc::ioctl(file.as_raw_fd(), libc::TUNSETIFF as _, &mut req) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(file)
}

/// Reserve the host interface before calibration. Keep it DOWN and unnumbered
/// until the parent admits this authenticated, calibrated exit.
pub fn reserve_host(interface: &str) -> io::Result<File> {
    create(interface)
}

pub fn isolated(address: Ipv4Addr) -> io::Result<File> {
    let file = create("shape0")?;
    ip(&["address", "add", &format!("{address}/32"), "dev", "shape0"])?;
    ip(&["link", "set", "dev", "shape0", "mtu", "1280", "up"])?;
    ip(&["-4", "route", "add", "default", "dev", "shape0"])?;
    Ok(file)
}
