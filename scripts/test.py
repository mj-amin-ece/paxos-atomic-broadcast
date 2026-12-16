"""The test suite (as root): runs the tests of a milestone on the simulated
network, and checks what the learners learned (see check.py).

  test.py MILESTONE [-k TEST]...   the milestone's tests, or only some of them
  test.py -k TEST [-k TEST]...     these tests only

Tests that share a network run on one, checked once, like a sweep. Each test
goes to a subfolder of logs/<date>_<time>_tests[_MILESTONE]/, like a run.py
folder; results in tests.json.
"""
import argparse
import json
import os
import shutil
import sys
import time

from check import NAMES, check
from run import LOGS, arg_parser, die, experiment, net_down, network_up, prepare, run_folder, say
from sweep import drain

MILESTONES = ("synod", "multipaxos", "election", "opt-checkpoint", "opt-final", "bonus")
NETS = {
    "faults": ["--delay", "5ms", "--jitter", "2ms", "--duplicate", "1%"],
    "lossy": ["--delay", "5ms", "--jitter", "2ms", "--duplicate", "1%", "--loss", "2%"],
    "plain": ["--delay", "5ms"],  # no jitter, for the latency in d
}
GRACE = 1  # seconds after the end, for values learned late (e.g. twice)
RECOVERY = 1  # seconds: after a kill or pause, the learners never go longer without learning

SYNOD = ["-c", "3", "-n", "1"]
ORDER = ["-c", "2", "-p", "2", "-n", "200", "-w", "8"]
THREE_P = ["-c", "2", "-p", "3", "-n", "200", "-w", "8"]
HOPS = ["-c", "1", "-n", "100", "-w", "1"]


def kill(name, at):
    return {"do": "kill", "name": name, "at": at}


LEADER_CRASH = [kill("proposer1", 0.25), kill("proposer2", 0.6)]

# name: (network, run.py options, events, checks, first milestone, last milestone)
# A hops test also checks the median latency, in multiples of d (H), and a test
# with a kill or a pause how long the learners went without learning (R).
TESTS = {
    "synod": ("faults", SYNOD + ["-p", "1"], [], "VUAS", "synod", "synod"),
    "synod-compete": ("faults", SYNOD + ["-p", "3"], [], "VUAS", "synod", "synod"),
    "order": ("faults", ORDER, [], "VUAL", "multipaxos", None),
    "order-large": ("faults", ["-c", "4", "-p", "3", "-a", "5", "-l", "3", "-n", "100", "-w", "8"],
                    [], "VUAL", "multipaxos", None),
    "acceptor-crash": ("faults", ORDER, [kill("acceptor3", 0.3)], "VUAL", "multipaxos", None),
    "proposer-crash": ("faults", THREE_P, [kill("proposer1", 0.3)], "VUAL", "multipaxos", None),
    "leader-crash": ("faults", THREE_P, LEADER_CRASH, "VUAL", "election", None),
    "leader-pause": ("faults", THREE_P, [{"do": "pause", "name": "proposer1", "at": 0.3, "secs": 2}],
                     "VUAL", "election", None),
}
HOPS_MAX = {}  # hops test -> highest median latency, in d
for short, opts, first in (("2b", ["2b-to-learners"], "opt-checkpoint"),
                           ("p1", ["phase1-ahead"], "opt-checkpoint"),
                           ("batch", ["batching"], "opt-final"),
                           ("all", ["2b-to-learners", "phase1-ahead", "batching"], "opt-final")):
    flags = [x for o in opts for x in ("--opt", o)]
    TESTS[f"opt-{short}"] = ("faults", ORDER + flags, [], "VUAL", first, None)
    TESTS[f"opt-{short}-crash"] = ("faults", THREE_P + flags, LEADER_CRASH, "VUAL", first, None)
for short, opts, hops, first in (("basic", [], 6, "opt-checkpoint"),
                                 ("2b", ["2b-to-learners"], 5, "opt-checkpoint"),
                                 ("p1", ["phase1-ahead"], 4, "opt-checkpoint"),
                                 ("all", ["2b-to-learners", "phase1-ahead", "batching"], 3, "opt-final")):
    TESTS[f"hops-{short}"] = ("plain", HOPS + [x for o in opts for x in ("--opt", o)], [],
                              "VUAL", first, None)
    HOPS_MAX[f"hops-{short}"] = hops + 0.5
TESTS["loss"] = ("lossy", ORDER, [], "VUAL", "bonus", None)
TESTS["loss-crash"] = ("lossy", THREE_P + [x for o in ("2b-to-learners", "phase1-ahead", "batching")
                                            for x in ("--opt", o)],
                       LEADER_CRASH, "VUAL", "bonus", None)
TESTS["late-learner"] = ("faults", ORDER, [{"do": "start", "name": "learner2", "at": 0.5}],
                         "VUAL", "bonus", None)


def required(milestone):
    m = MILESTONES.index(milestone)
    return [t for t, (_, _, _, _, first, last) in TESTS.items()
            if MILESTONES.index(first) <= m <= MILESTONES.index(last or MILESTONES[-1])]


def matrix():
    lines = [f"{'':<16}" + " ".join(MILESTONES)]
    for t in TESTS:
        lines.append(f"{t:<16}" + " ".join(f"{'x' if t in required(m) else '':^{len(m)}}"
                                           for m in MILESTONES))
    return "\n".join(lines)


def run_test(name, net, net_args, out):
    """One test in its subfolder of out: returns its result."""
    _, opts, events, checks, _, _ = TESTS[name]
    a = arg_parser().parse_args(opts + net_args)
    counts = prepare(a)
    sub = os.path.join(out, name)
    os.makedirs(sub)
    shutil.copy(os.path.join(out, f"netcheck-{TESTS[name][0]}.json"), os.path.join(sub, "netcheck.json"))
    expect = 1 if "S" in checks else None
    experiment(a, counts, net, sub, events=events, expect=expect, grace=GRACE, quiet=True)
    with open(os.path.join(sub, "summary.json")) as f:
        s = json.load(f)
    killed = [e["name"] for e in events if e["do"] == "kill"]
    res = {"test": name, "stop": s["stop"], "checks": check(sub, checks, exclude=killed)}
    if name in HOPS_MAX:
        d = (s.get("baseline") or {}).get("one_way_ms")
        hops = s["latency_ms"]["median"] / d if s.get("latency_ms") and d else None
        res["hops"] = hops
        res["checks"]["H"] = (None if hops is not None and hops <= HOPS_MAX[name] else
                              f"median latency {'-' if hops is None else f'{hops:.2f}'} d, "
                              f"at most {HOPS_MAX[name]:g} d")
    if any(e["do"] in ("kill", "pause") for e in events):
        stall = s.get("stall_s")
        res["stall"] = stall
        res["checks"]["R"] = (None if stall is not None and stall <= RECOVERY else
                              f"{'-' if stall is None else f'{stall:.2f}'} s without learning "
                              f"after a fault, at most {RECOVERY:g} s")
    res["passed"] = all(m is None for m in res["checks"].values())
    return res


def why(r):
    """The failed checks, and the first one's first violation."""
    failed = [c for c, m in r["checks"].items() if m]
    if not failed:
        if r.get("hops"):
            return f"median latency {r['hops']:.2f} d"
        if r.get("stall") is not None:
            return f"longest stall after a fault {r['stall']:.2f} s"
        return ""
    c = failed[0]
    why = f"{''.join(failed)}  {NAMES.get(c) or {'H': 'hops', 'R': 'recovery'}[c]}: {r['checks'][c]}"
    return why if r["stop"] == "done" else f"{why} (stopped: {r['stop']})"


def main():
    ap = argparse.ArgumentParser(description="Run the tests of a milestone.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Tests of each milestone:\n\n" + matrix())
    ap.add_argument("milestone", nargs="?", choices=MILESTONES)
    ap.add_argument("-k", dest="tests", action="append", default=[], choices=TESTS,
                    metavar="TEST", help="run only this test (repeat for several)")
    a = ap.parse_args()
    if a.milestone is None and not a.tests:
        ap.print_help()
        sys.exit(2)
    tests = a.tests or required(a.milestone)
    if a.milestone and a.tests and set(a.tests) - set(required(a.milestone)):
        die(f"not a test of {a.milestone}: {' '.join(sorted(set(a.tests) - set(required(a.milestone))))}")

    folder = run_folder("tests" + (f"_{a.milestone}" if a.milestone else ""))
    out = os.path.join(LOGS, folder)
    results = []
    started = time.monotonic()
    nets = [n for n in NETS if any(TESTS[t][0] == n for t in tests)]
    try:
        for net_name in nets:
            group = [t for t in tests if TESTS[t][0] == net_name]
            # One network for the group, with hosts for its largest test.
            sizes = []
            for t in group:
                c = prepare(arg_parser().parse_args(TESTS[t][1]))
                sizes.append(sum(c.values()))
            na = arg_parser().parse_args(NETS[net_name])
            say(f"=== Network {net_name}: {' '.join(NETS[net_name])} ===")
            net = network_up(na, max(sizes), out, f"netcheck-{net_name}.json")
            try:
                for t in group:
                    say(f"=== Test {len(results) + 1}/{len(tests)}: {t} ===")
                    drain(net)
                    r = run_test(t, net, NETS[net_name], out)
                    results.append(r)
                    say(f"{'PASS' if r['passed'] else 'FAIL'} {t}  {why(r)}")
                    with open(os.path.join(out, "tests.json"), "w") as f:
                        json.dump({"milestone": a.milestone, "results": results}, f, indent=2)
            finally:
                net_down()
    except KeyboardInterrupt:
        say("tests interrupted")
    say("network down")

    passed = sum(r["passed"] for r in results)
    say(f"\nTests{' of ' + a.milestone if a.milestone else ''}: {len(results)} run "
        f"in {time.monotonic() - started:.0f} s")
    for r in results:
        say(f"  {'PASS' if r['passed'] else 'FAIL'}  {r['test']:<16} {why(r)}")
    for t in tests[len(results):]:
        say(f"  ----  {t:<16} not run")
    say(f"{passed}/{len(tests)} passed: tests in logs/{folder}/")
    sys.exit(0 if passed == len(tests) else 1)


if __name__ == "__main__":
    main()
