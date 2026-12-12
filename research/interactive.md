# Do faster replies change the next request?

*Research areas 3 and 6 · New measurements on isolated Linux tunnels*

[Study protocol](interaction-plan.md) · [Measurements](interactive.jsonl.gz) · [Checksums](SHA256SUMS) · [Replay](../analysis/interactive.py) · [Results and confusion matrices](../results/research.json)

All **96 of 96** main sessions completed and delivered 2,304 verified application datagrams. In a separate stress cohort **11 of 16** sessions completed, delivering 264 verified datagrams. We retained the five failed admissions. No session was replaced.

## Why this test is different

In the earlier study, application sends followed a script regardless of when a reply came back. That leaves a gap. Delivering data earlier can make the next real upload happen sooner.

We measured two ways of exchanging exactly the same messages. Four small requests each trigger a two-part reply. **Serial** waits for both reply pieces before issuing the next request. **Parallel** sends all four requests up front. A third window stays idle. All windows last 2.8 seconds and their order varies by block. The experiment uses actual tunnels and synthetic UDP transactions. It omits HTTP, browser execution, DNS, user behavior and application-level retransmission.

![One held-out session for each of three arms showing outer packet times and lengths.](../results/interactive.svg)

Block 8 is the first held-out block. Each mark is one captured outer IPv4 packet, with the same time and length scale in every panel. The paired machines in this specific block are one of 24 pairs. The chart cannot establish how classifiers perform across the study.

## Main results

Both Economy builds used a coordinated padded UDP entry and a TCP exit with stock servers. The revised build selected read-ahead for all 12 short sessions and none of the other 12. The two references were unshaped OpenVPN UDP and the public Paired configuration from the earlier study. We verified binary digests against the released records and checked both peers’ logged policy indices during export. No commercial connection was involved.

| Held-out arm | Idle / serial / parallel correct | Serial vs. parallel correct | Median serial (ms) | Median parallel (ms) | Estimated MB/h |
| --- | ---: | ---: | ---: | ---: | ---: |
| Economy before | 11/48 | 14/32 | 1,259.7 | 513.6 | 227.8 |
| Economy revised | 12/48 | 14/32 | 1,223.6 | 473.2 | 237.2 |
| OpenVPN | 48/48 | 31/32 | 222.6 | 55.4 | 5.5 |
| Paired lab reference | 21/48 | 17/32 | 213.5 | 53.9 | 206.5 |

The observer fits a separate standardized centroid per arm on blocks 0–7 and evaluates blocks 8–23. It receives outer traces and window boundaries. We carried over the original 18 features, expanding each 100 ms histogram to 28 bins. The active-only classifier is refitted separately. Chance averages 16 correct in either column. Low counts can reflect imperfect generalization. There is no proof of privacy or superiority to deployed DAITA.

Here Paired had a lower pooled byte cost than revised Economy. On this workload even a configuration with fewer correct predictions can have much higher user-visible latency. DAITA policy choice and the application’s behavior both matter when comparing costs.

### Completion time for all four requests

Each time runs from the first request until the last reply arrives. All rows use the same held-out pairs as the classifiers. Positive paired savings mean the revised build finished sooner. A median of paired differences need not equal a difference of medians.

| One-way link | Mode | Median before → revised (ms) | p95 before → revised (ms) | Median paired saving (ms) | Earlier |
| --- | --- | ---: | ---: | ---: | ---: |
| 16 ms | Serial | 1,165.4 → 988.0 | 1,199.3 → 1,121.5 | 158.5 | 8/8 |
| 16 ms | Parallel | 465.4 → 370.2 | 526.8 → 424.6 | 98.6 | 8/8 |
| 32 ms | Serial | 1,441.7 → 1,419.6 | 1,504.8 → 1,692.4 | −19.4 | 3/8 |
| 32 ms | Parallel | 551.0 → 530.6 | 598.0 → 575.8 | 10.0 | 5/8 |

At eight observations, nearest-rank p95 is the maximum. The **32 ms** runs compare two ordinary read paths, so the sizable variation there cautions against attributing every difference to the optimization. On the 16 ms link the three-way classifier increased from 4/24 to 8/24. This sample is too small to decide whether timing leakage increased. The replay also gives all 24 matched blocks’ descriptive delay and traffic results under `including_training`.

## Stress cohort

| One-way link, 6 ms jitter | Before completed | Revised completed | Matched pairs |
| --- | ---: | ---: | ---: |
| 48 ms | 3/4 | 4/4 | 3 |
| 80 ms | 0/4 | 4/4 | 0 |

All five failures occurred on the earlier build during startup. The calibration estimate exceeded the maximum supported reserve. Blocks 25, 27, 28, 29 and 31 included single round trips of 382, 369, 250, 331 and 327 ms respectively. The other last-four probes were shorter. The revised client never enabled read-ahead on these paths. The two builds share the admission rule and this small, unbalanced result does not establish a reliability improvement. There are **no matched completion times at 80 ms**. Across the three matched 48 ms pairs, median serial times were 1,542.8 and 1,678.3 ms across the before and revised sessions.

A candidate for a separate experiment is one bounded second calibration before admission if just one probe dominates the estimate. Keep the original deadline and require the second full calibration to qualify independently. Evaluate refusals, delayed startup and late failures together. Discarding an unusually slow probe by itself could admit a link that cannot sustain the workload.

## Data dictionary

[interactive.jsonl.gz](interactive.jsonl.gz) contains 112 UTF-8 JSON Lines in planned submission order. A block matches arms on the offered workload and configured link. Submission order does not imply completion order. The original paper’s files remain separate.

* `arm` is `before`, `after`, `openvpn` or `paired`. `block` is 0–23 for the main study and 24–31 for stress. `link_ms` and `jitter_ms` are one-way settings.
* `windows` gives the shuffled labels and time series. **Times inside windows are integer microseconds**, relative to the window start. Earlier datasets use milliseconds.
* `events` entries are `[request_index, part, sent_us, signed_payload_bytes, received_us]`. Part 0 is an upload. Parts 1 and 2 are the reply downloads. `outer` entries are `[time_us, signed_ipv4_bytes]`. Negative lengths indicate uploads. The capture includes both directions.
* `sha256` records the build and policy file identifiers. `policy_block` is the matched policy index. `source` is the SHA-256 digest of the original measurement. `calibration` includes six round trips in ms, reserve in slots and, on the revised build, the logged activation decision.
* Failures have `failure`, `probes` in ms and a `log_digest`. Missing windows and costs are unknown. All matched comparisons omit both members of an incomplete stress pair.

The collector checked endpoint addresses, payload identity, deadlines, tunnel processes, capture direction and capture drops on the isolated link. The published verifier checks the normalized data and dependencies. Raw logs, network payloads, client binaries and collector infrastructure remain outside the research release.
