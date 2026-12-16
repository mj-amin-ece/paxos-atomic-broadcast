"""Local check of the acceptor for --opt phase1-ahead, without the VM: one acceptor
on localhost; we play the proposer. A 1A_all promises a round for every instance
from "inst" on, and its one 1B_all reports what was accepted in those instances."""
import json
import os
import socket
import sys
import threading
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the project folder
sys.path[:0] = [ROOT, os.environ.get("SRC", os.path.join(ROOT, "src"))]
import framework.node as node  # noqa: E402

node.RCVBUF = 1 << 20  # macOS refuses the framework's 16 MB buffer; test only
from acceptor import Acceptor  # noqa: E402

A = ("127.0.0.1", 48501)  # the acceptor
P = ("127.0.0.1", 48502)  # us, playing the proposer
config = {"processes": {"clients": {}, "learners": {},
                        "proposers": {"1": list(P)}, "acceptors": {"1": list(A)}},
          "opts": ["phase1-ahead"], "logs": "/tmp"}


def run(n):
    try:
        n.run()
    except Exception:
        print("  CRASH in the acceptor:")
        traceback.print_exc(file=sys.stdout)


acceptor = Acceptor(config, 1)
threading.Thread(target=run, args=(acceptor,), daemon=True).start()
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(P)
s.settimeout(0.3)


def send(msg):
    s.sendto(json.dumps(msg).encode(), A)
    try:
        got = json.loads(s.recvfrom(65536)[0])
    except socket.timeout:
        return None
    if "accepted" in got:
        got["accepted"] = sorted(got["accepted"])
    return got


V = {"id": [1, 0], "value": "xxxx"}
W = {"id": [2, 0], "value": "yyyy"}


def a1(frm, rnd):  # a 1A_all
    return {"type": "1A_all", "Sender": 1, "inst": frm, "c_rnd": rnd}


def b1(frm, rnd, accepted, upto=None):  # the 1B_all we expect
    return {"type": "1B_all", "Sender": 1, "inst": frm, "rnd": rnd, "accepted": accepted, "upto": upto}


def a2(i, rnd, val):  # a 2A
    return {"type": "2A", "Sender": 1, "inst": i, "c_rnd": rnd, "c_val": val}


def b2(i, rnd, val):  # the 2B we expect
    return {"type": "2B", "Sender": 1, "inst": i, "v_rnd": rnd, "v_val": val}


steps = [
    ("1A_all [0,1] from inst 0, nothing accepted: ONE reply, empty list", a1(0, [0, 1]), b1(0, [0, 1], [])),
    ("1A_all [0,1] again (duplicate): ignore", a1(0, [0, 1]), None),
    ("2A inst 0 [0,1] V: accept (no 1A for this instance)", a2(0, [0, 1], V), b2(0, [0, 1], V)),
    ("2A inst 1 [0,1] W: accept", a2(1, [0, 1], W), b2(1, [0, 1], W)),
    ("1A_all [0,2] from inst 1: promise, report only inst 1", a1(1, [0, 2]), b1(1, [0, 2], [[1, [0, 1], W]])),
    ("2A inst 5 [0,1], never seen, below the promise [0,2]: ignore", a2(5, [0, 1], V), None),
    ("2A inst 5 [0,2]: accept", a2(5, [0, 2], V), b2(5, [0, 2], V)),
    ("1A_all [0,1], below the promise [0,2]: ignore", a1(0, [0, 1]), None),
    ("1A_all [1,1] from inst 0: promise, report inst 0, 1 and 5 in one message", a1(0, [1, 1]),
     b1(0, [1, 1], [[0, [0, 1], V], [1, [0, 1], W], [5, [0, 2], V]])),
    ("SMALL report limit: 1A_all [2,1] from inst 0: only inst 0 and 1 fit; complete up to inst 4", a1(0, [2, 1]),
     b1(0, [2, 1], [[0, [0, 1], V], [1, [0, 1], W]], upto=4)),
    ("SMALL report limit: 1A_all [3,1] from inst 5: one instance always fits; complete", a1(5, [3, 1]),
     b1(5, [3, 1], [[5, [0, 2], V]])),
]
ok = 0
for name, msg, want in steps:
    if "SMALL" in name:
        acceptor.max_report = 100  # room for two of the three accepted values (about 46 bytes each)
    got = send(msg)
    passed = got == want
    ok += passed
    print(f"{'PASS' if passed else 'FAIL'}  {name}")
    if not passed:
        print(f"      expected {want}\n      got      {got}")
print(f"{ok}/{len(steps)} passed")
