//! The subset of the OpenVPN management protocol needed by this relay.
use zeroize::Zeroizing;

pub(super) enum Event {
    Hold,
    NeedProxyAuth,
    NeedAuth,
    AuthFailed,
    Ignore,
}

pub(super) fn parse_line(raw: &str) -> Event {
    match raw.trim_end_matches('\r') {
        line if line.starts_with(">HOLD:") => Event::Hold,
        ">PASSWORD:Need 'Auth' username/password" => Event::NeedAuth,
        ">PASSWORD:Need 'SOCKS Proxy' username/password" => Event::NeedProxyAuth,
        line if line.starts_with(">PASSWORD:") => Event::AuthFailed,
        _ => Event::Ignore,
    }
}

pub(super) fn command(proxy: bool, field: &str, value: &str) -> Option<Zeroizing<String>> {
    if !matches!(field, "username" | "password")
        || value.is_empty()
        || value.len() > 255
        || value.chars().any(char::is_control)
    {
        return None;
    }
    let label = if proxy { "SOCKS Proxy" } else { "Auth" };
    let mut out = Zeroizing::new(String::with_capacity(2 * value.len() + 40));
    out.push_str(field);
    out.push_str(" \"");
    out.push_str(label);
    out.push_str("\" \"");
    for c in value.chars() {
        if matches!(c, '\\' | '"') {
            out.push('\\');
        }
        out.push(c);
    }
    out.push('"');
    Some(out)
}
