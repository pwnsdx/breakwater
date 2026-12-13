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
between gateways is essential. Both schedules send cover while idle.
The Linux command and `Relay::new` keep the reference rate of 192 kbit/s
per direction. Historical trials used roughly 0.19–0.27 GB/hour combined.
The higher rate requires an explicit userspace API choice. On a fast path,
budget **1.5 GB or more per hour**, including both directions. Actual
usage depends on the entry and link.
Slow links, CPU contention and sustained transfers can end a session.

## Userspace TCP

The [adapter](transport/src/lib.rs) connects to a TCP exit through an existing
packet tunnel. It runs one smoltcp connection, with no system route to the exit.
The caller supplies a trusted entry, a private local stream to an exit codec,
a private socket carrying **authenticated** plaintext and load receipts,
and a protected device. It must own the policy, endpoints, DNS and capture
throughout setup and teardown. It must also block bypass traffic including
IPv6. This crate alone cannot provide a system kill switch.

Drive one `Relay` with elapsed monotonic milliseconds. Keep all descriptors
nonblocking. On Apple set `SO_NOSIGPIPE` on the local stream. Attach the exit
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

### Choosing a clock before application traffic

Use the [userspace adapter](transport/src/userspace.rs) with the same
entry and exit plumbing for either clock. The following construction
selects the higher continuous data rate. Obtain consent before using it.

```rust
use breakwater_transport::{Cadence, Framing, Relay};

let relay = Relay::with_cadence(local, peer, seed, Framing::Raw, Cadence::Responsive)?;
```

| Property | `Cadence::Reference` | `Cadence::Responsive` |
| --- | ---: | ---: |
| Stream bytes per write or maximum read | 912 | 1,152 |
| Interval in milliseconds | 38 | 6, 8, 10, 12, 14, 16, 19, 22, 26, 32 or 38 |
| Stream ceiling each way | 192 kbit/s | 243–1,536 kbit/s |
| Receive capacity before the SYN | 11 slots | 24 slots |
| Startup writes | 11–19 | 31 |
| Complete-record preview | Two slots at the five-slot reserve, otherwise zero | Up to 23 slots, subject to accounting headroom |

The [capacity example](core/examples/capacity.rs) checks the byte
position of every completed upload against the slot packer. Run it
with `-- --responsive` after the Cargo example name for
[all eleven periods](core/examples/capacity-responsive.csv). A single
slot at this width can encode an entire 1,081-byte IP packet after
the minimum control record. With a full queue of 1,280-byte datagrams
at 6 ms the ideal UDP application upload is 1,415 kbit/s. This excludes
stalls, traffic in other flows and missed deadlines.

Both clocks check six authenticated replies for consistent framing and
apply the same delay admission bound. In the [responsive policy](core/src/cadence.rs)
the last four requests cross two encrypted request sizes with two reply
targets. Comparing matched pairs gives a rough serialization cost for each
direction. The slower estimate plus 25% sets an initial interval floor.
The controller also budgets the worst round trip of those four probes,
one observed delay range, the encoder lead and three slots of window
headroom. It falls back to 38 ms when no faster interval qualifies.

Twenty-seven initial writes build a reserve. Four more grant reads before
device admission. At a clean record boundary the relay reuses the first
ten writes as a [spacing sample](transport/src/train.rs) at 6 ms. All
other startup writes use the initial interval limited to 14–26 ms.
Only the contiguous prefix present before the first read grant counts.
The decoder must authenticate every sampled record at the expected size.
No extra read or request is issued. Missing, ambiguous or late evidence
leaves the initial choice in place.

For pairs at least three writes apart, take the larger of elapsed
transmit and receive time per slot. The upper median sets the revised
floor. A verified prefix of six to nine can only slow the clock. All
ten are required to speed up. Selecting 6 ms also requires the initial
choice to be 6 ms and at least 15 of 28 pairs to support 7.5 ms or less.
Both decisions obey the same flight budget. A noisy path can still
produce a poor estimate.

The clock stays fixed from admission until a fresh connection. A full
transmit queue can defer preparation by whole intervals. Incomplete
encoding has a 300 ms grace period after the first missed boundary.
A late wakeup never produces a burst of missed writes or extra grants.
The [codec buffer](transport/src/codec.rs) holds an unsent local stream
suffix during backpressure. No new read can overtake it.

### Filling the return stream

Cover and application records share a FIFO. A read grant removes at most
one slot from the receive window. The [decoder](transport/src/ingress.rs)
can also authenticate complete records already buffered beyond the read
head. Later reads skip any forwarded prefix. The responsive controller
uses the current total of unconsumed authenticated IP bytes to reduce
new requests. It records how many of those bytes already displaced cover.
When a read reaches an IP record, only its unreserved suffix earns credit.
Preview and settlement together count a byte once. A preview never
releases TCP space, retires a receipt or refreshes the silence deadline.

On the next scheduled read, the responsive adapter can look past cover
that is already authenticated. Let A count the encrypted lengths of
validated return records after calibration and C count all bytes removed
from the stream, including the handshake. At most C of those A bytes
can have left the receive queue. Cap the positive difference by the
forwarded prefix, then subtract every unsettled IP byte, including any
record that spans the read head. The positive remainder is a lower
bound on buffered cover.

A second bound survives frequent key changes. Count only authenticated
full-slot cover. Debit a whole slot as soon as the second length byte
identifies any full-slot record at the read head. A split prefix costs
one extra byte. A full-size IP record cancels its own debit only after
retirement. Unreported control frames of other sizes cannot consume
this bound. The two bounds may overlap, so use the larger one once.
Only that many bytes may extend the ordinary preview, still within
23 slots. Both bounds rely on the negotiated fixed record overhead.
Peeking never creates an extra read or a write.

The [ledger](core/src/controller.rs) can substitute equally sized one-way
padding for a request while another remains outstanding. This keeps small
mandatory replies from filling a busy download queue. After the one-slot
opening surplus, each ordinary reduction requires authenticated bytes.
An earlier slow reply cannot keep reducing cover after a burst ends.

The responsive controller also stops requesting more cover once it
already has 28 slots' worth outstanding. This leaves four slots above
the receive window to absorb a partially read frame and interruptions
during key changes. Excess requests suppressed at this mark incur no
new deficit and grant no service credit. A short reply uses one whole
receipt position. For a slot of Q bytes, n outstanding requests and P
outstanding bytes, the next nonzero request must be at least
`28Q - P - (31 - n)Q` bytes. That keeps 28Q reachable within the 32
positions. Retiring a receipt frees a position and removes at most Q
bytes, so retirement preserves this bound. A run of short messages
cannot permanently drain the standing queue.

After three receive windows (72 slots) of authenticated service behind
the current oldest request, the relay may advance one slot to ease the
queue before the input brake. It records the unpaid bytes as a deficit.
Only a full substitution can draw on the advance. It never makes a
fractional reply smaller. A fresh request, an unconsumed preview or
waiting longer cannot renew that slot of credit. At 28Q the relay
already suppresses further requests and takes no advance.

At 32 outstanding receipts the relay always pads. Suppressed requests
count toward the same input brake until a receipt settles. At this
limit device traffic can share slots only while authenticated service
is less than three intervals old. At 84 slots of service behind one
request, new input waits even during a continuous download. Already
started records finish.
The reference policy keeps its original delay test, 24-receipt input
threshold and 24-slot service brake.

With receipts outstanding, 900 ms of silence in authenticated settlement
still ends the session. The paced userspace controller gives a pending
request time for actual service since issue. One unit of time is 38 ms
on the reference path and at least 14 ms on the faster one. Its absolute
age limit starts at 120 units and grows by one per later one-way slot,
up to 360 units. Every receipt must match in order.

On the faster clock a sudden loss of capacity can make real data take
longer to drain than its original slot budget. At each whole quantum of
authenticated settlement, the controller records the excess time over
that budget, capped at 38 ms total per interval. It discounts the first
interval that could straddle issue. Only service since the request can
extend its intermediate drain deadline. Neither the absolute age limit
nor the 900 ms silence limit changes. A delayed ACK, a preview and a
local timer by themselves buy no extra time. The Linux socket relay
keeps the original fixed 900 ms deadline.

### Sharing a stream under load

For ordinary IPv4 TCP flows, the [window tracker](transport/src/window.rs)
remembers up to 128 handshakes. The responsive adapter starts at 4 KiB
and shares a soft 30 KiB per direction among recent senders. A share is
normally 4–24 KiB, subject to TCP scaling, credit already advertised and
the receiver's smaller or closed window. The adapter updates checksums
and skips fragments, unsupported options and untracked connections.
The [queue](transport/src/queue.rs) can fit a short packet from a different
flow before a bulk packet only when both can start in the same slot.
UDP and simultaneous senders can still exceed capacity.

The exit connection coalesces ACKs for up to 6 ms. A single missing
full-sized segment can stall every application. The [recovery path](transport/src/recovery.rs)
keeps a run of at most 24 transmitted segments and requires an exact match
to the TCP send queue. It maps up to four separate selective ACK ranges to
bits relative to the cumulative ACK. At least three distinct full segments
past a gap must be present. Each qualifying packet can trigger one early
repeat of the original ciphertext, once per segment. To move further into
the first gap before its head advances, every previous repeat in that gap
must have strictly less evidence with the same nearest received segment.
Partial gaps, ambiguous feedback and a retry by TCP at the head fall back
to the stack. The [tests](transport/src/recovery_tests.rs) cover sequence
wrap, reordered ranges, repeated reports and a busy peer.

The responsive sender reserves space for at least 16 slots in its upper
limit on outstanding data, including the write in preparation. This gives
room for twelve missing segments and three later ones without changing the
scheduled rate. It does not guarantee recovery of a particular burst.
Neither a repeat nor an ACK credits an application read. Loss, queue
pressure, partial segments and timing can remain visible.

On the receive side, smoltcp 0.14 can discard a delayed data segment
when a later segment already advanced the cumulative acknowledgment.
The [responsive adapter](transport/src/resequence.rs) holds up to six
intact future segments for at most 32 ms from the first gap. It releases
them as soon as the TCP receive queue advances. A full buffer or an
expired deadline returns the gap to normal TCP recovery. This changes
neither the scheduled read allowance nor the silence deadline.

The [mobile](transport/src/mobile_tests.rs) and [sustained](transport/src/sustained_tests.rs)
tests exercise delayed connections, stalls, datagrams, concurrent short
requests and downloads across the supported clocks. They check volume,
ordering and recovery. These checks do not establish anonymity.

The [integer model](../research/responsive/ledger.py) checks the
receipt and byte invariants separately with Z3. Run
`python3 research/responsive/ledger.py --check` from the repository
root with the optional Z3 Python bindings. A [Rust regression](core/src/controller_tests.rs)
exercises reservation and retirement across 50,000 preparations with
bursts, quiet intervals and service pauses. The integer model assumes
correct authentication, framing and FIFO settlement. It does not model
timers, the network or implementation equivalence.

## Reuse the Rust crates

| Package | Responsibility |
| --- | --- |
| [breakwater-core](core/src/lib.rs) | Portable reference and responsive clocks, slot packing and authenticated return accounting. Uses the Rust standard library without external dependencies. |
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
feature. The original [OpenVPN](../paper/breakwater.pdf) and
[IKEv2](../research/ipsec.md) measurements predate this standalone build.
The [responsive study](../paper/responsive.pdf) evaluates the userspace
adapter on both entry protocols. Its [revision history and test results](../research/responsive/README.md)
separate transfer speed, timing inference and loss recovery. Both
[one-hour embedded trials](../research/responsive/integration.md) timed out.
Timing, packet sizes and the cover schedule can remain identifiable.

## Licensing

The standalone Rust relay and tests are [MIT licensed](LICENSE). The
separate OpenVPN client patch has [OpenVPN's GPL terms and exceptions](codec/README.md#license).
No provider profiles, credentials, application code or privileged VPN
service are included.
