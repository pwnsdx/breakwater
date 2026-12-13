# Breakwater and Mullvad DAITA

[Paper, sections 38–39](../../paper/responsive.pdf#page=40) · [Study index](README.md) · [Historical five-arm results](../../results/summary.json) · [Implementation](../../rust/README.md)

**Breakwater is a credible experimental way to shape both directions using stock VPN gateways. Equivalence to Mullvad’s deployed DAITA remains untested.** The most favorable evidence comes from synthetic traffic with known observation windows. Two results limit a stronger claim. Under sustained load, whether a session finishes can itself disclose activity. In the latest embedded endurance test, both entries timed out.

## What changes at the network boundary?

An observer between the client and the first gateway sees encrypted packet lengths, directions and timestamps. Both designs try to make those patterns less informative. This threat model excludes a listener who also sees traffic near the destination, endpoint compromise, active intervention and browser fingerprinting.

| Question | Breakwater responsive adapter | DAITA v2 as described by Mullvad |
| --- | --- | --- |
| Who acts? | The client controls a TCP stream inside an OpenVPN or IKEv2/IPsec entry. The separate exit must support OpenVPN TCP and the diagnostic exchange. | A WireGuard client and a DAITA-capable relay both run Maybenot defenses. |
| What sets the schedule? | The client measures the path before admitting application traffic. The chosen period stays fixed for the session. | The relay selects a configuration at connection time and communicates the client machines and limits. The pool can change. |
| What shapes downloads? | Paced diagnostic requests, read grants and TCP receive space influence how much the exit sends. Verified application data can be delivered before the corresponding space is released. | The relay can generate padding traffic directly. The two endpoints may use different machines. |
| What can vary on the wire? | ACKs, segmentation, rekeys, interruptions, congestion and recovery can alter lengths or timing even with a fixed grant. | Common packet sizes reduce length variation. Dummy packets change the observed pattern according to the policy. |
| How much does it cost? | Idle bytes continue at the selected rate. At 6 ms the stream alone budgets 1.3824 GB/h across both directions. | Mullvad reports roughly half as many dummy packets in v2 relative to v1. Total hourly traffic depends on padding, the workload and the selected defense. |
| What does the lab establish? | We can replay measurements of specific builds and compare policies within those workloads. | We can identify the public engine and the two lab configurations. We have no matched production observations or distribution of live policies. |

Sources checked 13 December 2026 include [Mullvad’s overview](https://mullvad.net/en/vpn/daita), its [v2 announcement of 28 March 2025](https://mullvad.net/en/blog/daita-version-2-now-available-on-all-platforms) and [Tobias Pulls’s technical description](https://pulls.name/blog/2025-03-27-daita-v1-and-v2-defenses/). A change in the dummy packet count alone gives no percentage reduction in total bytes or delay. None of these sources provides a production baseline for our workloads.

### What is distinctive about the stock exit?

Client-only shaping has precedents. [Smith et al. (QCSD, 2022)](https://www.usenix.org/system/files/sec22-smith.pdf) shaped both directions of web traffic using QUIC and HTTP/3 without changing the web server. [Witwer et al. (Dodge, 2026)](https://petsymposium.org/popets/2026/popets-2026-0072.pdf) used the client's knowledge of video requests.

Breakwater combines two controls on a single OpenVPN TCP connection. Authenticated diagnostic requests elicit cover replies when applications are quiet. Paced releases of TCP receive space govern how quickly the exit can send more bytes. This works below the application, so the client needs no knowledge of the page or video being requested. The exit still controls packet boundaries and retransmissions. See the [integration requirements](../../README.md#could-another-vpn-client-support-it) and [related work](../../paper/responsive.pdf#page=43).

## The direct comparison we can reproduce

In the [original experiment](../../paper/breakwater.pdf), the reference Breakwater schedule sent 912 stream bytes every 38 ms with an OpenVPN UDP entry. Two other arms ran the same [DAITA-capable WireGuard fork](https://github.com/mullvad/wireguard-go/tree/0b750ea8445a378b6f314fa6135c889e9d171b19). **Mirror** used four historical client machines at both ends. **Paired** used 24 client and relay configurations derived from the [ephemeral defenses research artifact](https://github.com/maybenot-io/popets-2026.1-ephemeral-defs-paper-artifacts/tree/31ff58466742c69b738191bc66789064bac849c2). These are two lab choices. See the [policy index](../../data/policy-index.jsonl.gz) and [configuration rules](../../METHODS.md#public-reference-configurations).

[The five-arm table](../../README.md#what-we-actually-measured) includes unprotected OpenVPN and WireGuard controls. Its 120 sessions furnished eight training blocks and 16 held-out blocks per arm. Every block contained two windows each of idle, regular and burst traffic. On 96 held-out windows the centroid rule identified 24 under Breakwater, 79 under Mirror and 80 under Paired. Uniform guessing averages 32. A weak observer can score below chance. A stronger observer can extract a different signal.

<!-- criteria -->

| Original criterion | Wins vs Mirror | p | Wins vs Paired | p | Passes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fewer correct labels | 16/16 | 1.52588e-05 | 15/16 | 0.000259399 | 2/2 |
| Fewer bytes per payload byte | 16/16 | 1.52588e-05 | 5/16 | 0.961594 | 1/2 |
| Lower burst p95 | 0/16 | 1 | 0/16 | 1 | 0/2 |

<!-- /criteria -->

Each win is a strict block win **for Breakwater** against the indicated configuration. Ties count in the denominator. The one-sided exact binomial criterion was p ≤ 0.05/6 for each of the six comparisons. It assumes independent blocks given the fitted classifiers. Shared host load and related traffic scripts may weaken that assumption. Only three tests passed.

### Why is the pooled byte cost lower despite only five wins?

The pooled byte ratio was 18.73 under Breakwater and 19.40 under Paired. The ratio divides the sum of all observed outer bytes by the sum of all delivered payload bytes. The paired test counts how often a policy won, regardless of the size of the difference.

<!-- volume -->

Across all 16 matched blocks, Breakwater used **389,775 fewer outer bytes** than Paired. The median paired difference (Breakwater minus Paired) was **+5.45 outer bytes per payload byte**. A few large differences can outweigh many smaller ones in the total.

As a sensitivity check, we omitted one [test block](../../data/reference.jsonl.gz) at a time. The sign of the total byte difference reversed in **3/16** deletions. Both arms carried the same payload in each block. This descriptive check retains all blocks in the reported estimates and leaves the six original tests unchanged.

<!-- /volume -->

### How quickly did replies arrive?

* Combined burst p95 was 281.5 ms under Breakwater, 36.3 ms for Mirror and 36.1 ms for Paired. Both WireGuard configurations delivered bursts faster in every block.
* In the [separate interactive study](../../research/interactive.md), four serial requests took 1,223.6 ms with revised Breakwater and 213.5 ms with Paired. Paired used fewer bytes. Its centroid correctly classified 21/48 windows versus 12/48.

The original claim required **all six** criteria. No improvement measured in a later, different workload changes that decision.

## How the newer adapter compares with its own reference

The [responsive adapter](https://github.com/pwnsdx/breakwater/commit/e9f174c56a4c1f03ff79ba29aa0057978f627b45) uses 1,152-byte grants and selects the period during startup. The following comparisons use the same test sessions for both Breakwater schedules. Each arrow runs from reference to responsive. Completions include training and test attempts. Models were fitted separately per schedule and workload. A smaller balanced accuracy means that specific observer recovered fewer labels on average across classes.

<!-- observations -->

| Release study | Attempts per arm | Completed | Test pairs | Forest (%) | Δ pp [95% interval] | Temporal (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Light echo | 120 | 119 → 120 | 59 | 99.51 → 32.98 | -66.53 [-69.28, -63.77] | 99.86 → 30.86 |
| Busy echo | 180 | 142 → 174 | 58 | 71.77 → 33.62 | -38.15 [-40.73, -35.56] | 69.32 → 33.05 |
| 60% load | 180 | 142 → 169 | 75 | 92.78 → 34.22 | -58.56 [-61.11, -55.78] | 97.44 → 35.50 |
| IPsec | 180 | 178 → 180 | 90 | 74.81 → 31.94 | -42.87 [-45.37, -40.28] | 69.91 → 34.40 |
| HTTP | 120 | 120 → 120 | 60 | 100.00 → 33.06 | -66.94 [-72.22, -61.67] | 100.00 → 34.44 |
| HTTPS | 180 | 174 → 179 | 83 | 97.39 → 13.05 | -84.34 [-87.15, -81.53] | 99.00 → 18.07 |
| GET vs POST | 180 | 179 → 180 | 89 | 85.21 → 15.92 | -69.29 [-73.03, -65.36] | 84.08 → 15.54 |

<!-- /observations -->

The last two tasks have six labels (16.67% balanced chance), the first five have three (33.33%). GET vs POST labels combine direction and layout. The [direction-only forest](release-composition.json) still scored 55.81% on the responsive schedule against a 50% chance baseline. For the 60% stress test each arm carries demand relative to its own capacity. Other paired rows use fixed application plans.

Forest changes are responsive minus reference percentage points. The descriptive intervals resample complete test sessions 5,000 times within link strata, keeping both arms and all windows together. They hold the trained models fixed. The temporal column uses [one-dimensional convolutions](temporal.py) without the known-block assignment rule. See [temporal results](release-temporal.json), [direction results](release-composition-temporal.json), [block-aware results](release-blocks.json) and the [whole-session analysis](longview.json). These tasks differ from identifying arbitrary real websites.

### What changes when the data budget is held fixed?

![Paired gains and observed entry bytes across four budgets](budgets.svg)

The [budget study](budget.json) used a separate development build based on [d067e50](https://github.com/pwnsdx/breakwater/commit/d067e50c3175413b79eb2e376339b5487c011cc1). Five arms × 60 plans × three workloads gave 900 attempts. We restrict each workload to sessions completed by all five arms in the assigned split. The matched clock used 1,152 bytes every 48 ms, equal to 912 every 38 ms in nominal stream rate. Other rows impose minimum periods.

<!-- costs -->

| Workload | Policy | Common test sessions | Speed | Entry bytes | Forest (%) |
| --- | --- | ---: | ---: | ---: | ---: |
| Busy echo | Equal stream rate | 30 | 0.664× | 0.984× | 42.64 |
| Busy echo | 24 ms floor | 30 | 2.042× | 1.888× | 37.78 |
| Busy echo | 12 ms floor | 30 | 3.634× | 3.517× | 33.06 |
| Busy echo | 6 ms floor | 30 | 4.976× | 6.683× | 34.72 |
| HTTP | Equal stream rate | 29 | 1.068× | 0.980× | 34.48 |
| HTTP | 24 ms floor | 29 | 2.096× | 1.886× | 28.74 |
| HTTP | 12 ms floor | 29 | 3.204× | 3.470× | 32.18 |
| HTTP | 6 ms floor | 29 | 4.163× | 5.319× | 33.91 |
| HTTPS | Equal stream rate | 28 | 1.029× | 0.977× | 32.74 |
| HTTPS | 24 ms floor | 28 | 1.594× | 1.873× | 23.21 |
| HTTPS | 12 ms floor | 28 | 2.174× | 3.482× | 19.05 |
| HTTPS | 6 ms floor | 28 | 2.739× | 6.771× | 21.43 |

<!-- /costs -->

Speed divides the reference elapsed time by the candidate time within a pair. The time statistic is the median reply delay for echo and HTTP or the sum of six task durations for HTTPS. Entry bytes divide the candidate’s observed outer IP bytes by the reference bytes in the same observation windows. Both ratios are medians. At matched rate busy echo slowed down, and the two web gains were modest. In the independent [transfer series](release-pages.json) the responsive adapter finished all 48 pairs sooner at a median 4.36×. That series moves fixed verified bodies instead of measuring bytes over a fixed horizon.

## How failures change the conclusion

* **Selection.** On the [43.2-second relative-load task](sensitivity.json), only 64/108 held-out pairs completed on both schedules. On those pairs the responsive three-label score was 33.64%. Counting the missing predictions as all wrong or all correct extends the possible balanced score to 20.37–61.11%. This range is a sensitivity calculation. A separate classifier using only completion reached 60.42% on the binary activity question. Some stops arose in the traffic generator. An observer may see a session end without knowing the reason.
* **Recovery.** With [6291fae](https://github.com/pwnsdx/breakwater/commit/6291fae7f11752961f6eae91b6f0a6db283541fe) the [final programmed-loss series](losses.json) completed 157/160 attempts versus 102/160 with the earlier sender. Three attempts on the later build failed admission. The interrupted loss-visibility collection cannot establish how the new behavior affects recognition.
* **Endurance.** In the [embedded host study](integration.md), both 124-second controlled-loss runs passed. Both one-hour runs on that same revision ended with a cover timeout. These hosts used isolated synthetic links. Neither physical iPhone stability nor a general failure rate follows from these trials.

## What a credible equivalence test would require

Choose the privacy, tail-delay, failure and cost margins **before** collecting a fresh sample. Use authorized production DAITA sessions or a fully specified policy distribution and label the scope accurately. Pair application plans, access links, observation points, time budgets and held-out destinations. Randomize order and collect new traffic across several days. Include the bytes and time spent on failed setup, quiet intervals, rekeys and retries.

Train observers separately on each treatment and reserve a later test period to measure drift. Report absolute accuracy and paired differences with uncertainty, both including observable failures and conditional on completion. Assess the predetermined margins jointly. An inability to detect a difference cannot establish equivalence.

The [comparison generator](comparison.py) reads the archived results. Run `python3 research/responsive/comparison.py --check` from the repository root to verify the generated tables and chart. The [replay guide](README.md#reproduce-the-analysis) describes how to recompute the inputs.
