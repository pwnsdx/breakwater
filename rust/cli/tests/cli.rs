#![cfg(target_os = "linux")]

use std::process::{Command, Output, Stdio};

fn invoke(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_breakwater"))
        .env_clear()
        .stdin(Stdio::null())
        .args(args)
        .output()
        .expect("run standalone binary")
}

#[test]
fn help_identifies_both_entries_and_the_exit_requirement() {
    let output = invoke(&["--help"]);
    assert!(output.status.success());
    let usage = String::from_utf8(output.stdout).unwrap();
    for phrase in [
        "OpenVPN",
        "IKEv2",
        "TCP exit",
        "--server-name",
        "--authorized-cover",
        "idle",
        "external supervisor",
    ] {
        assert!(usage.contains(phrase), "missing {phrase}");
    }
}

#[test]
fn no_launch_without_consent_or_with_an_incomplete_configuration() {
    for entry in ["tun0", "ipsec0"] {
        let output = invoke(&[
            "--entry",
            entry,
            "--exit",
            "192.0.2.42:1194",
            "--server-name",
            "lab.example",
        ]);
        assert!(!output.status.success());
        assert!(output.stdout.is_empty());
        assert!(
            String::from_utf8(output.stderr)
                .unwrap()
                .contains("--authorized-cover")
        );
        let missing_identity = invoke(&[
            "--authorized-cover",
            "--entry",
            entry,
            "--exit",
            "192.0.2.42:1194",
        ]);
        assert!(!missing_identity.status.success());
        assert!(missing_identity.stdout.is_empty());
        assert!(
            String::from_utf8(missing_identity.stderr)
                .unwrap()
                .contains("--server-name")
        );
    }
}

#[test]
fn binary_carries_the_relay_license() {
    let output = invoke(&["--license"]);
    assert!(output.status.success());
    assert_eq!(output.stdout, include_bytes!("../../LICENSE"));
}
