import json
import logging
from framework import Node

# MultiPaxos: the acceptor. An instance is one position in the sequence of
# decided values (0, 1, 2, ...), and each instance is decided by its own Synod.
# So the acceptor keeps its state per instance, every message carries the
# instance number, and the rules apply to each instance separately.
#
# A round is a list [k, proposer_id], compared element by element. [0, 0] means
# "no round": it is lower than every real round.
#
# Messages the acceptor receives, from a proposer:
#   1A  {"type": "1A", "Sender": proposer_id, "inst": instance, "c_rnd": round}
#   2A  {"type": "2A", "Sender": proposer_id, "inst": instance, "c_rnd": round, "c_val": value}
# Messages the acceptor sends, as a reply to that proposer (only this instance's state):
#   1B  {"type": "1B", "Sender": acceptor_id, "inst": instance, "rnd": round, "v_rnd": round, "v_val": value}
#   2B  {"type": "2B", "Sender": acceptor_id, "inst": instance, "v_rnd": round, "v_val": value}
# With --opt phase1-ahead, the proposer uses these instead of the 1A and 1B: one promise
# for all the instances from "inst" onward, and one reply reporting what was accepted there:
#   1A_all  {"type": "1A_all", "Sender": proposer_id, "inst": from_instance, "c_rnd": round}
#   1B_all  {"type": "1B_all", "Sender": acceptor_id, "inst": from_instance, "rnd": round, "accepted": [[instance, v_rnd, v_val], ...], "upto": instance or None}
# The promise covers all instances, but the report must fit in one UDP message: if there
# is too much to report, it stops early and "upto" says up to which instance it is complete.
# With --opt 2b-to-learners, the same 2B also goes to all learners (and clients): they
# decide when a majority of acceptors accepted in one round, saving one message delay.
#
# No NACK: a message that is rejected is simply ignored.


class Acceptor(Node):
    role = "acceptor"
    def __init__(self, config, id):
        super().__init__(config=config, id=id)
        # Dictionaries: instance number -> state of that instance
        self.rnd = {}        # instance -> the highest round I promised in it
        self.v_rnd = {}      # instance -> the round in which I last accepted a value in it
        self.v_val = {}    # instance -> the value I last accepted in it
        self.all_rnd=[0,0]    # the highest round I promised for all instances (phase1-ahead)
        self.max_report = 1300  # most bytes of accepted values in one 1B_all: one network packet, because a
                                # bigger message is cut in fragments, and bursts of fragments can overflow
                                # the receiver's input queue, which then drops some of them
    def run(self):
        while True:
            msg, addr = self.recv()
            inst = msg["inst"]  # every 1A and 2A is about one instance
            # phase 1
            if msg["type"] == "1A":
                # Promise only a round higher than every round promised before (">"),
                # so promises only go up (a duplicated 1A gets no second answer).
                if msg["c_rnd"] > self.rnd.get(inst, [0, 0]): #else we ignore the message
                    self.rnd[inst] = msg["c_rnd"]
                    # Send a 1B back to the proposer, with the value I last accepted
                    # (if any), so that the proposer can adopt it.
                    self.reply(addr,{
                        "type": "1B",
                        "Sender": self.id,
                        "inst": msg["inst"],
                        "rnd": self.rnd[inst],
                        "v_rnd": self.v_rnd.get(inst, [0, 0]),
                        "v_val": self.v_val.get(inst, None)
                    })
            # phase 1 for all instances (phase1-ahead). Always one reply, even with nothing
            # to report: an empty list still means "I promise".
            if msg["type"] == "1A_all":
                if msg["c_rnd"] > self.all_rnd:
                    self.all_rnd = msg["c_rnd"]
                    # Report what I accepted from inst on, in instance order, as long as it
                    # fits in max_report bytes (always at least one instance). If I must stop
                    # before instance i, the report is complete only up to i - 1: "upto" says
                    # so, and the proposer may not skip Phase 1 beyond it. None: complete.
                    messages = []
                    upto = None
                    size = 0
                    for i in sorted(k for k in self.v_rnd if k >= inst):
                        entry = [i, self.v_rnd[i], self.v_val[i]]
                        size += len(json.dumps(entry))
                        if messages and size > self.max_report:
                            upto = i - 1
                            break
                        messages.append(entry)
                    self.reply(addr, {
                        "type": "1B_all",
                        "Sender": self.id,
                        "inst": inst,
                        "rnd": self.all_rnd,
                        "accepted": messages,
                        "upto": upto
                    })

            # phase 2
            if msg["type"] == "2A":
                # Accept unless I promised a higher round. ">=": the 2A of the round I
                # promised must be accepted, and a higher round whose 1A I never got
                # breaks no promise. Accepting also promises that round. A promise made for
                # all instances (all_rnd) counts here too.
                if msg["c_rnd"] >= max(self.all_rnd, self.rnd.get(inst, [0, 0])): #else we ignore the message
                    self.rnd[inst] = msg["c_rnd"]
                    self.v_rnd[inst] = msg["c_rnd"]
                    self.v_val[inst] = msg["c_val"]
                    # With 2b-to-learners, tell the learners first: if I crash in between, any
                    # majority the proposer counts has also gone to the learners.
                    if self.opt("2b-to-learners"):
                        self.send_to("learners", {
                            "type": "2B",
                            "Sender": self.id,
                            "inst": msg["inst"],
                            "v_rnd": self.v_rnd[inst],
                            "v_val": self.v_val[inst]
                        })

                    # Send a 2B message back to the proposer.
                    self.reply(addr, {
                        "type": "2B",
                        "Sender": self.id,
                        "inst": msg["inst"],
                        "v_rnd": self.v_rnd[inst],
                        "v_val": self.v_val[inst]
                    })
