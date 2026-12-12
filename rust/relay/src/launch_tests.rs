use super::*;
fn allow(_: &str, _: &str) -> bool {
    true
}

#[test]
fn host_codec_requires_the_single_use_token_and_fixed_target() {
    let secret = ticket().unwrap();
    assert_eq!(secret.len(), 32);
    assert_ne!(*secret, *ticket().unwrap());
    for (valid, port) in [(true, 2121u16), (true, 2122u16), (false, 2121u16)] {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        client
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let (mut local, _) = listener.accept().unwrap();
        let token = secret.clone();
        let task = thread::spawn(move || {
            authenticate_codec(&mut local, &token, 2121, Instant::now() + LAUNCH)
        });
        client.write_all(&[5, 1, 2]).unwrap();
        let mut response = [0; 2];
        client.read_exact(&mut response).unwrap();
        assert_eq!(response, [5, 2]);
        client.write_all(b"\x01\x05codec\x20").unwrap();
        if valid {
            client.write_all(secret.as_bytes()).unwrap();
            client.read_exact(&mut response).unwrap();
            assert_eq!(response, [5, 0]);
            client.write_all(b"\x05\x01\x00\x03\x09127.0.0.1").unwrap();
            client.write_all(&port.to_be_bytes()).unwrap();
        } else {
            client.write_all(&[b'!'; 32]).unwrap();
        }
        assert_eq!(task.join().unwrap().is_ok(), valid && port == 2121);
    }
}

#[test]
fn incomplete_or_late_codec_exchange_is_never_admitted() {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let token = ticket().unwrap();
    let message = [
        b"\x05\x01\x02\x01\x05codec\x20".as_slice(),
        token.as_bytes(),
        b"\x05\x01\x00\x03\x09127.0.0.1",
        &2121u16.to_be_bytes(),
    ]
    .concat();
    for stop in [0, 1, 3, 5, 42, 43, message.len() - 1, message.len()] {
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (mut local, _) = listener.accept().unwrap();
        client.write_all(&message[..stop]).unwrap();
        client.shutdown(std::net::Shutdown::Write).unwrap();
        let deadline = if stop < message.len() {
            Instant::now() + LAUNCH
        } else {
            Instant::now() - LAUNCH
        };
        assert!(authenticate_codec(&mut local, &token, 2121, deadline).is_err());
    }
}

#[test]
fn management_sends_the_codec_challenge_only_once() {
    let login = Login::parse(b"user\npass\n", allow).unwrap();
    let (a, mut b) = UnixStream::pair().unwrap();
    let task = thread::spawn(move || login.serve(a, Some(Zeroizing::new("one".to_owned()))));
    b.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    let query = b">PASSWORD:Need 'SOCKS Proxy' username/password\r\n";
    b.write_all(query).unwrap();
    b.write_all(query).unwrap();
    let mut replies = String::new();
    b.read_to_string(&mut replies).unwrap();
    assert_eq!(
        replies,
        "username \"SOCKS Proxy\" \"codec\"\npassword \"SOCKS Proxy\" \"one\"\n"
    );
    assert!(task.join().unwrap().is_err());
}

#[test]
fn configure_tcp_before_the_kernel_sends_a_syn() {
    assert_eq!(SLOT_BYTES, 912);
    let s = Socket::new(Domain::IPV4, Type::STREAM, Some(Protocol::TCP)).unwrap();
    tune_socket(&s).unwrap();
    assert!(s.tcp_nodelay().unwrap());
    assert_eq!(s.tcp_mss().unwrap() as usize, SLOT_BYTES + 12);
    let mut clamp: libc::c_int = 0;
    let mut length = size_of_val(&clamp) as libc::socklen_t;
    // SAFETY: both output pointers remain valid for the duration of this call.
    let result = unsafe {
        libc::getsockopt(
            s.as_raw_fd(),
            libc::IPPROTO_TCP,
            libc::TCP_WINDOW_CLAMP,
            (&raw mut clamp).cast(),
            &mut length,
        )
    };
    assert_eq!(result, 0);
    assert_eq!(clamp as usize, 2 * SLOT_BYTES);
}

#[test]
fn read_secrets_only_from_a_private_regular_file_or_pipe() {
    let (reader, writer) = nix::unistd::pipe().unwrap();
    nix::unistd::write(&writer, b"test\nvalue\n").unwrap();
    drop(writer);
    assert!(Login::read(reader, allow).is_ok());
    let (reader, writer) = nix::unistd::pipe().unwrap();
    nix::sys::stat::fchmod(&reader, nix::sys::stat::Mode::from_bits_truncate(0o644)).unwrap();
    nix::unistd::write(&writer, b"test\nvalue\n").unwrap();
    drop(writer);
    assert!(Login::read(reader, allow).is_err());
    assert!(Login::read(fs::File::open("/dev/null").unwrap(), allow).is_err());
    let mut file = tempfile::NamedTempFile::new().unwrap();
    file.write_all(b"test\nvalue\n").unwrap();
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o644))
        .unwrap();
    assert!(Login::read(file.reopen().unwrap(), allow).is_err());
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o600))
        .unwrap();
    assert_eq!(
        Login::read(file.reopen().unwrap(), allow).is_ok(),
        Uid::effective().is_root()
    );
}

#[test]
fn login_is_bounded_and_only_sent_on_an_auth_challenge() {
    for bad in [
        "",
        "name",
        "\npass\n",
        "username\n\n",
        "user\npass\nextra",
        "user\npass\u{0}\n",
    ] {
        assert!(Login::parse(bad.as_bytes(), allow).is_err());
    }
    let login = Login::parse(b"user\r\nsecret\\word\r\n", allow).unwrap();
    let (a, mut b) = UnixStream::pair().unwrap();
    let task = thread::spawn(move || login.serve(a, None));
    b.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    b.write_all(b">HOLD:Waiting for hold release:0\r\n>PASSWORD:Need 'Auth' username/password\r\n")
        .unwrap();
    let expected =
        b"hold release\nusername \"Auth\" \"user\"\npassword \"Auth\" \"secret\\\\word\"\n";
    let mut read = vec![0; expected.len()];
    b.read_exact(&mut read).unwrap();
    assert_eq!(read, expected);
    drop(b);
    assert!(task.join().unwrap().is_err());
}

#[test]
fn fd_handoff_verifies_sender_and_ipv4_address() {
    let ip = Ipv4Addr::new(10, 78, 0, 2);
    let (tun, peer) = UnixDatagram::pair().unwrap();
    let (send, recv) = UnixStream::pair().unwrap();
    send_device(&send, send.as_raw_fd(), ip).unwrap();
    let uid = Uid::effective();
    assert!(receive_device(&recv, process::id(), Uid::from_raw(uid.as_raw() ^ 1)).is_err());
    assert!(receive_device(&recv, process::id(), uid).is_err());
    send_device(&send, tun.as_raw_fd(), ip).unwrap();
    assert!(receive_device(&recv, process::id() + 1, uid).is_err());
    send_device(&send, tun.as_raw_fd(), Ipv4Addr::LOCALHOST).unwrap();
    assert!(receive_device(&recv, process::id(), uid).is_err());
    send_device(&send, tun.as_raw_fd(), ip).unwrap();
    let (fd, received) = receive_device(&recv, process::id(), uid).unwrap();
    assert_eq!(ip, received);
    drop(tun);
    peer.send(b"x").unwrap();
    let mut data = [0u8; 1];
    assert_eq!(fd.recv(&mut data).unwrap(), 1);
    assert_eq!(data, *b"x");
}

#[test]
fn provider_may_narrow_but_cannot_relax_field_safety() {
    let input = b"user\npass\n";
    assert!(Login::parse(input, |_, _| false).is_err());
    assert!(Login::parse(input, |u, p| u == "user" && p == "pass").is_ok());
    assert!(Login::parse(b"user\npass\0word\n", allow).is_err());
}

#[test]
fn offload_is_never_an_implicit_fallback_for_tun() {
    let info = br#"[{"ifname":"tun0","flags":["UP"],"linkinfo":{"info_kind":"ovpn"}}]"#;
    assert!(!Link::Tun.matches(info, "tun0"));
    assert!(Link::Offload.matches(info, "tun0"));
    assert!(Link::TunOrOffload.matches(info, "tun0"));
    assert!(!Link::Xfrm(17).matches(info, "tun0"));
}
