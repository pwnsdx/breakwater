# Breakwater data

These ten files contain measurements from isolated Linux experiments with
synthetic traffic. Each gzip file holds UTF-8 JSON Lines, one JSON object per
line. **A row can represent a trial, several sessions, or a policy.** Use
the keys below to match observations within each experiment. Row order
does not establish the order in which sessions ran.

| File | Rows | What one row represents | Key |
| --- | ---: | --- | --- |
| [prototype.jsonl.gz](prototype.jsonl.gz) | 34 | Download-only trial | `campaign`, `index` |
| [integration.jsonl.gz](integration.jsonl.gz) | 35 | Delivery or fault check | `trial` |
| [diagnostics.jsonl.gz](diagnostics.jsonl.gz) | 46 | Set of three sessions | `name` |
| [reference.jsonl.gz](reference.jsonl.gz) | 120 | One of five tunnel configurations in a matched block | `block`, `arm` |
| [policy-index.jsonl.gz](policy-index.jsonl.gz) | 24 | Public research policy pair | `block` |
| [messages.jsonl.gz](messages.jsonl.gz) | 24 | Small-message session | `block`, `arm` |
| [aggregate.jsonl.gz](aggregate.jsonl.gz) | 96 | Early read-ahead comparison | `block`, `build` |
| [both.jsonl.gz](both.jsonl.gz) | 96 | Complete-frame read-ahead on both links | `block`, `build` |
| [short.jsonl.gz](short.jsonl.gz) | 96 | Read-ahead selected at startup | `block`, `build` |
| [pilots.jsonl.gz](pilots.jsonl.gz) | 69 | Unscored design or fixture trial | `trial`, `block`, `arm` when present |

## Reading a packet or a delay

Each packet is a pair `[time_ms, signed_bytes]`. **Negative lengths are
uploads. Positive lengths are downloads.** Sum absolute lengths for total
traffic. A negative *time* places a packet before the workload began.

| Field | Meaning |
| --- | --- |
| `outer`, `trace`, `full_trace` | Packet times at the client access link and IPv4 lengths including headers. Link-layer framing is excluded. |
| `clear` | Actual application send times and UDP payload lengths. These are inputs to the experiment. Only outer observations enter the traffic classifier. |
| Session `delay_ms`, `jitter_ms` | Configured one-way delay and jitter in each direction, in milliseconds. Older rows may put these under `settings` alongside `profile`. |
| Window `delay_ms` | Measured one-way delivery times in milliseconds for the datagrams issued in that window. See the ordering exception for diagnostics below. |
| `calibration` | Startup observations when available. `probes` gives round trips, `lead` the preparation time and `period` the tick interval, all in milliseconds. `slot` is stream bytes per tick. `reserve`, `prefill` and `window` count slots of target backlog, startup sends and TCP receive capacity, respectively. |
| `preview` | When recorded inside `calibration`, indicates whether read-ahead was enabled. A missing field leaves the setting unspecified. |

Window times start at zero for each window. The collector assigned packets
to intervals before rounding timestamps, so a displayed time can equal the
upper boundary. User-space timing includes scheduling delays. Packet
counts and datagram counts can differ because of framing, acknowledgments,
cover traffic and aggregation.

## Matched sessions

In `reference`, `aggregate`, `both` and `short`, `block` matches the offered
workload and link **within a file**. Even blocks use 16 ms one way and odd
blocks 32 ms, each with 2 ms jitter. The workload seed is 20261212 plus
`block` plus the study offset, which is zero for `reference`.
Each completed row has six `windows`
lasting 1,800 ms each. The 10.8 seconds include the last 600 ms of each
window as a guard. Setup, warmup and teardown fall outside the measurement.

Each `label` occurs twice. An `idle` window has no application sends.
Each `even` and `burst` window has 24 sends alternating directions, starting
with an upload. Corresponding repetitions share the ordered sizes, from
144 to 620 bytes. The schedule spaces even sends 48 ms apart and groups
bursts into three sets of eight. Each send has a planned offset of 0–3 ms.
Here `delay_ms[i]` belongs to `clear[i]`, even if delivery order changed.

### Public references and policies

The `reference` study trains separately per `arm` on blocks 0–7 and
evaluates blocks 8–23. All 120 sessions completed.

| Arm | Lab configuration |
| --- | --- |
| `economy` | Nested OpenVPN with a padded UDP entry and a TCP exit, before read-ahead |
| `mirror` | WireGuard with four historical public DAITA client machines at both ends |
| `paired` | WireGuard with a distinct research policy for each client and server pair |
| `openvpn` | Single stock OpenVPN UDP tunnel |
| `wireguard` | WireGuard control with DAITA and constant sizing disabled |

Join `paired` to `policy-index` by `block`. The index records the original
pair's `source_id` and the adjusted pair's `id`. The `client_budget` and
`server_budget` fields are initial packet allowances. The fractional
`client_limit` and `server_limit` apply after the relevant allowance, so
they impose no hard byte ceiling on short sessions. The index omits the
policy programs. Neither public configuration reproduces a live relay's
private policy choices.

### Small messages

`messages` uses fresh sessions for the three defended arms and blocks
0–7. Each `outer` array contains two four-second traces in time order.
`active` is the zero-based index of the busy interval. The other interval
is idle. The active interval schedules 540 alternating 64-byte UDP payloads
at 180 per second, starting with an upload, with one second left for
delivery. `sent_ms` measures time from the active interval's start.
`delivery_ms` gives elapsed delivery times in the same order.

This illustration began separately from the five-arm tests. A duplicate
field name prevented serialization of all 24 first attempts. The file
contains the full rerun only.

### Read-ahead comparisons

Each file pairs a fresh `before` baseline with its own `after` candidate.
Workload seed offsets are 1,000 for `aggregate`, 2,000 for `both` and 3,000
for `short`. Keep the studies separate. Training uses blocks 0–11 and
evaluation uses blocks 12–47.

* `aggregate` tested a discarded design. Internally consumed control
  records could allow it to credit bytes too early.
* `both` tested complete-frame read-ahead on both delay settings. Its
  results informed the selection rule for the next experiment.
* `short` enabled read-ahead only with a five-slot reserve. The `after`
  session in block 37 timed out with read-ahead disabled. Its delivery
  count is unknown. The successful baseline remains in the file. Exclude
  both rows of that pair from comparisons, leaving 35 complete evaluation
  pairs. The follow-up supports descriptive results only.

## Earlier experiments

**Prototype.** `campaign` groups trials and `index` starts at one within
each group. `name` identifies the workload. The four values of `mode`
describe a nested tunnel alone (`plain`), paced reads (`paced`), added
feedback (`feedback`) and a final adjustment to the cover budget (`settled`).
`app` counts scheduled datagrams, `bytes` counts payload bytes and
`delivered` counts arrivals. Idle trials have null `median_delay_ms` and
`max_delay_ms`. The central `trace` spans 2,880 ms. The overlapping
`full_trace` also covers any recorded calibration, warmup and drain.
Both omit the handshake and outer control traffic. `record_sizes` maps
received inner record lengths to counts, excluding calibration. Where
present, `goal` and `total_b_bytes` are the target and observed inner
record byte totals.

**Integration.** Of 35 checks, 31 completed, three declined admission and
one timed out. For completed trials, `padded_entry` indicates upload
padding. Some early rows give `period` and `slot` directly. Restrict
`trace` to 0–3,180 ms for the UDP workload. The phases are `idle` until
900 ms, `mixed` until 2,100 ms and `burst` until 3,180 ms. Under `metrics`,
each phase maps packet lengths to counts by direction. `latency_ms` lists
UDP delays by direction and `metrics.upload` and `metrics.download`
summarize them. Optional `tcp_bytes` covers a separate exchange.
`entry_uploads` compares tunnel and outer packet counts, with `excess`
equal to outer minus tunnel. `entry_loss_ms` measures time to observed
shutdown after deliberate entry loss. This intentional fault follows the
delivery check.

**Diagnostics.** Each row contains three seeded `sessions` with nine
windows each. The 1,200 ms `window_ms` excludes the 600 ms `guard_ms`.
Each session repeats three workloads three times each. Idle sends no
datagrams, steady sends 40 and burst sends 15. The classifier holds out
one session at a time. **Delays here follow receive order.** Pool them within each
workload across directions. Pairing them by index with `clear` can assign
the wrong direction.

The 46 sets comprise six tunnel comparisons and repeats, eight profile
tests, eight matched reserve tests and 24 exploratory tuning sets. In
the `match` names, `current` means the revised reserve before read-ahead.
Two aborted attempts have no rows. The first plain Legacy run missed an
encoder deadline. An initial plain q6 run failed a combined check whose
specific cause was unresolved. The completed reruns are included.

**Pilots.** Five fixture checks and 64 read-ahead design trials are
outside all scored comparisons. Three design trials ended early, two
with cover timeouts and one with route loss. The remaining 66 rows have
window measurements.

## Provenance and limits

[SHA256SUMS](SHA256SUMS) covers the ten compressed files. A row's
`source` is the SHA-256 digest of its original measurement file. Several
rows can share one digest. Where recorded, `sha256` identifies executable
or policy inputs. A `failure` row carries a reason and a `log_digest`
for the original log. Missing observations must never be treated as zero.

The export omits raw logs, executables, keys and packet contents.
Checksums allow readers to detect changes against the manifest. They
cannot independently establish how a session ran. Reanalysis uses
measurements from a shared lab host, with known workload boundaries.
Results are specific to those workloads, links and observers.
