//! Bind the exit connection to the existing VPN. Only the launcher owns
//! that socket. The unprivileged codec connects to a private namespace's
//! loopback or, with an external supervisor, an authenticated loopback port.

#[path = "management.rs"]
mod management;
#[path = "profile.rs"]
mod profile;
use std::{
    env, fs,
    io::{self, BufRead, BufReader, IoSlice, IoSliceMut, Read, Write},
    net::{Ipv4Addr, SocketAddrV4, TcpListener, TcpStream},
    os::{
        fd::{AsFd, AsRawFd, FromRawFd, OwnedFd},
        unix::{
            fs::{MetadataExt, PermissionsExt},
            net::{UnixDatagram, UnixListener, UnixStream},
            process::CommandExt,
        },
    },
    path::Path,
    process::{self, Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

use nix::{
    sched::{CloneFlags, unshare},
    sys::{
        prctl,
        signal::Signal,
        socket::{
            ControlMessage, ControlMessageOwned, MsgFlags, getsockopt, recvmsg, sendmsg, sockopt,
        },
    },
    unistd::{Gid, Uid, User, chown, getppid},
};
use socket2::{Domain, Protocol, Socket, Type};
use zeroize::Zeroizing;

use crate::controller::{Controller, SLOT_BYTES};

const ENGINE: &str = "/usr/local/libexec/breakwater-openvpn";
const HANDOFF: &str = "/usr/local/sbin/breakwater";
const ENGINE_USER: &str = "breakwater";
const MARK: u32 = 0x4257_4d4b;
const BAD_ARGS: &str = "expected [--whole-device] --entry tunN|ovpnN|xfrmN|ipsecN --exit IPv4:TCP-port --server-name CERT_CN [--profile economy]";
const AUTH_FAILED: &str =
    "expected two credential lines on a pipe or private root-owned stdin file";
const LAUNCH: Duration = Duration::from_secs(10);

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

struct Options {
    whole_device: bool,
    entry: String,
    exit: SocketAddrV4,
    server_name: String,
}

impl Options {
    fn parse(args: &[String]) -> io::Result<Self> {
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
                "--server-name" if name.is_none() && profile::valid_name(value) => {
                    name = Some(value.clone())
                }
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
        if !entry_name(&entry)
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
            server_name: name.ok_or_else(|| invalid(BAD_ARGS))?,
            entry,
            exit,
        })
    }

    fn config(&self, listener: Option<u16>) -> io::Result<Zeroizing<String>> {
        trusted(Path::new(ENGINE))?;
        trusted(Path::new(HANDOFF))?;
        profile::load(self.exit.port(), &self.server_name, listener)
    }
}

// Neither the privileged program nor its trust files can have a writable or symlinked ancestor.
fn trusted(path: &Path) -> io::Result<()> {
    trusted_path(path, true)
}

fn trusted_path(path: &Path, file: bool) -> io::Result<()> {
    for component in path.ancestors() {
        let meta = fs::symlink_metadata(component)?;
        if meta.uid() != 0
            || meta.mode() & 0o022 != 0
            || !(if file && component == path {
                meta.is_file()
            } else {
                meta.is_dir()
            })
        {
            return Err(invalid("untrusted Breakwater installation"));
        }
    }
    Ok(())
}

struct Login {
    user: Zeroizing<String>,
    password: Zeroizing<String>,
}

impl Login {
    fn read(input: impl AsFd) -> io::Result<Self> {
        let stat = nix::sys::stat::fstat(&input)?;
        if stat.st_mode & 0o077 != 0
            || !(stat.st_mode & libc::S_IFMT == libc::S_IFIFO
                || stat.st_mode & libc::S_IFMT == libc::S_IFREG && stat.st_uid == 0)
        {
            return Err(invalid(AUTH_FAILED));
        }
        // Avoid leaving a second copy in the process-wide stdin buffer.
        let mut bytes = Zeroizing::new([0u8; 1025]);
        let mut used = 0;
        while used < bytes.len() {
            let n = nix::unistd::read(&input, &mut bytes[used..])?;
            if n == 0 {
                break;
            }
            used += n;
        }
        Self::parse(&bytes[..used])
    }

    fn parse(bytes: &[u8]) -> io::Result<Self> {
        let mut lines = std::str::from_utf8(bytes)
            .map_err(|_| invalid(AUTH_FAILED))?
            .lines();
        let user = lines.next().ok_or_else(|| invalid(AUTH_FAILED))?;
        let password = lines.next().ok_or_else(|| invalid(AUTH_FAILED))?;
        if bytes.len() > 1024 || lines.next().is_some() {
            return Err(invalid(AUTH_FAILED));
        }
        let command = |field, value| {
            management::command(false, field, value).ok_or_else(|| invalid(AUTH_FAILED))
        };
        Ok(Self {
            user: command("username", user)?,
            password: command("password", password)?,
        })
    }

    // Only the verified child may ask, and only over the private
    // management stream. Neither the engine's argv nor its log has the login.
    fn serve(
        self,
        mut socket: UnixStream,
        mut ticket: Option<Zeroizing<String>>,
    ) -> io::Result<()> {
        let mut read = BufReader::new(socket.try_clone()?);
        let mut line = Zeroizing::new(Vec::with_capacity(8192));
        loop {
            line.clear();
            if read.by_ref().take(8192).read_until(b'\n', &mut line)? == 0
                || line.last() != Some(&b'\n')
            {
                return Err(invalid("management channel closed"));
            }
            match management::parse_line(
                std::str::from_utf8(&line[..line.len() - 1])
                    .map_err(|_| invalid("bad management data"))?,
            ) {
                management::Event::Hold => socket.write_all(b"hold release\n")?,
                management::Event::NeedProxyAuth => {
                    let secret = ticket
                        .take()
                        .ok_or_else(|| invalid("unexpected codec challenge"))?;
                    for (field, value) in [("username", "codec"), ("password", secret.as_str())] {
                        let command = management::command(true, field, value)
                            .ok_or_else(|| invalid(AUTH_FAILED))?;
                        socket.write_all(command.as_bytes())?;
                        socket.write_all(b"\n")?;
                    }
                }
                management::Event::NeedAuth => {
                    for command in [&self.user, &self.password] {
                        socket.write_all(command.as_bytes())?;
                        socket.write_all(b"\n")?;
                    }
                }
                management::Event::AuthFailed => return Err(invalid("authentication refused")),
                _ => {}
            }
        }
    }
}

fn ticket() -> io::Result<Zeroizing<String>> {
    let mut random = Zeroizing::new([0; 16]);
    getrandom::fill(&mut *random).map_err(|_| invalid("missing system randomness"))?;
    Ok(Zeroizing::new(format!(
        "{:032x}",
        u128::from_be_bytes(*random)
    )))
}

/// Verify one fixed SOCKS exchange from the bundled OpenVPN. No requested
/// destination is ever dialed. A wrong peer or token aborts the launch
/// before any local bytes can reach the pre-bound TCP exit.
fn authenticate_codec(
    local: &mut TcpStream,
    secret: &str,
    port: u16,
    deadline: Instant,
) -> io::Result<()> {
    // One deadline for every byte of the exchange. A local connection
    // sending a byte at a time cannot stretch the startup timeout.
    let remaining = || {
        deadline
            .checked_duration_since(Instant::now())
            .ok_or(io::ErrorKind::TimedOut)
    };
    let receive = |local: &mut TcpStream, mut buffer: &mut [u8]| -> io::Result<()> {
        while !buffer.is_empty() {
            local.set_read_timeout(Some(remaining()?))?;
            let count = local.read(buffer)?;
            if count == 0 {
                return Err(io::ErrorKind::UnexpectedEof.into());
            }
            buffer = &mut buffer[count..];
        }
        Ok(())
    };
    local.set_write_timeout(Some(remaining()?))?;
    let rejected = || invalid("unexpected local codec");
    let mut method = [0; 3];
    receive(local, &mut method)?;
    if method != [5, 1, 2] {
        return Err(rejected());
    }
    local.write_all(&[5, 2])?;
    let mut auth = Zeroizing::new([0; 40]);
    receive(local, &mut *auth)?;
    if &auth[..8] != b"\x01\x05codec\x20" || &auth[8..] != secret.as_bytes() {
        return Err(rejected());
    }
    // The pinned OpenVPN socks.c expects version 5 on its auth reply.
    local.write_all(&[5, 0])?;
    let mut connect = [0; 16];
    receive(local, &mut connect)?;
    if &connect[..14] != b"\x05\x01\x00\x03\x09127.0.0.1" || connect[14..] != port.to_be_bytes() {
        return Err(rejected());
    }
    local.write_all(&[5, 0, 0, 1, 127, 0, 0, 1, 0, 0])
}

fn suffix(name: &str, prefix: &str) -> Option<u32> {
    let n = name.strip_prefix(prefix)?;
    (name.len() < libc::IFNAMSIZ && !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
        .then(|| n.parse().ok())
        .flatten()
}

fn entry_name(name: &str) -> bool {
    ["tun", "ovpn", "ipsec"]
        .iter()
        .any(|prefix| suffix(name, prefix).is_some())
        || suffix(name, "xfrm").is_some_and(|id| id > 0)
}

fn valid_link(data: &[u8], name: &str) -> bool {
    let Ok(items) = serde_json::from_slice::<Vec<serde_json::Value>>(data) else {
        return false;
    };
    let [link] = items.as_slice() else {
        return false;
    };
    let info = &link["linkinfo"];
    entry_name(name)
        && link["ifname"] == name
        && link["flags"].as_array().is_some_and(|flags| {
            flags.iter().any(|f| f == "UP") && !flags.iter().any(|f| f == "NO-CARRIER")
        })
        && match info["info_kind"].as_str() {
            Some("tun") => {
                (name.starts_with("tun") || name.starts_with("ipsec"))
                    && info["info_data"]["type"] == "tun"
            }
            Some("ovpn") => name.starts_with("ovpn") || name.starts_with("tun"),
            Some("xfrm") => suffix(name, "xfrm").is_some_and(|expected| {
                let id = &info["info_data"]["if_id"];
                id == expected
                    || id
                        .as_str()
                        .and_then(|v| v.strip_prefix("0x"))
                        .and_then(|v| u32::from_str_radix(v, 16).ok())
                        == Some(expected)
            }),
            _ => false,
        }
}

pub(crate) fn ip_tool() -> io::Result<&'static str> {
    for path in ["/usr/sbin/ip", "/usr/bin/ip"] {
        if trusted(Path::new(path)).is_ok() {
            return Ok(path);
        }
    }
    Err(invalid("missing trusted iproute2"))
}

fn connect(options: &Options, ip: &str) -> io::Result<TcpStream> {
    let s = Socket::new(Domain::IPV4, Type::STREAM, Some(Protocol::TCP))?;
    s.bind_device(Some(options.entry.as_bytes()))?;
    if options.whole_device {
        // The supervisor must exempt only this marked TCP connection to this peer
        // on this entry from the all-device route and output filter.
        s.set_mark(MARK)?;
    }
    let link = Command::new(ip)
        .env_clear()
        .args(["-j", "-d", "link", "show", "dev", &options.entry])
        .output()?;
    if !link.status.success()
        || !valid_link(&link.stdout, &options.entry)
        || s.device()?.as_deref() != Some(options.entry.as_bytes())
    {
        return Err(invalid(
            "entry must be an active tunnel with the expected interface type",
        ));
    }
    tune_socket(&s)?;
    s.connect_timeout(&options.exit.into(), LAUNCH)?;
    if s.device()?.as_deref() != Some(options.entry.as_bytes()) {
        return Err(invalid("entry changed during exit connection"));
    }
    Ok(s.into())
}

fn tune_socket(s: &Socket) -> io::Result<()> {
    s.set_tcp_nodelay(true)?;
    // Linux deducts the common 12-byte TCP timestamp option from the MSS.
    s.set_tcp_mss((SLOT_BYTES + 12) as u32)?;
    window(s, 2 * SLOT_BYTES)
}

pub fn tune_calibrated_window(stream: &TcpStream, ctrl: &Controller) -> io::Result<()> {
    if ctrl.window_slots() > 2 {
        window(
            &socket2::SockRef::from(stream),
            SLOT_BYTES * ctrl.window_slots(),
        )?;
    }
    Ok(())
}

fn window(s: &Socket, bytes: usize) -> io::Result<()> {
    // Linux may adjust its advertised window after connect. The controller
    // does not rely on this being a hard cap.
    s.set_recv_buffer_size(2 * bytes)?;
    let clamp = bytes as libc::c_int;
    // SAFETY: the live socket and a correctly sized integer fit TCP_WINDOW_CLAMP.
    let result = unsafe {
        libc::setsockopt(
            s.as_raw_fd(),
            libc::IPPROTO_TCP,
            libc::TCP_WINDOW_CLAMP,
            (&raw const clamp).cast(),
            size_of_val(&clamp) as libc::socklen_t,
        )
    };
    if result != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

pub struct Session {
    pub remote: TcpStream,
    pub local: TcpStream,
    pub child: Child,
    pub host_tun: Option<fs::File>,
    engine_uid: Uid,
    device: UnixListener,
    guard: Option<UnixStream>,
    run_dir: Option<tempfile::TempDir>,
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn await_child<T>(
    child: &mut Child,
    deadline: Instant,
    mut accept: impl FnMut() -> io::Result<T>,
) -> io::Result<T> {
    loop {
        if child.try_wait()?.is_some() {
            return Err(invalid("OpenVPN exited during startup"));
        }
        match accept() {
            Err(e) if e.kind() == io::ErrorKind::WouldBlock && Instant::now() < deadline => {
                thread::sleep(Duration::from_millis(5))
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                return Err(io::ErrorKind::TimedOut.into());
            }
            other => return other,
        }
    }
}

/// Call before creating any threads. Only standalone launches create a
/// network namespace. Host mode needs no namespace privileges.
pub fn start(args: &[String]) -> io::Result<Session> {
    let options = Options::parse(args)?;
    if !Uid::effective().is_root() {
        return Err(invalid("root is required for the Linux tunnel"));
    }
    nix::sys::resource::setrlimit(nix::sys::resource::Resource::RLIMIT_CORE, 0, 0)?;
    let account = User::from_name(ENGINE_USER)?
        .filter(|user| !user.uid.is_root() && user.gid != Gid::from_raw(0))
        .ok_or_else(|| invalid("missing unprivileged breakwater account"))?;
    let runtime = Path::new("/run");
    trusted_path(runtime, false)?;
    // Joining this one group lets us share root-owned sockets without
    // CAP_CHOWN. Command::uid removes supplementary groups in the child.
    nix::unistd::setgroups(&[account.gid])?;
    let app_listener = options
        .whole_device
        .then(|| TcpListener::bind((Ipv4Addr::LOCALHOST, 0)))
        .transpose()?;
    let config = options.config(
        app_listener
            .as_ref()
            .map(TcpListener::local_addr)
            .transpose()?
            .map(|a| a.port()),
    )?;
    let token = options.whole_device.then(ticket).transpose()?;
    let login = Login::read(io::stdin())?;
    let ip = ip_tool()?;
    let remote = connect(&options, ip)?;
    let host_tun = options
        .whole_device
        .then(crate::device::reserve_host)
        .transpose()?;
    let listener = if let Some(listener) = app_listener {
        listener
    } else {
        unshare(CloneFlags::CLONE_NEWNET)?;
        if !Command::new(ip)
            .env_clear()
            .args(["link", "set", "lo", "up"])
            .status()?
            .success()
        {
            return Err(invalid("failed to bring up private loopback"));
        }
        TcpListener::bind((Ipv4Addr::LOCALHOST, options.exit.port()))?
    };
    listener.set_nonblocking(true)?;
    let dir = tempfile::Builder::new()
        .prefix("breakwater-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(runtime)?;
    let device_path = dir.path().join("device");
    let device = UnixListener::bind(&device_path)?;
    device.set_nonblocking(true)?;
    let path = dir.path().join("management");
    let management = UnixListener::bind(&path)?;
    management.set_nonblocking(true)?;
    // Let the packaged engine account connect, but never let it replace
    // either endpoint. Both sockets also verify their peer credentials.
    for socket in [&device_path, &path] {
        chown(socket, None, Some(account.gid))?;
        fs::set_permissions(socket, fs::Permissions::from_mode(0o660))?;
    }
    chown(dir.path(), None, Some(account.gid))?;
    fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o710))?;
    let mut command = Command::new(ENGINE);
    let parent = process::id();
    command
        .current_dir(dir.path())
        .env_clear()
        .gid(account.gid.as_raw())
        .uid(account.uid.as_raw())
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .args([
            "--config",
            "stdin",
            "--dev-node",
            &format!("unix:{}", HANDOFF),
            "--script-security",
            "2",
            "--ifconfig-noexec",
            "--route-noexec",
            "--remap-usr1",
            "SIGTERM",
            "--connect-retry-max",
            "1",
        ]);
    command.arg("--management").arg(path).args([
        "unix",
        "--management-client",
        "--management-query-passwords",
        "--management-hold",
    ]);
    // SAFETY: only async-signal-safe Linux syscalls in the single-threaded child.
    unsafe {
        command.pre_exec(move || {
            prctl::set_pdeathsig(Signal::SIGKILL)?;
            prctl::set_no_new_privs()?;
            if getppid().as_raw() as u32 != parent {
                return Err(io::ErrorKind::BrokenPipe.into());
            }
            Ok(())
        });
    }
    let mut child = command.spawn()?;
    let result = (|| -> io::Result<_> {
        child
            .stdin
            .take()
            .ok_or_else(|| invalid("missing profile input"))?
            .write_all(config.as_bytes())?;
        drop(config);
        let deadline = Instant::now() + LAUNCH;
        let (socket, _) = await_child(&mut child, deadline, || management.accept())?;
        let peer = getsockopt(&socket, sockopt::PeerCredentials)?;
        if peer.uid() != account.uid.as_raw() || peer.pid() as u32 != child.id() {
            return Err(invalid("unexpected management peer"));
        }
        let challenge = token.clone();
        thread::Builder::new().spawn(move || {
            let _ = login.serve(socket, challenge);
        })?;
        let (mut local, _) = await_child(&mut child, deadline, || listener.accept())?;
        drop(listener);
        local.set_nodelay(true)?;
        if let Some(token) = token {
            authenticate_codec(&mut local, &token, options.exit.port(), deadline)?;
        }
        Ok(local)
    })();
    match result {
        Ok(local) => Ok(Session {
            remote,
            local,
            child,
            host_tun,
            engine_uid: account.uid,
            device,
            guard: None,
            run_dir: Some(dir),
        }),
        Err(e) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(e)
        }
    }
}

/// OpenVPN runs this executable again for the AF_UNIX tunnel. The engine
/// owns its end, and SCM_RIGHTS transfers the peer into the launcher.
pub fn handoff() -> io::Result<()> {
    let fd = env::var("TUNTAP_SOCKET_FD")
        .ok()
        .and_then(|v| v.parse::<i32>().ok())
        .filter(|v| *v >= 3)
        .ok_or_else(|| invalid("missing tunnel fd"))?;
    let ip = env::var("ifconfig_local")
        .ok()
        .and_then(|v| v.parse::<Ipv4Addr>().ok())
        .ok_or_else(|| invalid("missing tunnel address"))?;
    let mut socket = UnixStream::connect("device")?;
    if getsockopt(&socket, sockopt::PeerCredentials)?.uid() != 0 {
        return Err(invalid("unexpected launcher peer"));
    }
    send_device(&socket, fd, ip)?;
    let _ = socket.read(&mut [0u8])?;
    Ok(())
}

fn send_device(socket: &UnixStream, fd: i32, ip: Ipv4Addr) -> io::Result<()> {
    let sent = sendmsg::<()>(
        socket.as_raw_fd(),
        &[IoSlice::new(&ip.octets())],
        &[ControlMessage::ScmRights(&[fd])],
        MsgFlags::MSG_NOSIGNAL,
        None,
    )?;
    if sent != 4 {
        return Err(invalid("short tunnel handoff"));
    }
    Ok(())
}

fn receive_device(
    socket: &UnixStream,
    engine: u32,
    uid: Uid,
) -> io::Result<(UnixDatagram, Ipv4Addr)> {
    if getsockopt(socket, sockopt::PeerCredentials)?.uid() != uid.as_raw() {
        return Err(invalid("unexpected tunnel helper"));
    }
    socket.set_read_timeout(Some(Duration::from_secs(1)))?;
    let mut ip = [0u8; 4];
    let mut cmsg = nix::cmsg_space!([i32; 2]);
    let mut buffer = [IoSliceMut::new(&mut ip)];
    let msg = recvmsg::<()>(
        socket.as_raw_fd(),
        &mut buffer,
        Some(&mut cmsg),
        MsgFlags::MSG_CMSG_CLOEXEC | MsgFlags::MSG_WAITALL,
    )?;
    let mut fds = Vec::new();
    for message in msg.cmsgs()? {
        if let ControlMessageOwned::ScmRights(received) = message {
            for fd in received {
                // SAFETY: each descriptor was newly installed by recvmsg. It
                // belongs to this process and has no Rust owner until here.
                fds.push(unsafe { OwnedFd::from_raw_fd(fd) });
            }
        }
    }
    if msg.bytes != 4 || fds.len() != 1 {
        return Err(invalid("invalid tunnel handoff"));
    }
    let tun = UnixDatagram::from(fds.remove(0));
    let peer = getsockopt(&tun, sockopt::PeerCredentials)?;
    if peer.pid() as u32 != engine
        || peer.uid() != uid.as_raw()
        || getsockopt(&tun, sockopt::SockType)? != nix::sys::socket::SockType::Datagram
    {
        return Err(invalid("unexpected tunnel peer"));
    }
    let ip = Ipv4Addr::from(ip);
    if !ip.is_private() {
        return Err(invalid("invalid tunnel address"));
    }
    Ok((tun, ip))
}

impl Session {
    pub fn take_device(&mut self) -> io::Result<Option<(UnixDatagram, Ipv4Addr)>> {
        if self.guard.is_some() {
            return Ok(None);
        }
        let (socket, _) = match self.device.accept() {
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Ok(None),
            other => other?,
        };
        let device = receive_device(&socket, self.child.id(), self.engine_uid)?;
        self.guard = Some(socket);
        // The two reverse connections are single-use. Unlink their paths
        // before reporting ready, even if a later SIGINT skips Drop.
        if let Some(dir) = self.run_dir.take() {
            dir.close()?;
        }
        Ok(Some(device))
    }
}
#[cfg(test)]
#[path = "launch_tests.rs"]
mod tests;
