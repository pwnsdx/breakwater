# Can strongSwan hide a burst?

[Research supplement](../paper/ipsec.pdf) · [LaTeX source](../paper/ipsec.tex) · [Main results](../results/ipsec.json) · [Cost control](../results/ipsec-control.json) · [Replay](../analysis/ipsec.py)

**119 of 120 main sessions completed and delivered 11,424 verified synthetic datagrams.** The paced IPsec client made every captured upload the same size, including idle cover. An observer using downloads alone still identified **90 of 90** test windows. With an inner TCP tunnel, the same observer identified **32 of 90**.

The conclusion applies to these short, independently scheduled UDP messages. A return packet has already crossed the observer when the client receives it. An inner TCP connection can influence future arrivals through flow control. Local delivery delays cannot undo observations of past arrivals.

![First held-out block of five configurations. Uniform paced uploads accompany recognizable download bursts in single-tunnel IPsec. Hybrid and Economy keep sending and receiving during silence.](../results/ipsec.svg)

Each panel shows the first window of its kind from block 8. The observer sees packet times, sizes and direction on the client access link. The horizontal axis covers 1.8 seconds per panel. Simultaneous packets may overlap.

## What we tested

| Configuration | Client behavior | Gateway |
| --- | --- | --- |
| Stock IPsec | Ordinary strongSwan userspace ESP | Stock strongSwan with Linux kernel ESP |
| Padded IPsec | Client adds traffic flow confidentiality (TFC) bytes before ESP alignment padding | Same |
| Paced IPsec | TFC plus one synthetic upload or one ESP dummy per 38 ms opportunity | Same |
| Hybrid | Stock strongSwan carries the existing client-paced TCP OpenVPN connection | Stock strongSwan entry and stock TCP OpenVPN exit |
| Economy | The same TCP connection through a padded UDP OpenVPN entry | Two stock OpenVPN roles |

The two nested designs use the same inner Economy schedule, diagnostic cover requests and [ordinary buffered read-ahead](../README.md#a-later-experiment-reduced-download-delay). Both gateway roles share one server namespace. There is no second geographic link. This experiment used no live service or DAITA configuration.

We built strongSwan [6.2.0](https://github.com/strongswan/strongswan/tree/6.2.0) from public source. IPsec used IKEv2 with an ephemeral pre-shared key, AES-256-GCM and UDP encapsulation. The padded and paced clients used a separate experimental build. This test did not require a modified gateway. Interoperability with other gateways depends in part on whether they accept [TFC padding](https://www.rfc-editor.org/rfc/rfc7296#section-1.3.1).

## Which direction gave the activity away?

Each classifier was trained separately for each configuration. The first three columns fit the same nearest-centroid rule on different inputs. The remaining columns use both directions. Each score is the number of correctly identified idle, evenly spaced or burst windows out of 90. Uniform guessing averages 30.

| Configuration | Upload only | Download only | Both | Timing centroid | 3-NN | Window forest | Rank forest |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stock IPsec | 90 | 90 | 90 | 90 | 90 | 90 | 90 |
| Padded IPsec | 90 | 90 | 90 | 90 | 90 | 90 | 90 |
| Paced IPsec | 27 | **90** | 89 | 89 | 81 | 90 | 90 |
| Hybrid | 34 | 32 | 31 | 31 | 30 | 32 | 34 |
| Economy | 28 | 28 | 29 | 29 | 36 | 29 | 23 |

A capable observer can ignore uploads entirely. A fitted classifier using both directions can perform worse than one using downloads alone. The upload result for paced IPsec therefore gives a misleading impression of whole-connection privacy. Low measured accuracy also cannot establish how a stronger observer would perform.

The even-versus-burst centroid identified 60/60 for stock and padded IPsec, 59/60 for paced IPsec, 24/60 for hybrid and 29/60 for Economy. Idle-versus-active balanced accuracy was 100% in all three single-tunnel arms, 54.2% for hybrid and 52.5% for Economy. [All confusion matrices](../results/ipsec.json)

### How much size information remained?

The largest offered payload was 620 bytes. The two modified clients padded these synthetic IPv4 uploads to 648 inner bytes including 28 bytes of inner IP and UDP headers. All 720 padded uploads and all 4,249 paced uploads in the matched test set measured 712 outer IPv4 bytes. Waiting for an opportunity contributed to application delay. The clock operated at the synthetic sender and did not schedule unrelated applications.

An exploratory check used the known workload to predict the multiset of outer download sizes in each window. For a UDP payload of `n` bytes, this fixture gives `60 + 4 × ceil((n + 30) / 4)` bytes. The inner headers and ESP trailer account for 30 bytes. The outer IP and UDP headers, ESP header, IV and tag account for 60. All **432 of 432** single-tunnel windows across training and test matched exactly, including silent intervals. The classifier never receives these known payload sizes. This check is specific to the encapsulation and packet sizes used here.

## What did the protection cost?

| Main study | MB/h | Idle MB/h | Burst upload p95 | Burst download median | Burst download p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stock IPsec | 15.2 | 0.0 | 21.7 ms | 18.0 ms | 21.5 ms |
| Padded IPsec | 19.0 | 0.0 | 21.6 ms | 18.0 ms | 21.0 ms |
| Paced IPsec | 74.8 | 67.1 | 138.5 ms | 18.0 ms | 22.2 ms |
| Hybrid | 189.9 | 189.6 | 121.6 ms | 135.6 ms | 309.8 ms |
| Economy | 267.3 | 265.7 | 116.1 ms | 134.4 ms | 219.8 ms |

Rates extrapolate decimal megabytes in both directions from 15 complete test sessions per configuration, each 10.8 seconds. Idle values extrapolate the two idle windows per session. A zero means the observer saw no packets in those windows. The study did not measure long-term keepalives, battery life, processor cost or mobile networks.

The hybrid used fewer bytes than padded-entry Economy in all 15 matched blocks. Its pooled burst download p95 was about 90 ms higher. The hybrid finished sooner at the within-block p95 in 8/15 blocks, with a median paired saving of only 0.59 ms. The pooled result combines all 360 downloads and is sensitive to slow sessions.

In blocks 16, 17 and 19 the hybrid disabled read-ahead at startup while Economy enabled it. These were the three largest hybrid regressions at burst download p95. A **post hoc check** restricted to the other 12 pairs gave 187.2 ms for hybrid and 219.9 ms for Economy. These selected sessions cannot establish a speed advantage. All planned comparisons retain the three slow sessions.

## Does the choice of baseline explain the bandwidth difference?

**All 36 follow-up sessions completed, verifying 3,456 additional datagrams.** We designed this check after seeing early differences in the main study. Twelve fresh blocks each compared three entries on the same inner Economy schedule. The plain-entry client used stock OpenVPN. No application of the classifier to this smaller follow-up was planned or performed.

| Entry configuration | Upload MB/h | Download MB/h | Total MB/h | Burst download p95 |
| --- | ---: | ---: | ---: | ---: |
| Coordinated padded OpenVPN | 178.7 | 91.2 | 269.9 | 184.4 ms |
| Plain OpenVPN | 96.6 | 90.5 | **187.1** | 190.3 ms |
| Hybrid with IPsec | 98.6 | 91.4 | 190.0 | 181.9 ms |

The hybrid used about **30% fewer bytes than the padded OpenVPN entry** and **1.6% more than the plain entry**. This ordering held in every block. The biggest change was in upload size. The padded entry expanded small packets such as TCP acknowledgments. Typical short uploads were 116 bytes with hybrid and 104 bytes with the plain entry. All three builds enabled ordinary read-ahead throughout this control.

The savings relative to padded OpenVPN disappeared against plain OpenVPN. This comparison also changes the entry executable, so we cannot assign all of the difference to one code path. We have no evidence here that the cheaper plain configuration preserves the same privacy.

## What the gateway recorded

The paced client generated **5,980** ESP dummies across 24 sessions, including warm-up. In each session the gateway's Linux `XfrmInStateProtoError` count matched the number of dummy sends exactly. All other IPsec arms recorded zero. The normal gateway ESP counts included 49 packets in each direction per single-tunnel session, including warm-up. Application messages arrived intact.

[RFC 4303](https://www.rfc-editor.org/rfc/rfc4303#section-2.6) uses Next Header 59 to indicate a dummy. The Linux [IPv4 ESP receive path](https://github.com/torvalds/linux/blob/master/net/ipv4/esp4.c) discards this case and returns a negative status. The [XFRM input path](https://github.com/torvalds/linux/blob/master/net/xfrm/xfrm_input.c) counts negative statuses as protocol errors. This behavior is consistent with the observations. The counter covers an entire network namespace, so a count alone cannot identify a particular packet or establish an authentication failure. Sustained cover could affect operational monitoring.

## Design and replay

The main study shuffled the five configurations within each of 24 blocks and ran up to four disconnected Linux containers concurrently. One-way delay was set to 16 ms with 2 ms jitter. The [application schedule](../analysis/records.py) permutes six 1.8-second windows. Each active window alternates 24 messages in both directions, evenly spaced or in three clusters of eight. Each download has an independent send time. An interactive application that waits for replies can behave differently.

Blocks 0–7 trained the observers. One Economy session in block 13 failed during a send with a network-unreachable error. Its cause is unresolved. The failed attempt stays in the ledger. We omitted block 13 for **all** configurations when scoring blocks 8–23. No failed session was replaced. The idle and active windows within a session are dependent. The analyses are descriptive, with no equivalence or significance threshold.

Run `make verify` for offline replay on Python 3.10 or later. Run `make ipsec-paper` to rebuild the supplement with pdfLaTeX. The main and control files are disjoint. The release includes the observation data and analysis. It excludes the proprietary VPN software, collection harness, secret material and raw logs.

| Files | Submission order | Units |
| --- | --- | --- |
| [Main measurements](ipsec.jsonl.gz) · [SHA-256](ipsec.sha256) | 24 shuffled blocks at seed 20261212 + 7000 | Milliseconds and signed bytes |
| [Cost control](ipsec-control.jsonl.gz) · [SHA-256](ipsec-control.sha256) | 12 new shuffled blocks at seed 20261212 + 8000 | Same |

Each gzip file holds one UTF-8 JSON object per attempt. `arm` gives the configuration, `block` the workload index, and `link_ms` and `jitter_ms` the link settings. `stock`, `padded` and `clock` mean the three single-tunnel configurations. `hybrid` and `economy` mean the nested configurations above. `plain` is the additional stock OpenVPN entry in the control.

Successful rows include the [fixed window fields](../data/README.md#reading-a-packet-or-a-delay), a `source` digest of the original record and a `sha256` inventory of all seven available executables. Each session uses only the relevant subset. `dummy` counts whole-session client dummy sends. `gateway` gives the whole-session ESP counts and namespace protocol-error counter sampled after a 100 ms drain, or null without IPsec. `read_ahead` gives the startup decision for the nested designs and is null otherwise. Failure records contain a generic reason and log digest. The [main scorer](../analysis/ipsec.py) and [control scorer](../analysis/ipsec_control.py) verify the schedules, expected inventory, checksums and data fields.
