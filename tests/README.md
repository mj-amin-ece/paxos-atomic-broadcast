# Tests

Two kinds of tests complement the standard suite in `scripts/test.py`.

## Unit and system tests (on your machine, no VM)

Each script starts the real processes of `src/` on localhost and plays the
missing roles by hand, so it can send exactly the messages a case needs (late,
duplicated, out of order) and check the replies. The prefix is the milestone
that introduced the behavior under test.

```bash
python3 tests/m2_acceptor.py         # MultiPaxos acceptor: promises and votes over several instances
python3 tests/m2_learner.py          # MultiPaxos learner: decisions out of order and duplicated
python3 tests/m2_system.py           # the whole system, 3 cases
python3 tests/m3_election.py         # leader election: who sends 1As, and who takes over
python3 tests/m4_learner_2b.py       # 2b-to-learners: how the learner counts 2Bs
python3 tests/m4_acceptor_p1.py      # phase1-ahead: the acceptor's promise for all instances
python3 tests/m5_proposer_horizon.py # phase1-ahead: a new Phase 1 beyond a truncated report
python3 tests/m6_bonus.py            # loss recovery: catch-up, client resend, a hole filled
```

`m2_system.py` runs with optimizations too:
`OPTS="batching phase1-ahead" python3 tests/m2_system.py`.
To test another copy of the code, set `SRC`, e.g.
`SRC=/path/to/src python3 tests/m6_bonus.py`.

## Stress tests (in the VM)

`vm_stress.py` uses the machinery of `scripts/test.py` with harder settings:
5% message loss, long runs, leader crashes and pauses with every combination of
optimizations, and a late learner with optimizations and with loss (17 tests).

```bash
python3 da.py run python3 tests/vm_stress.py        # all of them
python3 da.py run python3 tests/vm_stress.py loss   # only those whose name contains "loss"
```
