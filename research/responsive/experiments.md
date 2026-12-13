# Which changes earned their place?

[Study guide](README.md) · [Transport code](../../rust/transport/src) · [Controller](../../rust/core/src/controller.rs) · [Paper](../../paper/responsive.pdf)

The application is a client of an unchanged TCP OpenVPN exit through an encrypted entry. The research question is how much useful work can fit into a fixed bidirectional schedule. A candidate has to carry the offered workload, keep the same clock through idle and active periods, and survive changes in network service. A faster median alone is a poor selection rule.

## Reading the experiments

* **Development** covers the searches below. Their trial names are local to the file. The column called `release` in the early tuning search means its local control at that time. The `release-*` corpora in the study guide are separate evaluations of the final code. Trial numbers can repeat across different fixtures.
* **Timing** uses milliseconds unless the field gives another unit. The clock period is the nominal interval between scheduled writes. A late host can make the observed spacing longer. Each transfer comparison uses the intersection of completed attempts. The tables also retain the outcomes of rejected and interrupted attempts.
* **Ratios** in the tuning files usually divide candidate time or bytes by the paired control value. A value of 0.90 means 10% less. The transfer reports explicitly label their inverse measure as speedup. Most of the searches reuse paths and payloads, so do not pool all rows into a single confidence interval.
* **Packet lengths** are a diagnostic. In the UDP-entry fixture the common lengths are 96 and 1,248 bytes, including entry headers. Several reports also separate 104-byte packets. These lengths alone cannot identify what triggered a segment. A low count of other lengths is useful for rejecting a bad idea. It does not establish timing privacy.
* **Replay** uses the measured tables and signed packet series. The named variants below describe changes made to temporary builds. The client exposes none of these switches. The analysis scripts validate the trial grid, units and allowed outcomes. Exact host scheduling, private application code and every temporary binary are outside the archive.

Write Q for a full stream slot of 1,152 bytes, T for the calibrated period, and W for the 24-slot receive capacity. Application byte limits use KiB. All rates in Mbit/s and hourly data in GB are decimal.

## Finding a rate before admitting traffic

[clock.py](clock.py) measures a six-probe rule on 378 vectors. The first two check the exit's framing. Four more cross two outbound lengths with two requested reply lengths. Subtracting matched round trips cancels much of the propagation component. The rule takes the larger of the two inferred serialization times and allows 25% extra time. An alternative used both signs before clipping. Removing the size hint was particularly costly on the thin links.

An isolated response also includes scheduling noise. [pulse.py](pulse.py) reuses the first ten priming writes as a train. The client estimates each spacing from the larger of the departure and contiguous arrival intervals over at least three gaps. It only uses the estimate after authenticating the corresponding replies. A prefix of six through nine replies can slow the clock. Only the complete ten can justify an increase. `pulse.csv` and `long-clock.csv` preserve both short and long paths. Replaying a different choice on these inputs predicts a nominal rate. It does not predict the subsequent application goodput.

[periods.py](periods.py) tried a denser set of fixed periods. The training cost rewards delivered nominal rate up to the link limit and penalizes an excess over that limit at ten times the relative rate. A dynamic program kept the original eleven periods and proposed 7, 11, 13, 23 and 29 ms as additional choices when authenticated spacing was available. [period_trial.py](period_trial.py) checked the proposal on encrypted transfers. Median paired time fell about 5.5% in 71 complete pilot pairs. It fell only 0.13% in 126 fresh pairs. We retained the eleven periods.

[budget.py](budget.py) separates a higher stream budget from better use of each byte. It compares reference, responsive and three test builds with a minimum T of 12, 24 or 48 ms. At 48 ms the scheduled byte rate exactly matches 912 bytes per 38 ms. The two clocks still differ in packet size, packet frequency and headers. These builds used the verified-prefix revision before the last adjustments to receipt accounting. They are experimental controls.

## How quickly to fill and drain the pipe

[tuning.py](tuning.py) records two searches. The first compares eleven methods on sixteen paths and workloads, the second four methods on twenty-four. The `flight` control used the reservation policy. `previous` used the preceding time-based rule. The other names have these meanings.

| Family | Trial intervention |
| --- | --- |
| `prime25`, `prime26` | Withhold grants for 25 or 26 writes instead of 27 before normal priming reads. |
| `minimum3`, `minimum4` | Add periods down to 3 or 4 ms. |
| `missing6` | Treat up to six slots of unfilled read grants as replaceable future demand. |
| `flight10`, `flight14` | Limit a download by the estimated flight plus 0 or 4 KiB with respective floors of 10 and 14 KiB, capped at 24 KiB. Share an extra 5 KiB across flows. |
| `share16`, `share20` | Try 16 or 20 KiB per flow and 20 or 24 KiB shared. |
| `fine`, `upload704`, `upload512` | Try an upstream slot of 1,152, 704 or 512 bytes with a minimum period of 6, 5 or 4 ms. The maximum reply remains 1,152 bytes. |

Priming for only 25 writes reduced time by about 6% and raised the count of other return lengths from 12 to 102. The smallest upload slot saved about 15% in entry volume on the mixed grid, but pure uploads took about 54% longer and the count of other return lengths rose from 53 to 1,224. Both directions keep the same quantum.

[reorder.py](reorder.py) first compared immediate delivery to short bounded holds of four TCP segments. Its separate confirmation compared no hold with six validated future segments for at most 32 ms from the first gap. The latter completed all 18 scripts. A real hole still reaches TCP loss recovery. The hold cannot slide, award credit to the controller or increase the receive window.

[transitions.py](transitions.py) tests the failure mode in which a link becomes slower than its initial estimate. The `ledger` control predates the priming train. `train` adds a full-train estimate. `service` also counts excess time per settled quantum, within the absolute lifetime and silence limits. `shrink` additionally restricts application windows. A repeat isolates the service accounting (`witness`) from service with a partial-train brake (`brake`). On the 24 rate drops, service completed 24 attempts against 13 for the control. On 18 new rate drops, witness and brake each completed all 18 against 9. The shrink experiment reduced echo tails at a high cost in time and bytes. A silent exit still times out after 900 ms. A TCP acknowledgment is never proof of authenticated service.

## A smaller write for an asymmetric path

[duplex.csv](duplex.csv) records a second search for an asymmetric clock using the release adapter. The clock kept its 1,152-byte return grant. After admission the upload writes used 1,152, 768 or 576 bytes. `fixed` keeps the clock selected by normal calibration. `scaled` optimistically treats the train spacing as entirely uplink limited, multiplying the floor by (write size + 96) / 1,248, rounding up and retaining the 6 ms minimum. Both use the original round-trip limit. The clock stays fixed for the session. A link slower on download is a counterexample to the assumption behind `scaled`.

Two independent HTTP connections each verify 5, 50 and 100 KiB bodies in order. All six bodies go in the same direction. A 160-byte echo runs every 1.3 seconds. The client observes entry IP traffic from 1.5 seconds after admission until the last response. Each direction has its own FIFO link rate including IPv4 headers and a uniform additive delay from zero to the listed jitter. [duplex.py](duplex.py) checks all 160 trials. It groups the five paths with strictly slower upload separately and pairs only transfers completed in both arms. We retained the ten most frequent signed lengths and the packet total in the measurement. Bounds allow for a normal length missing from the ten. Expected lengths are the respective write and grant plus 96, or a 96-byte ACK in either direction.

The 576-byte scaled policy was faster on all nine comparable downloads in that group. Median speedup was 1.44× with 13% fewer entry bytes. It was slower on all ten uploads, used 46% more bytes and multiplied echo p95 by 3.44. The upload trials had 223–236 unusual packets compared with 14 at full width. Three sessions failed overall. Two timed out at 350 kbit/s up and 2,400 kbit/s down, including one with the release adapter. A third failed calibration. The clock keeps equal sizes in both directions. Picking a write size from the current application would itself expose direction.

[Diagnostic repetitions](duplex-repeat.csv) keep the same jitter seed, base delay, 2,400 kbit/s downlink and two GET streams as trial 12. The unmodified policy has additional local counters on termination. All 15 repetitions at 350 kbit/s and 24 at adjacent rates completed. The two original timeout logs closed within 0.5 seconds of each other on a shared host. This observation cannot distinguish scheduling delays from protocol effects. We retain the failures and count the repetitions separately.

### Can one upload carry several return requests?

[Grouped writes](grouped.csv) keep each transmitted body at 1,152 bytes.
During a deferred write the encoder contributes only a 45-byte command
to the stream. The next scheduled write can carry several commands.
Each read still consumes at most one original quantum. All three
prototypes leave the startup train intact. They optimistically assume
an upload constraint and multiply the measured interval floor by the
ratio of writes to reads. A faster period must still meet the original
delay constraint. Grouping starts only when that step shortens the
chosen period. The method is independent of the workload once admitted.

Using the same eight links and six-body script as the width experiment,
IDs 201–232 give two trials per load and link with each of four methods.
The following table selects the five paths with a slower upload. Ratios
divide candidate time, encrypted entry volume or concurrent echo p95 by
the unmodified responsive result in the same trial, then take the
median. Compare only completed pairs.

| Reads per writes | GET time | GET entry bytes | POST time | POST entry bytes | POST echo p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2 per 1 | 0.637 | 0.889 | 1.043 | 1.512 | 3.280 |
| 3 per 2 | 0.792 | 0.8985 | 1.021 | 1.248 | 2.195 |
| 3 per 1 | 0.736 | 0.852 | 1.355 | 2.005 | 5.080 |

Every row has ten GET pairs. A POST timed out in the two-way control
and another in the three-per-one candidate. This leaves nine, nine and
eight POST pairs respectively. On the first row the comparable uploads
show 1,306–1,359 packets outside the usual length set, against 18 on
the original schedule. Only the ten most frequent signed lengths were
recorded. The interval assigns any missing common size at most the
tenth-highest count and never more packets than were omitted.

[Sharing a write](sharing.csv) tests whether the cost comes from the
available receive space, the timing of ACKs or the order of queued
packets. IDs 301–332 repeat both loads with six methods. All 192 trials
completed. `search` keeps the standard clock and scans farther for a
short packet when the first short packet cannot move. It respects flow
order, stops at fragments or unknown protocols and always starts the old
head in the same slot. `couple` combines the two-per-one schedule, an
18-slot receive window, a two-period ACK delay and processing an already
granted read before polling the sender. `share` adds the search.
`tighten` also limits the application upload as if at least three flows
shared it. `active` instead remembers a previous sender for 96 slots.

The screen required a median time ratio below 0.85 for downloads and
1.05 for uploads. In each direction the p95 ratio had to be below 1.15
and at most five additional irregular lengths were allowed across
the comparable trials. On the five constrained uploads, `couple` and
`share` had just 14 and 13 irregular packets against 14 for the
control. Searching brought the median p95 ratio down from 2.668 to
1.147. Download time was 0.7515 of control with `share`, but upload
time was 1.116 and entry volume during upload was 1.561. None met
all the thresholds. A search on its own had little effect on this
workload.

### Use the age of a receipt to size the application window

[bottleneck.csv](bottleneck.csv) tests a way to limit a download queue without changing the schedule. The basic signal is how many full quanta of authenticated data have settled behind the oldest outstanding request. Use the larger of that count and the prior retiring request's count. When it reaches a threshold, apply a smaller shared download budget for the next 48 slots. Only a fresh threshold crossing or another qualifying sample can renew the interval. Two variants leave the adjustment active throughout.

The six fields in a name give the threshold, extra delay in ms, minimum size in KiB, distance rule, extra KiB and minimum period in ms. The distance in slots comes from the inner TCP handshake (rule 0), the outer transport's initial reserve (1), the smaller of those estimates (2) or the larger (3). The budget in KiB is the distance plus the extra delay rounded up to slots plus the extra KiB, clipped between the minimum and 30. Only the download window changes. All variants retain previous credit, respect smaller peer offers, and keep the normal per-flow minimum. The release control is `full`.

We repeated the two-connection GET script on the eight access profiles, twice each. All 96 runs completed. The five variants lowered the median ratio of echo p95 to 0.680–0.773, but took 1.140–1.246 times as long to finish and spent 1.14–1.23 times the bytes. Restricting the comparisons to pairs that selected the same clock leaves the trade-off in place. The release keeps its ordinary allocation. See `window_tests` in [duplex.json](duplex.json) for all ratios.

### Can an integer accumulator preserve upload capacity?

A second prototype retains the usable upload budget before losses and
scheduling delays. Let O be the original interval, T the proposed
shorter interval, Q = 1,152 and M = 45. Choose the fraction p of ticks
with an upload so that (pQ − M) / T = (Q − M) / O. This gives
p = ((Q − M)T + MO) / (QO). At each read tick the integer accumulator
adds the numerator. At the denominator it wraps and authorizes one
full write. Starting from any valid phase, the count differs by less
than one from p times the number of ticks. T is at least O/2, so the
client can defer at most once in a row. A deferred tick appends its
command to the next write. The command still occupies stream space.

There are [192 sessions](phase.csv) on the same eight links as the
grouping trials. The table shows the five links with slower upload,
with ratios to the full-width control on matching complete sessions.
The active column counts changes of schedule across **all** eight links
at admission. The [clock records](phase-clocks.csv) give the step and
modulus, with 1/1 when the proposal kept the original rate.

| Policy | Active / admitted | GET time | GET entry | POST time | POST entry | POST echo p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Gentle | 23/32 | 1.0129 | 1.0932 | 1.1030 | 1.2449 | 1.4203 |
| Half | 28/31 | 0.8428 | 1.0522 | 1.0668 | 1.3504 | 1.2910 |
| Gated | 18/32 | 0.8686 | 1.0673 | 1.0854 | 1.2128 | 1.3955 |
| Extra | 15/31 | 1.0013 | 1.0712 | 1.0487 | 1.2739 | 1.2363 |
| Twenty | 14/32 | 0.9150 | 1.0266 | 1.0661 | 1.1939 | 1.2344 |

Gentle uses T ≥ 2O/3 and Half uses T ≥ O/2. Gated also requires both
paired uplink timing differences to be positive, an estimated cost of
at least 8 ms and at least 3 ms more than the download estimate. It
keeps a spacing floor of 125% of the latter. Extra increases the gated
numerator by 4%, rounding up and capping at the modulus. Twenty uses
the gated rule with 20 slots instead of 18. All five prototypes keep
three slots outside the calibrated flight and include the short-flow
search and feedback changes from the previous trial.

One control timed out before admission on the 350/2,400 kbit/s path.
Half and Extra rejected the same trial during calibration. Two further
Extra sessions timed out after admission, one in each direction.
All five policies had ten comparable GETs on the links with slower
upload. Extra had eight comparable POSTs there and the rest had nine.
The extra irregular packet counts were at most two per method and
direction above the matched control. Half met the download target
but missed both upload latency targets. Each method missed at least
one threshold. There is no grouped or fractional clock in the client.

## Remove work from the critical path

[inflight.py](inflight.py) records the mixed-transfer variants. [interactive.py](interactive.py) measures 24 small exchanges spaced 240 ms apart on each of six base paths. A transfer-time win need not reduce the time for a short request to return.

| Series | Meaning of the arm names |
| --- | --- |
| `depth` | `depthN` changes the receive capacity in slots. `absolute` subtracts time spent in the current call from the next wake-up delay. `opening12` changes the initial TCP offer to 12 KiB. `share36x40` tests 36 KiB per flow and 40 KiB shared. |
| `queues` | `piggy2` sets the ACK timer to the smaller of T + 2 ms and 26 ms. `quant3` tries moving up to three short packets into a slot across distinct flows with space left for the head. `uploadNxM` adjusts the upload per-flow and shared limits in KiB. |
| `suffix` | `verified1` counts verified bytes including calibration, subtracts drained bytes and deducts the pending IP prefix. `verified2` instead walks the waiting suffix backwards. `verified3` omits handshake accounting. `depthN` again changes receive capacity. |
| `confirmation` | `conservative` deducts all bytes read including the handshake, ignores calibration credit, subtracts all previewed IP bytes and caps the result by the forwarded prefix. This became the verified-prefix revision. |
| `segmentation` | `alignAxB` tries smaller MSS limits on inner TCP handshakes. 65,535 leaves that direction alone. `astart8` tests an 8 KiB initial offer. `room3` allows three more outstanding send slots within the fixed capacity. |
| `timers` | `tandem` tries preparing immediately after the second poll for a grant. `precise` refines the wait. `opener` tries returning receive space before the write to let the window update ride with the data. |
| `turn`, `margin` | `follow` also looks at already received records on arrivals, without extra read grants. `lag2` delays preparation by 2 ms. `marginN` retains an extra N/4 slots of standing demand. |

The most promising early-delivery rule worked best on short paths. In the 72-pair confirmation, at a base 18 ms, the median per-session response time fell from 96.05 to 59.05 ms. At 36 ms it fell from 95.45 to 79.30 ms. At 50 ms it changed little among pairs using exactly the same clock, and longer paths gained little.

A superficially faster change opened the receive window before the write. It shortened the small-exchange time, but the count of other inbound lengths in the mixed-transfer trial rose from 21 to 490. The combination with extra previews exposed 527. Adding more standing work mostly erased the delay improvement. The released adapter only expands the preview on a scheduled grant.

## Prevent drift through key changes

[drift.py](drift.py) follows authenticated returns through 30 minutes and 20 soft resets per run. It also checks a grid of shorter transfers in [trim.csv](trim.csv). A read grant can be consumed by control bytes. If the controller then keeps replenishing the full slot as though every byte had retired a receipt, the queued work grows and the response time rises after each interruption.

* `baseline` is the verified-prefix revision. `debt27` stops asking for more at 27Q but records a deficit. `watermark26` stops at 26Q without creating a debt for work already supplied. The corresponding `_full` change also counts authenticated records of exactly Q bytes. The counter subtracts framing debits, including uncertainty at a split header, and cancels an IP debit only on authenticated retirement.
* `lag25` examines the minimum excess of the pending bytes plus reservations less the balance over a 25Q target for 24 preparations. `lag25_full` adds the full-size counter. This lowers median delay on one long run but produces hundreds of other lengths on normal transfers. A low latency under periodic echo traffic is insufficient.
* [rotation.py](rotation.py) tests continuously reused HTTPS connections. A short run has five 43.2-second blocks and a long one has fifteen. The TCP exit renews keys every 90 seconds. Each block repeats the same six tasks in its session order. The table keeps per-block times and lengths and the reset counters separately. Control traffic itself can introduce other sizes.
* In the short rotation search, `rawN` tests a hard watermark at N/4 slots. `boundN` makes room for the partial frame. `plainN` subtracts the settled surplus and adds reservations before computing excess. `rulerN` also adjusts for the partial frame. `s1` tests each preparation, `s24` the minimum excess in each disjoint group of 24. `cK` reduces the original two-slot opening balance by K/4 slots. Partial-frame offsets can affect the decision to request cover in these experiments. They never qualify as verified service.
* The long series calls the 26Q build with the input brake `brake`. `margin` uses 28Q, the one-slot opening, suppression accounting and the size counter. `fragment` tests `ruler104s24c4`. `release` adds the receipt-position bound and limited pressure relief described below.

Longer trials matter here. A constant 26Q ceiling looked attractive in ordinary traffic. In the eight short renewal trials the count of other lengths could exceed a thousand per run. The same schedule can therefore look clean during startup and become distinguishable later. [durability.py](durability.py) includes the separate 70-minute runs, variable paths and two renewal schedules. A minute marker reports recent observations. The final percentiles cover the complete run.

## Capacity is measured in both bytes and receipts

[footprint.py](footprint.py) compares equal-size uploads and downloads. An upload can leave the exit dependent on cover to keep return segments full. `cushionN` reduces the opening balance by N slots and raises the 26Q watermark by N slots. `fourthsK` does the same in quarters of a slot. `fractionN` prefers a whole request below Q/N of forecast credit. The suffix `p1` also keeps a one-slot cushion. Changing the opening balance was much more useful than just rounding the requests.

[fraction.py](fraction.py) applies a demand of about 60% of the admitted stream budget during active windows. A short reply takes one of the 32 positions even if it supplies very few bytes. Repeated fractional requests can leave much less than a window of cover outstanding. An idle period can preserve that shortfall until the next transfer.

For n pending replies with total size P, the largest amount attainable in the remaining positions is P + (32 − n)Q. Require this to stay at least 28Q. The next nonzero request must therefore be at least 28Q − P − (31 − n)Q, subject to the 128-byte minimum. Retiring a receipt frees one position and removes at most Q bytes, preserving the inequality. The bound preserves the **ability to refill**. It does not assert that 28Q are always available.

The `guard-trial` search uses `residualLxBxW` to cap nQ − P at LQ with opening balance BQ/4 and watermark (24 + W)Q. `integral` rounds the chosen request to a full quantum when space runs short. `longsize` allows additional positions. The `fastdriver` control has the watermark without the positional bound. In 24 sessions its measured downlink histogram contained 101, 262 and 230 lengths outside 96, 104 and 1,248 bytes for idle, even and burst windows. Both the three-slot and four-slot positional bounds reduced all three counts to zero in this grid. This diagnostic says nothing about classification using timestamps.

### Why permit one slot of pressure relief?

A complete byte reserve can also make a busy return queue slow to drain. The controller stops taking new input after 84 slots of authenticated service behind one receipt. In the model the break came first at 600 kbit/s in each direction and 90 ms one way. A full stream can conceal aggressive borrowing until it pauses. The interruption is essential to the test.

[frontier.py](frontier.py) covers 185 variants on 32 deliberately difficult scripts each. It compares steady UDP trains with the same trains interrupted at 4.7 s and resumed twice. There are eight delay and load combinations, each with single packets and groups of four. The digest hashes the ordered lines of integer time, a space, signed raw IP length and a newline. Both timing and segmentation must match the corresponding idle simulation. Failed workloads have no active digest and receive no equality credit. The model injects packets into a bounded input queue without application backpressure. Queue saturation in this test does not imply a VPN disconnect.

The ten integer fields in each trial name, in order, represent the opening balance in quarter slots, receipt capacity, watermark in quarter slots, required attainability in quarter slots, maximum advance in quarter slots, minimum service behind the oldest receipt, substitution rule, input brake in slots, ramp time per slot and additional repayment bytes. Rule 1 uses the allowance to decide whether to skip a whole reply. Rule 3 also reduces a fractional request. A zero ramp makes the advance available at once. The extreme repayment experiments allowed more than Q return bytes. The shipping protocol never does.

| Variant | Completed continuous | Identical continuous | Completed interrupted | Identical interrupted |
| --- | ---: | ---: | ---: | ---: |
| Watermark alone | 6/16 | 6 | 6/16 | 1 |
| With position bound | 4/16 | 4 | 6/16 | 6 |
| One-slot advance after 72 settled slots | 6/16 | 6 | 6/16 | 6 |
| Ten-slot maximum from 32, ramp of five | 16/16 | 16 | 16/16 | 0 |

The selected row is `4x32x112x112x4x72x1x84x0x0`. It recovers the two lost completions relative to the strict positional bound. The last row, `4x32x112x112x40x32x1x84x5x0`, illustrates why optimizing completion alone is dangerous. The independent, wider [rate sweep](twins.json) gives the more representative picture over light to heavy loads.

In the encrypted `relief-trial` search the name `reliefNxHxM` gives the advance in quarters, the pressure threshold and a local rule number. Rule 0 affects a complete substitution, rule 1 also affects the fractional target, and rule 2 requires evidence from a previous receipt delayed by at least 54 slots. The selected `relief4x72x0` uses only service behind the current head. After a debt is recorded it takes new authenticated bytes to pay it. The limit cannot refresh from retries, a repeated peek or a timer.

## Interactive requests during bulk use

[foreground.py](foreground.py) measures eight small requests on two persistent HTTP connections during a 384 KiB upload, download or mixed transfer. Each connection issues its own requests in order. The elapsed time includes waiting for the preceding request on that connection. Separate service times start when a request can actually begin. An earlier concurrent driver could reuse a connection before the prior response. We discarded those measurements and reran the searches with independent sequential drivers.

| Script | Cases per arm | Foreground body and spacing | Control |
| --- | ---: | --- | --- |
| [First grid](foreground.csv) | 18 | 2 KiB every 240 ms | Verified-prefix revision |
| [Repetition](foreground-repeat.csv) | 54 | 1, 3 or 5 KiB every 180, 300 or 230 ms respectively | Common lower bounds on T of 8, 10 and 12 ms for the three paths |
| [Waiting for a response](foreground-wait.csv) | 36 | 1,536 or 4,096 bytes every 205 or 264 ms | Position bound with the same minimum periods |
| [Confirmation](foreground-blind.csv) | 54 | 1,024, 2,304 or 4,608 bytes every 145, 215 or 330 ms | Final return accounting with the same minimum periods |

In each file `current` is the local control. The first three include a second run of that control (`repeat`) to expose host noise. Each policy only changes how the inner TCP senders share the pipe, or the order of eligible packets within a write. Neither the period nor the size of the outer write depends on foreground demand.

* `span` estimates round-trip distance in scheduled slots from the TCP handshake. A gap allowance, direction selector and lower bound in KiB set the shared window budget. `lead` ignores small data packets when refreshing activity. `inflight` shortens the history. `fair` experiments use the amount transferred over recent activity to tell a bulk sender from a sparse one.
* `awaitLxGxSxD` counts activity for twice the estimated span, clipped between L and 48 slots. A small outgoing request may also count as downstream demand for the span plus G slots, clipped to 8–60. S is a lower bound for a shared budget based on the span plus six KiB. Zero disables the corresponding adjustment. D = 1 limits the budget adjustment to the download direction. `choose` allows a wider set of short packets from other flows. `round` rounds the offer to groups of 2,456 bytes.
* `warmBxHxM` treats an outgoing payload of 1–768 bytes as an anticipated response for H slots. Mode 0 keeps the signal to expiry. Other modes clear it at the first response payload. For modes 0 and 1 a competing waiting flow triggers the smaller B KiB shared budget. Modes 2 and 3 use the smaller budget whenever downloads compete. Mode 3 also shortens the download activity history to 36 slots. The flow-control rule respects smaller or closed windows and previously granted space.
* We required a reproducible median improvement of at least 15% for foreground requests with less than 5% extra bulk time and bytes, and checked other lengths separately. The 36-case grid selected `warm18x32x1` for fresh evaluation. It reduced median foreground delay by 15.75% at 3.25% more bulk time and 3.21% more entry bytes in that grid. The confirmation changes the source and destination delays, flow counts, request sizes and pacing.

The 54-pair confirmation completed in both arms. The waiting rule made
45 foreground medians faster. The median time ratio was 0.8790 overall,
0.8123 with downloads, 0.7916 with mixed traffic and 1.0046 with uploads.
Bulk time rose 2.36% and entry volume 2.18%. Other return lengths numbered
59 and 58. The candidate missed the overall latency criterion. The adapter
keeps its existing window rule.

### When should an interactive flow return its share?

The next trials used the final credit and preview rules in all arms. Each
case uploads, downloads or exchanges 384 KiB on one to four background
connections while two other TCP connections alternate eight GETs. The
first is due 220 ms after the start. Each stays behind any earlier GET on
the same connection. We time both the wait from the intended launch and
the service from the actual launch. The former is the primary outcome.
Every completed request and response is checked against its expected bytes.

| Series | IDs | Foreground body in bytes / spacing in ms | Clock |
| --- | --- | --- | --- |
| [Pilot](sparse-pilot.csv) | 701–736 | 1,536 / 184 and 4,500 / 320 | Minimum period 8, 10 or 12 ms by path |
| [Confirmation](sparse-confirm.csv) | 801–872 | 512 / 135, 1,800 / 199, 3,200 / 246 and 5,900 / 334 | Native choice |
| [Release the share](sparse-tail.csv) | 901–936 | 1,300 / 184 and 5,100 / 302 | Native choice |

The [reader](foreground.py) specifies path and endpoint delays, direction
and concurrency for every ID. It pairs each arm with its local control
and recomputes median time and volume ratios. A value of 0.8 is a 20%
reduction. The separate comparison by initial period matches the provisional
clock after six probes. The train could revise it before admission, so it
cannot isolate the effect of traffic scheduling at a fixed rate.
Intervals for the confirmation use
5,000 resamples of complete pairs within path and traffic direction.

* `sprBxHxKxMxS` anticipates a response for H slots after a TCP payload of
  1–768 bytes. The first reply payload clears the wait. In M > 0 the
  signal also requires less than 16 KiB uploaded to date. A competing
  wait reduces the shared download budget to B KiB. K raises the
  per-flow minimum to at least K KiB for the first 6 KiB of a reply,
  for at most twice H slots. M ≥ 2 also limits uploads. M = 3 extends
  competition into the first 3 KiB. S = 1 tests rearranging up to six
  short packets from eligible flows within the same slot.
* `tailBxHxLxM` uses B and H as above. It releases a competing flow's
  download share L slots after traffic stops if the response so far is
  at most 6 KiB. M = 1 only narrows the budget of a flow that already
  received more than 6 KiB. M = 2 keeps the smaller budget through L
  quiet slots. M = 3 uses a 3 KiB cutoff for releasing a share.
* All policies preserve already advertised credit, TCP scaling and
  smaller peer offers. The ordinary 4 KiB floor and the 24 KiB cap still
  apply. The experiment reads length and direction only. Its scheduling
  decisions cannot create a new outer write, grant or credit.

We chose three policies for the fresh comparison after the first 20
complete ten-arm pilot groups. The primary candidate was
`spr14x36x8x0x0`. The two alternatives were `spr16x32x0x0x0` and
`spr16x32x8x0x1`. All 360 pilot runs finished. The simpler 16 KiB
alternative had the lowest paired foreground ratio (0.826), at bulk
and entry ratios of 1.035 and 1.032. Our screen requires at least a 15%
foreground reduction, less than 5% extra bulk time and bytes, and no
direction more than 5% slower on the foreground measure. A passing
screen would still require new visibility and continuity tests.

All 288 runs on the fresh grid completed. The primary 14 KiB arm
missed the latency target, as did the variant that reordered more
packets. The 16 KiB alternative passed by a very small margin. Its
paired elapsed ratio was 0.8499 (95% interval 0.8212–0.8912) with bulk
and byte ratios of 1.0381 and 1.0394. It won 56 of 72 foreground pairs.
The elapsed ratio was 0.8293 among 57 pairs with the same initial period.
Median service time fell only 9.0%. The difference comes partly from
avoiding waits behind the preceding GET.

We included this 16 KiB policy as a second control in the next 36 cases.
It improved elapsed time by 11.72%, with 4.96% extra bulk time. On 31
pairs with the same initial period the improvement fell to 5.71%. None of the policies
that released a quiet share met the target. The closest yielded 0.8504
for foreground time and raised the number of return packets of other
lengths from 40 to 59. All 288 trials completed. Given the variation
between paths and higher cost, we left the production window policy
unchanged. These are exploratory timing results. Counts of unusual
lengths cannot demonstrate equal privacy.

## Recovering several adjacent losses

The two directions have different failure modes. The application upload
passes through a local TCP sender before it reaches the independent
exit. A lost segment in that stream can block every flow. The peer can
send a selective acknowledgement (SACK) on data in each return packet.
The smoltcp version in the experiment counts empty duplicate ACKs. Its
ordinary timer can wait one second, longer than the 900 ms cover
deadline. The original implementation (`single`) has a separate fast
path for a single missing segment.

[Loss trials](losses.csv) record the actual erasure times as well as the
plan. After admission the fixture requests a checked echo every 71–196 ms
through 4.3 seconds. Every tenth packet, starting with the first, is
1,040 bytes and the others are 160 bytes. At the specified offset, remove
the next *n* full 1,248-byte IPv4 datagrams on one leg of the encrypted
entry. Leave short packets alone. Complete trials require every scheduled
loss and every application response in order. Calibration refusals
and runs stopped before all erasures still count in the denominator.
A completed trace records downstream packet lengths outside 96 and
1,248 bytes. The time series in different trials faced different host
scheduling noise.

The first alternative (`aligned`) requires both edges of a single SACK
block to fall on full recorded segment boundaries. The gap must be one
to four segments wide. At least three consecutive full segments beyond
it must appear in that block. This uses a restricted form of the loss
evidence in [RFC 6675, section 4](https://www.rfc-editor.org/rfc/rfc6675#section-4).
The method repeats the exact oldest frame only once. The receiver must
advance the cumulative ACK to authorize a different frame. The `four`
variant retains the original rule for an unaligned right edge when there
is only one missing segment. The `flight` variant removes the four-segment
cutoff and keeps the checks on the actual TCP send queue. There are at
most 24 full segments in the recorded flight. Three must already be
reported as received, which bounds the gap at 21. A SACK is transport
feedback. It provides no authenticated credit, no read grant and no
extension to the cover deadline.

| Series | Attempts per method | Completed | Question |
| --- | ---: | --- | --- |
| Pilot | 72 | single 49 | Which direction and gap sizes stop the connection? |
| Instrumented | 72 | single 45, aligned 70 | Can the sender identify a wider gap? |
| Short | 180 | single 123, four 166 | Does the four-segment bound explain remaining stops? |
| Long | 48 | four 10, flight 32 | Can feedback bound the width instead? |
| Confirmation | 160 | single 104, flight 154 | Do shorter, longer and opposite-direction erasures behave consistently? |
| Further evidence | 48 | flight 33, growth 43 | Can new positive evidence help before the cumulative ACK advances? |

The confirmation set covers five paths, two offsets, both directions
and zero through seven erasures. All 40 zero- and one-loss cases
completed on both methods. `flight` recovered all 30 cases with two to
four consecutive uplink erasures. On the full set, 104 pairs completed
in both arms, 50 only on `flight`, and six in neither. Each arm refused
one session before admission. On the 104 comparable sessions, the
median of the session p95 values rose from 202.35 to 220.5 ms. A higher
completion rate alone does not establish a latency or privacy gain.

An experimental `growth` rule repeats at most one additional frame when
the same single SACK block grows by at least one full segment. The
cumulative ACK and left edge must still describe the same gap. The
sender remembers how much evidence it has used even as the head of
the flight advances. Duplicate blocks, shrinkage and TCP's own retries
cannot justify another copy. This can save a round trip on a long path.
In the further-evidence screen the p95 median over 31 comparable runs
went from 591.8 to 329.0 ms. Two runs completed only on `flight` and
twelve only on `growth`. A long burst may still exhaust the send queue
before any new SACK can arrive.

### When acknowledgements stop and when they split

A short path can fill its transmit allowance before enough later frames
have arrived to report a gap. We crossed the two feedback rules with
a minimum transmit allowance of either eight or sixteen full segments.
This allocation includes the write in preparation. It changes neither
the cadence nor the 24-segment buffer. The extra room lets the sender
place twelve missing segments, three following segments and one reserved
write in the same flight. A longer calibrated flight still takes
precedence. Each method saw the same 48 scenarios with zero, three,
six, eight, ten or twelve adjacent uplink erasures.

| Rule | Minimum | Completed | Median p95 in ms on 29 common runs |
| --- | ---: | ---: | ---: |
| `flight` | 8 | 31 | 341.7 |
| `stretch` | 16 | 35 | 351.6 |
| `growth` | 8 | 42 | 277.8 |
| `widen` | 16 | 48 | 248.0 |

The same link can also lose nonconsecutive packets. Drop every second
or third full datagram until two to four have been lost. The receiver
now often returns several disjoint ranges. Both `single` and `widen`
finished only nine of these 30 sessions, seven in common.

Represent accepted evidence with a bit per full segment relative to
the current cumulative ACK. One SACK option can name up to four ranges.
Check all four, including the fourth range that the TCP library omits
from its summary. Reject duplicates, overlap, touching ranges, a range
below the ACK, unsupported partial edges and evidence beyond the actual
recorded flight. The original single-gap rule may ignore a partial
trailing segment in its single range. At least three distinct complete
segments must have been reported. No segment beyond the first reported
range is eligible for early retransmission.

An early retransmission stores the map relative to that frame. To
repeat the next frame before cumulative progress, the new map must
include every old bit plus a new one and its first set bit must stay put.
Charge the new evidence to every earlier candidate. Moving the frontier
therefore cannot release the same increment twice. A segment already
retried by TCP closes this early path. A repeated frame has the exact
bytes emitted before, including the original TCP header. TCP may still
retransmit on its own. A reordered or incomplete report can still lead to
an unnecessary repeat.

The separate `masked` run repeated the same identifiers with this rule.
The eight-slot minimum (`compact`) finished 30 sessions. The sixteen-slot
minimum (`map`) finished 29. One timeout followed admission at 38 ms
before the first planned erasure. In the 29 common successes the median
of p95 went from 331.3 to 307.8 ms and the count of other downstream
lengths from 833 to 889. The earlier and later sweeps ran at different
times. These four arms were never interleaved as one experiment.
They motivate a new comparison with fresh identifiers.

The `final` comparison uses [the public lab driver](live_losses.py) with
two versions of the same offline Rust example. Both programs use the
same clock policy as the release measurements. The candidate adds the
map and the sixteen-slot floor. The earlier screens used a separate
harness with the same traffic script and an inherited Unix datagram
socket for admission. For all series, [losses.py](losses.py) checks the exact set
of identifiers, workloads, planned losses, actual erasures and every
completion count. Intact delivery and recovery speed do not determine
how much information a visible retransmission discloses.

### Final loss comparison

The two [senders](losses.csv) use the responsive policy. The baseline
is [e9f174c](https://github.com/pwnsdx/breakwater/commit/e9f174c56a4c1f03ff79ba29aa0057978f627b45).
The [6291fae sender](https://github.com/pwnsdx/breakwater/commit/6291fae7f11752961f6eae91b6f0a6db283541fe)
keeps a bit set for each report and increases the minimum transmit
allowance. This comparison measures those changes together. No attempt
was replaced. Host load led to pauses between some launches. Pairs
share the loss plan and link parameters. Actual packet timings differ.

| Loss plan | Pairs | Both | Only baseline | Only new | Neither | Baseline p95 ms | New p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| All | 160 | 101 | 1 | 56 | 2 | 249.6 | 237.1 |
| Zero or one drop | 32 | 30 | 0 | 2 | 0 | 208 | 214 |
| Adjacent, including zero and one | 96 | 65 | 0 | 30 | 1 | 245 | 227 |
| Every second or third | 64 | 36 | 1 | 26 | 1 | 255 | 246 |
| Two to five on upload, any spacing | 48 | 8 | 0 | 38 | 2 | 270 | 228 |

Subsets overlap. For subsets the times are rounded to the nearest
millisecond. They are medians of session p95 over the pairs completed
by both versions. Admission failed on latency once for the earlier
sender and three times for the new one. The earlier sender then
recorded 56 timeouts and one channel stop. All 157 admitted sessions
with the new sender completed, verifying 5,959 responses despite 597
programmed losses. This does not guarantee recovery on other links.
For example, one of the earlier `masked` sessions timed out with the
same rule. The count of other downstream lengths on the 101 complete
pairs was 711 and 706 respectively. These counts do not measure how
well an observer can infer activity.

## Capacity and sender deadlines

These are development comparisons with [6291fae](https://github.com/pwnsdx/breakwater/commit/6291fae7f11752961f6eae91b6f0a6db283541fe) as the 24-slot control. None of the larger-window, staging, prefix or deadline changes described here became the default.

### Compare identical demand

[demand.py](demand.py) reconstructs 616 plans per configuration. Each one-way delay in 13, 25, 42, 55, 66, 79, 91, 104, 121, 139 and 153 ms combines with 512 or 1,024 payload bytes, bursts of one or six packets, seven target loads from 42% to 89%, and either a continuous or interrupted pattern. The seed starts at 117200 and changes with the delay, size and grouping. It identifies the corresponding idle simulation. A seed is reused across loads. The control period determines the number of offers in both directions for every arm.

For control period `T` in milliseconds, payload size `s` and integer load `u`, the count per direction is `floor(10800 × 1107 × u / (100 × T × (s + 54)))`. This deducts the recurring 45-byte command from each slot and accounts for 28 bytes of UDP/IP and 26 bytes of framing per datagram. An interrupted plan retains the intervals [0, 3900), [6010, 7475) and [8740, 9760) ms. Offers are simultaneous within a group. We hash ASCII lines containing integer time, one space and signed IP length followed by a newline. A stable time sort preserves within-tick order. A failed trial lacks an active digest and receives no equality credit.

| Arm | Changes | Complete and identical to own idle control | Median paired p95 ratio |
| --- | --- | ---: | ---: |
| `map24` | Public control | 481 | 1.000 |
| `same28` / `same31` | Increase window and send space while retaining the 21-slot calibration limit | 522 / 551 | 1.002 / 1.002 |
| `map28` / `map31` | Allow 25 / 28 calibration slots as well | 577 / 593 | 0.812 / 0.766 |
| `brake28` / `brake31` | Keep the 72 / 84 service thresholds of the control while increasing calibration capacity | 534 / 538 | 0.807 / 0.756 |
| `prefix24` | Change input pressure only for already authenticated replies | 511 | 1.000 |
| `prefix28` / `prefix31` | Combine the verified prefix and the larger calibrated window | 593 / 601 | 0.812 / 0.766 |

The prefix rule keeps the existing limit for the first unverified reply. If authenticated cover records awaiting the scheduled read match the oldest pending replies, the input pause may wait up to eight additional service slots. A lack of progress for three periods blocks the extension. The rule cannot retire a reply, extend a silence deadline or issue an additional read. The two `brake` variants each lost eight plans previously completed by the control, despite more completions overall. The [full table](demand.json) includes those reversals. The mean nominal rate ratios of the two larger calibrated settings were 1.137 and 1.203. A higher completion count alone cannot separate an improvement in the algorithm from more available service.

[variants.csv.gz](variants.csv.gz) records twelve further offline experiments. The `bound` variants added a conservative size-bin estimate (`b`), adjusted partial-record debit (`r`), tightened the latest possible receipt end using framed sizes (`e`) or combined them. `staging` varies the check ceiling from 18 to 32 slots, with `a` raising the stored imbalance bound as well and `x` allowing the full preview. A final `p` means the prefix rule above was active. [audit.py](audit.py) compares every stored field, including the seed, offer count, completion flag, p95 and both trace digests. All 7,392 rows matched their respective `map24` or `prefix24` control after omitting the method name and the redundant control period. These are replayable data checks. The archived results do not include every temporary source tree.

### Larger windows on an encrypted link

The [flight screen](flight.py) uses 60 plans for each of four settings. Each plan transferred 5, 50 and 100 KiB over each of two clients, either GET or POST, with a concurrent 160-byte echo. The 10 links crossed both directions and three repetitions. The seven broadband round trips were 36, 90, 122, 160, 176, 230 and 279 ms at 6,000 kbit/s each way. Two links used 900/2,800 kbit/s at 90 and 176 ms. The last used 350/2,400 kbit/s at 90 ms.

The threshold for advancement was a median paired elapsed ratio ≤ 0.90, simultaneous echo p95 ratio ≤ 1.05, entry volume ratio ≤ 1.10, at most one lost control completion and at most 0.2 extra irregular lengths per shared completion. The last condition takes the candidate’s upper bound and the control’s lower bound. None of the variants passed all five checks.

The control completed 59 attempts. `map28` and `same31` each completed 57. `map31` completed all 60. On its 59 common pairs, `map31` gave an elapsed ratio of 0.976, echo p95 ratio 0.964 and entry byte ratio 1.030. The duration ratio was 0.881 beyond 90 ms and 1.021 at or below 90 ms. Its irregular count was 123–124, against 81 for the control. This proxy measures variation in packet lengths. It cannot replace a classifier experiment.

### Write preparation under pressure

The [encoder diagnostic](encoder.json) repeats twelve active `session-load` plans, four on each path. The sender normally prepares a record one lead time before writing it. A late preparation can push transmission back. The adjustable version permits a reduction of 0, 1, 2 or 4 ms in the lead while retaining a minimum separation of one period between preparations and between writes. It preserves at least the smaller of 4 ms and the original lead. Neither side can run a catch-up burst.

[encoder.py](encoder.py) checks one-second counter arrays. The fields are second, period, sends, submitted inputs, encoded packets, delivered outputs, pressure ticks, blocked ticks with pending input, input ticks, maximum queue, one-way padding, maximum pending count and bytes, maximum and total service age, missed writes for socket space and encoding, total lateness, count of long gaps, maximum gap, total queue occupancy and total excess gap time. The estimated mean spacing adds summed positive excess to period × sends, then divides by sends. We omit the first partial active second.

The four arms completed 7, 8, 9 and 7 attempts respectively out of 12. The remaining attempts ended in generator refusals. Relative to the zero-reduction control, just 2, 2 and 3 pairs respectively completed at the same admitted period. Their median p95 ratios were 0.9951, 0.9926 and 0.9960. This small, selected sample gives no compelling reason to change the deadlines. Only counters were collected in this experiment.

## What the observer can learn

The short-window, block-aware, temporal and whole-session classifiers answer different questions. [longview.py](longview.py) fixes the label for an entire 43.2-second connection. Each half of a 216-pair corpus contains twelve attempts per path and original label. The split and labels are fixed by session ID before capture. The two corpora use a common message count or a fraction of each admitted rate. The second compares equal relative load and carries different numbers of messages in the two arms.

The whole-session observer sees all 24 windows. It can vote over window predictions, fit a forest to summaries of each feature across windows, or use length counts and volume alone. Summaries include minimum, maximum, median, sum, sum of squares and the sum of absolute changes. The class order breaks ties. The activity task duplicates idle training examples to match the two active classes. The timing-pattern task excludes idle. Held-out scores average recall with equal class weights. The paired bootstrap keeps paths and original classes together and resamples whole sessions 5,000 times. It keeps trained models fixed. No observer receives the trial number, request log or calibrated rate as an input.

These experiments exclude a passive listener who also sees the exit, malicious endpoints and active manipulation. They do not measure anonymity, differential privacy or success against an unknown future classifier. Fixed application schedules cannot control every TCP acknowledgment, retransmission, processor delay or change in network service.

### Missing predictions and source errors

[sensitivity.py](sensitivity.py) keeps the trained whole-session models fixed, then places every missing prediction at either extreme of correctness within its original class. For each class the lower numerator counts observed correct predictions. The upper numerator also counts every missing pair. Divide both by the full planned class count before averaging over classes. These bounds describe possible assignments of missing predictions. They are separate from bootstrap intervals on observed data.

The fixed-volume responsive three-label result of 34.52% spans 34.26–35.19% under this check. At 60% nominal load it spans 20.37–61.11%, since only 64/108 pairs completed. A classifier using only success or failure, trained on the original training split with uniform class priors, recognized idle versus active with 60.42% balanced accuracy for the responsive arm and 52.78% for the reference. The corresponding bounds for the responsive pooled binary observer are 29.86–68.06%.

The [source-error register](producer-errors.json) identifies 20 `session-load` and four `release-load` trials marked `other` in the raw rows. The application generator received a local refusal on a nonblocking send. We retain those outcomes as unsuccessful attempts. The observer may see a trace terminate, but the reported local error itself is unavailable on the wire.

See the [integration notes](integration.md) for per-entry transfer measurements, failed long runs and the separate table of interrupted collections.
