"""Stress tests for the VM, harder than the standard suite.
They use the test machinery of scripts/test.py with other settings:
more loss, longer runs, leader crashes and pauses with every setting of the flags,
a late learner with flags and with loss.

  python3 da.py run python3 tests/vm_stress.py           all of them
  python3 da.py run python3 tests/vm_stress.py loss      only those whose name contains "loss"
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import test as T  # noqa: E402

ALL = ["--opt", "2b-to-learners", "--opt", "phase1-ahead", "--opt", "batching"]
PAIRS = {"2b-p1": ["--opt", "2b-to-learners", "--opt", "phase1-ahead"],
         "2b-batch": ["--opt", "2b-to-learners", "--opt", "batching"],
         "p1-batch": ["--opt", "phase1-ahead", "--opt", "batching"]}
LONG = ["-c", "2", "-p", "3", "-n", "3000", "-w", "32"]
PAUSE = [{"do": "pause", "name": "proposer1", "at": 0.3, "secs": 2}]
LATE = [{"do": "start", "name": "learner2", "at": 0.5}]
T.NETS["lossy5"] = ["--delay", "5ms", "--jitter", "2ms", "--duplicate", "1%", "--loss", "5%"]

NEW = {
    # no loss: every pair of flags, with two leader crashes; a long pause with all flags
    **{f"pair-{k}-crash": ("faults", T.THREE_P + v, T.LEADER_CRASH, "VUAL") for k, v in PAIRS.items()},
    "pause-all": ("faults", T.THREE_P + ALL, PAUSE, "VUAL"),
    "pause-all-long": ("faults", LONG + ALL, PAUSE, "VUAL"),
    "late-all": ("faults", T.ORDER + ALL, LATE, "VUAL"),
    # 2% loss: leader crashes with no flag, each flag pair, a long run, a pause, a late learner
    "loss-crash-noflag": ("lossy", T.THREE_P, T.LEADER_CRASH, "VUAL"),
    **{f"loss-{k}-crash": ("lossy", T.THREE_P + v, T.LEADER_CRASH, "VUAL") for k, v in PAIRS.items()},
    "loss-all-long-crash": ("lossy", LONG + ALL, T.LEADER_CRASH, "VUAL"),
    "loss-noflag-long": ("lossy", ["-c", "2", "-p", "2", "-n", "1000", "-w", "8"], [], "VUAL"),
    "loss-pause-all": ("lossy", T.THREE_P + ALL, PAUSE, "VUAL"),
    "loss-late": ("lossy", T.ORDER, LATE, "VUAL"),
    "loss-late-all": ("lossy", T.ORDER + ALL, LATE, "VUAL"),
    # 5% loss
    "loss5": ("lossy5", T.ORDER, [], "VUAL"),
    "loss5-all-crash": ("lossy5", T.THREE_P + ALL, T.LEADER_CRASH, "VUAL"),
}
for name, (net, opts, events, checks) in NEW.items():
    T.TESTS[name] = (net, opts, events, checks, "bonus", None)

pick = [n for n in NEW if len(sys.argv) < 2 or any(a in n for a in sys.argv[1:])]
sys.argv = ["test.py"] + [x for n in pick for x in ("-k", n)]
T.main()
