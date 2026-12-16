"""Local check of leader election (Milestone 3), without the VM: 3 acceptors, up
to 3 proposers and the real learner on localhost. We record which proposers send
1As, to see that only the leader proposes and that the next one takes over.

  all alive:    proposers 1, 2, 3 run          -> only proposer 1 sends 1As
  1 is dead:    proposer 1 never starts        -> only proposer 2 sends 1As
  1 freezes:    proposer 1 stops in mid-run    -> proposer 2 takes over, 3 stays quiet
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
senders = {}  # case -> the proposer ids seen in 1As
real_recv = Acceptor.recv


def recv(self, timeout=None):  # records who sends the 1As
    msg, addr = real_recv(self, timeout)
    if msg is not None and msg["type"] == "1A":
        senders[self.case].add(msg["Sender"])
    return msg, addr


Acceptor.recv = recv


def start(n):
    def run():
        try:
            n.run()
        except Exception:
            print(f"  CRASH in {n.name}:")
            traceback.print_exc(file=sys.stdout)
    threading.Thread(target=run, daemon=True).start()
    return n


def freeze(p):  # the proposer stops at its next recv, like a crashed or paused process
    def blocked(timeout=None):
        time.sleep(3600)
    p.recv = blocked


def case(name, base, running, want, freeze_first=False):
    print(f"=== {name}")
    senders[name] = set()
    config = {"processes": {"clients": {"1": [H, base + 21]}, "learners": {"1": [H, base + 31]},
                            "proposers": {str(p): [H, base + 10 + p] for p in (1, 2, 3)},
                            "acceptors": {str(i): [H, base + i] for i in (1, 2, 3)}},
              "opts": [], "logs": tempfile.mkdtemp()}
    for i in (1, 2, 3):
        a = Acceptor(config, i)
        a.case = name
        start(a)
    proposers = {p: start(Proposer(config, p)) for p in running}
    learner = start(Learner(config, 1))
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.bind((H, base + 21))

    def send(reqs):
        for c, s in reqs:
            req = {"type": "REQUEST", "id": [c, s], "value": "xxxx"}
            for p in (1, 2, 3):
                client.sendto(json.dumps(req).encode(), (H, base + 10 + p))

    sent = [(1, s) for s in range(3)]
    send(sent)
    time.sleep(1.0)
    if freeze_first:
        freeze(proposers[1])
        time.sleep(0.1)
        more = [(2, s) for s in range(3)]
        send(more)
        sent += more
        time.sleep(1.5)
    learned = [tuple(map(int, line.split())) for line in open(learner.out.name).read().splitlines()]
    print(f"  proposers that sent 1As: {sorted(senders[name])}  (expected {want})")
    print(f"  learner1.out: {len(learned)} of {len(sent)} requests")
    ok = sorted(senders[name]) == want and sorted(learned) == sorted(sent)
    print(f"  {'PASS' if ok else 'FAIL'}")


case("all alive", 48100, running=(1, 2, 3), want=[1])
case("1 is dead from the start", 48200, running=(2, 3), want=[2])
case("1 freezes in mid-run", 48300, running=(1, 2, 3), want=[1, 2], freeze_first=True)
