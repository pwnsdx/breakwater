# Breakwater Rust libraries and Linux relay

The Rust relay shapes IPv4 traffic through an established **OpenVPN or
IKEv2/IPsec entry**. It connects a separate **OpenVPN TCP exit** through that
interface. Both gateways can use stock software. The exit needs a dedicated
[local OpenVPN client](codec/README.md) to report authenticated replies to Rust.

```text
application → TUN → Rust relay + local OpenVPN client
                     ↓ paced TCP stream inside the entry
               OpenVPN or IKEv2/IPsec gateway → OpenVPN TCP gateway → destination
```

This is experimental software for an authorized lab. Get permission for two
simultaneous tunnels and sustained diagnostic traffic. A compatible route
between gateways is essential. The relay sends cover even while idle. The
Economy schedule budgets 912 bytes per 38 ms, a ceiling of 192 kbit/s in
each direction before protocol overhead. Historical trials used roughly
0.19–0.27 GB/hour combined. Actual usage depends on the entry and link.
Slow links, CPU contention and sustained transfers can end a session.

## Userspace TCP

The [adapter](transport/src/lib.rs) connects to a TCP exit through an existing
packet tunnel. It runs one smoltcp connection, with no system route to the exit.
The caller supplies a trusted entry, a private local stream to an exit codec,
a private socket carrying **authenticated** plaintext and load receipts,
and a protected device. It must own the policy, endpoints, DNS and capture
throughout setup and teardown. It must also block bypass traffic including
IPv6. This crate alone cannot provide a system kill switch.

Drive one `Relay` with elapsed monotonic milliseconds. Attach the exit
datagram socket after authentication and expose the device only after
`admitted()`. Discard the generation on any error. The optional `test-peer`
feature exposes a synthetic remote endpoint only for tests.

```sh
cd rust
cargo test --locked -p breakwater-core -p breakwater-transport
```

The scheduler now rolls the position within each 120-slot period without
resetting the reply ledger. A virtual-clock test runs 19,000 periods (over
24 hours) with one admission. This removes the old 1,000-period software
limit. It says nothing about network uptime, codec rekeying or battery life.

The Linux relay and the userspace adapter hold at most 48 queued
application packets. At the limit they stop reading the device until the
encoder consumes a packet. This keeps the slot rate fixed during an upload
burst. The operating system may still queue or drop excess traffic. A
stalled codec, late replies and an excessive return balance remain terminal.

The userspace TCP client allocates its receive window before it can
calibrate the connection. The old 2,736-byte buffer held only 114 ms of
traffic at 192 kbit/s. A longer round trip could stall replies even on
an idle, lossless link. The window now holds 11 slots (10,032 bytes),
enough for the longest accepted flight of nine slots plus two for window
updates. Each read grant still consumes at most 912 bytes. The larger
window can change packet bursts on the entry link. The published
classification results predate this change.

### Sustained downloads

Application data and cover replies share an ordered TCP stream. Asking for
even the minimum 128-byte reply every 38 ms would require another 27 kbit/s
on a saturated return path. The userspace adapter keeps the 912-byte write
and the scheduled read grant. After prefill, it can replace an OCC request
with an equally sized one-way OCC load. A stock OpenVPN peer consumes that
load locally. No receipt is expected for it.

The controller spends a whole slot of surplus above the startup cushion,
or drains a measured backlog. To qualify as backlogged, the current or
last completed request must have waited behind at least 11 slots of settled
records, with IP data settling in the last three intervals. During that
drain the return goal can shrink once debt reaches 11 slots. Missed reads
cannot be made up later. If no request remains, the controller asks for
at least 128 bytes to keep the reply clock running.

At 24 pending requests or 24 slots of service ahead of the oldest request,
the adapter holds new application packets. It finishes partial records and
continues the same schedule. Excess outstanding cover above prefill can
reduce the next goal after a pause. The ledger holds at most 120 requests.
Every requested receipt must match in order. Only complete, authenticated
records settled since issue earn time, 38 ms per 912 bytes beyond the
initial 900 ms. A preview alone earns nothing. A gap of 900 ms in settlement
with a reply outstanding still ends the session. The separate 4.56 s age
limit gains 38 ms for each subsequent one-way slot, up to 13.68 s total.
The Linux reference relay retains its original 900 ms deadline.

For eligible IPv4 TCP connections, the [adapter](transport/src/window.rs)
limits the advertised receive window to 16 KiB, about 680 ms of service
before overhead. It tracks up to 128 handshakes, respects negotiated
scaling and smaller windows, and updates the TCP checksum. It skips
fragments, unsupported options and untracked connections. UDP and the
aggregate of concurrent senders can still overwhelm the queue.

The [sustained tests](transport/src/sustained_tests.rs) exercise a growing
TCP sender and a separate stream of 2,800 datagrams at 35, 160 and 320 ms
round trips. Each run mixes in 61 small queries across 40 periods. They
check the write clock, aggregate read volume and delivery. A short read
can still reveal a transition back to idle. Neither these synthetic
workloads nor the [ordered burst test](core/src/queued_tests.rs) establish
equivalent privacy on the wire.

The [delayed TCP tests](transport/src/mobile_tests.rs) run two smoltcp
endpoints on a virtual clock. They check four application exchanges at
170, 300, 330 and 334 ms round trips and recovery after a 450 ms pause
on the return path at 300 ms. These trials use no physical network.

On a calibrated five-slot reserve, both transports can preview up to
1,824 bytes already buffered after a scheduled read. Only complete records
go to the authenticated decoder. The next reads skip the forwarded bytes.
Validation is immediate, settlement waits for the scheduled read cursor.
The smoltcp test checks that three queued records can reach the decoder in
one grant while only 912 bytes leave the TCP receive window. With a deeper
reserve the same test needs three grants. The two-period difference is a
best-case mechanism check, not an end-to-end speed measurement.

## Reuse the Rust crates

| Package | Responsibility |
| --- | --- |
| [breakwater-core](core/src/lib.rs) | Portable Economy controller, timing, slot packing and authenticated return accounting. Uses the Rust standard library without external dependencies. |
| [breakwater-transport](transport/src/lib.rs) | Userspace TCP over an existing entry on Unix. Accepts raw IPv4 or Darwin frames. |
| [breakwater-relay](relay/src/lib.rs) | Linux socket binding, codec launch, TUN handoff, calibration, pacing, buffering and optional arrival preview. |
| [breakwater-cli](cli/src/main.rs) | The standalone `breakwater` binary. Its [provider adapter](cli/src/options.rs) handles entry names, trust files and the exit profile. |

For a downstream Cargo project, resolve a reviewed commit with
`git rev-parse HEAD` in this checkout, then use its **full hash** for
`--rev`. Run the following in the downstream project after setting
`REV` to that hash.

```sh
cargo add breakwater-core --git https://github.com/pwnsdx/breakwater --rev "$REV"
cargo add breakwater-relay --target 'cfg(target_os = "linux")' --git https://github.com/pwnsdx/breakwater --rev "$REV"
```

Commit the resulting lockfile. Only the core is needed for platform-neutral
simulations. A Linux launcher implements [Provider](relay/src/lib.rs)
and passes its parser to `breakwater_relay::command`. It must restrict
allowed peers and interfaces, supply a fixed authenticated profile, and
own the entry and any host policy. The relay holds any registration guard
for the lifetime of the selected connection. No privileged launcher should
accept arbitrary executable paths or raw profiles from another process.

For regression tests enable the core's `test-vectors` feature on a
dev-dependency and call `breakwater_core::test_vectors::assert_economy()`.
It checks two [deterministic traces](core/src/test_vectors.rs) from the
original standalone release, including admission, a delayed encoder,
spanning records, cover targets and read grants. The feature is off in
normal builds.

## Build and check

Use Linux with a recent Rust toolchain, rustfmt and Clippy. CI uses Rust
1.99.1. From the repository root, run

```sh
make rust-check
rust/target/release/breakwater --help
```

This checks formatting and lints, runs the default and optional
`arrival-preview` suites, and builds the default release. It uses no VPN
account or network privileges. The tests use synthetic messages, loopback
and local sockets. To check the Python results, the Rust relay and the
dedicated exit client together, first obtain the [pinned archive and build
dependencies](codec/README.md#build), then run

```sh
make ci OPENVPN_ARCHIVE=/path/to/openvpn-2.7.10.tar.gz
```

The Python replay remains independent. See [reproduce the analysis](../README.md#reproduce-the-analysis).
Neither the replay nor CI connects to a VPN.

## Prepare a disposable lab

1. Install iproute2 and enable Linux TUN and network namespaces. Create a
   dedicated system user and group named `breakwater`, both with nonzero
   IDs, no login and no other workloads. The launcher runs as root, then
   starts the OpenVPN client under that account with no new privileges.
2. Install both programs from the build above. The binaries, trust files
   and their parent directories must be root-owned, free of symlinks and
   unwritable by group and others.

   ```sh
   sudo install -D -o root -g root -m 0755 rust/target/release/breakwater /usr/local/sbin/breakwater
   sudo install -D -o root -g root -m 0755 rust/target/breakwater-openvpn /usr/local/libexec/breakwater-openvpn
   ```

3. Supply the exit lab's single PEM CA certificate at
   `/etc/breakwater/ca.crt` and its OpenVPN static key at
   `/etc/breakwater/tls-crypt.key` (mode 0600). Keep both outside the
   repository. The fixed client profile requires username/password
   authentication, a certificate for server use with an exact common name,
   TLS 1.2 or newer, tls-crypt, uncompressed AES-256-GCM, P_DATA_V2 and
   an RFC 1918 IPv4 tunnel address. It requires compatible MTU load replies.
   Exits requiring a client certificate or a different control channel
   configuration are unsupported.
4. Establish the entry separately and check the route to a distinct exit.
   Use unprivileged application traffic only after admission. The relay
   checks the interface type, binds its exit socket to that device and
   checks the binding again after connecting. The entry client remains
   responsible for authentication, routing, firewall rules and recovery.

| Entry | Linux device | Validation |
| --- | --- | --- |
| OpenVPN UDP or TCP | `tun0`, `tun1`, … | Active TUN |
| OpenVPN with data channel offload | `ovpn0` or `tun0`, … | Active `ovpn` link |
| strongSwan IKEv2, userspace IPsec | `ipsec0`, `ipsec1`, … | Active TUN |
| strongSwan IKEv2, route-based kernel IPsec | e.g. `xfrm42` | Active XFRM link whose nonzero interface ID equals the numeric suffix |

Policy-only IPsec without a suitable interface is unsupported. An interface
name cannot prove the identity of the entry or the presence of a working SA.
Check those using the entry client before starting Breakwater.

## Run in a private network namespace

In a root shell, supply a **root-owned 0600 file** with the test username
and password on separate lines, or a private pipe that closes after those
two lines. Keep login data out of command arguments and logs. The example
uses a documentation address. Replace it, the TCP port and the certificate
common name with the authorized lab values.

```sh
# For an OpenVPN entry
/usr/local/sbin/breakwater --authorized-cover --entry tun0 \
    --exit 192.0.2.10:1194 --server-name exit.lab < /run/lab-login

# For a strongSwan entry, run this instead
/usr/local/sbin/breakwater --authorized-cover --entry ipsec0 \
    --exit 192.0.2.10:1194 --server-name exit.lab < /run/lab-login
```

The relay stays in the foreground. It authenticates the exit, checks six
probe replies and fills the stream reserve. Wait for `READY <pid> <address>`
on stdout. The process now owns a private network namespace with a
nonpersistent `shape0` TUN and an IPv4 default route. A lab supervisor can
enter that network namespace using the reported PID and start an
unprivileged test process there. Use an IP address for the first check.
Configure a resolver reachable through the exit for applications that need
DNS. The host's ordinary applications and DNS settings stay unchanged.
A network namespace alone does not isolate a workload's filesystem, local
Unix sockets or host services.

Stop the relay with Ctrl-C and terminate the workload. On a failed
handshake, missed deadline, stall or loss of the stream, discard the
session and start a fresh one. An exit before `READY` means admission
failed. Diagnostics go to stderr. Do not retry on a plain entry as a
fallback.

## Optional host integration

`--whole-device` goes immediately after `--authorized-cover`. This interface
is for an **external privileged supervisor**. The relay reserves a host
TUN named `bw0` and prints `READY <address>` when calibrated. The interface
remains down until the supervisor configures it. Enabling this flag alone
does **not** protect host traffic.

The supervisor must block ordinary traffic before launching the relay,
preserve routes for both VPN transports, allow the relay's marked
(`0x42574d4b`) root TCP socket only through the specified entry to the
chosen exit, and keep the entry unavailable to applications. After
`READY`, it must assign the address to `bw0` with MTU 1280, verify protected
IPv4 routing and DNS, and prevent IPv6 and LAN bypasses before allowing
application traffic. Maintain the block across failures, reconnects and
interface removal. The launcher owns the TUN descriptor. Losing the relay
removes the device and attached routes. Firewall policy must outlive it.

## What was checked

Five isolated Linux ARM64 smoke trials exercised the standalone relay and
the local OpenVPN 2.7.10 exit client against a stock OpenVPN 2.5.11 exit
server. Namespace mode used OpenVPN UDP and strongSwan `ipsec0`. Host
mode with a lab supervisor used OpenVPN UDP, OpenVPN TCP and strongSwan
`ipsec0`. Each trial carried UDP and TCP. Incorrect certificate names and
invalid logins failed before readiness. The host trials also checked
entry loss or abrupt relay termination. DCO and kernel XFRM have interface
validation tests only. These were compatibility checks in a separate lab,
outside CI. The lab supervisor and original collection environment are
outside this release.

The [Economy controller](core/src/controller.rs), [scheduler](core/src/schedule.rs),
[stream framing](core/src/slots.rs) and [receive logic](transport/src/ingress.rs) implement
the relay. The [arrival preview](transport/src/arrival.rs) is an opt-in research
feature. The published [OpenVPN](../paper/breakwater.pdf) and
[IKEv2](../research/ipsec.md) measurements predate this standalone build.
They do not establish protection for arbitrary workloads. Timing, packet
sizes and the cover schedule can remain identifiable.

## Licensing

The standalone Rust relay and tests are [MIT licensed](LICENSE). The
separate OpenVPN client patch has [OpenVPN's GPL terms and exceptions](codec/README.md#license).
No provider profiles, credentials, application code or privileged VPN
service are included.
