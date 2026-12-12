# Can the cover budget fall below 100 MB/h?

In this queue model a smaller, slower schedule nearly halves the nominal byte cost. The price is a much longer wait for messages. Even the best fixed schedule we found below 100 MB/h had a **154.48 ms pooled queue p95**, before adding any network delay.

These are offline simulations of synthetic arrivals. They do not measure actual OpenVPN delivery times or privacy. No client setting changes.

## Compare three schedules

For each of 35 complete follow-up test pairs, replay the revised session's actual application sends once per schedule, in order across all six windows. This gives 3,360 messages. Exclude training blocks and block 37, which lacked a revised trace. Pool uploads and downloads, including both even and burst traffic.

| Schedule | Grants per direction | Nominal outer MB/h | Queue p95 | Messages over 100 ms |
| --- | --- | ---: | ---: | ---: |
| Baseline | 912 B every 38 ms | 192.51 | 73.73 ms | 5 |
| Lean | 712 B every 60 ms | 97.92 | 161.59 ms | 942 |
| Shuffled | 616 B after 52 ms and 808 B after 68 ms, in random order | 97.92 | 166.80 ms | 968 |

All messages drained within their 10.8-second sessions. The absolute baseline cost differs from the measured tunnel because the ideal model omits extra packets and variable packetization.

### Change the timing without changing the budget

A connection draws its own sequence of fair coin flips before considering demand. Each flip chooses which of the two gap-and-size pairs goes first. Every 120 ms the shuffled and lean schedules have offered exactly 1,424 bytes per direction. The longest gap is 68 ms. Reproduction uses a separate random stream seeded with 469684, drawing one 128-bit seed per session in block order.

This design constrains the burstiness of cover at fixed cost. It leaves the 120 ms boundary visible. It provides no evidence of improved classification resistance. Choosing short gaps when a queue fills could itself reveal activity. A real implementation would also need to preserve its clock through backpressure and retransmissions.

## When limited queues overflow

Replay the eight Economy active intervals from the [small-message illustration](../data/README.md#small-messages). Each carries 540 alternating 64-byte messages over three seconds with a fourth second for drainage. With unlimited queues, all 4,320 finish. Peak queued download bytes rise from 472 to 3,244 for Lean and 3,340 for Shuffled.

During activity the download stream offers 90 × (64 + 54) = 10,620 B/s. Both cheaper schedules provide only 584 / 0.060 ≈ 9,733 B/s for download records. A shortfall can build even while the upload queue has spare room.

As a sensitivity check, cap each queue at 2,736 bytes, three baseline grants. Reject a new record in full if it would exceed the limit. Baseline drops zero messages, Lean drops 40 and Shuffled drops 45. The cap and rejection rule are hypothetical. We suppress latency summaries whenever messages are lost or unfinished.

## Two different limits

Assume one padded packet per direction per grant. Each packet costs the grant size plus 104 bytes of encapsulation. A grant of Q bytes leaves Q − 45 bytes for upstream data and Q − 128 for downstream data. Each UDP payload adds 28 bytes of inner IP/UDP and 26 bytes of framing. FIFO service can split a record across grants. Unused service expires. Arrivals win ties. Completion means the final byte received service. The model omits startup, cover feedback, processing, separate ACKs, loss, network delay and application responses.

**Pooled p95 at a fixed clock origin.** Use integer periods T from 20 to 80 ms, first tick at T and equal integer grants in both directions up to 912 bytes. The nominal cost is 7.2 × (Q + 104) / T decimal MB/h. For each period use the largest grant at or below 100 MB/h. Increasing the grant can only move FIFO completions earlier. Discard schedules with unfinished messages. The smallest pooled p95 occurs at 909 bytes every 73 ms, costing 99.912 MB/h. This is an in-sample calculation over this grid, with the original workload phases.

**All messages by a deadline, for every clock phase.** Consider any contiguous group of framed records in one direction, with B bytes arriving between the first send s and last send e. Every byte must receive service in the closed interval [s, e + D] for all records to meet a relative deadline D. The minimum tick count across arbitrary phases is floor((e + D − s) / T). Multiplying by the usable bytes per tick must give at least B. Maximize the resulting required grant across all groups and directions, then minimize nominal cost over the same period grid.

| Strict queue deadline | Necessary nominal MB/h, rounded |
| ---: | ---: |
| 100 ms | 212.28 |
| 150 ms | 148.92 |
| 200 ms | 114.00 |
| 250 ms | 92.51 |
| 300 ms | 77.91 |

A necessary cost for a strict deadline says nothing by itself about the 95th percentile. These bounds depend on the assumed packetization, symmetric grants and fixed periods. They do not cover variable schedules, other workloads or a new transport.

[Model](../analysis/envelopes.py) · [Tests](../tests/test_envelopes.py) · [Results](../results/research.json) under `envelopes`
