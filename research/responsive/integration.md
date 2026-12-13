# Embedded entry and continuity measurements

[Paper, sections 34–37](../../paper/responsive.pdf#page=36) · [Session summaries](integration.csv) · [Continuity checkpoints](continuity.csv) · [Computed results](audit.json) · [Replay](audit.py)

These measurements address three separate questions. Can the adapter run over either entry engine? Do shorter transfers survive constrained paths? Does a session remain available over time? The first two have encouraging results in this fixture. The latest one-hour attempts both failed.

## Scope of the evidence

All traffic was synthetic and stayed inside an isolated laboratory. In the embedded setup, a macOS test host used an OpenVPN 3.11.8 UDP entry or strongSwan 6.2.0 IKEv2. Isolated guests supplied the gateways and application peer. The second tunnel used an unmodified OpenVPN TCP exit. Only the encrypted entry path crossed the emulated link. Local sessions ran without added path delay.

The host-specific integration is external to this repository. [Per-session aggregates](integration.csv) allow independent verification of the arithmetic and the paired comparisons. They cannot reconstruct packet traces or the host implementation. There are no subscriber sessions, handset captures or live VPN accounts in these data. Physical iOS scheduling, handover, background restrictions, memory use and battery cost remain unmeasured.

### Entry profiles

The embedded setup added delay and variation per leg with Linux network emulation. Rates are decimal kbit/s. Labels describe emulated parameters and make no claim to model a particular radio.

| Link | Delay and variation | Upload / download | Reference → responsive HTTPS, OpenVPN | IKEv2 |
| --- | ---: | ---: | ---: | ---: |
| Local | No added delay | Uncapped | 11,753.5 → 1,819 ms | 11,742 → 1,823 ms |
| Fast | 18 ± 2 ms | 6,000 / 6,000 | 12,178 → 2,422 ms | 12,394 → 2,394 ms |
| Asymmetric | 45 ± 4 ms | 900 / 2,800 | 13,761 → 4,939 ms | 13,780 → 5,003 ms |
| Limited | 38 ± 3 ms | 550 / 950 | 13,932 → 6,769 ms | 14,151 → 7,003 ms |
| Distant | 88 ± 4 ms | 2,100 / 2,100 | 14,446 → 5,921 ms | 14,536 → 5,900 ms |
| Thin uplink | 45 ± 3 ms | 350 / 2,400 | 14,388 → 10,409 ms | 14,194 → 10,350 ms |

The reference schedule used 912 bytes every 38 ms. The responsive schedule chose a period before accepting traffic. Median speedup uses the ratios of completion times *within pairs*. Dividing the two columns of medians can give a different value.

### Four operations over TLS 1.3

A fresh tunnel served four HTTP/1.1 exchanges. Two GETs returned 2 and 32 KiB. A 20 KiB POST returned 3 KiB. The last GET returned 128 KiB. The timer covered TLS setup and the application operations after admission. Each response had to match the expected bytes.

With [e9f174c](https://github.com/pwnsdx/breakwater/commit/e9f174c56a4c1f03ff79ba29aa0057978f627b45) the two entries ran on the same host. In the six local pairs per entry the first arm alternated. All 96 local bodies verified, with a median 6.43× speedup for each entry. On the five constrained links, three pairs per entry per link verified all 240 bodies. The responsive policy won all 30 pairs. The median gains were 2.45× and 2.52× for OpenVPN and IKEv2 respectively. On the thin uplink the six responsive sessions all selected 32 ms.

Two further local smoke tests with [6291fae](https://github.com/pwnsdx/breakwater/commit/6291fae7f11752961f6eae91b6f0a6db283541fe) completed in 1,729 ms for OpenVPN and 2,118 ms for IKEv2. Each build also passed a separate exit-refusal test per entry. There was no matched speed comparison for these smoke tests.

### Sustained downloads

A separate 75-second workload replenished requests as replies arrived and then drained the queue. Each success required all expected replies including 19 DNS answers. The load varied with the service rate, so counts and durations differ. Each entry had one local pair, then one pair per constrained link.

| Local result, e9f174c | Verified datagrams | Application kbit/s | Delivery p95 | Worst DNS |
| --- | ---: | ---: | ---: | ---: |
| OpenVPN | 1,387 → 8,743 | 170 → 1,149 | 5,331 → 794 ms | 5,113 → 835 ms |
| IKEv2 | 1,387 → 8,735 | 170 → 1,150 | 5,356 → 794 ms | 5,305 → 789 ms |

Among the first 20 constrained attempts, 19 completed. The reference OpenVPN session on the thin uplink failed with a channel error after its 60-second report. Both arms were repeated. The repeat delivered 1,371 and 1,763 datagrams with 169 and 220 kbit/s of useful throughput. This additional pair is identified by `pair=2`. The original failure and its successful counterpart stay in the data. Use the complete pairs for descriptive timing only.

### HTTP/2 and HTTP/3

One connection fetched an 8 KiB document, nine parallel assets totaling 344 KiB and three parallel API responses totaling 32 KiB. The timer includes TLS or QUIC setup through the final body. A separate check verifies orderly tunnel termination. We used the embedded OpenVPN entry and three pairs per path and protocol on e9f174c.

| Protocol | Link | Complete pairs | Reference | Responsive | Median speedup |
| --- | --- | ---: | ---: | ---: | ---: |
| HTTP/2 | Fast | 3 | 20,860 ms | 5,008 ms | 4.09× |
| HTTP/2 | Asymmetric | 3 | 23,605 ms | 9,798 ms | 2.41× |
| HTTP/2 | Thin uplink | 3 | 23,643 ms | 20,065 ms | 1.19× |
| HTTP/3 | Fast | 3 | 21,512 ms | 5,193 ms | 4.42× |
| HTTP/3 | Asymmetric | 3 | 21,276 ms | 7,173 ms | 2.97× |
| HTTP/3 | Thin uplink | 2 | 21,624 ms | 16,542.5 ms | 1.31× |

All 468 bodies verified. A reference HTTP/3 session subsequently failed its channel check, leaving 35 successful sessions and 17 complete pairs. All 17 favored the new clock with a median 2.45× gain. These are synthetic object dependencies, without browser rendering.

### Separate modeled entry

`pilot` and `model` use a client test harness with independent FIFO queues in each direction and 56 added bytes per IPv4 packet, including acknowledgments. No embedded entry engine contributes to these rows. The per-leg delays were 17–20 ms (fast), 44–51 ms (asymmetric), 38–42 ms (limited) and 85–91 ms (distant). The rates match their embedded counterparts. The variable path used 17–20, 69–74 and 40–44 ms at symmetric rates of 6,000, 850 and 2,200 kbit/s. Transmissions paused for 230 ms at second nine. The second change occurred at second 21.

Three pilot trials failed a fixture check at teardown after their application exchanges. All 30 repeated TLS sessions on the instrumented harness passed, with 15/15 wins and 2.79× median speedup. Some completed before the first path change. A separate download pair per path ran through both changes on the variable path. All ten downloads delivered their expected datagrams and 19 DNS answers each. The largest DNS wait on the faster schedule on the limited path was about 2.56 seconds.

## Controlled loss and endurance

In [continuity.csv](continuity.csv), `marker_s` is the last full report, never a substitute for the exact failure time. The exit requested a key change every 90 seconds. Each batch verified an echo and a DNS response. Selected batches added 8–24 maximum-size numbered datagrams. Replies could interleave across flows but had to preserve order within a flow. `dns_first` counts batches where DNS arrived first. Empty cells indicate missing or inapplicable observations.

The latest four runs used a 12 ms schedule with the asymmetric profile. At 15, 30, 45, 60, 75 and 105 seconds, the loss runs dropped the next 3, 5, 7, 9, 10 and 12 encrypted outgoing UDP payloads between 1,200 and 1,350 bytes. Each short run verified 46 erasures, one exit key renewal and the complete reply sequence.

| Entry, 6291fae | Target | Status | Last report | Replies | p50 / p95 / max at report |
| --- | ---: | --- | ---: | ---: | ---: |
| OpenVPN | 124 s | Complete | 124 s | 1,180 | 296 / 651 / 1,115 ms |
| IKEv2 | 124 s | Complete | 124 s | 1,180 | 284 / 535 / 643 ms |
| OpenVPN | 3,600 s | Cover timeout | 3,540 s | 33,518 | 292 / 562 / 1,115 ms |
| IKEv2 | 3,600 s | Cover timeout | 2,160 s | 20,448 | 287 / 546 / 878 ms |

Neither long trial used programmed erasures. Both failed in the same recorded second on a shared host. This limits independence and leaves causation unresolved. A timeout ends a session when authenticated service stops. Application latency can exceed the silence threshold while other replies continue.

The register retains early tests and diagnostic builds, including an early ordering-check failure, two original timeouts after 1,140 and 600 seconds of reported progress, and a gap prototype that timed out after its 540-second report. One IKEv2 prototype and two OpenVPN trace builds completed an hour. Those are different builds. The [Linux endurance results](durability.json) are a separate experiment as well. We do not combine these attempts into an availability estimate.

## Interrupted collections

[interrupted.csv](interrupted.csv) lists every planned assignment in five additional collections that stopped administratively. The combination of study, design, arm and trial identifies a row. A recorded outcome includes failures. `unobserved` means no final record was available and includes unstarted or interrupted work. The register uses completed worker output when present, even if an outer scheduler had already stopped reading it. We compute no observer scores, averages or success rates from these series.

| Study | Planned | Recorded | Completed task | Other outcome | Unobserved |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pressure relief over three paths | 144 | 130 | 58 | 72 | 14 |
| Instrumented repetition of seven earlier series | 2,424 | 382 | 317 | 65 | 2,042 |
| Recognition under six loss schedules | 1,080 | 400 | 303 | 97 | 680 |
| Repayment of a withheld TCP window | 288 | 22 | 21 | 1 | 266 |
| Additional HTTP/2 and HTTP/3 transfers | 48 | 31 | 28 | 3 | 17 |

The pressure study includes 71 application-generator refusals. The additional page study includes one guest startup failure, one latency rejection and one channel stop. Its `wifi`, `cell` and `low` design labels refer to the fast, asymmetric and thin-uplink profiles. No endpoints were real websites. The two hour-long timeouts in the preceding section were observed terminal outcomes and do not belong in this interrupted register.

## Replay and fields

From the repository root, `python3 research/responsive/audit.py --check` verifies the file fingerprints, planned assignments, status counts, verified bodies, delivery conditions and paired summaries. [audit.json](audit.json) includes all path groups. The `paths` aggregate excludes the local profile. The 12 additional capacity controls in [variants.csv.gz](variants.csv.gz) are described in [the development notes](experiments.md#capacity-and-sender-deadlines).

In `integration.csv` the trial key is schedule setup, revision, entry, task, path, pair and arm. The first six fields match arms. For downloads, `elapsed_ms` includes drain time or the last reported time before an error. For other tasks it covers the operation through its final body. `bodies` counts verified responses even if a later termination check failed. `replies` and `expected` describe the download batch, `kbit_s` the useful rate, `p95_ms` the delivery quantile, and `dns` and `dns_max_ms` the reply count and maximum wait. A `refused_exit_test` marker groups a separate negative test with the matching build and engine. Blank cells carry no numeric meaning.
