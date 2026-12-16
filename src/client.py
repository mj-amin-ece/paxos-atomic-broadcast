import logging
import time
from framework import ClientBase
from learner import Learner


class Client(ClientBase, Learner):
    """A client is also a learner: Learner receives the decisions and calls
    learn(); ClientBase (provided) then submits the next request, keeps the
    window and measures the latencies.

    A REQUEST can be lost. ClientBase keeps the requests that are not learned
    yet in self.pending ({rid: value}); the client sends them again every
    resend_after seconds. A proposer ignores a request that is already in its
    queue or already decided, so sending twice does no harm."""

    def __init__(self, config, id):
        super().__init__(config, id)
        self.resend_after = 0.2  # seconds before a request that is still not learned is sent again
        self.last_sent = {}  # rid -> when I last sent this request

    def submit(self, rid, value):
        logging.debug(f"request {rid}")
        self.last_sent[rid] = time.monotonic()
        self.send_to("proposers", {"type": "REQUEST", "id": rid, "value": value})

    # The learner's timer (see Learner.tick): first the learner's own check, then
    # the requests that have waited too long are sent again.
    def tick(self):
        super().tick()
        now = time.monotonic()
        # forget the requests that are learned
        self.last_sent = {rid: t for rid, t in self.last_sent.items() if rid in self.pending}
        for rid, value in list(self.pending.items()):
            if now - self.last_sent.get(rid, 0) >= self.resend_after:
                self.submit(rid, value)
