# Can delivery advance while feedback stays on schedule?

**In this ordered-stream model, one extra preview between scheduled reads saved a median 22 ms on complete, regularly spaced arrivals.** It saved nothing on the chosen fragmented arrival pattern. A persistent queue also erased the improvement at p95. These are simulation results. A [later Linux experiment](arrival.md) tested a more conservative variant with real tunnel software.

## Two views of the same stream

The [original model](../analysis/read_ahead.py) consumes up to 912 bytes every 38 ms and can inspect the next 1,824 bytes immediately after a read. If a complete record arrives just after that point, the decoder waits almost a full period.

The [candidate](../analysis/receiver_study.py) keeps the five-slot startup gate and adds at most one non-consuming preview per 38 ms period. The first between-tick arrival with room in the preview window triggers it, even when the previous tick had no bytes to consume. A real implementation would need a reliable signal that the queue grew. Only complete records can advance through preview. An ordered decoder must still authenticate each record. Consuming reads skip any bytes already forwarded.

Early decoding can change how the decoder groups records. Consider an application record ending at byte 2,736. A later group with a silent 112-byte control record can leave its upper bound at 2,848. Using the earlier group would allow feedback a tick sooner. To avoid that change, a second cursor reconstructs the byte boundaries the scheduled decoder would have seen. It defers newly decoded observations until that cursor admits them, then tightens bounds in the same order as the original model.

The model assumes exact attribution of decoder events to frames, including knowledge of which frames are silent. Without such attribution an implementation cannot claim this equivalence. The lab variant instead holds all new receipts until the regular read and preview cover the prefix. This can delay an older receipt.

## What should remain invariant?

* Fixed arrivals and unchanged grants imply identical consumption by induction over ticks. Peeking never advances the read head.
* The scheduled cursor therefore sees identical boundaries. It admits the same groups and releases feedback at the same ticks. The simulation computes both traces independently and checks every bound and feedback time.
* Delivery advances through disjoint byte ranges. Any complete frame reached by an extra preview lies within the next scheduled read and preview horizon. With instantaneous decoding, the incremental gain is strictly less than 38 ms per frame.

Earlier application replies can still change the next upload. Equal reads and feedback in a fixed-arrival model do not establish equal observable packets or privacy.

## Six stress cases

Each case has 32 streams with 96 units of 912 bytes each. A unit contains one application record, cover and occasionally a silent control record. Every seventh unit starting at zero includes 96 silent bytes. Application lengths are uniform from 144 to 620 bytes plus 54 bytes of framing. Seeds 7840–7871 vary sizes and link delay. The default source emits one unit every 38 ms. The queue receives it 16 ms later with integer jitter of ±2 ms. Calibration is fixed at 31, 33, 34 and 32 ms.

| Arrival case | Scheduled p95 | Candidate p95 | Earlier / 3,072 | Extra peeks | Cover age over 900 ms / 3,072 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Complete units | 38 ms | 18 ms | 3,072 | 3,072 | 0 |
| First 64 bytes arrive 3 ms before the rest | 38 ms | 38 ms | 0 | 3,072 | 0 |
| Batches of four | 152 ms | 132 ms | 1,536 | 768 | 0 |
| 1,140 ms stall at capacity | 1,102 ms | 1,102 ms | 832 | 800 | 2,304 |
| Same stall, one unit every 57 ms | 1,026 ms | 1,026 ms | 1,280 | 1,248 | 480 |
| Overload, one unit every 28 ms | 872 ms | 872 ms | 160 | 160 | 288 |

Delivery p95 spans generation to local decode. Batches wait for the fourth unit before transit. For a stall, arrivals from unit 24 onward cannot precede its nominal arrival plus 1,140 ms. The last column counts cover records whose age from generation to feedback exceeded 900 ms. That age is the same in both runs. It is a stress indicator only. The model omits request transit, backpressure, retransmission and timeout enforcement, and continues to drain after crossing the threshold.

## Fragmentation and spare capacity

Could one timer salvage a preview spent on a partial header or body? After seeing the fragment result we tried a 4 ms wait. We swept the first 64 bytes of one unit through all 38 integer phases. For a 3 ms split the delayed peek improved 36 phases versus 3 immediately. With a 7 ms split both improved only 7 phases. With no split, waiting reduced the median saving from 18.5 to 14.5 ms. A scheduled tick cancels a pending timer.

For a queued burst of B bytes followed by A(n) more bytes through the next n grants, clearing the queue requires **B + A(n) ≤ 912n**. When arrivals consistently consume the entire grant, a backlog cannot drain during the workload. Earlier decoding cannot create spare service capacity. The 57 ms scenario illustrates the benefit of spare capacity at lower offered load. It leaves the receiver grants unchanged and does not establish a safe production rate.

The [arrival experiment](arrival.md) measured the immediate preview. A delayed preview under fragmentation remains an open question. Future tests could also measure extra copies, delayed feedback and changes in acknowledgment timing.
