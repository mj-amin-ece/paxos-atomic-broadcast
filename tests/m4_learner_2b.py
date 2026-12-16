"""Local check of the learner with --opt 2b-to-learners, without the VM: the real
learner on localhost; we play 3 acceptors and send it 2Bs. A value is decided only
when a majority of different acceptors accepted it in one instance and one round."""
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

L = ("127.0.0.1", 48401)  # the learner
A = ("127.0.0.1", 48402)  # us, playing the acceptors
config = {"processes": {"clients": {}, "learners": {"1": list(L)}, "proposers": {},
                        "acceptors": {str(i): list(A) for i in (1, 2, 3)}},
          "opts": ["2b-to-learners"], "logs": tempfile.mkdtemp()}
learner = Learner(config, 1)


def run():
    try:
        learner.run()
    except Exception:
        print("  CRASH in the learner:")
        traceback.print_exc(file=sys.stdout)


threading.Thread(target=run, daemon=True).start()
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(A)


def vote(acceptor, inst, rnd, c, seq):
    return {"type": "2B", "Sender": acceptor, "inst": inst, "v_rnd": rnd, "v_val": [{"id": [c, seq], "value": "xxxx"}]}


steps = [  # (what we send, the whole .out file we expect after it)
    ("inst 0, round [0,1]: acceptor 1 votes: not a majority", vote(1, 0, [0, 1], 1, 0), []),
    ("the same 2B again (duplicate): still one acceptor", vote(1, 0, [0, 1], 1, 0), []),
    ("inst 0, round [1,2]: acceptor 2 votes for another value in another round: no majority",
     vote(2, 0, [1, 2], 2, 0), []),
    ("inst 1, round [0,1]: acceptor 2 votes: another instance, no majority", vote(2, 1, [0, 1], 1, 1), []),
    ("inst 0, round [1,2]: acceptor 3 votes: a majority in round [1,2]: learn [2,0]",
     vote(3, 0, [1, 2], 2, 0), ["2 0"]),
    ("inst 1, round [0,1]: acceptor 3 votes: a majority: learn [1,1]", vote(3, 1, [0, 1], 1, 1), ["2 0", "1 1"]),
    ("inst 0, round [0,1]: acceptor 2 votes: already learned: ignore", vote(2, 0, [0, 1], 1, 0), ["2 0", "1 1"]),
    ("inst 3, 2 votes: a majority, but too early: wait for inst 2", vote(1, 3, [0, 1], 2, 1), ["2 0", "1 1"]),
    ("  (second vote for inst 3)", vote(2, 3, [0, 1], 2, 1), ["2 0", "1 1"]),
    ("inst 2, 1 vote: not yet", vote(1, 2, [0, 1], 1, 2), ["2 0", "1 1"]),
    ("inst 2, a majority: learn inst 2, then the waiting inst 3", vote(2, 2, [0, 1], 1, 2),
     ["2 0", "1 1", "1 2", "2 1"]),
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
