# Breakwater research notes

[Main comparison](../README.md#breakwater-and-mullvad-daita) · [Original paper](../paper/breakwater.pdf) · [Follow-up results](../results/research.json) · [Interaction traces](interactive.jsonl.gz)

These exploratory studies follow the original paper. They use four kinds of evidence. A new measurement runs real tunnel software on an isolated link. A reanalysis asks a new question of existing traces. A simulation estimates what could happen under explicit assumptions. A mathematical bound applies only to its stated model.

## Fixed-rate service at higher speeds

[Protocol and replay guide](responsive/README.md) · [Supplement](../paper/responsive.pdf) · [HTTP/3 and TCP](responsive/release-pages.json) · [Encrypted HTTPS workloads](responsive/release-tls.json)

The userspace adapter can choose a clock before the workload begins and reserve authenticated bytes against future cover. This study separates changes to the clock, the return ledger and delivery timing. It includes a comparison at the earlier stream budget, failed trials, two entry protocols and a second observer that knows how the lab randomized each block.

[The DAITA comparison](responsive/comparison.md) distinguishes the two public lab configurations from the deployed service. [The integration register](responsive/integration.md) reports paired timings for both entry engines and the failed one-hour attempts. The [development notes](responsive/experiments.md) describe recovery under loss, capacity tests and the experiments that did not justify a change.

## StrongSwan and the return path

[Study and packet traces](ipsec.md) · [Supplement](../paper/ipsec.pdf) · [Five configurations](../results/ipsec.json) · [Entry cost control](../results/ipsec-control.json)

The next experiment changed the entry transport. All 4,249 paced IPsec uploads in the matched test set had the same length. The observer still identified 90/90 windows from downloads alone. Carrying the TCP exit through IPsec reduced this to 32/90. See the [startup and latency caveats](ipsec.md#what-did-the-protection-cost) before comparing throughput or delay.

## Findings and next steps

| Area | Evidence | Candidate and decision |
| --- | --- | --- |
| [1. Stronger classifiers](observers.md) | Reanalysis | Add nonlinear classifiers that compare windows within the same connection. Keep the timing centroid too. One observer improved while another got worse after read-ahead. |
| [2. Earlier local delivery](receiver.md) | Simulation and [128 lab sessions](arrival.md) | The extra preview improved burst p95 in 13/20 pairs. Interactive wins split evenly and both interactive observers gained accuracy. Keep ordinary read-ahead. | |
| [3. Congestion and long paths](interactive.md#stress-cohort) | New measurements and [queue stress tests](receiver.md#six-stress-cases) | Measure admission refusals separately from delivery stalls. Try one bounded second calibration for isolated startup outliers in a new cohort. Keep failed attempts in the reliability denominator. |
| [4. Lower cover cost](envelopes.md) | Simulation and fixed-clock bound | A cheaper schedule increases queueing and can exceed finite buffers. Retain the existing clock as the reference. Explore whether different grants in each direction can use spare capacity without exposing workload changes. |
| [5. Connection-specific timing](envelopes.md#change-the-timing-without-changing-the-budget) | Simulation | Shuffle pairs of slots independently of application demand, preserving the total budget. This costs some delay and leaves the pair boundary visible. Test across unseen schedules before drawing privacy conclusions. |
| [6. Interactive workloads](interactive.md) | 112 new attempts | The shorter-path optimization helped every held-out short-link serial and parallel exchange. The four-request serial median still approached a second. Next include concurrent applications with independent schedules. |
| [7. Formal limits](overlap.md) | Proof and exhaustive checks | Compute the cheapest common trace for a known pair of inputs and a strict deadline. Use its cost as an optimistic baseline for future designs. |

The next latency question is how often an earlier preview delivers application data and how long the client holds the resulting feedback. An early preview can also pick up cover traffic or a control record. The most useful negative result is the cost of a slower, smaller clock. Among the fixed schedules evaluated under 100 MB/h, none also met 100 ms of pooled queue p95. That result leaves room for other scheduling families.

## Read the numbers in context

* The original five-arm comparison uses the pre-read-ahead build. Its endpoint is one-way datagram delay in both directions. The original follow-up measures one-way downloads and has one failed session.
* The new interactive study measures elapsed time across four request/reply exchanges. It uses two Economy builds, stock OpenVPN and one public WireGuard reference. [The study plan](interaction-plan.md) preceded this batch. The 96 main sessions and 16 stress attempts are separate cohorts.
* The [arrival experiment](arrival.md) compares ordinary read-ahead with one additional preview on a 16 ms link. It has a separate [dataset](arrival.jsonl.gz), [figure](../results/arrival.svg) and [results file](../results/arrival.json). Its baseline is the revised build from the earlier interactive study.
* The receiver simulation measures generation to decode. The schedule simulation measures FIFO service delay. Neither includes a complete network stack. Their p95 values cannot be added to or subtracted from the tunnel measurements.
* The ideal common trace construction uses a hard deadline for every byte. It does not supply a privacy guarantee for the VPN. The studies do not test censorship resistance or access to commercial services.

## Replay

From the repository root, `make verify` checks the original study and these follow-ups. For the new outputs alone, use `python3 -m analysis.research --check`. To rewrite them, omit `--check`. Python 3.10 or later is sufficient. The workflow does not download data or open a network connection.

[research.json](../results/research.json) contains the five analysis sections `observers`, `receiver`, `envelopes`, `interactive` and `overlap`. The extra field `short_revised_mb_hour` extrapolates the original follow-up’s revised traffic separately for idle, even and burst windows. It averages 70 windows of 1.8 seconds per label. For idle, the result was 232.7 MB/h, compared with 232.3 for even and 233.0 for burst. These are brief samples with guard intervals. They cannot establish sustained consumption or identical packet timing.

The release covers research and replay only. The original proprietary client and lab harness remain separate. The proposed models have not changed any installed client, production service or server configuration.
