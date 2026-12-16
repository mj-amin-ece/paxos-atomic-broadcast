<div align="center">

# Atomic Broadcast with Paxos

**A fault-tolerant, totally ordered broadcast built on MultiPaxos: from
single-decree consensus to an optimized, loss-tolerant protocol, evaluated on
an emulated network.**

![Python](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/protocol-standard%20library%20only-2ea44f)
![Platform](https://img.shields.io/badge/runs%20on-Linux%20VM%20(Multipass)-E95420?logo=ubuntu&logoColor=white)

[**Paper (PDF)**](docs/paper.pdf) · [**Slides (PDF)**](docs/slides.pdf) · [**Results**](#results) · [**Getting started**](#getting-started)

</div>

---

## Overview

Atomic broadcast guarantees that every process delivers the same messages in
the same order. It is the foundation of state machine replication. This
project implements it with **Paxos**, in four roles (clients, proposers,
acceptors and learners) that run as separate processes and communicate over
**UDP**. Each process runs on its own host of an emulated Linux network that
**delays, reorders, duplicates and drops messages**.

The protocol was built incrementally, and every stage was validated against
crash, pause and message-loss scenarios.

### Highlights

- **6 → 3 message delays** per request, with two latency optimizations that
  keep Paxos's safety guarantees.
- **15× throughput** (49 → 755 requests/s) with all three optimizations.
  Batching adds no latency under low load.
- **Survives** acceptor crashes, successive leader crashes, paused leaders,
  2% message loss and a late-joining learner. The longest delivery stall
  is **0.40 s**, against a 1 s bound.
- **~650 lines** of protocol code, using only the Python standard library.

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Results](#results)
- [Getting started](#getting-started)
- [Repository structure](#repository-structure)
- [Design highlights](#design-highlights)
- [Findings from stress testing](#findings-from-stress-testing)
- [Limitations and future work](#limitations-and-future-work)
- [References](#references)
- [Acknowledgments](#acknowledgments)

## Features

| Stage | Capability |
|---|---|
| **Synod** | Single-decree Paxos: one value is chosen among competing proposers. |
| **MultiPaxos** | A sequence of consensus instances; learners deliver in instance order, exactly once. |
| **Leader election** | An Ω failure detector based on heartbeats (every 50 ms, suspicion after 200 ms); the lowest live proposer id leads. |
| **`2b-to-learners`** | Acceptors send their votes directly to the learners, which skips the decision message. |
| **`phase1-ahead`** | The leader runs Phase 1 once for all future instances, so each request needs only Phase 2. |
| **`batching`** | One consensus instance decides a list of requests (up to 1300 bytes, one network packet). |
| **Loss recovery** | Clients retransmit; learners and proposers pull missed decisions (`CATCHUP`); gaps in the sequence are filled. |

The three optimizations are independent flags (`--opt NAME`) and can be
combined.

## Architecture

| Role | Responsibility |
|---|---|
| **Client** | Submits requests with up to *W* outstanding (its *window*), retransmits a request not delivered within 200 ms, and learns every decision (a client is also a learner). |
| **Proposer** | Queues requests. The elected leader drives consensus instance by instance; every proposer keeps a log of decisions, so any of them can take over or answer catch-up requests. |
| **Acceptor** | Promises and votes. A majority of acceptors forms a quorum. |
| **Learner** | Delivers decided requests in instance order, exactly once, and requests the decisions it has missed. |

### Message flow

Without optimizations, a request crosses six message delays from submission
to delivery:

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Leader
    participant A as Acceptors
    participant L as Learners
    C->>P: REQUEST
    Note over P,A: Phase 1 (prepare)
    P->>A: 1A (round)
    A->>P: 1B (promise, last accepted value)
    Note over P,A: Phase 2 (accept)
    P->>A: 2A (round, value)
    A->>P: 2B (vote)
    P->>L: DECISION
```

Each optimization removes messages from this path:

| Configuration | Path of a request | Message delays |
|---|---|---|
| No optimization | `REQUEST → 1A → 1B → 2A → 2B → DECISION` | 6 |
| `2b-to-learners` | `REQUEST → 1A → 1B → 2A → 2B` (to the learners) | 5 |
| `phase1-ahead` | `REQUEST → 2A → 2B → DECISION` | 4 |
| All three | `REQUEST → 2A → 2B` (to the learners) | 3 |

Batching leaves the path unchanged and increases the number of requests that
each instance decides.

## Results

Measured on the emulated network: 5 ms one-way delay *d*; correctness tests
with 2 ms jitter, 1% duplicated messages and, where noted, 2% loss.

### Correctness

Every development stage passed its test set in at least three runs. The tests
check validity, exactly-once delivery, agreement on the order, liveness, the
number of message delays, and the recovery time after a fault. The code in
this repository is the final stage, verified by the complete suite.

| Test set | Passed | Longest stall |
|---|:---:|:---:|
| Synod | 2 / 2 | – |
| MultiPaxos | 4 / 4 | 0.05 s |
| Leader election | 6 / 6 | 0.25 s |
| Two optimizations | 13 / 13 | 0.35 s |
| Three optimizations | 18 / 18 | 0.30 s |
| **Complete suite** (with 2% loss and a late learner) | **21 / 21** | **0.40 s** |

An additional 17 stress tests (5% loss, 6000-request runs, leader crashes and
pauses under loss with every pair of optimizations) also pass, with a longest
stall of 0.55 s.

### Latency

One client, one request at a time, no jitter (range over six runs):

| Configuration | Expected | Measured |
|---|:---:|:---:|
| No optimization | 6 *d* | 6.04 – 6.12 *d* |
| `2b-to-learners` | 5 *d* | 5.03 – 5.09 *d* |
| `phase1-ahead` | 4 *d* | 4.02 – 4.08 *d* |
| All three | 3 *d* | 3.02 – 3.05 *d* |

The small excess over theory (tens of microseconds per hop) is processing
time: decoding, handling and re-encoding each message.

### Throughput

Two clients with 8 outstanding requests each (median over six runs):

| Configuration | Throughput | Median latency |
|---|:---:|:---:|
| No optimization | 49 requests/s | 326 ms |
| `phase1-ahead` | 98 requests/s | 162 ms |
| `batching` | 376 requests/s | 41 ms |
| **All three** | **755 requests/s** | **21 ms** |

### Latency against throughput

<p align="center">
  <img src="docs/figures/sweep.png" alt="Median latency against throughput for each configuration, one point per window size" width="720">
</p>

One point per window size *W* = 1 … 128, with 1 ms jitter and 10 Mbit/s
links. Without batching, the throughput is fixed by the round-trip time,
because the leader decides one request per instance. With batching, the
throughput grows with the load until the batches are full (13 requests),
reaching about 440 requests/s, and about 684 requests/s with all three
optimizations.

## Getting started

### Prerequisites

- **Python 3.8+** on the host machine
- **[Multipass](https://multipass.run)** to create the Linux VM (4 CPUs,
  4 GB RAM, 10 GB disk). On Ubuntu 24.04 you can run natively instead: add
  `--native` after `da.py` (requires `sudo`).

### Setup

```bash
git clone https://github.com/mj-amin-ece/paxos-atomic-broadcast.git
cd paxos-atomic-broadcast
python3 da.py setup        # creates and provisions the VM (first time: a few minutes)
```

`da.py run` copies the project into the VM, runs the command there, and
brings the results back to `logs/`.

### Run the protocol

All three optimizations, two clients with eight outstanding requests each, on
a network with 5 ms delay, 1 ms jitter and 10 Mbit/s links:

```bash
python3 da.py run python3 scripts/run.py -w 8 \
    --opt 2b-to-learners --opt phase1-ahead --opt batching \
    --delay 5ms --jitter 1ms --rate 10mbit
```

The run prints the latency and the throughput, and writes every process's
log, each learner's delivery order and a `summary.json` to a new folder in
`logs/`.

### Run the test suite

```bash
python3 da.py run python3 scripts/test.py bonus      # the complete suite: 21 tests
python3 da.py run python3 scripts/test.py -k loss    # a single test
python3 da.py run python3 tests/vm_stress.py         # 17 additional stress tests
```

Unit and system tests that run on localhost in seconds, without the VM, are
described in [`tests/README.md`](tests/README.md).

### Measure latency against throughput

```bash
python3 da.py run python3 scripts/sweep.py --name all \
    --opt 2b-to-learners --opt phase1-ahead --opt batching \
    --delay 5ms --jitter 1ms --rate 10mbit
```

This runs one experiment per window size, from 1 to 128, and plots the median
latency against the throughput (`plot.png` in the sweep's folder).

### Options

| Option | Default | Description |
|---|:---:|---|
| `-c`, `-p`, `-a`, `-l` | 2, 2, 3, 2 | Number of clients, proposers, acceptors, learners |
| `-n` | 100 | Requests per client |
| `-w` | 1 | Window: outstanding requests per client |
| `--value-size` | 64 | Bytes per request |
| `--opt NAME` | – | `2b-to-learners`, `phase1-ahead` or `batching` (repeatable) |
| `--delay`, `--jitter` | – | One-way delay and its variation, e.g. `5ms`, `1ms` |
| `--rate` | – | Bandwidth of each host's link, e.g. `10mbit` |
| `--loss`, `--duplicate` | – | Probability of losing or duplicating a message, e.g. `2%` |

To remove the VM: `python3 da.py delete`.

## Repository structure

```
.
├── src/                  The protocol
│   ├── client.py         request submission and retransmission
│   ├── proposer.py       leader election, Phase 1/2, batching, catch-up
│   ├── acceptor.py       promises, votes, Phase 1 for all instances
│   └── learner.py        ordered, exactly-once delivery; gap detection
├── tests/                Unit, system and stress tests
├── docs/
│   ├── paper.tex / .pdf  Paper (IEEE conference format)
│   ├── slides.tex / .pdf Presentation
│   └── figures/          Evaluation plots
├── framework/            Process base classes and UDP messaging  ┐
├── scripts/              Network emulation, runs, sweeps, tests  ├ course-provided
└── da.py                 VM launcher                             ┘
```

## Design highlights

- **Rounds without negative acknowledgements.** A round is a pair
  `[k, proposer_id]`, compared lexicographically, so two proposers never share
  a round. A proposer that gets no majority within a randomized timeout
  (50–100 ms) retries with a higher round.
- **Quorums acted on exactly once.** Replies are de-duplicated per sender, and
  the leader acts when the count *reaches* a majority. A late reply therefore
  can never trigger a second, possibly different, proposal in the same round.
- **No request is decided twice.** The leader runs one instance at a time and
  builds the value of instance *k* only after it knows every decision below
  *k* and has removed those requests from its queue. Late duplicates of
  decided requests are ignored.
- **Batching without waiting.** When an instance is decided, the next one
  takes every request that arrived in the meantime. A lone request is proposed
  immediately, so batching adds no latency at low load.
- **Phase 1 ahead, with bounded replies.** One Phase 1 covers all future
  instances. Each acceptor's report must fit in one packet, so it states up
  to which instance it is complete, and the leader runs Phase 1 again beyond
  that point instead of assuming nothing was accepted there.
- **Safety independent of the leader oracle.** If two proposers believe they
  lead, each instance is still a full Synod: they only cause retries, never
  conflicting decisions.
- **Loss recovery only repeats existing information.** Retransmitted requests
  and re-sent decisions restore liveness without touching the safety
  argument. A learner checks every 100 ms whether it is stuck and pulls what
  it misses. Gaps in the sequence are filled by re-proposing the reported
  value, or an empty batch if none exists.

## Findings from stress testing

Three defects passed the standard tests and appeared only in longer runs or
with larger values:

1. **Fragmented messages lost in bursts.** Messages above one packet were
   fragmented, and bursts of fragments overflowed the VM kernel's input queue
   (1000 packets). Batches are therefore capped at one packet, at a cost in
   peak throughput.
2. **Oversized Phase 1 replies.** A leader starting Phase 1 from an old
   instance could receive a reply larger than a UDP datagram. This led to the
   bounded, self-describing reports described above.
3. **A recovery time near the bound.** A first loss-recovery design, without
   catch-up among proposers, passed every standard test but stalled for up to
   0.91 s in long runs, against a 1 s bound. Proposer-to-proposer catch-up
   brought this down to 0.55 s.

## Limitations and future work

- **Fixed timeouts.** The retry timeout is tuned for the test network. With
  50 ms per hop, every attempt times out before the replies arrive. An
  adaptive timeout (exponential back-off, or one derived from the measured
  round-trip time) would restore progress. Safety is unaffected.
- **One instance at a time.** Throughput is bounded by the round-trip time and
  the batch size. Pipelining several instances would lift this.
- **No negative acknowledgements.** A new leader with a low round climbs one
  round per timeout. Reporting the highest round seen would speed up recovery.
- **Unbounded state.** Old instances are never garbage-collected. Checkpointing
  the log would bound memory.

The [paper](docs/paper.pdf) discusses these limitations in detail, together
with a rare residual loss scenario.

## References

1. L. Lamport, "The part-time parliament," *ACM TOCS*, 16(2), 1998.
2. L. Lamport, "Paxos made simple," *ACM SIGACT News*, 32(4), 2001.
3. T. D. Chandra, V. Hadzilacos, S. Toueg, "The weakest failure detector for
   solving consensus," *J. ACM*, 43(4), 1996.
4. T. D. Chandra, R. Griesemer, J. Redstone, "Paxos made live: An engineering
   perspective," *PODC*, 2007.
5. X. Défago, A. Schiper, P. Urbán, "Total order broadcast and multicast
   algorithms: Taxonomy and survey," *ACM Computing Surveys*, 36(4), 2004.

## Acknowledgments

Developed as the course project of *Distributed Algorithms* at the Università
della Svizzera italiana (USI), Autumn 2026. The course staff provided the
process framework (`framework/`), the network emulation and test harness
(`scripts/`) and the VM launcher (`da.py`). The protocol (`src/`), the tests
in `tests/`, the paper and the slides are original work.

**Author:** Mohammad Javad Amin · [github.com/mj-amin-ece](https://github.com/mj-amin-ece)
