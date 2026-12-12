# Do the results survive a nonlinear classifier?

**The gap between Economy and the two public references persisted on these traces.** The original centroid identified 24 of 96 Economy windows. A forest of randomized decision trees identified 34. A second forest that could compare windows within a session identified 32. Guessing uniformly across idle, even and burst would average 32 correct.

These are exploratory checks on previously studied synthetic data. They leave the paper’s six planned tests unchanged.

## Five-arm comparison

The first forest sees one window at a time. The second ranks each feature across the six unlabeled windows of one session, then classifies each window from its ranks. The latter can discount differences that persist across a session, such as a high overall packet rate.

| Pre-read-ahead study | Original centroid | Window forest | Rank forest |
| --- | ---: | ---: | ---: |
| Economy | 24/96 | 34/96 | 32/96 |
| Mirror | 79/96 | 91/96 | 96/96 |
| Paired | 80/96 | 85/96 | 92/96 |
| OpenVPN | 96/96 | 96/96 | 96/96 |
| WireGuard | 96/96 | 96/96 | 96/96 |

For Economy the bootstrap range for window accuracy was 28.1–43.8%. For ranks it was 26.0–40.6%. Both include chance. That leaves room for leakage. Mirror and Paired use laboratory policies on a DAITA-capable engine. We have no corresponding observations of production DAITA.

## Short-path follow-up

| Correct classifications out of 210 | Baseline | Revised |
| --- | ---: | ---: |
| Original timing centroid | 61 | 80 |
| Window forest | 88 | 65 |
| Rank forest | 74 | 74 |

The direction of the apparent privacy change depends on the observer. The window forest’s decline cannot rule out the timing model’s gain. The rank forest also changed which classes it could recognize. For example, it recognized 22 of 70 even windows at baseline and 31 after revision despite the identical overall scores.

The original 12 training pairs remained intact. The failed revised session in block 37 removes that pair from both test sets. The 35 remaining pairs include 18 with a 16 ms one-way link and 17 with 32 ms. We report descriptive counts only.

## Replay and assumptions

[Observer code](../analysis/observers.py) · [Results and confusion matrices](../results/research.json) under `observers` · [Data dictionary](../data/README.md)

* Each arm and representation gets its own fresh fit using the original training blocks. The five-arm study uses blocks 0–7 for training and 8–23 for testing. Label order breaks ties in favor of idle, then even, then burst. Neither model receives the link setting, cleartext schedule, session identifier or window index.
* The 83 features describe runs of packet directions and, separately for uploads and downloads, packet sizes, counts, interarrival gaps, twelve 150 ms bins of counts and bytes, and differences between the first 1.2 seconds and the final 600 ms after scaling for duration. Each feature uses only the signed outer trace. The observer knows the window boundaries and the lab design, including the 38 ms period.
* Both forests use the same settings. Each of 127 trees starts from all training examples. At each mixed node the tree samples nine columns without replacement, draws one random integer cut per nonconstant candidate and chooses the split minimizing weighted Gini impurity. Each pure node or node without a candidate split votes for its most common class. The class with the most tree votes wins. The pseudorandom seed is 20261212.
* For the complete reference study, resample whole held-out sessions within each link delay, with replacement, 5,000 times. Report the nearest-rank 2.5th and 97.5th percentiles of accuracy with the fitted model fixed. The ranges omit training and model-selection uncertainty. A perfect test score produces a degenerate range because resampling cannot create unseen mistakes.

A follow-up should freeze these two observers before collecting new sessions on an independent host and test how much session context still helps when workload boundaries are unknown. Recognizing synthetic activity classes is a different task from identifying websites.
