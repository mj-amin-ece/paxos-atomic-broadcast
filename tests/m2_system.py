"""Local check of the whole MultiPaxos system (src/), without the VM: 3 acceptors,
1 or 2 proposers and the real learner on localhost. We play 2 clients that send
their requests at once to every proposer, then check what the learner learned:
every request exactly once (the order may be any, but it is the instance order).
Flags: put OPTS="batching phase1-ahead" (any of the three names) in front of the command.
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the project folder
sys.path[:0] = [ROOT, os.environ.get("SRC", os.path.join(ROOT, "src"))]
import framework.node as node  # noqa: E402

node.RCVBUF = 1 << 20  # macOS refuses the framework's 16 MB buffer; test only
from acceptor import Acceptor  # noqa: E402
from learner import Learner  # noqa: E402
from proposer import Proposer  # noqa: E402

H = "127.0.0.1"


def start(n):
    def run():
        try:
            n.run()
        except Exception:
            print(f"  CRASH in {n.name}:")
            traceback.print_exc(file=sys.stdout)
    threading.Thread(target=run, daemon=True).start()
    return n


def case(name, base, proposers, per_client, wait=1.5, late_duplicate=False):
    print(f"=== {name}")
    config = {"processes": {"clients": {"1": [H, base + 21]}, "learners": {"1": [H, base + 31]},
                            "proposers": {str(p): [H, base + 10 + p] for p in range(1, proposers + 1)},
                            "acceptors": {str(i): [H, base + i] for i in (1, 2, 3)}},
              "opts": os.environ.get("OPTS", "").split(), "logs": tempfile.mkdtemp()}
    acceptors = [start(Acceptor(config, i)) for i in (1, 2, 3)]
    try:
        for p in range(1, proposers + 1):
            start(Proposer(config, p))
    except Exception:
        print("  CRASH while creating a proposer:")
        traceback.print_exc(file=sys.stdout)
        return
    learner = start(Learner(config, 1))
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.bind((H, base + 21))
    sent = [(c, s) for c in (1, 2) for s in range(per_client)]
    for c, s in sent:  # like 2 clients with a window of per_client: all at once
        req = {"type": "REQUEST", "id": [c, s], "value": "xxxx"}
        for p in range(1, proposers + 1):
            client.sendto(json.dumps(req).encode(), (H, base + 10 + p))
    time.sleep(wait)
    if late_duplicate:  # a duplicate of [1, 0] arrives after [1, 0] was decided
        req = {"type": "REQUEST", "id": [1, 0], "value": "xxxx"}
        for p in range(1, proposers + 1):
            client.sendto(json.dumps(req).encode(), (H, base + 10 + p))
        time.sleep(0.5)
    out = open(learner.out.name).read().splitlines()
    learned = [tuple(map(int, line.split())) for line in out]
    print(f"  learner1.out ({len(out)} lines): {out}")
    for a in acceptors:
        print(f"  acceptor{a.id}: accepted in instances {sorted(a.v_val)}")
    missing = sorted(set(sent) - set(learned))
    twice = sorted({r for r in learned if learned.count(r) > 1})
    if not missing and not twice and len(learned) == len(sent):
        print(f"  PASS: all {len(sent)} requests learned, each exactly once")
    else:
        print(f"  FAIL: missing {missing}, learned twice {twice}")
    used = max(len(a.v_val) for a in acceptors)
    if "batching" in config["opts"]:  # several requests per instance: fewer instances than requests
        print(f"  {'PASS' if used < len(sent) else 'FAIL'}: batching, {used} instances used for {len(sent)} requests")
    elif late_duplicate:  # each request decided in one instance only: no instance wasted
        print(f"  {'PASS' if used == len(sent) else 'FAIL'}: {used} instances used for {len(sent)} requests")


case("1 proposer, 2 clients x 3 requests", 47800, proposers=1, per_client=3)
case("2 proposers, 2 clients x 3 requests", 47900, proposers=2, per_client=3)
case("2 proposers, then a late duplicate REQUEST of [1,0]", 48000, proposers=2, per_client=3,
     late_duplicate=True)
