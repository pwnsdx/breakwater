# Interactive workload protocol

This is a new exploratory study. The earlier comparisons used fixed send schedules. Here we ask whether delivery to the application changes the next observable exchange. The workload and analysis below were specified before collecting this batch.

## Design

* Use the isolated Linux fixture with networking disabled. Start new connections for Economy before read-ahead, Economy with startup-selected read-ahead, stock OpenVPN UDP and the Paired public WireGuard reference. Keep the four build identities and policy assignment of the published studies. Allow four concurrent sessions. Shuffle submission order within each block with one Python random generator seeded at 20261212 + 4000.
* Use 24 matched blocks. Even blocks have 16 ms one way, odd blocks 32 ms, both with 2 ms jitter. Separately run Economy before and after at 48 and 80 ms with 6 ms jitter, alternating by parity on blocks 24–31. These eight stress pairs assess longer paths only.
* Issue a bidirectional warmup, wait half a second and record three 2.8 s windows per session. Shuffle idle, serial and parallel once per block with Python seed 20261212 + 4000 + block. After the shuffle, draw four triples of integer payload sizes uniformly in 80–220, 320–620 and 480–960 bytes. Use those same four request and two-part reply sizes in both active windows.
* In parallel mode all four requests start together. In serial mode the next request waits for both pieces of the previous reply. Each received request triggers both reply pieces immediately in user space. Verify payload and endpoint. Idle has zero application messages. Include all outer IPv4 packets in the 8.4 s measurement. These synthetic exchanges model dependencies in interactive applications. They do not use websites, production servers or personal data.
* Keep all failures and never substitute runs. A missed window, failed admission, unexpected payload, capture failure or tunnel exit invalidates that session. Keep a reason and a log digest. Do not assign zero latency or bytes to missing sessions.

## Descriptive endpoints

Report completion for each arm first. Use complete matched blocks within each cohort for comparisons. Report median and nearest-rank p95 time from first request to final reply per active window, including queueing and all dependencies. Show results per link, estimated outer MB/hour and matched differences between Economy builds. Keep the longer-path checks separate.

Train a separate nearest centroid for each arm on blocks 0–7. Test only on blocks 8–23, using the original nine summary features per direction with 28 bins of 100 ms. Report three-class scores, a separate serial-versus-parallel fit, and confusion matrices. Do not train on the stress runs. No pass threshold, causal guarantee or inference about websites follows from this small experiment.
