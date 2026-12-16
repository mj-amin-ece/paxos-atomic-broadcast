"""Local check of the proposer with --opt phase1-ahead when the acceptors' Phase 1
reports had to stop early ("upto"), without the VM: the real proposer on localhost;
we play 3 acceptors and a client. Beyond the instance up to which the reports are
complete, the proposer must run a new Phase 1 instead of sending a 2A."""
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
from proposer import Proposer  # noqa: E402

H = "127.0.0.1"
PORT = 48711
config = {"processes": {"clients": {}, "learners": {}, "proposers": {"1": [H, PORT]},
                        "acceptors": {str(i): [H, 48700 + i] for i in (1, 2, 3)}},
          "opts": ["phase1-ahead"], "logs": tempfile.mkdtemp()}
socks = {}
for i in (1, 2, 3):
    socks[i] = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    socks[i].bind((H, 48700 + i))
    socks[i].settimeout(0.3)
p = Proposer(config, 1)


def run():
    try:
        p.run()
    except Exception:
        print("  CRASH in the proposer:")
        traceback.print_exc(file=sys.stdout)


threading.Thread(target=run, daemon=True).start()
ok = []


def check(name, cond, extra=""):
    ok.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


def recv(i):  # the next message acceptor i receives from the proposer
    try:
        return json.loads(socks[i].recvfrom(65536)[0])
    except socket.timeout:
        return None


def to_proposer(i, msg):
    socks[i].sendto(json.dumps(msg).encode(), (H, PORT))


X = [{"id": [9, 0], "value": "x"}]  # a value accepted before, in instance 0
Y = [{"id": [9, 1], "value": "y"}]  # a value accepted before, in instance 1

# The proposer leads at once (it is alone) and runs Phase 1 ahead, from instance 0.
m = [recv(i) for i in (1, 2, 3)]
check("the leader sends a 1A_all from instance 0", all(x and x["type"] == "1A_all" and x["inst"] == 0 for x in m), m)
rnd = m[0]["c_rnd"]
# Acceptor 1 reports instance 0 only, and says it stopped there (upto 0); acceptor 2 is complete.
to_proposer(1, {"type": "1B_all", "Sender": 1, "inst": 0, "rnd": rnd, "accepted": [[0, [0, 2], X]], "upto": 0})
to_proposer(2, {"type": "1B_all", "Sender": 2, "inst": 0, "rnd": rnd, "accepted": [[0, [0, 2], X], [1, [0, 2], Y]], "upto": None})
m = [recv(i) for i in (1, 2, 3)]
check("instance 0 is within the reports: a 2A for instance 0 with the adopted value X",
      all(x and x["type"] == "2A" and x["inst"] == 0 and x["c_val"] == X and x["c_rnd"] == rnd for x in m), m)
check("the reports are complete only up to instance 0", p.horizon == 0, p.horizon)
for i in (1, 2):
    to_proposer(i, {"type": "2B", "Sender": i, "inst": 0, "v_rnd": rnd, "v_val": X})
# Instance 0 is decided. Instance 1 is beyond the horizon: a new Phase 1, not a 2A
# (even though acceptor 2 reported a value for instance 1).
m = [recv(i) for i in (1, 2, 3)]
check("instance 1 is beyond the reports: a new 1A_all from instance 1, with a higher round",
      all(x and x["type"] == "1A_all" and x["inst"] == 1 and x["c_rnd"] > rnd for x in m), m)
rnd2 = m[0]["c_rnd"]
for i in (1, 2):
    to_proposer(i, {"type": "1B_all", "Sender": i, "inst": 1, "rnd": rnd2, "accepted": [[1, [0, 2], Y]], "upto": None})
m = [recv(i) for i in (1, 2, 3)]
check("after the new Phase 1: a 2A for instance 1 with the adopted value Y",
      all(x and x["type"] == "2A" and x["inst"] == 1 and x["c_val"] == Y and x["c_rnd"] == rnd2 for x in m), m)
check("the new reports are complete", p.horizon is None, p.horizon)
print(f"{sum(ok)}/{len(ok)} passed")
