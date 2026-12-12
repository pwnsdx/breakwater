# Does an extra preview help between reads?

[Measurements](arrival.jsonl.gz) · [Checksum](arrival.sha256) · [Replay](../analysis/arrival.py) · [All results](../results/arrival.json) · [Earlier model](receiver.md)

**All 128 sessions completed, delivering 7,680 synthetic datagrams.** The extra preview reduced burst download p95 in 13 of 20 held-out pairs. For interactive requests the two builds split the wins evenly, and the classifier recognized more activity with the extra preview. **Keep ordinary read-ahead as the default.**

Both builds run Economy against two stock OpenVPN servers in a disconnected Linux lab. The baseline already has [ordinary read-ahead](../README.md#a-later-experiment-reduced-download-delay). This experiment measures the incremental benefit of one more chance to forward a complete frame. It includes no DAITA arm.

## What changed for the application?

![Block-by-block time savings. Burst p95 improved in 13 pairs. Serial and parallel completion improved in 10 each, with the largest gains in a pair where only one build enabled read-ahead.](../results/arrival.svg)

| Held-out endpoint | Ordinary | Extra preview | Median paired saving | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| Burst download p95, pooled | 182.37 ms | 178.61 ms | 6.01 ms | 13/20 |
| Four serial requests, median | 1,001.69 ms | 986.85 ms | 2.94 ms | 10/20 |
| Four parallel requests, median | 386.47 ms | 386.29 ms | 3.76 ms | 10/20 |

For each pair we subtract the candidate time from the baseline time and then take the median. The burst endpoint uses nearest-rank p95 of 24 downloads per session. The first two numeric columns pool 480 downloads per build for that row. The interactive rows measure elapsed time from the first request to the last reply piece. Each median covers 20 sessions per build. Subtracting pooled values answers a different question from the median paired saving.

The tail moved in opposite directions. Serial p95 rose from 1,065.76 to 1,085.47 ms. Parallel p95 fell from 467.73 to 429.02 ms. With only 20 samples each p95 is the second slowest observation.

### A startup difference explains why the largest gains are hard to interpret

Each session selects a reserve independently. In interactive block 19 the baseline chose six slots and disabled ordinary read-ahead. The candidate chose five slots and enabled both previews. That pair had the largest apparent savings for both serial (165.78 ms) and parallel (118.77 ms) requests. It compares two changes at once.

We retained that pair in every planned comparison. In a **post hoc sensitivity check**, both builds enabled ordinary read-ahead in the other 19 held-out interactive pairs. The candidate won 9/19 for each mode, with median savings of **−0.47 ms serial and −0.36 ms parallel**. The only other reserve mismatch was fixed block 9, a training pair. All 20 fixed test pairs had five slots on both sides. See `read_ahead_disabled` and `exploratory_both_enabled` in the [results](../results/arrival.json).

## What could the observer infer?

A passive observer sees signed outer IPv4 sizes and times with known window boundaries. We fit each classifier separately per build and study. Higher counts mean the observer distinguished more windows. The rank forest can compare windows from the same session.

| Task and observer | Ordinary | Extra preview |
| --- | ---: | ---: |
| Idle / even / burst · centroid | 42/120 | 38/120 |
| Same · three nearest neighbours | 37/120 | 40/120 |
| Same · timing centroid | 46/120 | 43/120 |
| Same · window forest | 45/120 | 45/120 |
| Same · rank forest | 42/120 | 45/120 |
| Even / burst · centroid | 43/80 | 43/80 |
| Idle / active · balanced accuracy | 49.4% | 50.6% |
| Idle / serial / parallel · centroid | 20/60 | 25/60 |
| Serial / parallel · centroid | 18/40 | 22/40 |

Uniform guessing averages one third correct for the three-class tasks and one half for the binary tasks. Idle / active uses the mean of per-class recalls because there are twice as many active windows. Windows within a session are related. These exploratory scores establish neither a privacy improvement nor equivalent leakage. See the [observer definitions](observers.md) and [confusion matrices](../results/arrival.json).

Traffic rose slightly. Extrapolating the measured windows gives **270.60 → 271.76 MB/h** for fixed activity and **269.36 → 269.75 MB/h** for interactive activity. These are decimal megabytes in both directions. The sessions are too short to estimate sustained battery or bandwidth cost reliably.

## How the preview works

1. After startup, only a five-slot reserve permits read-ahead. The client can consume up to 912 bytes on a grant and immediately inspect up to 1,824 more. The schedule remains 38 ms.
2. On the experimental build, a receive notification between reads can trigger one extra non-consuming peek within the same horizon. A stale notification or incomplete fragment can use up this chance. A scheduled read takes priority. The decoder sees each new complete prefix once and authenticates it normally.
3. The client validates receipts immediately. After an extra advance it holds new accounting information until a regular read and preview can account for the prefix. This protects the feedback bounds when control records produce no receipt. A delayed older receipt can consequently settle later. The 900 ms cover deadline remains in force.

The [simulation](receiver.md) assumes exact attribution of decoder events to frames. The experimental client cannot make that assumption. It waits conservatively and only arms after a real read. In addition, earlier application delivery can change future requests, and TCP controls acknowledgments and segmentation. A fixed clock alone cannot guarantee identical observable traffic.

At the 160th admitted read each candidate session wrote one diagnostic covering up to 159 opportunities. Across all 32 candidates per study, the decoder received new bytes on 761/2,661 attempts in the fixed study and 899/1,866 in the interactive study. These partial counts include cover and control traffic. They cannot tell us how many application messages arrived sooner. The extra log write itself could perturb timing.

## Design and replay

We excluded one pilot pair per study before collecting the 128 sessions. The fixed study delivered 6,144 datagrams and the interactive study delivered 1,536. Both used 16 ms one way with 2 ms jitter and up to four concurrent isolated containers. Each study shuffled submission order within 32 matched pairs. Blocks 0–11 train the observers and 12–31 test them. Matching fixes the offered workload and link settings. Queueing, startup probes and actual packet times can vary. There was no decision threshold or test of equivalence.

* **Fixed** uses six shuffled 1.8 s windows, two per label. Each active window has 24 alternating messages. The [fixed schedule](../analysis/records.py) uses seed 20261212 plus 5000 plus the block number.
* **Interactive** uses three shuffled 2.8 s windows. Serial requests wait for both pieces of the previous reply. Parallel requests start together. The [interactive schedule](../analysis/interactive.py) adds 6000 and the block number to the same seed.

Run `make verify` from the repository root. The [replay](../analysis/arrival.py) checks identities, the digest, planned order, workloads, startup decisions and counters. It regenerates the JSON and chart for byte comparison. The public release supports offline analysis of the normalized records. It excludes private client software, binaries, collection infrastructure, payloads and raw logs.

### Data dictionary

[The compressed JSON Lines file](arrival.jsonl.gz) has one row per attempt in submission order. Compare on `study` and `block`. For this study only, `before` means ordinary read-ahead and `after` means the build with the extra preview. Each build can still disable read-ahead at startup.

* `link_ms` and `jitter_ms` describe the link. `calibration` gives six round trips in ms, the reserve in slots and the ordinary preview decision. `arrival` gives the partial candidate counts for grants, attempts, advances and ciphertext bytes.
* `windows` contains the label and `outer` pairs of time and signed IPv4 bytes. Times are relative to the window start. Negative sizes indicate uploads.
* **Fixed windows use milliseconds.** The [fixed format](../data/README.md#reading-a-packet-or-a-delay) includes `clear` send times and signed payload sizes, with a matching `delay_ms` entry for each delivery.
* **Interactive windows use integer microseconds.** The [interactive format](interactive.md#data-dictionary) includes `events` tuples of request index, part, send time, signed payload size and receipt time.
* `source` is the SHA-256 digest of the original session measurement. `sha256` identifies the four executables.

The next useful test would record which previewed bytes reach the application and how long each feedback event waits. It should use the same instrumentation in both builds, keep startup mismatches visible and measure a fresh set of interactive pairs.
