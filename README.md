# ![Breakwater](assets/breakwater.svg)

**Client-side traffic shaping for OpenVPN and IKEv2/IPsec**

[Rust implementation](rust/README.md) · [OpenVPN paper](paper/breakwater.pdf) · [IPsec supplement](paper/ipsec.pdf) · [Replay the analysis](#reproduce-the-analysis) · [Follow-up research](research/README.md)

Breakwater aims to make quiet periods and bursts of activity harder to distinguish on a VPN connection. The entry tunnel can use **OpenVPN** or **IKEv2/IPsec (strongSwan)**. Both paths require a **separate OpenVPN TCP exit**. The gateways can run stock software.

| Entry tunnel | Exit tunnel | Lab evidence |
| --- | --- | --- |
| OpenVPN over UDP or TCP | OpenVPN over TCP | [Original study with a UDP entry](paper/breakwater.pdf) |
| IKEv2/IPsec via strongSwan | OpenVPN over TCP | [Hybrid study](research/ipsec.md) |

The client paces the inner TCP stream. When applications are quiet, encrypted diagnostic replies supply cover. Application data replaces part of that cover as traffic picks up. The **Economy** schedule keeps running even at idle, so [bandwidth and latency costs](#who-might-benefit) matter.

Use the [standalone Rust implementation](rust/README.md) only where you have permission to run two tunnels and send sustained diagnostic traffic. The results below come from earlier Linux lab experiments with a proprietary VPN client that remains outside this repository. You can [replay the results](#reproduce-the-analysis) offline without a VPN account.

On Linux, run `make rust-check` to test and build the relay without starting a VPN. The [setup guide](rust/README.md) covers the dedicated exit client, lab requirements and verified entry modes. To reuse the scheduler or build a provider adapter, see the [Rust crates](rust/README.md#reuse-the-rust-crates).

### Userspace adapter and capacity

The [MIT userspace TCP adapter](rust/transport) runs over an existing IPv4 packet tunnel on Unix. It shares scheduled read-ahead with the Linux relay. A host must still supply the packet tunnel, authenticated decoder, DNS and traffic policy. The [implementation appendix](paper/breakwater.pdf#page=12) separates these tests from the earlier classifier experiments.

| Check | Result | Limit of the result |
| --- | --- | --- |
| [Fixed-rate packing](rust/core/examples/capacity.csv) | A single slot fits 841 IP bytes. Continuous 1,280-byte datagrams carry at most about 175 kbit/s of UDP payload in this model. | No link loss or codec stalls |
| [Buffered delivery](rust/transport/src/tests.rs) | The decoder saw the third queued record two periods earlier on the short-path setting. | Best case with three full records already present |
| [Queued replies](rust/core/src/queued_tests.rs) | The userspace policy delivered all 44 application records and stayed connected for three periods at 56, 84 and 140 ms round trips. | Synthetic, lossless stream with fixed read and write grants |
| [Delayed TCP](rust/transport/src/mobile_tests.rs) | Four application exchanges completed at each tested round trip up to 334 ms. At 300 ms they also resumed after a 450 ms return pause. | Two simulated TCP endpoints. The larger receive window may change burst patterns. |
| [Sustained downloads](rust/transport/src/sustained_tests.rs) | All 61 small queries completed in each 182.4 s simulation. With one TCP download, the slowest took 760 ms at 35 ms RTT and 1,178 ms at 320 ms RTT. | Synthetic lossless FIFO, virtual clock, no device or privacy inference |
| [Long sessions](rust/core/src/controller_tests.rs) | 19,000 accounting periods, one admission on the reference path | Virtual clock, no device uptime claim |
| [Upload pressure](rust/relay/src/relay.rs) | Pause input at 48 queued IP packets and resume when space opens. | The OS can still drop excess traffic |

Under sustained load the userspace adapter can send one-way padding and limit the advertised receive window on eligible TCP flows. The 192 kbit/s ceiling is unchanged. The updated return pattern may affect observability. The classifier results below predate [these changes](rust/README.md#sustained-downloads).

## Breakwater and Mullvad DAITA

Both designs aim to reduce what a passive observer can learn from encrypted packet sizes, directions and timing on the client’s access link.

| Design choice | Breakwater · Economy | [Mullvad DAITA v2](https://mullvad.net/en/blog/daita-version-2-now-available-on-all-platforms) |
| --- | --- | --- |
| Who shapes the traffic? | Client software, with an OpenVPN or IKEv2/IPsec entry and an OpenVPN TCP exit | DAITA-capable WireGuard client and relay |
| How are downloads shaped? | Paced reads influence TCP flow control. Diagnostic replies supply cover. | Both endpoints insert cover under coordinated policies. |
| Packet sizes | With the original OpenVPN UDP entry, a full write typically yielded a 1,016-byte outer IPv4 packet. TCP can vary the result. | Pads tunnel packets to a common size. |
| Connection setup | Six probes select a reserve. The 38 ms schedule stays fixed. | The relay assigns a dynamic configuration per connection. |
| Cost when idle | Sustained cover even during silence | Depends on the assigned policy and traffic |
| Evidence | Short synthetic sessions in an isolated Linux lab | Deployed service with a private policy distribution |
| Censorship resistance | Untested. The regular clock may be recognizable. | [Separate from Mullvad’s anti-censorship features](https://mullvad.net/en/help/connecting-to-mullvad-vpn-from-restrictive-locations) |

### What we actually measured

The DAITA comparison used Breakwater with an **OpenVPN UDP entry**. The [strongSwan experiment](#can-strongswan-carry-breakwater) ran separately. **No live Mullvad sessions were measured.**

Mirror and Paired use Mullvad’s public DAITA-capable engine with two lab configurations. Mirror repeats four historical client machines at both ends. Paired rotates 24 client and relay policy pairs derived from a public research artifact. [Configuration details and sources](METHODS.md#public-reference-configurations)

| Held-out metric | Breakwater | DAITA lab · Mirror | DAITA lab · Paired | Stock OpenVPN | WireGuard |
| --- | ---: | ---: | ---: | ---: | ---: |
| Correct activity labels out of 96 | 24 | 79 | 80 | 96 | 96 |
| Correct even vs. burst labels out of 64 | 31 | 48 | 57 | 64 | 64 |
| Outer bytes per payload byte | 18.73 | 32.31 | 19.40 | 1.22 | 1.25 |
| Estimated outer traffic (MB/h) | 228.4 | 394.0 | 236.5 | 14.8 | 15.3 |
| Burst delivery p95, both directions (ms) | 281.5 | 36.3 | 36.1 | 35.9 | 36.3 |

![Five-arm study. Breakwater had fewer correctly identified windows and markedly higher burst latency than either protected WireGuard reference.](results/comparison.svg)

Each arm contributed 16 held-out sessions lasting 10.8 seconds. Hourly volumes extrapolate those short measurements. The primary centroid classifier distinguished idle, evenly spaced and bursty traffic. Random guessing averages 32 correct labels out of 96. A below-chance result can reflect a poor classifier.

**Three of six planned comparisons passed.** The classifier identified fewer Breakwater windows against both references. Breakwater used fewer bytes than Mirror in all 16 blocks, but beat Paired on cost in only five despite the lower pooled ratio. Both references delivered bursts faster in every block. The experiment cannot establish superiority to production DAITA.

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

The design is most relevant to research on short, low-volume messaging where the *timing of an exchange* could be sensitive. Brief idle windows on the revised build imply approximately 233 MB/h if sustained. Its inner stream ceiling is 192 kbit/s per direction before overhead. The measured delays and sustained cover make it a poor fit for calls, games, streaming, large transfers or metered connections.

We have no evidence that Breakwater conceals VPN use, resists blocking in mainland China or protects a person against an observer watching both ends of a connection. It is experimental and unsuitable as a sole safeguard for high-risk communication.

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

Use Python 3.10 or later. The replay uses the standard library and runs offline. From the repository root, run

```sh
make verify
make model
```

Without Make, use

```sh
python3 -m unittest discover -s tests
python3 -m analysis.replay --check
python3 -m analysis.research --check
python3 -m analysis.read_ahead
```

The verifier checks the ten original data files and four follow-up datasets against their SHA-256 manifests, reconstructs the scheduled workloads and recomputes the classifiers, matched tests, bootstrap screens and figures. It compares all generated outputs byte for byte with the saved versions. The model prints a synthetic three-tick example of early delivery and delayed feedback.

To regenerate the outputs after editing the analysis, run `make replay`. To compile the paper, run `make paper` with pdfLaTeX, Latin Modern, TikZ, booktabs, fancyhdr, microtype, hyperref and bookmark installed. Use `make ipsec-paper` for the IPsec supplement. Both PDFs are included for readers without TeX. Different TeX releases can produce different PDF bytes.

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

For the software, cite *Breakwater — Client-side traffic shaping for OpenVPN and IKEv2/IPsec*, pwnsdx, 2026 ([CITATION.cff](CITATION.cff)). Include the commit used. The [original paper](paper/breakwater.tex) and [IPsec supplement](paper/ipsec.tex) describe separate experiments.

The [Rust relay and its tests](rust/LICENSE) and the [analysis and build files](LICENSE) use the MIT license. The separate [OpenVPN client patch](rust/codec/README.md#license) uses GPLv2 with OpenVPN’s linking exceptions. The [paper, documentation, measurements and results](LICENSE-DATA.md) are available under CC BY 4.0. Third-party projects retain their own licenses. This independent study has no affiliation with Mullvad, OpenVPN or strongSwan.
