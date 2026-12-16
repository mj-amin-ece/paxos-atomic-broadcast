"""Start one process of a run (scripts/run.py starts them all).
Provided: do not modify.

  python3 framework/main.py ROLE ID --config logs/<run>/config.json [--debug]
"""
import argparse
import logging
import os
import signal
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:1] = [ROOT, os.path.join(ROOT, "src")]  # `framework` and the roles in src/

from framework.node import load_config  # noqa: E402
from acceptor import Acceptor  # noqa: E402
from client import Client  # noqa: E402
from learner import Learner  # noqa: E402
from proposer import Proposer  # noqa: E402

ROLES = {"client": Client, "proposer": Proposer, "acceptor": Acceptor, "learner": Learner}


def stop(signum, frame):
    sys.exit(0)  # run the `finally` blocks (e.g. the client saving its latencies)


def main():
    ap = argparse.ArgumentParser(description="Start one Paxos process.")
    ap.add_argument("role", choices=ROLES)
    ap.add_argument("id", type=int)
    ap.add_argument("--config", required=True, help="the run's config.json (written by run.py)")
    ap.add_argument("-d", "--debug", action="store_true", help="print debug messages")
    a = ap.parse_args()

    # Default logging for the roles (to logs/<run>/<name>.log); they may replace it
    # with their own logging.basicConfig(..., force=True).
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO,
                        format=f"[{a.role}{a.id}] %(message)s")
    signal.signal(signal.SIGTERM, stop)
    node = ROLES[a.role](load_config(a.config), a.id)

    # Startup handshake with run.py: the socket is bound now, so say so; clients
    # then wait for the signal that every process is ready, and only then send.
    ready = os.environ.get("DA_READY_DIR")
    if ready:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
        open(os.path.join(ready, node.name), "w").close()
        if a.role == "client":
            signal.sigwait({signal.SIGUSR1})
    node.run()


if __name__ == "__main__":
    main()
