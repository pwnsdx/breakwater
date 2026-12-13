# Study notes

The [paper](paper/breakwater.pdf) gives the design, equations and main results. This guide connects the release files to the comparison rules. All sessions used local synthetic workloads. The scored activity studies used isolated Linux arm64 containers, a shared host, fresh sessions and up to four concurrent trials. The private link emulated delay and jitter in both directions. The original measurements used stock OpenVPN 2.5.11 servers. Client-side changes handled stream pacing, entry padding and feedback from authenticated messages.

## Scope of replay

The archive contains 640 normalized JSON records from ten exports. The [data dictionary](data/README.md) defines units, fields, coverage and missing attempts. The analysis and model are independently written for this release. They operate entirely on local files or synthetic inputs.

The original collection environment checked received payloads and endpoints. The public verifier checks the recorded delivery entries and schedule. The archive excludes payloads, credentials, original logs, policy programs, collection binaries and the proprietary client source. The [standalone Rust implementation](rust/README.md) was released after these experiments. Running it does not recreate the original testbed. New measurements require an authorized lab. The measurements do not establish that an arbitrary provider supports concurrent tunnels, routing between them or sustained test replies.

1. [records.py](analysis/records.py) checks the SHA-256 manifest and study structure. It reconstructs the scheduled labels, sizes and earliest send times. It checks recorded build consistency, calibration and the failure ledger. Hashes identify the source material but cannot authenticate the original collection process.
2. [classify.py](analysis/classify.py) refits the specified observers on training blocks only. The inputs for predictions are outer packet traces. Window boundaries and tunnel type are known.
3. [metrics.py](analysis/metrics.py) computes delivery quantiles, cost, confusion matrices, exact tails and paired bootstrap screens. [history.py](analysis/history.py) uses the separate 14-feature diagnostic design.
4. [appendix.py](analysis/appendix.py) checks and summarizes the prototype, integration, policy, pilot and earlier diagnostic records.
5. [replay.py](analysis/replay.py) and [figures.py](analysis/figures.py) generate the JSON, CSV, SVG, and LaTeX table and plot data. JSON floating point values are rounded to ten decimal places at export. The PDF contains authored prose and a worked example in addition to generated material.
6. [read_ahead.py](analysis/read_ahead.py) models a single ordered stream with a fixed arrival sequence. The model omits the network, cryptography and application responses. It demonstrates the distinction between delivery to a decoder, actual reads and the return of feedback.

## Responsive schedule and recovery

The [new paper](paper/responsive.pdf) uses additional corpora. Its main encrypted observer and transfer trials compare two Breakwater schedules. The [public DAITA controls](#public-reference-configurations) belong to the earlier five-arm study. The [comparison notes](research/responsive/comparison.md) explain the scope of each comparison. The [replay guide](research/responsive/README.md) lists adapter revisions, input schemas and checks. The [host register](research/responsive/integration.md) retains failures and separates the five interrupted collections from the completed experiments.

## The five-arm study

Each block has a session per arm. The training sample has 48 windows per arm. The test sample has 96. Two windows of each class appear in each block. The primary metric counts correct three-way centroid predictions. Class order breaks ties. The sensitivity checks include a three-neighbor vote, an even-versus-burst fit and a balanced idle-versus-active fit. The latter duplicates idle training samples before fitting and averages the two class recalls at evaluation.

The planned claim requires fewer correct centroid predictions, a lower ratio of outer bytes to payload bytes and lower p95 burst delay in both directions combined. Each comparison uses strict block wins against a single reference. Ties stay in the denominator. The exact one-sided binomial tail must be at most 0.05/6 in all six tests, conditional on the fitted models and assuming independent blocks. Shared host load and repeated patterns make independence uncertain. The plan was set in the original lab before scoring. This repository is a retrospective publication of that work.

### Public reference configurations

* Both protected references use the [Mullvad WireGuard fork](https://github.com/mullvad/wireguard-go/tree/0b750ea8445a378b6f314fa6135c889e9d171b19) with DAITA active and fixed packet sizes at each endpoint. The fixture used 1,280-byte inner packets, event capacity 2,048 and action capacity 1,024. The undefended control used the same fork with these defenses disabled.
* Mirror uses [four historical client machines](https://github.com/mullvad/mullvadvpn-app/blob/fd09cfe53e5595f96eb70a823208b7a581010284/dist-assets/maybenot_machines) on both sides, with global padding and blocking limits set to zero as in the [historical wrapper](https://github.com/mullvad/mullvadvpn-app/blob/2024.7/wireguard-go-rs/libwg/libwg_daita.go). In Maybenot 2.1.0, zero here leaves limits to the machines. Mirroring the client on the relay is a lab assumption.
* Paired derives distinct client and server machines from the [ephemeral defenses research artifact](https://github.com/maybenot-io/popets-2026.1-ephemeral-defs-paper-artifacts/tree/31ff58466742c69b738191bc66789064bac849c2). The configuration was `experiments/wf-overview-table/eph-padding/infinite.toml`, search seed 0, search size parameter 1,000. The collector used indices 0–23 before the combination step, sorted by identifier and shuffled without replacement by DealerFixed with simulator seed 0. Its scale of 0.75 applied to the initial allowances and to the fraction of 0.95. The initial allowances can dominate these brief sessions. See [policy-index](data/policy-index.jsonl.gz) and [Pulls et al.](https://doi.org/10.56553/popets-2026-0022).
* [Mullvad’s deployment description](https://mullvad.net/en/blog/daita-version-2-now-available-on-all-platforms) and [Tobias Pulls’s account](https://pulls.name/blog/2025-03-27-daita-v1-and-v2-defenses/) explain why these configurations cannot stand in for the service’s private selection of defenses.

### Separate small-message illustration

The [send path](https://github.com/mullvad/wireguard-go/blob/0b750ea8445a378b6f314fa6135c889e9d171b19/device/send.go) and fixed packet size supply the assumption for the 723,600-byte floor under this configuration. Counting large packets checks a necessary condition. It cannot tell which packets contained real messages. The aggregation benefit depends on message size and transport. This illustration began after the main study started and contributes no primary endpoints.

## The three read-ahead comparisons

Each comparison has its own new baseline, training blocks, held-out blocks and workload seeds. The final gate was chosen after examining the all-path results. The follow-up tests that choice on fresh sessions. No session from the earlier pilots contributes to these fits.

The delay endpoint uses **download** burst p95, calculated within a block before taking paired differences. A win requires a reduction over 19 ms. The classification screen holds fitted models fixed and resamples corresponding blocks together within each link delay. On every draw it takes the maximum correct count across the three observers separately for each build. It uses 10,000 draws and the nearest-rank 95th percentile of the change in percentage points. The permitted increase is strictly below five points. This empirical screen omits model training uncertainty.

The complete-frame comparison used the pooled delay and classification checks. The final follow-up planned the short-link delay check and pooled classification check. It lost one session with preview disabled. The analysis retains that failure and its successful baseline, uses complete pairs for descriptive summaries and withholds decision statistics for that experiment. The post hoc 385 ms observer uses the downstream timestamps and the known burst period. It was never part of a decision.

## Reading the outputs

* [summary.json](results/summary.json) groups findings by study. Under `measurements`, choose an arm, then `all`, `16` or `32`. Model accuracies are proportions. Confusion rows are true labels and columns are predictions. The `paired` entries use positive reductions for earlier delivery. The `appendix` includes the diagnostic sets and stress checks.
* [blocks.csv](results/blocks.csv) has one line per held-out session in a complete block. Each correct count is out of six. The timing classifier was added for the read-ahead comparisons. Its empty cell in the earlier study means it was outside that design.
* The [PDF](paper/breakwater.pdf) reports measurements in milliseconds and decimal MB/h. Per-hour figures extrapolate short sessions and can differ from sustained usage. The financial, battery and congestion costs of long sessions were not measured.

## Follow-up research

The [seven follow-up investigations](research/README.md) extend the original study without changing its endpoints, recordings or paper. Their [separate measurement file](research/interactive.jsonl.gz) contains 112 new attempts. Its timestamps within windows use **microseconds**. Use [the new data dictionary](research/interactive.md#data-dictionary) and [its own checksum manifest](research/SHA256SUMS). The original ten exports and their units are unchanged.

A [subsequent preview experiment](research/arrival.md) adds 128 sessions on the short link. It compares two Economy builds with 12 training and 20 held-out pairs for each of two workloads. Its [measurements](research/arrival.jsonl.gz) use **milliseconds for fixed windows** and **microseconds for interactive windows**. See the [data dictionary](research/arrival.md#data-dictionary), [checksum](research/arrival.sha256) and [results](results/arrival.json). The additional analysis restricted to pairs with read-ahead active on both sides was exploratory and leaves the planned comparisons intact.

The [IPsec study](research/ipsec.md) contains a separate [five-arm measurement file](research/ipsec.jsonl.gz) and [three-arm cost control](research/ipsec-control.jsonl.gz). Both use the fixed schedule with millisecond timestamps. The [directional classifier analysis](analysis/ipsec.py) trains on eight blocks, then tests only complete held-out blocks. The [control analysis](analysis/ipsec_control.py) evaluates traffic and delay on fresh, complete blocks. The [supplement](paper/ipsec.pdf) uses generated [table rows](results/ipsec-tables.tex). Neither study compared against a DAITA configuration.
