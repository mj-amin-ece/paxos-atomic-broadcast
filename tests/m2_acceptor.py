"""Local check of src/acceptor.py with instances (MultiPaxos), without the VM:
one acceptor on localhost; we play the proposer and send 1As and 2As for
several instances, then compare the replies with Paxos, instance by instance."""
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

A = ("127.0.0.1", 47601)  # the acceptor
P = ("127.0.0.1", 47602)  # us, playing the proposer
config = {"processes": {"clients": {}, "learners": {},
                        "proposers": {"1": list(P)}, "acceptors": {"1": list(A)}},
          "opts": [], "logs": "/tmp"}


def run(n):
    try:
        n.run()
    except Exception:
        print("  CRASH in the acceptor:")
        traceback.print_exc(file=sys.stdout)


threading.Thread(target=run, args=(Acceptor(config, 1),), daemon=True).start()
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(P)
s.settimeout(0.3)


def send(msg):
    s.sendto(json.dumps(msg).encode(), A)
    try:
        return json.loads(s.recvfrom(65536)[0])
    except socket.timeout:
        return None


V = {"id": [1, 0], "value": "xxxx"}
W = {"id": [2, 0], "value": "yyyy"}


def p1(i, rnd, v_rnd=(0, 0), v_val=None):  # the 1B we expect
    return {"type": "1B", "Sender": 1, "inst": i, "rnd": rnd, "v_rnd": list(v_rnd), "v_val": v_val}


def p2(i, rnd, val):  # the 2B we expect
    return {"type": "2B", "Sender": 1, "inst": i, "v_rnd": rnd, "v_val": val}


steps = [
    ("inst 0: 1A [1,1] -> promise", {"type": "1A", "Sender": 1, "inst": 0, "c_rnd": [1, 1]}, p1(0, [1, 1])),
    ("inst 5: 1A [1,1], a new instance -> promise", {"type": "1A", "Sender": 1, "inst": 5, "c_rnd": [1, 1]}, p1(5, [1, 1])),
    ("inst 0: 2A [1,1] V -> accept", {"type": "2A", "Sender": 1, "inst": 0, "c_rnd": [1, 1], "c_val": V}, p2(0, [1, 1], V)),
    ("inst 5: 1A [1,1] again (duplicate) -> ignore", {"type": "1A", "Sender": 1, "inst": 5, "c_rnd": [1, 1]}, None),
    ("inst 7: 2A [2,3] W, never seen -> accept", {"type": "2A", "Sender": 3, "inst": 7, "c_rnd": [2, 3], "c_val": W}, p2(7, [2, 3], W)),
    ("inst 0: 1A [2,2] -> promise, report V of inst 0", {"type": "1A", "Sender": 2, "inst": 0, "c_rnd": [2, 2]}, p1(0, [2, 2], [1, 1], V)),
    ("inst 5: 1A [1,2] -> promise, nothing accepted in inst 5", {"type": "1A", "Sender": 2, "inst": 5, "c_rnd": [1, 2]}, p1(5, [1, 2])),
    ("inst 0: 2A [1,1] again -> ignore (promised [2,2])", {"type": "2A", "Sender": 1, "inst": 0, "c_rnd": [1, 1], "c_val": W}, None),
    ("inst 5: 2A [1,2] W -> accept (inst 0's promise doesn't matter)", {"type": "2A", "Sender": 2, "inst": 5, "c_rnd": [1, 2], "c_val": W}, p2(5, [1, 2], W)),
]
ok = 0
for name, msg, want in steps:
    got = send(msg)
    passed = got == want
    ok += passed
    print(f"{'PASS' if passed else 'FAIL'}  {name}")
    if not passed:
        print(f"      expected {want}\n      got      {got}")
print(f"{ok}/{len(steps)} passed")
