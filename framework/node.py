"""Base classes of the processes: messaging, output of learned values, and
the clients' requests and measurements. Provided: do not modify.

Processes communicate by unicast UDP, one socket each. Every process has an
address (IP, port) listed in the run's config file, together with the
addresses of all the other processes, late ones too. Messages are dicts,
sent as JSON. UDP gives no guarantees: a message can be delayed, reordered,
duplicated or lost by the network, and a message sent to a process that is
not running (yet) is silently lost.
"""
import json
import os
import socket
import time

GROUPS = ("clients", "proposers", "acceptors", "learners")
RCVBUF = 16 * 1024 * 1024  # room for bursts: messages beyond it are dropped


def load_config(path):
    with open(path) as f:
        return json.load(f)


class Node:
    """A process: a role (set by the subclass) and an id (1, 2, ...)."""

    role = None

    def __init__(self, config, id):
        self.config = config
        self.id = id
        self.name = f"{self.role}{id}"
        # {"acceptors": {1: ("10.213.0.5", 5000), ...}, ...}
        self.addrs = {
            g: {int(i): tuple(a) for i, a in config["processes"][g].items()}
            for g in GROUPS
        }
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF)
        self.sock.bind(self.addrs[self.role + "s"][id])

    def run(self):
        raise NotImplementedError

    def count(self, group):
        """Number of processes in a group, e.g. count("acceptors")."""
        return len(self.addrs[group])

    def opt(self, name):
        """True if the optimization `name` is turned on for this run."""
        return name in self.config["opts"]

    def send_to(self, group, msg, id=None):
        """Send msg to every process of a group, or only to the one with this id.
        Clients are learners too: send_to("learners", ...) reaches them as well."""
        data = json.dumps(msg).encode()
        targets = dict(self.addrs[group])
        if group == "learners":
            targets.update({("c", i): a for i, a in self.addrs["clients"].items()})
        if id is not None:
            targets = {id: targets[id]}
        for addr in targets.values():
            self.sock.sendto(data, addr)

    def reply(self, addr, msg):
        """Send msg to the process at addr (e.g. the sender of a message)."""
        self.sock.sendto(json.dumps(msg).encode(), addr)

    def recv(self, timeout=None):
        """Wait for the next message: returns (msg, sender's addr).
        With a timeout (seconds), returns (None, None) if nothing arrives in time;
        a timeout of 0 or less does not wait (only a message already there)."""
        self.sock.settimeout(None if timeout is None else max(timeout, 0))
        try:
            data, addr = self.sock.recvfrom(65536)
        except (socket.timeout, BlockingIOError):  # BlockingIOError: timeout 0, nothing there
            return None, None
        return json.loads(data), addr


class LearnerBase(Node):
    """A learner calls learn() for each decided value, in order. learn() writes
    it to logs/<run>/<name>.out: one line per value, its request id `client_id seq`."""

    role = "learner"

    def __init__(self, config, id):
        super().__init__(config, id)
        path = os.path.join(config["logs"], f"{self.name}.out")
        self.out = open(path, "w", buffering=1)  # line by line: nothing lost if killed

    def learn(self, rid, value):
        self.out.write(f"{rid[0]} {rid[1]}\n")


class ClientBase(LearnerBase):
    """Submits `values` requests, with at most `window` of them waiting for a
    decision at any time. Each request has a unique id (client id, seq).

    A client is also a learner: it learns every decided value (its own and the
    other clients'), and a request is done when the client learns it. Then the
    next one is submitted. The subclass decides how: submit(rid, value).

    Latencies go to logs/<run>/<name>.lat (milliseconds, one per request, in seq
    order), and start/end times to logs/<run>/<name>.json.
    """

    role = "client"

    def __init__(self, config, id):
        super().__init__(config, id)
        self.values = config["values"]
        self.window = config["window"]
        self.payload = "x" * config["value_size"]
        self.next_seq = 0
        self.pending = {}  # rid -> value, for the requests waiting for a decision
        self.sent_at = {}  # rid -> time of the request
        self.latencies = {}  # seq -> seconds
        self.start = self.end = None

    def submit(self, rid, value):
        """Send a new request (rid, value) to the system."""
        raise NotImplementedError

    def run(self):
        self.start = time.monotonic()
        try:
            while self.next_seq < min(self.window, self.values):
                self._next()
            super().run()  # the learner's loop
        finally:
            self._save()

    def learn(self, rid, value):
        super().learn(rid, value)
        rid = tuple(rid)
        if rid not in self.pending:
            return  # another client's request (or learned twice)
        del self.pending[rid]
        self.latencies[rid[1]] = time.monotonic() - self.sent_at.pop(rid)
        if self.next_seq < self.values:
            self._next()
        elif not self.pending:
            # All done; keep learning the other clients' values.
            self.end = time.monotonic()
            self._save()

    def _next(self):
        rid = (self.id, self.next_seq)
        self.next_seq += 1
        self.pending[rid] = self.payload
        self.sent_at[rid] = time.monotonic()
        self.submit(rid, self.payload)

    def _save(self):
        base = os.path.join(self.config["logs"], self.name)
        with open(base + ".lat", "w") as f:
            f.writelines(f"{self.latencies[s] * 1e3:.3f}\n" for s in sorted(self.latencies))
        with open(base + ".json", "w") as f:
            json.dump({"start": self.start, "end": self.end,
                       "sent": self.next_seq, "done": len(self.latencies)}, f)
