# How much extra traffic buys an identical trace?

*Research area 7 · An exact result in a simplified model*

Two calls send the same number of bytes, one in a burst and the other evenly spaced. If all bytes have to arrive quickly, some of the burst's transmission opportunities occur before the evenly spaced call has anything to send. How much cover does it take to make the two traces identical?

## A deadline example

Call A releases 100 bytes at time 0 and call B releases 100 bytes at time 50. With a 49 ms deadline the possible transmission intervals are disjoint. A common trace costs 200 bytes. With a 50 ms deadline both can transmit 100 bytes at time 50. The difference depends on whether the endpoint is included.

## Assumptions

An observer sees every signed byte count and time through the last deadline. The alternative inputs are known deterministic plans, equally likely, with identical total real bytes $Q$. An algorithm may know the plans in advance but cannot transmit data before release. It may add indistinguishable filler. It may split messages, serve many bytes at one instant and send independently in each direction. Arrivals precede service on a tie. Every real byte must cross this link by its release time plus $D$ inclusive. Assume no compression, side channels, retransmissions, framing, capacity limit or propagation delay.

This is an ideal service model. Its **minimum** costs are optimistic. A protocol may face extra constraints. A real network can also violate the premises, for example when deadlines are missed or the observer sees only part of the trace.

## Constructing the cheapest common trace

Work one direction at a time. For each alternative, sort messages by release time $r_i$ with sizes $n_i$. For every contiguous group $i,\ldots,j$ add the constraint that $[r_i,r_j+D]$ must contain at least $w=\sum_{k=i}^j n_k$ bytes of service. Those bytes cannot travel outside that interval. Take the union of constraints from both alternatives. Overlapping demands from different alternatives may reuse the same capacity because only one alternative occurs.

At every distinct deadline $t$ in increasing order define cumulative service

$$
F(t)=\max\left(F(t^-),\ \max_{[s,t],w}\{F(s^-)+w\}\right).
$$

Start at zero. Put exactly the increase in $F$ at each deadline. The strict predecessor $s^-$ allows service at the instant of release. The common cost $L$ is the sum of the two directions' final cumulative totals.

**Necessity and sufficiency.** Induction over deadlines shows that any feasible cumulative service dominates this construction. The recurrence also computes the maximum total weight of pairwise disjoint closed demand intervals. For sufficiency, replay either plan individually using FIFO, filling unused capacity with cover. If some message $j$ missed its deadline, look back to the start $r_i$ of the last uninterrupted backlog through that message. Every grant since then went to this backlog. The service between $r_i$ and $r_j+D$ would be strictly less than the bytes of $i,\ldots,j$, violating a constraint. Equal deadlines preserve release order. Thus the constructed trace serves both plans.

## Tight cost versus classification bound

Let $P_0,P_1$ be the distributions of observed traces, $B$ their mean cost under equal priors, and $\lambda=1-\mathrm{TV}(P_0,P_1)$ the overlap mass. This is the integral of the smaller density with respect to the sum of both measures. A trace in the shared mass must serve either plan, costing at least $L$. The rest must cost at least $Q$. Therefore

$$
B\ \ge\ Q+\lambda(L-Q), \qquad
\Pr[\text{optimal guess correct}]=1-\lambda/2.
$$

When $L>Q$ and $B\ge Q$, the best possible observer has accuracy at least

$$
\max\left(\frac12,\ 1-\frac{B-Q}{2(L-Q)}\right).
$$

The result is tight here. Choose the common trace with probability $\lambda$ independently of the input. Otherwise send only the real bytes at their release times. When $L>Q$ those two minimal traces must be distinct. The construction spends the stated mean and realizes the stated overlap for $Q\le B\le L$. With $B\ge L$ a common trace suffices. If $L=Q$, even the minimum cost permits identical traces. Below $Q$ complete delivery is infeasible.

### An independent check

For two plans, let $M$ be the most real bytes that can use the same service opportunity in both alternatives. Match only bytes moving in the same direction with intersecting release-to-deadline intervals. Then $L=2Q-M$. Each byte matched once saves one otherwise separate transmission. We can serve it when the later byte arrives. The unmatched bytes use separate opportunities with filler in the other plan.

A second algorithm walks both sorted release lists in each direction. Discard the earlier head when the intervals are disjoint. Otherwise match as many bytes as possible and advance the exhausted head. With equal relative deadlines, any crossing matches can be uncrossed without losing compatibility. This gives the same cost as the interval recurrence in all 256 plan/deadline combinations tested. A separate enumerator checks tiny schedules byte by byte.

## Applying it to the published schedules

The inputs are 32 matched pairs of **nominal** even and burst plans from held-out blocks 8–23 in the five-arm study. Each pair is a separate binary problem whose two possible schedules are known to the observer. The 1.2× budget applies separately to each problem. We average factors and accuracy bounds with equal weight across the 32 problems.

| Hard deadline for every byte | Mean minimum common cost / real bytes | Mean optimal accuracy floor at 1.2× |
| ---: | ---: | ---: |
| 0 ms | 1.970 | 89.7% |
| 38 ms | 1.747 | 86.6% |
| 76 ms | 1.570 | 82.4% |
| 100 ms | 1.481 | 79.1% |
| 150 ms | 1.297 | 65.7% |
| 200 ms | 1.158 | 50.2% |
| 300 ms | 1.049 | 50.0% |
| 500 ms | 1.000 | 50.0% |

These numbers address a different question from the empirical classifiers. They use a strict deadline and advance knowledge of a specific pair. They cannot be applied to Breakwater's observed p95, website identification, unknown workload mixes, or measured outer-byte ratio. The ideal common trace can be irregular. A fixed clock has additional costs, quantified separately in the [schedule study](envelopes.md).

[Construction](../analysis/overlap.py) · [Independent tiny enumeration and boundary tests](../tests/test_overlap.py) · [Numeric results](../results/research.json) under **overlap**
