# Breakwater

**Client-side traffic shaping for OpenVPN**

[Read the paper](paper/breakwater.pdf) · [LaTeX source](paper/breakwater.tex) · [Data dictionary](data/README.md) · [Results by block](results/blocks.csv) · [All results](results/summary.json)

Can a VPN client make idle time and bursts harder to distinguish while both servers keep running stock OpenVPN? Breakwater studies that question in an isolated Linux lab.

The experimental client runs a TCP tunnel through a UDP entry. It paces the inner stream and uses encrypted diagnostic replies to keep data returning during quiet periods. Real traffic displaces part of this cover. The client can deliver some complete records earlier while leaving their bytes queued for the normal socket reads.

This repository contains **research data, offline analysis and a receiver model**. The client used for collection is proprietary and excluded. Nothing here connects to a VPN or requires credentials.

## What we found

![The Economy classifier identified 24 of 96 windows. Two protected WireGuard references scored 79 and 80. Economy had much higher burst latency.](results/comparison.svg)

The primary classifier tried to distinguish idle, evenly spaced and bursty traffic. Fewer correct labels mean that specific classifier had more difficulty. Mirror and Paired use Mullvad’s public DAITA-capable WireGuard engine with laboratory policies. The live service selects policies privately. **The experiment cannot establish parity with or superiority to production DAITA.**

Economy passed **three of six** planned comparisons. It had fewer correctly classified windows against both references and lower byte cost against Mirror. It lost both latency comparisons. Its pooled byte ratio was lower than Paired’s, but it was cheaper in only five of sixteen matched blocks.

### A later experiment reduced download delay

The five-arm comparison predates read-ahead. A separate follow-up enabled read-ahead only when startup measurements selected a five-slot reserve. On the 16 ms one-way link, all 18 complete held-out pairs improved by more than 19 ms at burst download p95.

| Short link, complete test pairs | Baseline | Revised |
| --- | ---: | ---: |
| Median burst download | 200.8 ms | 125.2 ms |
| Burst download p95 | 262.1 ms | 183.3 ms |
| Estimated outer traffic | 271.5 MB/h | 271.0 MB/h |
| Timing classifier accuracy | 30.6% | 37.0% |

**One of 96 sessions failed** on the longer path with read-ahead off. The follow-up is descriptive. Across the 35 complete test pairs, the timing classifier rose from 29.0% to 38.1%. We cannot rule out additional timing leakage. The study used scheduled synthetic messages with known window boundaries. It did not measure browsing privacy.

## Reproduce the analysis

Use Python 3.10 or later. The replay uses the standard library and runs offline. From the repository root, run

```sh
make verify
make model
```

Without Make, use

```sh
python3 -m unittest discover -s tests
python3 -m analysis.replay --check
python3 -m analysis.read_ahead
```

The verifier checks the ten data files against their SHA-256 manifest, reconstructs the scheduled workloads and recomputes the classifiers, matched tests, bootstrap screens and figures. It compares all generated outputs byte for byte with the saved versions. The model prints a synthetic three-tick example of early delivery and delayed feedback.

To regenerate the outputs after editing the analysis, run `make replay`. To compile the paper, run `make paper` with pdfLaTeX, Latin Modern, TikZ, booktabs, fancyhdr, microtype, hyperref and bookmark installed. The PDF is included for readers without TeX. Different TeX releases can produce different PDF bytes.

## Explore the experiments

| Study | Evidence and interpretation |
| --- | --- |
| [Five arms](data/reference.jsonl.gz) | 120 complete sessions. Train per arm on blocks 0–7 and test on 8–23. See [policy identifiers and budgets](data/policy-index.jsonl.gz). |
| [Small messages](data/messages.jsonl.gz) | 24 sessions. Sharing a TCP segment can beat a conditional byte floor for one-message-per-packet encapsulation. See page 6 for the assumptions. |
| [Aggregate accounting](data/aggregate.jsonl.gz) | Discarded design. Silent control records could release cover credit too early. |
| [Both links](data/both.jsonl.gz) | First complete-frame comparison. It motivated limiting read-ahead to the shortest reserve. |
| [Short paths](data/short.jsonl.gz) | Fresh comparison with the final startup rule. Includes the failure in block 37. |
| [Earlier tests](data/README.md#earlier-experiments) | Prototype, integration, workload diagnostics, profile selection, tuning and unscored pilots. |

[The data dictionary](data/README.md) explains signs, units, window boundaries and excluded attempts. [The study notes](METHODS.md) document scoring, policy sources and the boundary of what can be reproduced. The [summary](results/summary.json) includes confusion matrices, link-specific measurements, failure counts and fingerprints. The [CSV](results/blocks.csv) contains held-out blocks only.

## Citation and licensing

Cite *Breakwater — Client-side traffic shaping for OpenVPN*, pwnsdx, 2026. See [CITATION.cff](CITATION.cff). Please identify the commit used for a replay.

The [MIT License](LICENSE) covers the analysis, tests and build files. The [paper, documentation, measurements and results](LICENSE-DATA.md) are available under CC BY 4.0. Third-party projects retain their own licenses. This independent study has no affiliation with Mullvad or the OpenVPN project.
