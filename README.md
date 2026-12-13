# ![Breakwater](assets/breakwater.svg)

**Client-side traffic shaping for OpenVPN and IKEv2/IPsec**

[Read the paper](paper/responsive.pdf) · [Compare with DAITA](#breakwater-and-mullvad-daita) · [Rust implementation](rust/README.md) · [Replay the study](#reproduce-the-analysis) · [Data and methods](research/responsive/README.md)

A VPN encrypts the content of a message. The time it was sent and the size of the reply can still be visible on the access link. Breakwater experiments with making quiet periods, regular messages and bursts look more alike to a passive observer.

The client sends a paced stream through two tunnels. When applications are quiet, encrypted diagnostic replies supply cover. As traffic increases, application records replace some of that cover. Both gateways can run stock software.

Think of [constant-bitrate Opus audio with silence suppression turned off](https://www.rfc-editor.org/rfc/rfc7587#section-3.1.2). Breakwater applies a similar idea to tunnel bytes. The client keeps a steady budget during silence, while TCP and the network still influence the packets an observer sees.

| Entry | Separate exit | Evidence |
| --- | --- | --- |
| OpenVPN over UDP or TCP | OpenVPN over TCP | [Encrypted UDP entry trials](research/responsive/release-http.json) · [Original study](paper/breakwater.pdf) |
| IKEv2/IPsec via strongSwan | OpenVPN over TCP | [Encrypted ESP trials](research/responsive/release-ike.json) · [IPsec study](paper/ipsec.pdf) |

> [!WARNING]
> **Experimental.** The fastest schedule can use **over 1.5 GB per hour** including overhead, even while idle. Both recent one-hour tests of the embedded client ended in a timeout. No live Mullvad comparison or physical iPhone endurance test was performed. Use only where you have permission to run both tunnels and sustained diagnostic traffic.

## Faster service on a stock exit

[Research paper](paper/responsive.pdf) · [LaTeX source](paper/responsive.tex) · [Results and controls](research/responsive/comparison.md) · [Experiments that did not advance](research/responsive/experiments.md)

The portable Rust adapter now measures the path before admitting application traffic. It uses authenticated probes and the spacing of startup replies to choose one fixed period. A verified response can reach the application while the bytes still occupy the TCP receive window. This shortens delivery time without issuing extra read grants.

In [48 paired HTTP and HTTP/3 scenarios](research/responsive/release-pages.json), each session moved 375 KiB of verified bodies in each direction. All 96 sessions completed. The responsive clock finished first in all 48 pairs. The **median paired speedup was 4.36×** (95% stratified bootstrap interval 4.33–4.71×) against the original Breakwater schedule.

| Median over the same 48 pairs | Reference | Responsive |
| --- | ---: | ---: |
| GET and POST, including setup | 41.94 s | 9.95 s |
| Download payload | 147 kbit/s | 565 kbit/s |
| Upload payload | 149 kbit/s | 692 kbit/s |
| Concurrent echo p95 | 2,428.7 ms | 474.5 ms |
| Entry data during the transfer | 3.69 MB | 4.67 MB |

**Much of this gain comes from using more bandwidth.** A separate [900-attempt study](research/responsive/comparison.md#what-changes-when-the-data-budget-is-held-fixed) compared five settings. At the same nominal stream rate, HTTP improved by 1.07× and HTTPS by 1.03×. Busy echo traffic took longer. The chart uses fixed observation windows. A faster transfer can finish sooner even while consuming more bytes per second.

![Speed and observed entry bytes across four settings, each relative to the 38 ms reference](research/responsive/budgets.svg)

### What an observer could still learn

The [main encrypted trials](research/responsive/comparison.md#how-the-newer-adapter-compares-with-its-own-reference) paired both Breakwater schedules on the same synthetic workloads. The table shows balanced accuracy for a forest predicting idle, regular or burst activity. Chance is 33.33%. The test pairs include only sessions that completed on both schedules.

| Workload | Test pairs | Reference | Responsive | Median session p95 |
| --- | ---: | ---: | ---: | ---: |
| [OpenVPN · busy echo](research/responsive/release-busy.json) | 58/90 | 71.77% | 33.62% | 1,106 → 234 ms |
| [IKEv2 · busy echo](research/responsive/release-ike.json) | 90/90 | 74.81% | 31.94% | 1,063 → 175 ms |
| [OpenVPN · HTTP](research/responsive/release-http.json) | 60/60 | 100.00% | 33.06% | 3,847 → 709 ms |
| [OpenVPN · 60% of each schedule’s capacity](research/responsive/release-load.json) | 75/90 | 92.78% | 34.22% | 876 → 658 ms |

An accuracy near chance describes one observer on one task. In a separate [whole-session test](research/responsive/sensitivity.json) at 60% nominal load, only 64/108 held-out pairs completed on both schedules. On the responsive arm, a rule using **only whether the session finished** distinguished activity from silence with 60.42% balanced accuracy (chance 50%). Some source failures occurred inside the lab generator.

### What changed after those tests

* [`e9f174c`](https://github.com/pwnsdx/breakwater/commit/e9f174c56a4c1f03ff79ba29aa0057978f627b45) supplied the encrypted transfer and recognition results above. On [five simulated entry links with embedded engines](research/responsive/integration.md), all 30 paired HTTPS workloads finished sooner. The median gains were 2.45× with OpenVPN and 2.52× with IKEv2.
* [`6291fae`](https://github.com/pwnsdx/breakwater/commit/6291fae7f11752961f6eae91b6f0a6db283541fe) improved recovery across multiple TCP gaps. In the [final programmed-loss series](research/responsive/losses.json) it completed **157/160** attempts versus **102/160** before. Three attempts failed the initial latency check. The new sender’s visibility under loss remains open.
* With that later sender, both [124-second embedded tests](research/responsive/continuity.csv) verified 1,180 replies despite 46 programmed drops each. **Both one-hour attempts timed out.** The last full checkpoints were at 59 and 36 minutes. The tests shared a Mac. Their timing alone cannot identify the cause. The [interrupted collections](research/responsive/integration.md#interrupted-collections) have their own register and contribute no efficacy estimates.

## Breakwater and Mullvad DAITA

**A credible experimental alternative for stock gateways. Equivalence to production DAITA remains untested.** Both designs address packet sizes, directions and timing on the access link. [The detailed comparison](research/responsive/comparison.md) separates the deployed design, the public lab configurations and the newer Breakwater measurements.

| Design choice | Breakwater · responsive adapter | [Mullvad DAITA v2](https://mullvad.net/en/blog/daita-version-2-now-available-on-all-platforms) |
| --- | --- | --- |
| Who shapes traffic? | Client with an OpenVPN or IKEv2/IPsec entry and a separate OpenVPN TCP exit | DAITA-capable WireGuard client and relay |
| How are downloads shaped? | Diagnostic replies and paced TCP receive space influence the exit | A cooperating relay generates cover traffic directly |
| Packet sizes | Fixed stream grants. ACKs, segmentation and retries can still vary. | Pads packets to a common size |
| Connection setup | Authenticated measurements choose a period before application traffic | Relay assigns a randomized configuration for each connection |
| Idle cost | Continuous cover, up to 1.3824 GB/h in stream bytes before overhead | Depends on the policy and traffic. No matched hourly measurement. |
| Evidence | Synthetic workloads, two entry protocols and explicit failure counts | Deployed service with a changing policy distribution |
| Censorship resistance | Untested. The regular clock may be recognizable. | [Separate from Mullvad’s anti-censorship measures](https://mullvad.net/en/help/connecting-to-mullvad-vpn-from-restrictive-locations) |

### What we actually measured

The following table concerns the **original Breakwater Economy clock** with an OpenVPN UDP entry. Mirror and Paired use Mullvad’s public DAITA-capable engine in the isolated lab. Mirror repeats four historical client machines at both ends. Paired rotates 24 client and relay policy pairs derived from a public research artifact. Neither reproduces the deployed policy distribution. [Configuration details and sources](METHODS.md#public-reference-configurations)

| Held-out metric | Breakwater · original | DAITA lab · Mirror | DAITA lab · Paired | Stock OpenVPN | WireGuard |
| --- | ---: | ---: | ---: | ---: | ---: |
| Correct activity labels out of 96 | 24 | 79 | 80 | 96 | 96 |
| Correct even vs. burst labels out of 64 | 31 | 48 | 57 | 64 | 64 |
| Outer bytes per payload byte | 18.73 | 32.31 | 19.40 | 1.22 | 1.25 |
| Estimated outer traffic (MB/h) | 228.4 | 394.0 | 236.5 | 14.8 | 15.3 |
| Burst delivery p95, both directions (ms) | 281.5 | 36.3 | 36.1 | 35.9 | 36.3 |

![Five-arm study. Breakwater had fewer correctly identified windows and markedly higher burst latency than either protected WireGuard reference.](results/comparison.svg)

Each arm contributed 16 held-out sessions lasting 10.8 seconds. Hourly volumes extrapolate those short measurements. The primary centroid classifier distinguished idle, evenly spaced and bursty traffic. Random guessing averages 32 correct labels out of 96. A below-chance result can reflect a poor classifier.

**Three of six planned comparisons passed.** The classifier identified fewer Breakwater windows against both references. Breakwater used fewer bytes than Mirror in all 16 blocks. Against Paired, [a few large savings lowered the total](research/responsive/comparison.md#why-is-the-pooled-byte-cost-lower-despite-only-five-wins) even though Breakwater used more data in 11 of 16 blocks. Both references delivered bursts faster in every block. The experiment cannot establish superiority to production DAITA.

### A later experiment reduced download delay

The five-arm comparison predates read-ahead. A separate follow-up enabled read-ahead only when startup measurements selected a five-slot reserve. On the 16 ms one-way link, all 18 complete held-out pairs improved by more than 19 ms at burst download p95.

| Short link, complete test pairs | Baseline | Revised |
| --- | ---: | ---: |
| Median burst download | 200.8 ms | 125.2 ms |
| Burst download p95 | 262.1 ms | 183.3 ms |
| Estimated outer traffic | 271.5 MB/h | 271.0 MB/h |
| Timing classifier accuracy | 30.6% | 37.0% |

**One of 96 sessions failed** on the longer path with read-ahead off. The follow-up is descriptive. Across the 35 complete test pairs, the timing classifier rose from 29.0% to 38.1%. We cannot rule out additional timing leakage. The study used scheduled synthetic messages with known window boundaries. It did not measure browsing privacy.

### Who might benefit?

Breakwater is most useful for experiments on short, low-volume messaging where the *timing of an exchange* could be sensitive. The reference clock has a 192 kbit/s stream ceiling per direction. The fastest responsive setting budgets 1.536 Mbit/s per direction. Useful payload is lower. The data cost, delays and unresolved timeouts make it a poor fit for metered connections, calls, games and streaming.

We have no evidence that Breakwater conceals VPN use, resists blocking in mainland China or protects a person against an observer watching both ends of a connection. It is unsuitable as a sole safeguard for high-risk communication.

## Using the Rust implementation

The [Linux CLI](rust/README.md#run-in-a-private-network-namespace) keeps the reference clock. Integrators can opt into the new policy in the [userspace adapter](rust/README.md#choosing-a-clock-before-application-traffic) after obtaining consent for the higher cost. The host supplies the IPv4 tunnel, authenticated decoder, DNS and traffic policy. The public repository contains the standalone Rust implementation. Older and embedded integration studies also used an external VPN client.

On Linux, `make rust-check` tests and builds the relay without starting a VPN. See the [setup guide](rust/README.md) for entry requirements and the [crate guide](rust/README.md#reuse-the-rust-crates) for embedding.

### Could another VPN client support it?

Yes, if its developers can control the packet path and integrate a compatible local OpenVPN client. For example, [Viscosity](https://www.sparklabs.com/viscosity/) is an OpenVPN client. We have not tested it or built a Viscosity integration. Importing an ordinary VPN profile alone cannot add this feature.

| Requirement | Why it matters |
| --- | --- |
| Two simultaneous tunnels, with permission for sustained diagnostic traffic | The exit must be reachable through the entry. A single permitted connection is insufficient. |
| A compatible OpenVPN TCP exit | The adapter depends on authenticated MTU load replies and predictable record overhead. A UDP-only or WireGuard-only service cannot supply this exit. |
| A local client that reports authenticated replies | The [client patch](rust/codec/README.md) exposes receipts normally consumed by OpenVPN. Both servers can remain unchanged. |
| Control of routing, DNS and failure handling | The host must keep the exit inside the entry, block unsupported traffic including IPv6 and prevent bypass during setup or failure. |

The [compatibility checks](rust/README.md#what-was-checked) used specific versions and paths. Gateway policies, negotiated framing and the startup latency check can still prevent admission. The Rust libraries are MIT licensed. Redistributing the modified OpenVPN client carries [separate license obligations](rust/codec/README.md#license).

[How this differs from earlier client-only designs](research/responsive/comparison.md#what-is-distinctive-about-the-stock-exit)

### Userspace adapter and capacity

The [reference implementation appendix](paper/breakwater.pdf#page=12) describes the earlier clock. Its capacity limits and tests below remain relevant to the CLI.

| Check | Result | Limit of the result |
| --- | --- | --- |
| [Fixed-rate packing](rust/core/examples/capacity.csv) | A single slot fits 841 IP bytes. Continuous 1,280-byte datagrams carry at most about 175 kbit/s of UDP payload in this model. | No link loss or codec stalls |
| [Buffered delivery](rust/transport/src/tests.rs) | The decoder saw the third queued record two periods earlier on the short-path setting. | Best case with three full records already present |
| [Queued replies](rust/core/src/queued_tests.rs) | The userspace policy delivered all 44 application records and stayed connected for three periods at 56, 84 and 140 ms round trips. | Synthetic, lossless stream with fixed read and write grants |
| [Delayed TCP](rust/transport/src/mobile_tests.rs) | Four application exchanges completed at each tested round trip up to 334 ms. At 300 ms they also resumed after a 450 ms return pause. | Two simulated TCP endpoints. The larger receive window may change burst patterns. |
| [Sustained downloads](rust/transport/src/sustained_tests.rs) | All 61 small queries completed in each 182.4 s simulation. With one TCP download, the slowest took 760 ms at 35 ms RTT and 1,178 ms at 320 ms RTT. | Synthetic lossless FIFO, virtual clock, no device or privacy inference |
| [Long sessions](rust/core/src/controller_tests.rs) | 19,000 accounting periods, one admission on the reference path | Virtual clock, no device uptime claim |
| [Upload pressure](rust/relay/src/relay.rs) | Pause input at 48 queued IP packets and resume when space opens. | The OS can still drop excess traffic |

Under sustained load the userspace adapter can send one-way padding and [limit the advertised receive window on eligible TCP flows](rust/README.md#sharing-a-stream-under-load).

## Seven follow-up investigations

[Read the research notes](research/README.md) · [Interactive experiment](research/interactive.md) · [Recomputed results](results/research.json)

![In the first held-out interaction block, stock OpenVPN shows distinctive bursts. Paired adds irregular traffic. Breakwater produces similar packet trains during idle, serial and parallel exchanges.](results/interactive.svg)

Each panel is an actual 2.8-second capture from the first held-out block of a new experiment. In one window the next request waits for the previous reply. In another, four requests start together. The chart shows one example. All 96 main sessions completed. The table covers the 16 held-out blocks.

| Interactive study | Correct labels / 48 | Four serial requests, median | Four parallel requests, median | Estimated MB/h |
| --- | ---: | ---: | ---: | ---: |
| Breakwater before read-ahead | 11 | 1,259.7 ms | 513.6 ms | 227.8 |
| **Breakwater revised** | **12** | **1,223.6 ms** | **473.2 ms** | **237.2** |
| DAITA lab · Paired | 21 | 213.5 ms | 53.9 ms | 206.5 |
| Stock OpenVPN | 48 | 222.6 ms | 55.4 ms | 5.5 |

On this workload Paired used fewer bytes and finished much sooner than revised Breakwater. The centroid recognized more Paired windows. In a separate stress cohort, 11 of 16 sessions completed. All five failures were startup refusals on the earlier build. [Stress results and limitations](research/interactive.md#stress-cohort)

| Question | Finding |
| --- | --- |
| [1. Can stronger observers identify more windows?](research/observers.md) | An ensemble of decision trees identified 34/96 Economy windows, 91/96 Mirror windows and 85/96 Paired windows in the original five-arm data. |
| [2. Can queued records be delivered earlier?](research/receiver.md) | A model predicted a 20 ms improvement at p95 for steady arrivals. A [new lab test](research/arrival.md) found a 6 ms median paired improvement for bursts and mixed interactive results. |
| [3. What happens when a link stalls?](research/receiver.md#six-stress-cases) | At capacity, a backlog persisted in the simulation. The lab also tested 48 and 80 ms links separately. |
| [4. Can traffic fall below 100 MB/h?](research/envelopes.md) | Yes in the model, with a cost. The best fixed schedule tested under that cap had 154.5 ms of queueing at p95 before network delay. |
| [5. Can each connection use different timing?](research/envelopes.md#change-the-timing-without-changing-the-budget) | Shuffling two grants preserved the budget every 120 ms and increased simulated delay. A privacy benefit remains unproven. |
| [6. What if replies trigger new requests?](research/interactive.md) | On the 16 ms link, revised Economy finished four serial exchanges sooner in all eight held-out pairs. Median paired saving was 159 ms. |
| [7. What can we prove?](research/overlap.md) | In an ideal model with a strict 100 ms deadline, the cheapest common trace for two known schedules averaged 1.48× payload. |

### Testing a second preview

[Read the experiment](research/arrival.md) · [See every pair](results/arrival.svg) · [Inspect the results](results/arrival.json)

The next experiment compared ordinary read-ahead with an extra preview between scheduled reads. All **128 sessions** completed. Burst download p95 improved in 13 of 20 held-out pairs. Serial and parallel requests each finished sooner in 10 of 20 pairs. The interactive classifier identified **25/60** windows with the extra preview, up from **20/60**.

The largest interactive gains came from a pair where only one build enabled read-ahead at startup. Across the 19 pairs where both enabled it, median savings were within half a millisecond of zero. **Ordinary read-ahead remains the default.**

## Can strongSwan carry Breakwater?

[Read the experiment](research/ipsec.md) · [Research supplement](paper/ipsec.pdf) · [LaTeX source](paper/ipsec.tex) · [Data and results](results/ipsec.json)

**Yes.** In the hybrid configuration, strongSwan used IKEv2 to establish an IPsec tunnel to the entry gateway. The OpenVPN TCP connection to the exit ran inside that tunnel. With IPsec upload pacing alone, a classifier using only downloads recognized 90 of 90 test windows. With the hybrid it recognized 32 of 90.

![Block 8. Native pacing fills the upload timeline during idle, even and burst windows. Downloads still reveal the workload. Both nested configurations send in both directions while idle.](results/ipsec.svg)

| Configuration | Upload labels / 90 | Download labels / 90 | MB/h | Burst download p95 |
| --- | ---: | ---: | ---: | ---: |
| Stock IPsec | 90 | 90 | 15.2 | 21.5 ms |
| Padded IPsec | 90 | 90 | 19.0 | 21.0 ms |
| Paced IPsec | 27 | 90 | 74.8 | 22.2 ms |
| Hybrid | 34 | 32 | 189.9 | 309.8 ms |
| Padded-entry Economy | 28 | 28 | 267.3 | 219.8 ms |

The two label columns use separately trained centroid classifiers. Uniform guessing averages 30 correct. One Economy session failed, leaving 15 complete test blocks out of 16. The main comparison changes both the entry protocol and the padding policy. In a [separate cost control](research/ipsec.md#does-the-choice-of-baseline-explain-the-bandwidth-difference), the hybrid used fewer bytes than the padded entry and more than a plain OpenVPN entry in every one of 12 blocks.

## Reproduce the analysis

From the repository root, use Python 3.12 or newer. The archive replays need no network access, VPN account or packet capture.

```sh
make verify              # Unit tests, integrity checks and historical replays
make model               # Small read-ahead example
make responsive-replay   # Measured data, forests, statistics and tables
```

The [reproduction guide](research/responsive/README.md#reproduce-the-analysis) describes the additional dependencies. The Rust experiments use cached dependencies. Neural training runs on CPU and takes longer. These checks are independent of one another.

```sh
make responsive-model                     # Virtual network and controls
make responsive-proof                     # Integer assertions with Z3
make responsive-temporal PYTHON=python3   # Optional PyTorch observers
make responsive-paper                     # Typeset the checked LaTeX supplement
```

Use `make replay` to regenerate the original analysis. Use `make paper` and `make ipsec-paper` for the two historical papers. All three PDFs are included. Different TeX releases can produce different PDF bytes.

## Explore the experiments

| Study | Evidence and interpretation |
| --- | --- |
| [Five arms](data/reference.jsonl.gz) | 120 complete sessions. Train per arm on blocks 0–7 and test on 8–23. See [policy identifiers and budgets](data/policy-index.jsonl.gz). |
| [Small messages](data/messages.jsonl.gz) | 24 sessions. Sharing a TCP segment can beat a conditional byte floor for one-message-per-packet encapsulation. See page 6 for the assumptions. |
| [Aggregate accounting](data/aggregate.jsonl.gz) | Discarded design. Silent control records could release cover credit too early. |
| [Both links](data/both.jsonl.gz) | First complete-frame comparison. It motivated limiting read-ahead to the shortest reserve. |
| [Short paths](data/short.jsonl.gz) | Fresh comparison with the final startup rule. Includes the failure in block 37. |
| [Earlier tests](data/README.md#earlier-experiments) | Prototype, integration, workload diagnostics, profile selection, tuning and unscored pilots. |

[The data dictionary](data/README.md) explains signs, units, window boundaries and excluded attempts. [The study notes](METHODS.md) document scoring, policy sources and the boundary of what can be reproduced. The [original summary](results/summary.json) includes confusion matrices, link-specific measurements, failure counts and fingerprints. The [CSV](results/blocks.csv) contains held-out blocks only.

## Citation and licensing

For the main results, cite *Breakwater — Faster fixed-rate service on a stock VPN exit*, pwnsdx (2026). [Download the PDF](paper/responsive.pdf) or [copy the BibTeX entries for the three papers](paper/breakwater.bib).

For the software, cite *Breakwater — Client-side traffic shaping for OpenVPN and IKEv2/IPsec*, pwnsdx, 2026 ([CITATION.cff](CITATION.cff)). Include the commit used. The [responsive paper](paper/responsive.tex), [original paper](paper/breakwater.tex) and [IPsec supplement](paper/ipsec.tex) describe separate experiments.

The [Rust relay, adapter and tests](rust/LICENSE) and the [analysis and build files](LICENSE) use the MIT license. The separate [OpenVPN client patch](rust/codec/README.md#license) uses GPLv2 with OpenVPN’s linking exceptions. The [paper, documentation, measurements and results](LICENSE-DATA.md) are available under CC BY 4.0. Third-party projects retain their own licenses. This independent study has no affiliation with Mullvad, OpenVPN or strongSwan.
