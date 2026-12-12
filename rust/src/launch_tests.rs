use super::*;

fn parse(fields: &str) -> io::Result<Options> {
    Options::parse(
        &fields
            .split_whitespace()
            .map(str::to_owned)
            .collect::<Vec<_>>(),
    )
}

#[test]
fn accept_supported_entries_and_pin_the_exit_name() {
    for entry in ["tun0", "ovpn1", "xfrm42", "ipsec0", "ipsec123456"] {
        for port in [443u16, 1194, 2121, 65535] {
            let dial =
                format!("--entry {entry} --exit 192.0.2.10:{port} --server-name vpn.example");
            let options = parse(&dial).unwrap();
            assert_eq!(options.exit.port(), port);
            assert_eq!(options.server_name, "vpn.example");
            assert!(!options.whole_device);
            assert!(
                parse(&format!("--whole-device {dial}"))
                    .unwrap()
                    .whole_device
            );
        }
    }
    for bad in [
        "",
        "--entry",
        "--entry tun0",
        "--exit 192.0.2.10:1194",
        "--entry eth0 --exit 192.0.2.10:1194",
        "--whole-device --whole-device --entry tun0 --exit 192.0.2.10:1194",
        "--entry bw0 --exit 192.0.2.10:1194",
        "--entry ipsec --exit 192.0.2.10:1194",
        "--entry ipsec12345678901 --exit 192.0.2.10:1194",
        "--entry ipsec-1 --exit 192.0.2.10:1194",
        "--entry xfrm0 --exit 192.0.2.10:1194",
        "--entry tun0 --exit 192.0.2.10:1194 --mark 0",
        "--entry tun0 --entry tun2 --exit 192.0.2.10:1194",
        "--entry tun2 --exit 192.0.2.10:1194 --exit 192.0.2.20:1194",
        "--entry tun0 --exit 192.0.2.10:1194 --config /tmp/arbitrary",
        "--entry tun0 --exit 192.0.2.10:1194 --engine /tmp/arbitrary",
        "--entry tun0 --exit 192.0.2.10:1194 --profile",
        "--entry tun0 --exit 192.0.2.10:1194 --profile auto",
        "--profile economy --entry tun0 --exit 192.0.2.10:1194 --profile economy",
        "--entry tun0 --exit example.org:1194",
        "--entry tun0 --exit 127.0.0.1:1194",
        "--entry tun0 --exit 0.0.0.0:1194",
        "--entry tun0 --exit 169.254.1.1:1194",
        "--entry tun0 --exit 224.0.0.1:1194",
        "--entry tun0 --exit 192.0.2.10:0",
        "--entry tun0 --exit [::1]:1194",
        "--entry tunA --exit 10.77.0.1:1195",
        "--entry tun0 --exit 192.0.2.10:1194 --server-name other",
    ] {
        assert!(
            parse(&format!("{bad} --server-name vpn.example")).is_err(),
            "{bad}"
        );
    }
    let base = "--entry ipsec0 --exit 192.0.2.10:1194";
    assert!(parse(base).is_err());
    for name in ["", "-config", "name#change", "a/b", "b;foo", "a\nverb 9"] {
        assert!(!profile::valid_name(name));
    }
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
    let login = Login::parse(b"user\npass\n").unwrap();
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
fn ikev2_requires_the_right_kind_and_xfrm_identifier() {
    let tun = r#"[{"ifname":"ipsec0","flags":["UP","LOWER_UP"],"linkinfo":{"info_kind":"tun","info_data":{"type":"tun"}}}]"#;
    assert!(valid_link(tun.as_bytes(), "ipsec0"));
    for name in ["xfrm42", "ovpn1", "eth0", "ipsec", "bw0"] {
        assert!(!valid_link(tun.replace("ipsec0", name).as_bytes(), name));
    }
    let xfrm = r#"[{"ifname":"xfrm42","flags":["UP"],"linkinfo":{"info_kind":"xfrm","info_data":{"if_id":"0x2a"}}}]"#;
    assert!(valid_link(xfrm.as_bytes(), "xfrm42"));
    for (id, valid) in [
        ("42", true),
        ("1", false),
        ("null", false),
        (r#""0x2b""#, false),
    ] {
        let link = xfrm.replace(r#""0x2a""#, id);
        assert_eq!(valid_link(link.as_bytes(), "xfrm42"), valid);
    }
    assert!(!valid_link(
        xfrm.replace("xfrm", "tun").as_bytes(),
        "xfrm42"
    ));
}

#[test]
fn require_matching_active_tun_or_offload_interface() {
    let link = r#"[{"ifname":"tun0","flags":["UP","LOWER_UP"],"linkinfo":{"info_kind":"tun","info_data":{"type":"tun"}}}]"#;
    assert!(valid_link(link.as_bytes(), "tun0"));
    assert!(!valid_link(link.as_bytes(), "ovpn1"));
    for down in [
        link.replace("UP", "DOWN"),
        link.replace("LOWER_UP", "NO-CARRIER"),
        link.replace("tun", "tunbridge"),
        link.replace("type\":\"tun", "type\":\"tap"),
        "[]".into(),
        "data".into(),
    ] {
        assert!(!valid_link(down.as_bytes(), "tun0"));
    }
    assert!(valid_link(
        br#"[{"ifname":"ovpn1","flags":["UP"],"linkinfo":{"info_kind":"ovpn"}}]"#,
        "ovpn1"
    ));
}

#[test]
fn economy_is_implicit_and_the_only_accepted_alias() {
    let args = "--entry tun0 --exit 192.0.2.10:2121 --server-name vpn.example";
    let implicit = parse(args).unwrap();
    let explicit = parse(&format!("--profile economy {args}")).unwrap();
    assert_eq!(
        (implicit.entry, implicit.exit),
        (explicit.entry, explicit.exit)
    );
    for name in ["legacy", "balanced", "maximum"] {
        assert!(parse(&format!("{args} --profile {name}")).is_err());
    }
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
fn strict_profile_isolates_the_remote_and_requires_one_trust_anchor() {
    const CA: &str = "-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----";
    const KEY: &str = "# generated key\n-----BEGIN OpenVPN Static key V1-----\ntest\n-----END OpenVPN Static key V1-----";
    for port in [None, Some(43030)] {
        let config = profile::render(2121, "vpn.example", port, CA, KEY).unwrap();
        assert_eq!(
            config.lines().filter(|l| l.starts_with("remote ")).count(),
            1
        );
        assert_eq!(
            config.contains("\nsocks-proxy 127.0.0.1 43030 stdin\n"),
            port.is_some()
        );
        for line in [
            "remote 127.0.0.1 2121",
            "remote-cert-tls server",
            "verify-x509-name vpn.example name",
            "tls-version-min 1.2",
            "data-ciphers AES-256-GCM",
            "cipher AES-256-GCM",
            "disable-dco",
            "auth-nocache",
            "auth-user-pass",
            "allow-compression no",
            "dns-updown disable",
            "route-nopull",
            "pull-filter ignore \"route\"",
            "pull-filter ignore \"verb\"",
            "<ca>",
            "<tls-crypt>",
        ] {
            assert!(config.lines().any(|l| l == line), "missing {line}");
        }
        for bad in [
            "data-ciphers-fallback",
            "redirect-gateway ",
            "route-ipv6 ",
            "auth-retry interact",
            "route ",
        ] {
            assert!(!config.lines().any(|l| l.starts_with(bad)));
        }
        assert!(!config.contains("CBC"));
    }
    for bad in [
        "".into(),
        format!("{CA}\nverb 9"),
        format!("{CA}\n{CA}"),
        CA.replace("test", "</ca>"),
    ] {
        assert!(profile::render(2121, "server", None, &bad, KEY).is_err());
    }
    assert!(profile::render(2121, "server", None, CA, CA).is_err());
    assert!(profile::render(2121, "server\nremote bad", None, CA, KEY).is_err());
}

#[test]
fn read_secrets_only_from_a_private_regular_file_or_pipe() {
    let (reader, writer) = nix::unistd::pipe().unwrap();
    nix::unistd::write(&writer, b"test\nvalue\n").unwrap();
    drop(writer);
    assert!(Login::read(reader).is_ok());
    let (reader, writer) = nix::unistd::pipe().unwrap();
    nix::sys::stat::fchmod(&reader, nix::sys::stat::Mode::from_bits_truncate(0o644)).unwrap();
    nix::unistd::write(&writer, b"test\nvalue\n").unwrap();
    drop(writer);
    assert!(Login::read(reader).is_err());
    assert!(Login::read(fs::File::open("/dev/null").unwrap()).is_err());
    let mut file = tempfile::NamedTempFile::new().unwrap();
    file.write_all(b"test\nvalue\n").unwrap();
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o644))
        .unwrap();
    assert!(Login::read(file.reopen().unwrap()).is_err());
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o600))
        .unwrap();
    assert_eq!(
        Login::read(file.reopen().unwrap()).is_ok(),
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
        assert!(Login::parse(bad.as_bytes()).is_err());
    }
    let login = Login::parse(b"user\r\nsecret\\word\r\n").unwrap();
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
