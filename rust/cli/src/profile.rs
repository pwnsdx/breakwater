//! Build a fixed, client-only OpenVPN configuration. The caller supplies
//! trust anchors and an exact server certificate name, never directives.
use crate::options::invalid;
use breakwater_relay::trusted;
use std::{fs, io, os::unix::fs::PermissionsExt, path::Path};
use zeroize::Zeroizing;

const CA: &str = "/etc/breakwater/ca.crt";
const KEY: &str = "/etc/breakwater/tls-crypt.key";

pub(super) fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 64
        && name.as_bytes()[0].is_ascii_alphanumeric()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}

fn read(path: &str, secret: bool) -> io::Result<Zeroizing<String>> {
    trusted(Path::new(path))?;
    let meta = fs::metadata(path)?;
    if meta.len() > 64 * 1024 || (secret && meta.permissions().mode() & 0o077 != 0) {
        return Err(invalid(
            "check size and permissions of Breakwater trust files",
        ));
    }
    Ok(Zeroizing::new(fs::read_to_string(path)?))
}

pub(super) fn load(
    port: u16,
    server_name: &str,
    proxy: Option<u16>,
) -> io::Result<Zeroizing<String>> {
    render(
        port,
        server_name,
        proxy,
        &read(CA, false)?,
        &read(KEY, true)?,
    )
}

// OpenVPN must interpret this as one inline file, even if an administrator
// accidentally supplies a full client profile in place of a certificate.
fn block<'a>(input: &'a str, label: &str) -> io::Result<&'a str> {
    let bad = || invalid("expected one PEM certificate or one OpenVPN static key");
    let start = format!("-----BEGIN {label}-----");
    let end = format!("-----END {label}-----");
    let data = input.trim_start_matches(|c: char| c.is_ascii_whitespace());
    let offset = data.find(&start).ok_or_else(bad)?;
    if data[..offset]
        .lines()
        .any(|l| !l.trim().is_empty() && !l.starts_with('#'))
    {
        return Err(bad());
    }
    let body = data[offset..].trim_end();
    let encoded = body
        .strip_prefix(&start)
        .and_then(|s| s.strip_suffix(&end))
        .ok_or_else(bad)?;
    if encoded.trim().is_empty()
        || !encoded.starts_with(['\n', '\r'])
        || !encoded.ends_with('\n')
        || !encoded
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"+/=\r\n".contains(&c))
    {
        return Err(bad());
    }
    Ok(body)
}

pub(super) fn render(
    port: u16,
    server_name: &str,
    proxy: Option<u16>,
    ca: &str,
    key: &str,
) -> io::Result<Zeroizing<String>> {
    if port == 0 || proxy == Some(0) || !valid_name(server_name) {
        return Err(invalid("invalid server identity or port"));
    }
    let ca = block(ca, "CERTIFICATE")?;
    let key = block(key, "OpenVPN Static key V1")?;
    let mut profile = Zeroizing::new(format!(
        "client\ndev tun\nproto tcp4-client\nremote 127.0.0.1 {port}\nnobind\n\
         remote-cert-tls server\nverify-x509-name {server_name} name\ntls-version-min 1.2\n\
         auth-user-pass\nauth-nocache\ncipher AES-256-GCM\ndata-ciphers AES-256-GCM\n\
         allow-compression no\ndisable-dco\nroute-nopull\ndns-updown disable\n\
         pull-filter reject \"compress\"\npull-filter reject \"comp-lzo\"\n\
         pull-filter ignore \"setenv\"\npull-filter ignore \"verb\"\n\
         pull-filter ignore \"route\"\npull-filter ignore \"redirect\"\n\
         pull-filter ignore \"ifconfig-ipv6\"\npull-filter ignore \"dhcp-option\"\n"
    ));
    if let Some(port) = proxy {
        profile.push_str(&format!("socks-proxy 127.0.0.1 {port} stdin\n"));
    }
    profile.reserve(ca.len() + key.len() + 64);
    profile.push_str("<ca>\n");
    profile.push_str(ca);
    profile.push_str("\n</ca>\n<tls-crypt>\n");
    profile.push_str(key);
    profile.push_str("\n</tls-crypt>\n");
    Ok(profile)
}
