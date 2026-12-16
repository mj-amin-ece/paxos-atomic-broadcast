# Atomic Broadcast with Paxos

A Paxos-based atomic broadcast protocol in Python, built step by step from
single-value consensus to an optimized, loss-tolerant MultiPaxos, and
evaluated on an emulated network that delays, reorders, duplicates and loses
messages.

Clients, proposers, acceptors and learners are separate processes that
communicate over UDP. Each one runs on its own host of a simulated Linux
network (network namespaces with `netem`). Every learner delivers the same
requests in the same order, each exactly once, despite crashes, leader changes
and message loss.

**Paper:** [docs/paper.pdf](docs/paper.pdf) (IEEE conference format, 5 pages)
· **Slides:** [docs/slides.pdf](docs/slides.pdf)

## Features

| Stage | What it adds |
|---|---|
| Synod | Single-decree Paxos: one value decided among competing proposers. |
| MultiPaxos | A sequence of consensus instances; learners deliver in instance order, exactly once. |
| Leader election | Heartbeats every 50 ms; a proposer not heard from for 200 ms is suspected; the lowest live id leads. |
| `--opt 2b-to-learners` | Acceptors send their votes straight to the learners: 6 → 5 message delays. |
| `--opt phase1-ahead` | The leader runs Phase 1 once for all future instances: 6 → 4 message delays. |
| `--opt batching` | One instance decides a list of requests (up to 1300 bytes, one packet). |
| Loss recovery | Clients resend lost requests; learners and proposers pull missed decisions (`CATCHUP`), so a learner that starts late catches up. |

Each optimization is behind its own flag, and all three combine.

## Results

Each development stage passed its test set, in at least three runs each. The
code in this repository is the final stage, checked by the last set
(`scripts/test.py bonus`, 21 tests):

| Stage's test set | Passed | Longest stall |
|---|---|---|
| Synod | 2 / 2 | – |
| MultiPaxos | 4 / 4 | 0.05 s |
| Leader election | 6 / 6 | 0.25 s |
| Two optimizations | 13 / 13 | 0.35 s |
| Three optimizations | 18 / 18 | 0.30 s |
| All, with 2% loss and a late learner | 21 / 21 | 0.40 s |

**Latency in message delays** (one client, one request at a time, 5 ms per
hop, range of six runs):

| Configuration | Expected | Measured |
|---|---|---|
| No optimization | 6 d | 6.04–6.12 d |
| `2b-to-learners` | 5 d | 5.03–5.09 d |
| `phase1-ahead` | 4 d | 4.02–4.08 d |
| All three | 3 d | 3.02–3.05 d |

**Throughput** (2 clients, 8 outstanding requests each, median of six runs):
49 requests/s without optimization, 98 with `phase1-ahead`, 376 with
`batching`, and **755 with all three**.

![Median latency against throughput, one point per window size](docs/figures/sweep.png)

*Median latency against throughput, one point per window size W from 1 to
128 (1 ms jitter, 10 Mbit/s links). Without batching the throughput is fixed
by the round trip; batching moves the wall from ~46 to ~440 requests/s, and
all three optimizations reach ~684 requests/s.*

## Repository layout

```
src/          the protocol: client.py, proposer.py, acceptor.py, learner.py
tests/        unit and system tests (localhost) and stress tests (VM)
docs/         paper and slides (LaTeX sources and PDFs), figures
framework/    process base classes and UDP messaging           (course-provided)
scripts/      network emulation, runs, sweeps, tests, plots    (course-provided)
da.py         launcher that runs everything inside a Linux VM  (course-provided)
```

## Running it

**Requirements:** Python 3.8+, and [Multipass](https://multipass.run) to
create the VM (4 CPUs, 4 GB of memory). On Ubuntu 24.04 you can skip the VM
and add `--native` after `da.py` (uses `sudo`).

```bash
python3 da.py setup     # create the VM (first time: a few minutes)
```

**One run**, all three optimizations, 2 clients with 8 outstanding requests
each, on a network with 5 ms delay, 1 ms jitter and 10 Mbit/s links:

```bash
python3 da.py run python3 scripts/run.py -w 8 \
    --opt 2b-to-learners --opt phase1-ahead --opt batching \
    --delay 5ms --jitter 1ms --rate 10mbit
```

It prints the latency and the throughput. Each run gets a folder in `logs/`
with every process's log, the order each learner delivered, and a
`summary.json`.

**The test suite** (21 tests: crashes, leader changes, pauses, 2% loss, a
late learner; checks validity, exactly-once delivery, agreement, liveness,
latency in message delays and recovery time):

```bash
python3 da.py run python3 scripts/test.py bonus
```

**A sweep** over window sizes 1 to 128, with a latency-throughput plot:

```bash
python3 da.py run python3 scripts/sweep.py --name all \
    --opt 2b-to-learners --opt phase1-ahead --opt batching \
    --delay 5ms --jitter 1ms --rate 10mbit
```

**Tests without the VM** (localhost, seconds each): see
[tests/README.md](tests/README.md).

Main options of `run.py` and `sweep.py`:

| Option | Default | Meaning |
|---|---|---|
| `-c`, `-p`, `-a`, `-l` | 2, 2, 3, 2 | clients, proposers, acceptors, learners |
| `-n` | 100 | requests per client |
| `-w` | 1 | window: requests a client can have waiting for a decision |
| `--value-size` | 64 | bytes per request |
| `--opt NAME` | none | `2b-to-learners`, `phase1-ahead`, `batching` (repeatable) |
| `--delay`, `--jitter`, `--rate`, `--loss`, `--duplicate` | off | network emulation, e.g. `5ms`, `1ms`, `10mbit`, `2%`, `1%` |

`python3 da.py delete` removes the VM.

## Design in brief

- **Rounds** are pairs `[k, proposer_id]`, compared lexicographically, so
  two proposers never use the same round. There are no negative
  acknowledgements: a proposer that gets no majority within a randomized
  timeout (50–100 ms) retries with a higher round.
- **A value is always a list of requests.** Without batching it holds one
  request. The leader never waits to fill a batch: when an instance is
  decided, the next one takes every request that arrived meanwhile.
- **One instance at a time.** A proposer builds the value of instance *k* only
  after it knows every decision below *k* and has removed those requests from
  its queue, so a request is decided at most once.
- **`phase1-ahead`** is safe because each acceptor reports every value it
  accepted from the leader's current instance on. When a report would not fit
  in one packet, the acceptor marks where it stops, and the leader runs a new
  Phase 1 beyond that point.
- **Loss recovery only repeats existing information** (requests, decisions),
  on timers, so it never touches the safety argument.

The paper covers the protocol, the safety arguments, the evaluation and the
limitations (fixed timeouts, one instance at a time, unbounded state) in
detail.

## Acknowledgments

Built as the course project of *Distributed Algorithms* at the Università della
Svizzera italiana (USI), Autumn 2026. The process framework (`framework/`), the
network emulation and test harness (`scripts/`) and the VM launcher (`da.py`)
were provided by the course staff. The protocol (`src/`), the tests in
`tests/`, the paper and the slides are by Mohammad Javad Amin.
