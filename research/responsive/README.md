# Faster fixed-rate service on a stock exit

[Paper](../../paper/responsive.pdf) · [DAITA comparison](comparison.md) · [Host tests](integration.md) · [Rust adapter](../../rust/transport) · [Methods](#what-is-measured) · [Repeat a session](#repeat-a-session)

This study asks whether a client can shorten the wait for real traffic while holding the observable schedule independent of user demand. The observer sits between the device and the entry. The entry and exit, a cooperating destination and someone observing both ends are outside this model.

The comparison uses a fixed 912-byte write every 38 ms as the reference. The responsive client chooses a fixed period for 1,152-byte return grants before accepting application traffic. The fastest symmetric setting budgets 1.536 Mbit/s of stream data per direction. Framing, padding, TCP acknowledgments and scheduling delays reduce useful application throughput. An idle connection at that rate spends 1.3824 GB per hour in stream bytes alone. Depending on the tunnel and link, total traffic can exceed 1.5 GB per hour. This cost continues on a metered connection.

The main Linux command-line relay still runs the reference schedule. A host selects the responsive behavior in the portable userspace adapter. Both use a separate OpenVPN TCP exit. The new results describe this adapter. Earlier DAITA comparison tables use other trials, software and workloads. We did not run production DAITA.

## What is measured

The [development ledger](experiments.md) describes the candidate policies,
which tests ruled them out and how to read the trial IDs. Names ending in
`-final` belong to an earlier repetition. Files beginning with `release-`
identify the main encrypted evaluation on e9f174c. The subsequent loss
study uses 6291fae for the new sender. Some diagnostics reuse conditions
and identifiers. The index below distinguishes the cohorts.

Each version below has its own observations. Some experiments start before the last implementation change. Keep those results separate from the release repetitions.

| Artifact | Question | Design |
| --- | --- | --- |
| [Clock](clock.json) | Can six authenticated probes find a workable period? | 378 measured calibration vectors with symmetric or one-way serialization at the entry. Replays selection only. |
| [Upload capacity](../../rust/core/examples/capacity-responsive.csv) | How many UDP payload bytes could leave in each slot? | Exact byte positions checked against the Rust packer over 120,000 slots for seven packet sizes. No network delay or losses. |
| [Integer ledger](ledger.py), [results](ledger.json) | Can an operation spend a preview twice, exceed the receipt capacity or deepen the debt through a partial substitution? | Z3 checks twenty statements in a separate mathematical model. Each antecedent has a witness. |
| [Simulation](results.json) | Can the two TCP endpoints exchange the same synthetic messages faster? | 300 development and 300 held-out paired sessions across five paths. Millisecond virtual time, actual Rust TCP code and modeled record lengths. |
| [Identical traces](twins.json) | Does adding a fixed offered load change observed times, lengths or directions? | Each policy compares 100 active simulations per load to the same 50 idle controls, with one or four packets per burst. Equality is exact at 1 ms resolution on completed pairs. We count failures separately. |
| [Controls](controls.json) | How much comes from rate, early delivery, reservations and the cover bound? | Four temporary offline builds rerun the model. The equal-stream build budgets 192 kbit/s per direction. |
| [Reordering](reorder.json) | Can a bounded hold protect TCP from inversions? | Exploratory trials with five delays, then 18 new paired scripts with the hold disabled or set to 32 ms. |
| [Early stock path](stock.json) | Does the pattern survive a real TCP exit? | 60 trials per arm with an inner TCP observation and 64 bytes added per packet. |
| [Light](outer.json), [busy](busy.json), [IPsec](ike.json) | Does a real entry change the result? | First responsive implementation, measured encrypted IP packets. 180, 180 and 120 sessions per arm respectively. |
| [Light repetition](outer-final.json), [busy repetition](busy-final.json), [IPsec repetition](ike-final.json) | How does the revised return ledger perform? | 120 new sessions per arm per condition, with disjoint session IDs. |
| [HTTP](http.json), [HTTPS](tls.json) | Can a local observer distinguish visits or different tasks? | Encrypted OpenVPN entry, 90 HTTP and 120 HTTPS sessions per arm. Synthetic origins inside the lab. |
| [First HTTP pilot](http-first.json), [repetition](http-repeat.json) | Why change the cover predictor? | 36 trial plans with the same reference observations in both files. The first uses the timing heuristic. The repetition uses reservations. Both are development data. |
| [Known blocks](blocks.json) | Does knowing the schedule design help? | A separate observer ranks each window against its five neighbours and assigns the allowed labels jointly. |
| [Transfers](pages.json), [repetition](transfers.json) | How fast do GET and POST complete? | 48 matched scenarios, 375 KiB each way. Linux TCP or HTTP/3. |
| [Asymmetric clocks](duplex.json) | Does shortening the upload help when the return path is faster? | Five policies, eight access paths, two repetitions each for uploads and downloads. Includes timeouts and admission failure. |
| [Pressure](pressure.json), [repetition](resilience.json) | What breaks under contention? | 48 responsive runs each, including concurrent transfers, loss, pauses, constrained links and changes after admission. |
| [Continuity](durability.json) | What happens through rekeys and changing conditions? | Minute markers from encrypted lab sessions. Both VPN peers and the origin stay in the lab. |
| [Verification](verification-blocks.json), [neural replay](verification-temporal.json) | Do improvements persist on fresh sessions? | Six new cohorts with the authenticated cover bound, including a load that scales with capacity. |
| [Direction](direction.json), [other observers](composition-temporal.json) | Can the observer recover a transfer's direction? | Six tasks vary direction and request layout at equal main body volume. |
| [Budget](budget.json) | How much does increasing the rate buy? | Compare five policies on the same 60 task plans per workload. The interval floors exist only in the study. |
| [Final visits](release-http.json), [HTTPS](release-tls.json), [direction](release-direction.json) | What changes on actual application transfers? | 120 HTTP, 180 heterogeneous HTTPS and 180 equal-volume HTTPS trials per arm. |
| [Light load](release-echo.json), [busy](release-busy.json), [IPsec](release-ike.json), [60%](release-load.json) | How much timing information survives? | Respectively 120, 180, 180 and 180 fresh sessions per arm. |
| [Joint labels](release-blocks.json), [temporal convolution](release-temporal.json), [direction](release-composition-temporal.json) | Can a stronger observer recover more? | Fit on the training half of each new cohort. Compare on matching completed test pairs. |
| [Final transfers](release-pages.json), [stress](release-pressure.json) | Does the actual release carry large transfers? | 48 paired GET and POST trials and another 48 pressure trials. |
| [Continuous activity](longview.json) | Can a model use the entire 43.2-second connection to distinguish idle, regular and burst traffic? | Two disjoint sets of 216 pairs each, one at fixed volume and one at fixed relative load. |
| [Thin uplinks](access-echo.json), [busy](access-busy.json), [HTTP](access-http.json) | Do the gains survive a bottleneck on the first hop? | 420 paired reruns with independent FIFO queues and a slower uplink. The session IDs and seeds match the release trials. |
| Temporal results for [light](access-echo-temporal.json), [busy](access-busy-temporal.json) and [HTTP](access-http-temporal.json) | Can an observer exploit serialized traffic? | Same network model, labels and training procedure. The classifier is fit again from scratch on each constrained training split. |
| [Sharing a stream](sparse-pilot.json), [confirmation](sparse-confirm.json), [short-lived shares](sparse-tail.json) | Can a small request get through while a large transfer is active? | Eight foreground GETs per run with 384 KiB of upload, download or mixed traffic. |
| [Loss recovery](losses.json) | Can the sender repair consecutive gaps before the silence deadline? | Development series and 160 new matched pairs, including unsuccessful admissions. |
| [Embedded entries](integration.md) · [Continuity checkpoints](continuity.csv) | How did the two engines behave in a host integration? | Recompute paired times, including a retry. The two latest hour-long attempts ended in cover timeouts. |
| [Capacity under pressure](demand.json) | Can more outstanding replies help without a different visible schedule? | Ten configurations, each with the same 616 scripts and an idle comparison for each seed. |
| [Larger windows](flight.json) | Do those gains survive encryption and TCP flow control? | Two clients, ten paths, two directions and three repetitions at four settings. |
| [Encoder timing](encoder.json) · [Additional controls](variants.csv.gz) | Does more timing precision or capacity change the outcome? | Four timing variants with source failures and twelve additional virtual load controls. |
| [Selection effects](sensitivity.json) · [Source refusals](producer-errors.json) | Do failures reveal activity? | Apply a completion-only rule and bound the effect of missing observations on accuracy. |
| [Interrupted collections](interrupted.csv) · [Outcome counts](audit.json) | Which plans were excluded? | Five unfinished collections, with one disposition per planned assignment and no efficacy estimates. |

### How to interpret the files

* [The comparison](comparison.md) keeps the historical public DAITA configurations separate from the new schedule and its controls. [The study register](integration.md#interrupted-collections) records administrative stops separately from failed sessions.
* `make responsive-replay` recomputes summaries from the archived observations. The optional neural fits and integer checks have separate commands. `make responsive-model` regenerates the principal virtual study and the public 24-slot control in the demand sweep. Other development variants have measurement replays only.
* [The development notes](experiments.md#capacity-and-sender-deadlines) document the workload generator, pilot choices, threshold tests and candidate configurations. Build identifiers below refer to the adapter that generated observations. They are separate from the revision containing this publication.

### Implementation history

* [8fd5517](https://github.com/pwnsdx/breakwater/commit/8fd55175a4753603d651a7c7da45ad9674743c10) is the original reference for the early stock measurements.
* [364a9c0](https://github.com/pwnsdx/breakwater/commit/364a9c0f0e664848f9b648c09a8e279054d783c8) introduced larger slots, matched probe pairs, a bounded preview and a timing heuristic for displacing cover. The first entry, pressure, transfer and continuity runs use this version.
* [daca1b3](https://github.com/pwnsdx/breakwater/commit/daca1b3887886ddb28d0be36745e703a3fa0447c) added bounded TCP resequencing.
* [7f83adc](https://github.com/pwnsdx/breakwater/commit/7f83adcc6a7e26a521d2f8fb583599bdb844c028) replaced the timing heuristic with reservations against authenticated bytes, increased the receive window and added the offline lab driver. The `-final` repetitions, `http` and `tls` trials use this snapshot. The reference setting in the same binary is used for the HTTP, HTTPS and OpenVPN echo repetitions.
* [887c737](https://github.com/pwnsdx/breakwater/commit/887c737b07daa3b797aed15555843ee0ae88139b) measures authenticated spacing during priming and accounts for slow authenticated service.
* [d067e50](https://github.com/pwnsdx/breakwater/commit/d067e50c3175413b79eb2e376339b5487c011cc1) uses a lower bound on buffered cover. This snapshot supplies `verify-*`, `utilization`, `direction` and the base for the budget study.
* [e9f174c](https://github.com/pwnsdx/breakwater/commit/e9f174c56a4c1f03ff79ba29aa0057978f627b45) includes the receipt and byte limits, the full-length cover bound and the extended lab runner. The release and whole-session trials use this adapter. The commit did not change the default Linux relay clock.
* [6291fae](https://github.com/pwnsdx/breakwater/commit/6291fae7f11752961f6eae91b6f0a6db283541fe) retains new selective acknowledgments across multiple TCP gaps. It supplies the `map` recovery arm and the 24-slot control in the subsequent development tests. The original `release-*`, `session-*` and `access-*` observations stay attributed to e9f174c. The two versions agree on the main loss-free virtual study and idle comparisons. See [the design changes](experiments.md#recovering-several-adjacent-losses) for the limits of this comparison.

### Observer and timing data

The regular classification files use the format below. The [encoder diagnostic](encoder.py) retained timing and queue counters in place of packet samples. The [host experiments and interrupted series](integration.md) provide per-session summaries and dispositions. Those registers cannot reconstruct raw traffic.

The compressed files contain one JSON line per arm and session. A complete row has a flat list of alternating nonnegative time deltas in microseconds and signed IPv4 lengths. A positive size travels towards the device. Times start at the measurement origin. The early inner observation uses a projection. The subsequent encrypted observations count actual IPv4 lengths at the entry boundary. No header values, addresses, payloads, login data or absolute timestamps are in the traces. Task plans come from a separate seed. Timing summaries, selected periods and labels are excluded from observer inputs.

The split is by complete session. Both arms share the same planned workload and link stratum. A failed trial stays in the denominator. The primary comparison trains and tests on complete pairs only. Each arm also has a sensitivity analysis using all its complete sessions. A failed connection may itself reveal information and cannot count as a successful defence.

* Each echo trial spans 24 windows of 1.8 s. In the mixed trials, each six-window block contains two idle, two evenly spaced and two burst windows in random order. Light activity uses 12 messages per active window. The busy load uses 66 messages with 512 data bytes each. The same bytes occur in both active patterns.
* The whole-session trials use one label throughout the connection. In each group of nine sessions, each base path carries each label once. An idle session has no application response times. See [the full-connection observers](experiments.md#what-the-observer-can-learn) for the sampling and scoring rules.
* At 60% load the generator rounds 60% of a window's nominal capacity to the nearest six messages. One message has 1,024 bytes of payload, 28 IP and ICMP bytes and 26 bytes of framing. The test deliberately sends more messages through a faster clock. The arms share labels and path settings. Only the fixed-load tests match workload volume across arms.
* HTTP uses three persistent connections. The two active conditions each fetch three 20 KiB bodies in a 7.2 s window, with a start spacing of 2.1 s or 15 ms. Each trial has four active windows and two idle ones.
* HTTPS uses three local connections with certificate verification. Each window begins with a 2 KiB index. The subsequent tasks are a memo, a small feed, a gallery, one bundle, a submitted form or a timed ticker. The gallery and bundle have equal response body volume. These are synthetic pages. There are no live browsing histories.
* A separate HTTPS study uses a 96 KiB main body in one request, three concurrent requests or three sequential requests. A GET retrieves the body and a POST sends it. The POST response is 1 KiB per request. TLS framing, headers, acknowledgments and those small responses make the actual byte totals different. Direction and layout are scored separately as well as jointly.
* The observers map each window to the same 1.8 s axis, fit fresh models per arm and score balanced accuracy. A separate binary forest doubles the idle training weight. Chance is 1/3 for the primary activity labels, 1/2 for two classes, and 1/6 for the six HTTPS tasks. The block observer uses full-size packet timing, lag between the directions and within-block ranks. It maximizes total votes across the 90 possible activity assignments or 720 task permutations. Its additional knowledge makes it a stress test.
* Confidence intervals for score differences use 5,000 resamples of whole paired sessions within each base RTT stratum. The fitted models stay fixed. These intervals describe variation among these test sessions only. Near-chance performance for a particular model gives no upper bound on the performance of another observer.

The [temporal observer](temporal.py) uses 180 time bins per window, packet
counts in three size classes per direction, byte totals and timing within
each bin. It also sees each window relative to the session mean. It averages
three fits of a convolutional network with 24 epochs each. This is an offline
observer with access to the full session. A label shuffle within each
training block supplies a negative control. [Verification](verification.py)
checks the hashes of both secondary observer programs. The [composition
study](composition.py) evaluates projections of six-way predictions and
classifiers fitted directly to direction and layout.

In the OpenVPN entry lab, a local UDP proxy adds half the base RTT and independent uniform extra delay to each leg. The FIFO prevents reordering. The main base RTT and one-way jitter pairs in milliseconds are (36, 3), (90, 5) and (176, 6). The IPsec lab instead uses Linux netem in two isolated network namespaces. Its jitter can reorder packets. Its ESP-in-UDP packets have different overhead. These are separate experiments. The IPsec gateway remains a stock IKEv2 peer. The paced channel through it terminates at the separate OpenVPN TCP exit.

The transfer series uses five body sizes in each direction (5, 20, 50, 100 and 200 KiB). Serial TCP includes setup of each connection. HTTP/3 uses one connection and counts the handshake once. It uses 1,200-byte datagrams in the serial cases and up to 1,252 in the five-stream cases. Compare results within a given protocol and layout. The transfer speedup is the median of within-pair ratios. Each session has a separate low-rate echo stream. Some runs have few echo samples.

## Reproduce the analysis

The [SHA-256 manifest](SHA256SUMS) covers the archived CSV, JSON, JSON Lines and compressed files here. A quick check after downloading a snapshot is `(cd research/responsive && shasum -a 256 -c SHA256SUMS)`. From the repository root, `python3 research/responsive/audit.py --check` also verifies the trial registers. The manifest checks file integrity. It cannot certify how an observation was collected.

To regenerate the manifest after an intentional data change, run `python3 research/responsive/audit.py --manifest > research/responsive/SHA256SUMS`. Regenerate the derived summaries first and review the changed fingerprints.

From the repository root, `make responsive-replay` verifies the measured data, classifiers and summaries using standard-library Python. Use Python 3.12 or newer. The larger corpora take several minutes to process. No VPN, packet capture, elevated privilege or network access is required. To run individual checks use commands such as

```sh
python3 research/responsive/pages.py --release --check
python3 research/responsive/stock.py --release-busy --check
python3 research/responsive/sites.py --release-direction --check
python3 research/responsive/blocks.py --set http --check
python3 research/responsive/access.py --set access-busy --observer blocks --check
python3 research/responsive/losses.py --check
python3 research/responsive/sensitivity.py --check
python3 research/responsive/demand.py --check
python3 research/responsive/encoder.py --check
python3 research/responsive/audit.py --check
python3 research/responsive/comparison.py --check
```

With a Rust toolchain installed and the dependencies in `rust/Cargo.lock` cached, `make responsive-model` checks the selector against the compiled library and reruns the virtual experiments and controls offline. The controls make temporary copies and check that each targeted source replacement occurs exactly once. The three additional commands `python3 research/responsive/report.py --write`, `python3 research/responsive/comparison.py --write` and `make responsive-paper` update the typeset tables, comparison tables and SVG, then produce the supplement. It requires pdfLaTeX, Latin Modern, TikZ and the other packages in the preamble installed.

The optional `make responsive-temporal PYTHON=/absolute/path/to/python`
repeats the neural fits. The recorded CPU run used Python 3.12.9, PyTorch
2.10.0 and NumPy 2.4.2 with a single PyTorch thread. Numeric libraries,
instruction sets and package versions can change the fitted weights.
An exact check is meaningful on a matching environment. No saved weights
or downloaded models are required.

### Check the integer model

`make responsive-proof` uses the optional Z3 Python package (tested with
5.5.0). For each property it first checks that the assumptions are
satisfiable. It then asks whether any integer state satisfies the assumptions
and violates the conclusion. Each second query must be unsatisfiable.

The model tracks pending bytes, receipt count, unsettled IP, reserved IP
and the balance in [the controller](../../rust/core/src/controller.rs).
Two separate arguments check lower bounds on authenticated bytes remaining
in [the decoder](../../rust/transport/src/ingress.rs). They assume FIFO
delivery, correctly accounted framing and counters below saturation. The
model omits timeouts and treats the service-based allowance as available
at any preparation. The Rust implementation enables it only after
sufficient authenticated service. This arithmetic check provides no
guarantee of availability, classifier resistance or correspondence
between a binary and the model.

## Repeat a session

This optional procedure generates a new observation. Real timers and kernel scheduling vary across runs. Exact replay uses the archived rows above. Run on an isolated Linux test machine you administer. The harness requires an existing disposable Docker image with Python 3.12 or newer at `/usr/bin/python3`, OpenSSL, iproute2 and the shared libraries for all three binaries. Build the two OpenVPN binaries from the same 2.7.10 source for that image. Set `STOCK` to an unmodified build which supports the Unix TUN handoff, `CODEC` to the [client-only codec build](../../rust/codec/README.md), and `IMAGE` to the image name. Use absolute paths.

```sh
(cd rust && cargo build --locked --release -p breakwater-transport --example offline)
RUNNER="$PWD/rust/target/release/examples/offline"
docker run --rm --network none --device /dev/net/tun --cap-add NET_ADMIN \
  --cpus=1 --memory=384m -v "$PWD:/repo:ro" -v "$STOCK:/stock:ro" \
  -v "$CODEC:/codec:ro" -v "$RUNNER:/runner:ro" --entrypoint python3 \
  "$IMAGE" -B /repo/research/responsive/live.py responsive 4010 > session.json
```

Use `reference` for the other arm. Session numbers 20010–20129 select
light echoes, 21010–21189 busy echoes, 23010–23189 HTTPS, 24010–24129
HTTP, 25010–25189 fractional load and 26010–26189 transfer direction.
The continuous-label trials use 27010–27225 for fixed volume and
28010–28225 for fixed relative load.
For the constrained access comparisons, run [live_access.py](live_access.py)
in place of `live.py` with a light, busy or HTTP session number from the
release ranges. This preserves the workload seed. The 36, 90 and 176 ms
paths have up/down limits of 550/950, 350/2,400 and 900/2,800 kbit/s.
Serialization charges every encrypted IPv4 datagram in its direction,
including acknowledgments. A completed script has a new packet trace.
The [replay](access.py) reads only those recorded traces.

Use a new container for each run. Each creates temporary lab certificates,
exercises two local stock OpenVPN servers and emits one normalized row.
Keep the network isolation and temporary credentials. The archived IPsec,
reordering, transfer, pressure and long-run fixtures have replay tools
here. Their original host orchestration is outside the release.
