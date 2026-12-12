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

fn valid_link(data: &[u8], name: &str) -> bool {
    entry_link(name).is_some_and(|link| link.matches(data, name))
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
fn shared_economy_decisions() {
    breakwater_core::test_vectors::assert_economy();
}

#[test]
fn launch_plan_keeps_entry_constraints_and_host_policy() {
    for (name, expected) in [
        ("tun0", Link::TunOrOffload),
        ("ovpn0", Link::Offload),
        ("ipsec0", Link::Tun),
        ("xfrm42", Link::Xfrm(42)),
    ] {
        let args = format!("--entry {name} --exit 192.0.2.1:1194 --server-name test");
        let private = parse(&args).unwrap();
        assert!(private.launch().host.is_none());
        let provider = parse(&format!("--whole-device {args}")).unwrap();
        let launch = provider.launch();
        assert_eq!((launch.entry, launch.link), (name, expected));
        let host = launch.host.unwrap();
        assert_eq!((host.interface, host.mark), ("bw0", 0x4257_4d4b));
        assert_eq!(launch.exit.to_string(), "192.0.2.1:1194");
    }
}
