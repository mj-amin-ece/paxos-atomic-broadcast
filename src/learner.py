import logging
import time
from framework import LearnerBase

# MultiPaxos: the learner (the clients run this code too). Each instance (a
# position in the sequence: 0, 1, 2, ...) decides one value, which is a list of
# requests (one request, or several with --opt batching). Every learner learns the
# instances in order, and the requests of an instance in the order of the list, so
# all learners learn the same sequence.
#
# Messages the learner receives:
#   DECISION  from a proposer   {"type": "DECISION", "Sender": proposer_id, "inst": instance, "batch": [request, ...]}
#   2B        from an acceptor  {"type": "2B", "Sender": acceptor_id, "inst": instance, "v_rnd": round, "v_val": [request, ...]}
#             (only with --opt 2b-to-learners, instead of the DECISION: a value is decided
#             when a majority of acceptors accepted it in the same round)
# A request is {"id": [client_id, seq], "value": value}.
# Message the learner sends, to all proposers:
#   CATCHUP   {"type": "CATCHUP", "Sender": name, "from": instance, "to": instance or None}
#             "please send me again the decisions of the instances from ... to ..."
#
# Decisions can arrive out of order (and twice): one that arrives too early waits
# until all the instances before it are learned.
#
# Messages can be lost, and a learner can start late. A learner that is stuck asks the
# proposers for the instances it misses (CATCHUP); they answer with ordinary DECISIONs.
# It asks on a timer, never on a single lost message: the timer only helps progress.

class Learner(LearnerBase):
    def __init__(self, config, id):
        super().__init__(config, id)
        self.received_decisions = {}  # instance -> its decision, received but not learned yet (the waiting room)
        self.next_instance = 0  # the next instance number to learn; instances are learned in order
        self.learned = set()  # the request ids already learned
        self.votes = {}  # (instance, round as a tuple) -> the set of acceptors that accepted in it (2b-to-learners)
        self.tick_every = 0.1  # seconds between two checks of "am I stuck?"
        self.next_tick = time.monotonic() + self.tick_every  # when to check next
        self.last_instance = 0  # next_instance at the last check: equal now means no progress since then

    # Learn, in order, every instance that is ready: the next one, and the ones
    # after it that were already waiting.
    def deliver(self):
        while self.next_instance in self.received_decisions:
            msg = self.received_decisions[self.next_instance]
            del self.received_decisions[self.next_instance]
            self.next_instance += 1
            # An instance decides a list of requests (the batch): learn them in the
            # order of the list, which is the same on every learner.
            for r in msg["batch"]:
                rid = tuple(r["id"])
                # A request is decided in one instance only: a proposer removes the
                # decided requests from its queue before it builds the next batch.
                # This check is a safety net: a request is learned at most once.
                if rid not in self.learned:
                    self.learned.add(rid)
                    logging.debug(f"learned {rid}")
                    self.learn(rid, r["value"])

    # Called every tick_every seconds. If I learned nothing since the last call, or
    # decisions are waiting behind a gap, ask the proposers for what I miss.
    # - A gap: ask for the instances before the first one that is waiting.
    # - No gap: I can't know whether I miss something (the last DECISION of a run can be
    #   the lost one, and a late learner has seen nothing), so ask "from next_instance on".
    #   If nothing is missing, the proposers simply don't answer.
    def tick(self):
        if self.next_instance == self.last_instance or self.received_decisions:
            to = min(self.received_decisions) - 1 if self.received_decisions else None
            self.send_to("proposers", {
                "type": "CATCHUP",
                "Sender": self.name,
                "from": self.next_instance,
                "to": to
            })
        self.last_instance = self.next_instance

    def run(self):
        while True:
            # The timer is checked here and not when recv times out: DECISIONs keep
            # arriving, so recv may almost never time out.
            now = time.monotonic()
            if now >= self.next_tick:
                self.next_tick = now + self.tick_every
                self.tick()
            msg, addr = self.recv(self.next_tick - time.monotonic())
            if msg is None: continue
            # A DECISION for an instance already learned is old (a duplicate): ignore it.
            if msg["type"] == "DECISION" and msg["inst"] >= self.next_instance:
                self.received_decisions[msg["inst"]] = msg  # into the waiting room
                self.deliver()

            # With 2b-to-learners, each 2B is one vote. Votes count only within one instance
            # and one round (2Bs of different rounds may carry different values), and a set
            # counts each acceptor once, even if the network duplicates its 2B.
            elif msg["type"] == "2B" and msg["inst"] >= self.next_instance and self.opt("2b-to-learners"):
                key = (msg["inst"], tuple(msg["v_rnd"]))
                if key not in self.votes:
                    self.votes[key] = set()
                self.votes[key].add(msg["Sender"])
                # "==": act exactly once, when the majority is reached. v_val is the
                # decided list of requests: it goes in the waiting room as the "batch".
                if len(self.votes[key]) == self.count("acceptors")//2 + 1:
                    self.received_decisions[msg["inst"]] = {
                        "type": "DECISION",
                        "Sender": msg["Sender"],
                        "inst": msg["inst"],
                        "batch": msg["v_val"]
                    }
                    self.deliver()
