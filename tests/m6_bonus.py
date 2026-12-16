"""Local checks of the bonus mechanisms (lost messages, late learner), without the VM.
Each part starts one real process on localhost; we play the others by hand.

  1. learner:  a DECISION is "lost" -> it asks with CATCHUP -> it learns from the answer
  2. proposer: it answers a CATCHUP from its log, only what it knows, in the asked range
  3. client:   a REQUEST is "lost" -> it sends it again; not any more once it is learned
  4. proposer: it missed a DECISION -> it asks the other proposers with CATCHUP
  5. leader:   a hole in the sequence, empty queue -> it decides the empty list there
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
from client import Client  # noqa: E402
from learner import Learner  # noqa: E402
from proposer import Proposer  # noqa: E402

H = "127.0.0.1"
ok = []


def check(name, cond, extra=""):
    ok.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


def start(n):
    def run():
        try:
            n.run()
        except Exception:
            print(f"  CRASH in {n.name}:")
            traceback.print_exc(file=sys.stdout)
    threading.Thread(target=run, daemon=True).start()
    return n


def sock(port, timeout=0.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((H, port))
    s.settimeout(timeout)
    return s


def recv_type(s, kind, within=1.0):  # the next message of this type on s, or None
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            m = json.loads(s.recvfrom(65536)[0])
        except socket.timeout:
            continue
        if m["type"] == kind:
            return m
    return None


def send(s, port, msg):
    s.sendto(json.dumps(msg).encode(), (H, port))


def config(base, opts=()):
    return {"processes": {"clients": {"1": [H, base + 21]}, "learners": {"1": [H, base + 31]},
                          "proposers": {"1": [H, base + 11], "2": [H, base + 12]},
                          "acceptors": {str(i): [H, base + i] for i in (1, 2, 3)}},
            "opts": list(opts), "logs": tempfile.mkdtemp(), "values": 3, "window": 1, "value_size": 4}


def req(c, s):
    return {"id": [c, s], "value": "xxxx"}


def dec(inst, batch):
    return {"type": "DECISION", "Sender": 1, "inst": inst, "batch": batch}


# ---------------------------------------------------------------- 1. learner
print("=== 1. learner: a lost DECISION")
c = config(48800)
p1 = sock(48811)
p2 = sock(48812)
learner = start(Learner(c, 1))
m = recv_type(p1, "CATCHUP")
check("a learner that learned nothing asks from instance 0, open-ended",
      m and m["from"] == 0 and m["to"] is None, m)
send(p1, 48831, dec(1, [req(2, 0)]))  # instance 0 is "lost": only instance 1 arrives
time.sleep(0.05)
check("instance 1 waits: nothing learned", open(learner.out.name).read() == "")
m = None
for _ in range(6):  # skip a CATCHUP that was sent before instance 1 arrived
    m = recv_type(p1, "CATCHUP")
    if m and m["to"] is not None:
        break
check("with a gap it asks exactly for the missing instances: from 0 to 0",
      m and m["from"] == 0 and m["to"] == 0, m)
check("it asks all the proposers", recv_type(p2, "CATCHUP") is not None)
send(p1, 48831, dec(0, [req(1, 0)]))  # the answer
time.sleep(0.05)
out = open(learner.out.name).read().splitlines()
check("after the answer it learns instance 0, then instance 1", out == ["1 0", "2 0"], out)

# ---------------------------------------------------------------- 2. proposer answers
print("=== 2. proposer: answering a CATCHUP")
c = config(48900)
p2 = sock(48912)
me = sock(48931)  # we play a learner
prop = start(Proposer(c, 1))
send(p2, 48911, {"type": "Heartbeat", "Sender": 2})
for i in (0, 1, 3):  # the proposer learns instances 0, 1 and 3 (not 2)
    send(p2, 48911, dec(i, [req(1, i)]))
time.sleep(0.1)
send(me, 48911, {"type": "CATCHUP", "Sender": "learner1", "from": 0, "to": None})
got = sorted(m["inst"] for m in [recv_type(me, "DECISION", 0.3) for _ in range(4)] if m)
check("it answers with the instances it knows (0, 1, 3), not instance 2", got == [0, 1, 3], got)
send(me, 48911, {"type": "CATCHUP", "Sender": "learner1", "from": 1, "to": 1})
got = [(m["inst"], m["batch"]) for m in [recv_type(me, "DECISION", 0.3) for _ in range(2)] if m]
check("'from 1 to 1' gets instance 1 only, with its value", got == [(1, [req(1, 1)])], got)
send(me, 48911, {"type": "CATCHUP", "Sender": "learner1", "from": 2, "to": 2})
check("an instance it does not know: no answer", recv_type(me, "DECISION", 0.3) is None)

# ---------------------------------------------------------------- 4. proposer asks
print("=== 4. proposer: it missed a DECISION itself")
m = recv_type(p2, "CATCHUP", 0.5)
check("it knows instance 3 but not instance 2: it asks the proposers from 2 to 3",
      m and m["from"] == 2 and m["to"] == 3, m)
send(p2, 48911, dec(2, [req(1, 2)]))
time.sleep(0.15)
check("after the answer it is up to date (instance 4)", prop.inst == 4, prop.inst)
while recv_type(p2, "CATCHUP", 0.2):  # empty what was already on its way
    pass
check("and it stops asking", recv_type(p2, "CATCHUP", 0.3) is None)

# ---------------------------------------------------------------- 3. client
print("=== 3. client: a lost REQUEST")
c = config(49000)
p1 = sock(49011)
p2 = sock(49012)
client = start(Client(c, 1))
m = recv_type(p1, "REQUEST")
check("the client sends its first request", m and m["id"] == [1, 0], m)
m = recv_type(p1, "REQUEST", 0.6)
check("no decision comes: it sends the same request again", m and m["id"] == [1, 0], m)
send(p1, 49021, dec(0, [req(1, 0)]))
m = recv_type(p1, "REQUEST")
check("once it is learned, the client sends the next request", m and m["id"] == [1, 1], m)
later = [recv_type(p1, "REQUEST", 0.3) for _ in range(2)]
check("and it never sends the learned request again",
      all(x is None or x["id"] != [1, 0] for x in later), later)

# ---------------------------------------------------------------- 5. leader fills a hole
print("=== 5. leader: a hole in the sequence, with an empty queue")
c = config(49100)
acc = {i: sock(49100 + i) for i in (1, 2, 3)}
lrn = sock(49131)
p2 = sock(49112)  # proposer 2 stays silent: proposer 1 leads
prop = start(Proposer(c, 1))
send(p2, 49111, dec(1, [req(1, 0)]))  # instance 1 is decided, instance 0 is unknown
m = recv_type(acc[1], "1A", 1.0)
check("the leader starts instance 0 without any request", m and m["inst"] == 0, m)
if m:
    for i in (1, 2):
        send(acc[i], 49111, {"type": "1B", "Sender": i, "inst": 0, "rnd": m["c_rnd"],
                             "v_rnd": [0, 0], "v_val": None})
    a = recv_type(acc[1], "2A", 1.0)
    check("nothing was accepted there: it proposes the empty list", a and a["inst"] == 0 and a["c_val"] == [], a)
    if a:
        for i in (1, 2):
            send(acc[i], 49111, {"type": "2B", "Sender": i, "inst": 0, "v_rnd": a["c_rnd"], "v_val": []})
        d = recv_type(lrn, "DECISION", 1.0)
        check("the learners get the decision of instance 0: an empty batch",
              d and d["inst"] == 0 and d["batch"] == [], d)
        time.sleep(0.1)
        check("the leader is then past both instances and starts nothing more",
              prop.inst == 2 and recv_type(acc[1], "1A", 0.4) is None, prop.inst)

print(f"{sum(ok)}/{len(ok)} passed")
