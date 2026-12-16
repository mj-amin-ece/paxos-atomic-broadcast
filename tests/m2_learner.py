"""Local check of src/learner.py with instances (MultiPaxos), without the VM:
the real learner on localhost; we play the proposers and send DECISIONs out of
order and duplicated, and read the learner's .out file after each one."""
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
from learner import Learner  # noqa: E402

L = ("127.0.0.1", 47701)  # the learner
P = ("127.0.0.1", 47702)  # us, playing the proposers
config = {"processes": {"clients": {}, "learners": {"1": list(L)},
                        "proposers": {"1": list(P)}, "acceptors": {}},
          "opts": [], "logs": tempfile.mkdtemp()}
learner = Learner(config, 1)


def run():
    try:
        learner.run()
    except Exception:
        print("  CRASH in the learner:")
        traceback.print_exc(file=sys.stdout)


threading.Thread(target=run, daemon=True).start()
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(P)


def decision(inst, c, seq):
    return {"type": "DECISION", "Sender": 1, "inst": inst, "batch": [{"id": [c, seq], "value": "xxxx"}]}


steps = [  # (what we send, the whole .out file we expect after it)
    ("inst 1 = [2,0] arrives first: wait for inst 0", decision(1, 2, 0), []),
    ("inst 0 = [1,0]: learn inst 0, then inst 1", decision(0, 1, 0), ["1 0", "2 0"]),
    ("inst 0 again (duplicate): ignore", decision(0, 1, 0), ["1 0", "2 0"]),
    ("inst 3 = [1,1]: wait for inst 2", decision(3, 1, 1), ["1 0", "2 0"]),
    ("inst 2 = [1,0], already learned: skip it, then learn inst 3", decision(2, 1, 0), ["1 0", "2 0", "1 1"]),
    ("inst 4 = [2,1]: learn", decision(4, 2, 1), ["1 0", "2 0", "1 1", "2 1"]),
]
ok = 0
for name, msg, want in steps:
    s.sendto(json.dumps(msg).encode(), L)
    time.sleep(0.05)
    got = open(learner.out.name).read().splitlines()
    passed = got == want
    ok += passed
    print(f"{'PASS' if passed else 'FAIL'}  {name}")
    if not passed:
        print(f"      expected .out {want}\n      got      .out {got}")
print(f"{ok}/{len(steps)} passed")
