import json
import logging
import random
import time
from framework import Node


# MultiPaxos: the proposer. An instance is one position in the sequence of
# decided values (0, 1, 2, ...), and each instance is decided by its own Synod.
# The proposer keeps a queue of the requests not decided yet, and decides them
# one instance after another: the first request of the queue in instance 0, the
# next one in instance 1, and so on.
#
# A round is a list [k, proposer_id]. Lists compare element by element, so the
# rounds of two proposers never tie, and [k + 1, id] is higher than every round
# this proposer used before. Always lists, never tuples: JSON turns tuples into lists.
# Each instance starts at round [0, my id]: proposer ids start at 1, so [0, 0]
# (an acceptor's "no round yet") is still lower than every real round.
#
# Messages the proposer receives:
#   REQUEST   from a client     {"type": "REQUEST", "id": [client_id, seq], "value": value}
#   1B        from an acceptor  {"type": "1B", "Sender": acceptor_id, "inst": instance, "rnd": round, "v_rnd": round, "v_val": value}
#   1B_all    from an acceptor  {"type": "1B_all", "Sender": acceptor_id, "inst": from_instance, "rnd": round, "accepted": [[instance, v_rnd, v_val], ...], "upto": instance or None}
#             (only with --opt phase1-ahead, instead of the 1B; "upto": the report is complete
#             only up to that instance, because it had to fit in one message; None: complete)
#   2B        from an acceptor  {"type": "2B", "Sender": acceptor_id, "inst": instance, "v_rnd": round, "v_val": value}
#   CATCHUP   from a learner    {"type": "CATCHUP", "Sender": name, "from": instance, "to": instance or None}
#             or a proposer     (it missed decisions: answered with one DECISION per instance, from the log)
# Messages the proposer sends:
#   1A        to all acceptors  {"type": "1A", "Sender": proposer_id, "inst": instance, "c_rnd": round}
#   1A_all    to all acceptors  {"type": "1A_all", "Sender": proposer_id, "inst": from_instance, "c_rnd": round}
#             (only with --opt phase1-ahead, instead of the 1A)
#   2A        to all acceptors  {"type": "2A", "Sender": proposer_id, "inst": instance, "c_rnd": round, "c_val": value}
#   DECISION  to all learners,  {"type": "DECISION", "Sender": proposer_id, "inst": instance, "batch": [request, ...]}
#             then to all proposers (the clients are learners too; the learner reads
#             "inst" and "batch"). A proposer also receives the other proposers'
#             DECISIONs, and its own: handling one twice does no harm.
#   Heartbeat to all proposers  {"type": "Heartbeat", "Sender": proposer_id}
#   CATCHUP   to all proposers  when I know that a later instance is decided but not my current one
#             (a DECISION sent to me was lost): the others answer from their logs
#             (and a proposer receives everyone's, its own included)
#
# Leader election (the oracle Omega): every proposer sends a heartbeat every 50 ms.
# The leader is the lowest id among the proposers heard from recently, and only the
# leader proposes. The others keep their queue and the decided instances up to date
# from the REQUESTs and DECISIONs, so any of them can take over at once.
# Safety does not depend on the oracle: if two proposers believe they lead (for a
# while, after a pause), each instance is still a full Synod, so they can only make
# each other retry. They can never decide two different values for one instance.
#
# A request is {"id": [client_id, seq], "value": ...}: every client sends the same
# payload, so the id is what tells which request was decided.
# A value (c_val, v_val, the "batch" of a DECISION) is a LIST of requests. Without
# --opt batching the list has one request. With it, the leader puts in one value all the
# requests that are waiting in its queue (up to max_batch bytes): while one instance is
# being decided, new requests arrive, and the next instance takes them all. It never
# waits to fill a batch, so a request that comes alone is proposed at once. The
# acceptors do not look inside a value, so nothing changes for them.
#
# With --opt phase1-ahead, the leader runs Phase 1 once, as soon as it leads and before
# any request arrives, for all the instances from its current one onward, with one round.
# Each request then needs only Phase 2, which saves two message delays. The rule is the
# same as in Synod, per instance: a value that Phase 1 reports must be proposed there.
#
# No NACK: an acceptor ignores what it rejects. A proposer that gets no majority
# before its deadline retries with a higher round (timeout + random backoff).
# The timeout only helps progress (liveness); safety never depends on it.


class Proposer(Node):
    role = "proposer"
    def __init__(self, config, id):

        super().__init__(config=config, id=id)
        self.c_rnd = [0, self.id]        # the round I am proposing [k, my id] (reset for each instance)
        self.c_val = None      # the value I send in the 2A, a list of requests: from my queue, or an adopted value
        self.idle= True        # True while I am not working on an instance (a follower, or the queue was empty)
        self.timeout = 0.05    # seconds to wait for a majority in one phase (a try takes ~20-35 ms)
        self.max_batch = 1300  # batching: most bytes (as JSON) of one value, so that the 2A, the 2B and the
                               # DECISION that carry it fit in ONE network packet (about 1470 bytes): a bigger
                               # message is cut in fragments, and bursts of fragments can overflow the
                               # receiver's input queue, which then drops some of them
        self.acceptor_majority_list=[]           # the 1Bs of the current round, one per acceptor
        self.acceptor_majority_list_decision=[]  # the 2Bs of the current round, one per acceptor
        self.inst = 0  # the instance number of the current Synod (the position in the sequence of decided values)
        self.requests = []  # the queue: the requests {"id": ..., "value": ...} not decided yet, in arrival order
        self.decided_inst = set()  # the instances I know are decided (by me or another proposer), to skip them
        self.decided_ids = set()  # the request ids already decided (as tuples: a set can't hold lists), to ignore late REQUESTs
        self.hearbeat_every = 0.05  # seconds between two heartbeats
        self.suspected_after = 0.20  # a proposer not heard from for this long is suspected (4 heartbeats missed)
        self.next_heartbeat = time.monotonic() + self.hearbeat_every  # when to send the next heartbeat
        self.last_seen = {}  # proposer id -> the time I last heard its heartbeat (filled in run)
        self.leader = False  # True while I believe I am the leader (updated by leader_election)
        self.ready = False  # phase1-ahead: Phase 1 is done for my round, so I can send 2As directly
        self.adopted={} # phase1-ahead: instance -> the value Phase 1 reported, which I must propose there
        self.horizon = None  # phase1-ahead: my Phase 1 is complete only up to this instance (None: for all instances)
        self.log = {}  # instance -> its decided value, for every decision I know: to answer a CATCHUP
        self.top = -1  # the highest instance I know is decided (inst < top: I missed a decision)
        self.catchup_max = 30  # most DECISIONs sent in answer to one CATCHUP
    # A new round of the current instance: a higher round, no answers yet, a new
    # deadline, and a 1A to all acceptors. Used to start an instance, and to retry.
    def start_round(self):
        self.c_rnd[0] += 1
        self.acceptor_majority_list.clear()
        self.acceptor_majority_list_decision.clear()
        # random extra wait, so that competing proposers don't retry together
        self.deadline = time.monotonic() + self.timeout + random.uniform(0, self.timeout)
        # send 1A message to all acceptors
        self.send_to("acceptors", {
            "type": "1A",
            "Sender": self.id,
            "c_rnd": self.c_rnd,
            "inst": self.inst
        })
    # phase1-ahead: Phase 1 for all instances from the current one onward, with a higher
    # round. Until a majority answers I am "working" (not idle), so the retry timer runs.
    def start_phase1(self):
        self.c_rnd[0] += 1
        self.ready = False
        self.idle = False
        self.adopted={} 
        self.horizon = None
        self.acceptor_majority_list.clear()
        self.acceptor_majority_list_decision.clear()
        self.send_to("acceptors", {
            "type": "1A_all",
            "Sender": self.id,
            "c_rnd": self.c_rnd,
            "inst": self.inst
        })
        self.deadline = time.monotonic() + self.timeout + random.uniform(0, self.timeout)
    # The value to propose from my queue: a list of requests. Without batching, the
    # first request only. With batching, the requests of the queue in arrival order,
    # as many as fit in max_batch bytes (always at least one).
    def next_batch(self):
        if not self.opt("batching"):
            return self.requests[:1]
        batch = []
        size = 0
        for r in self.requests:
            size += len(json.dumps(r)) + 2  # + 2: the ", " between two requests
            if batch and size > self.max_batch:
                break
            batch.append(r)
        return batch

    # Start Synod on the current instance with the next value from the queue. Without
    # phase1-ahead the value is built once per instance: a retry keeps it (or adopts a
    # reported one). With phase1-ahead a retry is a new Phase 1, and the value is chosen
    # again here: the one Phase 1 reported, or a new batch.
    def start_instance(self):
        # phase1-ahead: Phase 1 is already done, so go straight to the 2A. The value is the
        # one Phase 1 reported for this instance, if any, otherwise my first request. The
        # round is not reset: it is one round for all instances.
        if self.opt("phase1-ahead"):
            if not self.ready: return  # never send a 2A before Phase 1 is done
            # The reports of my Phase 1 stop at horizon: beyond it I don't know what was
            # accepted, so I need a new Phase 1 from this instance (the loop starts it).
            if self.horizon is not None and self.inst > self.horizon:
                self.ready = False
                return
            self.c_val = self.adopted[self.inst] if self.inst in self.adopted else self.next_batch()
            self.idle = False
            self.acceptor_majority_list_decision.clear()
            self.deadline = time.monotonic() + self.timeout + random.uniform(0, self.timeout)
            self.send_to("acceptors", {
                "type": "2A",
                "Sender": self.id,
                "c_rnd": self.c_rnd,
                "c_val": self.c_val,
                "inst": self.inst
            })
            return
        
        self.c_rnd = [-1, self.id]  # start_round adds 1: the first round is [0, my id]
        self.c_val = self.next_batch()

        self.idle = False
        self.start_round()

    # Instance inst is decided with value (a list of requests), by me or by another proposer.
    def decided(self, inst,value):
        # Remember it, and remove the decided requests from the queue (by their ids: if
        # the value was another proposer's, my own requests stay for a later instance).
        for r in value:
            self.decided_ids.add(tuple(r["id"]))
        self.decided_inst.add(inst)
        self.log[inst] = value
        self.top = max(self.top, inst)
        self.requests = [r for r in self.requests if tuple(r["id"]) not in self.decided_ids]

        # Only if it is my current instance: move on, skipping the instances already
        # known decided, and (if I am the leader) start the next one if the queue isn't
        # empty. A decision about another instance is only remembered (my current work
        # goes on). Followers move on too, so a new leader already knows where to start.
        if inst == self.inst:
            self.inst += 1
            # During Phase 1 (phase1-ahead, not ready) I stay "working": a late DECISION
            # must not make me restart Phase 1.
            if self.ready or not self.opt("phase1-ahead"): self.idle = True
            while self.inst in self.decided_inst:
                self.inst += 1
            if self.requests and self.leader: self.start_instance()
    
    # The oracle: I am the leader if I have the lowest id among the proposers heard
    # from in the last suspected_after seconds. A proposer that comes back is alive
    # again as soon as its next heartbeat arrives.
    def leader_election(self):

        now = time.monotonic()

        live_proposers = {p for p, t in self.last_seen.items() if now - t <= self.suspected_after}
        self.leader = (self.id == min(live_proposers)) if live_proposers else True

    def run(self):
        # At the start, assume everyone is alive, so that only proposer 1 leads.
        self.last_seen = {p: time.monotonic() for p in self.addrs["proposers"]}

        while True:
            now = time.monotonic()
            # Timer 1: the heartbeat. It must go out even when I am idle, or the
            # others would believe I am dead.
            if now >= self.next_heartbeat:
                self.next_heartbeat = now + self.hearbeat_every
                self.send_to("proposers", {
                    "type": "Heartbeat",
                    "Sender": self.id,
                })
                # On the same timer: a later instance is decided but not my current one, so a
                # DECISION sent to me was lost. Ask the other proposers for what I miss. A
                # follower that stays up to date can take over at once when the leader crashes.
                if self.inst < self.top:
                    self.send_to("proposers", {
                        "type": "CATCHUP",
                        "Sender": self.name,
                        "from": self.inst,
                        "to": self.top
                    })
            self.leader_election()


            # No longer the leader: stop working on the instance (the new leader finishes it).
            if not self.leader and not self.idle:
                self.idle = True
            # My promises only hold while I lead: if I lead again, I need a new Phase 1.
            if not self.leader: self.ready = False

            # Timer 2: the retry. No majority in time (a lost message, a higher round, or
            # a rival that crashed): a higher round; old answers don't count in it. It is
            # checked here and not when recv times out, because messages keep arriving
            # (heartbeats), so recv may almost never time out. With phase1-ahead, the round is
            # shared by all instances, so a retry is a new Phase 1 with a higher round.
            if self.leader and not self.idle and now >= self.deadline:
                if self.opt("phase1-ahead"): self.start_phase1() 
                else: self.start_round()  # retry the current instance with a higher round
            # phase1-ahead: my Phase 1 says nothing about an instance beyond horizon. If that is
            # my current instance, I need a new Phase 1 from here, even with an empty queue.
            if self.leader and self.idle and self.ready and self.horizon is not None and self.inst > self.horizon:
                self.ready = False
            # phase1-ahead: run Phase 1 as soon as I lead, even with an empty queue.
            if self.opt("phase1-ahead") and self.leader and self.idle and not self.ready: self.start_phase1()

            # I just became the leader (or had nothing to do): start the current instance,
            # even with an empty queue, in two cases:
            # - Phase 1 reported a value for it: it must be finished;
            # - inst < top: a later instance is decided, so this one is a hole in the sequence
            #   and the learners wait behind it. Phase 1 finds its value if it has one;
            #   otherwise the empty list is decided (it decides no request, it fills the hole).
            if self.leader and self.idle and (self.requests or self.inst in self.adopted or self.inst < self.top): self.start_instance()


            # Wait for a message, at most until the earlier timer. Never wait forever:
            # the heartbeats must keep going out.
            wait_time = self.next_heartbeat - time.monotonic()  # time left until the next heartbeat
            if not self.idle and self.leader: wait_time = min(wait_time, self.deadline - time.monotonic())
            msg, addr = self.recv(wait_time)


            if msg is None: continue

            # A client sent a request to all proposers: add it to the queue, unless it
            # is already there (the network duplicates messages), or already decided
            # (a late duplicate: proposing it again would waste an instance).
            if msg["type"] == "REQUEST" and not any(item["id"] == msg["id"] for item in self.requests) and tuple(msg["id"]) not in self.decided_ids:
                self.requests.append({"id": msg["id"], "value": msg["value"]})


            # If I am the leader and was idle, this request starts the current instance (only
            # if the queue isn't empty: an ignored late duplicate leaves nothing to propose).
            # A follower only keeps the request in its queue, in case it becomes the leader.
            
            if msg["type"] == "REQUEST" and self.idle and self.requests and self.leader:
                self.start_instance()

            # 1B_all (phase1-ahead): a promise for my round in all instances, counted once per
            # acceptor. It isn't checked against self.inst, which may have moved on since.
            elif msg["type"]== "1B_all" and not any(item["Sender"] == msg["Sender"] for item in self.acceptor_majority_list) and msg["rnd"] == self.c_rnd and self.leader:
                self.acceptor_majority_list.append(msg)

                # At a majority, Phase 1 is done. The same rule as for a 1B, for each instance:
                # of all the values reported for it, keep the one with the highest v_rnd. No 2A
                # goes out here: start_instance sends it when there is a value to propose.
                if len(self.acceptor_majority_list) == self.count("acceptors")//2 +1:
                    best = {}
                    for answer in self.acceptor_majority_list:
                        for i, v_rnd, v_val in answer["accepted"]:
                            if i not in best or v_rnd > best[i][0]:
                                best[i] = (v_rnd, v_val)
                    self.adopted = {i: best[i][1] for i in best}
                    # A report that had to stop early is complete only up to its "upto". All
                    # the reports together are complete up to the lowest of those.
                    limits = [answer["upto"] for answer in self.acceptor_majority_list if answer["upto"] is not None]
                    self.horizon = min(limits) if limits else None
                    self.ready = True
                    self.idle = True

            # 1B: a promise for my current instance and round, counted once per acceptor
            # (the network duplicates messages; 1Bs of other instances or older rounds
            # are ignored).
            elif msg["type"]== "1B" and not any(item["Sender"] == msg["Sender"] for item in self.acceptor_majority_list) and msg["rnd"] == self.c_rnd and msg["inst"] == self.inst and self.leader:
                self.acceptor_majority_list.append(msg)
    

                # "==": act exactly once, when the majority is reached. A late 1B must not
                # send a second 2A, maybe with another value, in the same round.
                if len(self.acceptor_majority_list) == self.count("acceptors")//2 +1:
                    # If an acceptor already accepted a value, propose the one with the
                    # highest v_rnd: it may already be decided, and any two majorities share
                    # an acceptor, so this majority reports it. Adopt the value only, never
                    # its round. If nothing was accepted (all v_rnd are [0, 0]), keep mine.
                    highest_msg = max(self.acceptor_majority_list,key=lambda msg: msg["v_rnd"])
                    if highest_msg["v_rnd"] > [0, 0]:
                        self.c_val = highest_msg["v_val"]

                    # send 2A message to all acceptors
                    self.send_to("acceptors", {
                        "type": "2A",
                        "Sender": self.id,
                        "c_rnd": self.c_rnd,
                        "c_val": self.c_val,
                        "inst": self.inst
                    })
                    # Phase 2 gets its own deadline
                    self.deadline = time.monotonic() + self.timeout + random.uniform(0, self.timeout)

            # 2B: an acceptance in my current instance and round, counted once per acceptor.
            elif msg["type"]== "2B" and msg["v_rnd"] == self.c_rnd and not any(item["Sender"] == msg["Sender"] for item in self.acceptor_majority_list_decision) and msg["inst"] == self.inst and self.leader:
                self.acceptor_majority_list_decision.append(msg)
                # A majority accepted c_val in this round: it is decided ("==": only once).
                if len(self.acceptor_majority_list_decision) == self.count("acceptors")//2 +1:
                    
                    # send DECISION message to all learners (and clients) first, then to all
                    # proposers: if I crash in between, a proposer that knows the decision
                    # proves that every learner got it.
                    # With 2b-to-learners, the learners decide from the acceptors' 2Bs instead.
                    if not self.opt("2b-to-learners"):
                        self.send_to("learners", {
                            "type": "DECISION",
                            "Sender": self.id,
                            "batch": self.c_val,
                            "inst": self.inst
                        })
                    # Always: the other proposers need it to move on, and to take over.
                    self.send_to("proposers", {
                        "type": "DECISION",
                        "Sender": self.id,
                        "batch": self.c_val,
                        "inst": self.inst
                    })
                    logging.debug(f"proposer {self.id} decided value {self.c_val}")
                    # My current instance is decided: decided() moves me to the next one.
                    self.decided(self.inst,self.c_val)
            # Another proposer's DECISION (or my own, coming back): handled the same way,
            # once per instance.
            elif msg["type"]== "DECISION" and msg["inst"] not in self.decided_inst:
                self.decided(msg["inst"], msg["batch"])
            
            # A learner (or client) missed decisions and asks for them again. Answer only
            # from the log, which holds real decisions (my own 2B majorities and the
            # DECISIONs I received), one DECISION per message so that each fits in a packet,
            # and at most catchup_max of them. What I don't know, I don't answer.
            elif msg["type"]== "CATCHUP":
                last = msg["from"] + self.catchup_max - 1
                if msg["to"] is not None: last = min(last, msg["to"])
                for i in range(msg["from"], last + 1):
                    if i in self.log:
                        self.reply(addr, {
                            "type": "DECISION",
                            "Sender": self.id,
                            "batch": self.log[i],
                            "inst": i
                        })

            # A heartbeat: this proposer is alive now.
            elif msg["type"]== "Heartbeat":
                self.last_seen[msg["Sender"]] = time.monotonic()