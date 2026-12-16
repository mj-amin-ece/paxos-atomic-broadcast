"""Run one experiment on the simulated network (as root).

Starts clients, proposers, acceptors and learners, one per host, waits until
every learner (clients included) has learned all the values, or until nothing
has been learned for --idle seconds, then stops them all and prints a summary.
Output goes to a new folder per run, logs/<date>_<time>[_NAME]/, with the
summary in summary.json.

Every run has a network of its own, with the given options (net.sh's):
net.sh up (one host per process) -> netcheck.py -> run -> net.sh down.
sweep.py uses the pieces (arg_parser, network_up, experiment) to run several
experiments on one network.

  run.py [-c 2] [-p 2] [-a 3] [-l 2] [-n 100] [-w 1] [--value-size 64]
         [--opt NAME]... [--idle 5] [--debug] [--name NAME]
         [--delay 5ms] [--jitter 1ms] [--rate 10mbit] [--loss 0%]
         [--duplicate 0%]
"""
import argparse
import datetime
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

STATE = "/run/da-net.env"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
LOGS = os.path.join(ROOT, "logs")
NET_OPTS = ("delay", "jitter", "rate", "loss", "duplicate")  # net.sh's; its --spin stays auto
PORT = 5000
OPTS = ("2b-to-learners", "phase1-ahead", "batching")
# Hosts are assigned in this order: clients on 10.213.0.1, 10.213.0.2, ...
ORDER = ("client", "proposer", "acceptor", "learner")
START = ("acceptor", "learner", "proposer", "client")


def die(msg):
    sys.exit(f"run.py: {msg}")


def say(*args):
    """print, but go on if the output is gone: Ctrl+C in da.py closes it (it
    stops multipass), and the run must still stop everything and write its
    summary."""
    try:
        print(*args)
    except BrokenPipeError:
        sys.stdout = open(os.devnull, "w")


def interrupted(signum, frame):
    raise KeyboardInterrupt


def count_lines(path):
    try:
        with open(path, "rb") as f:
            return f.read().count(b"\n")
    except FileNotFoundError:
        return 0


def tail(path, n=10):
    try:
        with open(path) as f:
            return "".join(f.readlines()[-n:])
    except FileNotFoundError:
        return ""


def run_folder(name):
    """A new folder for the run's output: logs/<date>_<time>[_name]."""
    base = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + (f"_{name}" if name else "")
    folder, n = base, 1
    while os.path.exists(os.path.join(LOGS, folder)):  # two runs in the same second
        n += 1
        folder = f"{base}-{n}"
    os.makedirs(os.path.join(LOGS, folder))
    return folder


def read_state():
    return dict(line.strip().split("=", 1) for line in open(STATE) if "=" in line)


def net_up(n, a):
    cmd = ["bash", os.path.join(SCRIPTS, "net.sh"), "up", str(n)]
    for o in NET_OPTS:
        if getattr(a, o) is not None:
            cmd += [f"--{o}", getattr(a, o)]
    if subprocess.run(cmd).returncode != 0:
        die("could not bring the network up")


def net_down():
    subprocess.run(["bash", os.path.join(SCRIPTS, "net.sh"), "down"], stdout=subprocess.DEVNULL)


def network_up(a, n, out, baseline="netcheck.json"):
    """Bring up the network for n processes with a's network options, start
    the spinners if it uses them, and check it (baseline in out/<baseline>).
    Returns the network's state."""
    net_up(n, a)
    start_spinners(read_state())
    check = subprocess.run([sys.executable, os.path.join(SCRIPTS, "netcheck.py"),
                            "--out", os.path.relpath(os.path.join(out, baseline))])
    if check.returncode != 0:
        die("network check failed, run not started")
    return read_state()  # netcheck may have switched spinners on


def start_spinners(net):
    """net.sh up only records whether the network uses spinners: start them.
    They stop at net.sh down (and when the da.py command ends)."""
    if net.get("SPIN") == "on":
        subprocess.run(["bash", os.path.join(SCRIPTS, "spinners.sh"), "start"],
                       check=True, stdout=subprocess.DEVNULL)
        time.sleep(0.2)


def arg_parser(**kw):
    ap = argparse.ArgumentParser(**kw)
    ap.add_argument("-c", "--clients", type=int, default=2)
    ap.add_argument("-p", "--proposers", type=int, default=2)
    ap.add_argument("-a", "--acceptors", type=int, default=3)
    ap.add_argument("-l", "--learners", type=int, default=2)
    ap.add_argument("-n", "--values", type=int, default=100, help="values per client")
    ap.add_argument("-w", "--window", type=int, default=1,
                    help="requests a client can have waiting for a decision")
    ap.add_argument("--value-size", type=int, default=64, help="bytes per value")
    ap.add_argument("--opt", action="append", default=[], choices=OPTS,
                    help="turn on an optimization (repeat for several)")
    ap.add_argument("--idle", type=float, default=5,
                    help="stop after this many seconds without progress")
    ap.add_argument("-d", "--debug", action="store_true", help="debug output in the logs")
    ap.add_argument("--name", help="added to the name of the run's folder in logs/")
    net_args = ap.add_argument_group(
        "network", "the run's network, brought up and checked before the run and "
        "taken down after it (see net.sh)")
    for o in NET_OPTS:
        net_args.add_argument(f"--{o}")
    return ap


def prepare(a):
    """Checks and signal handlers common to run.py and sweep.py; returns the
    number of processes of each role."""
    sys.stdout.reconfigure(line_buffering=True)  # in order with net.sh's and netcheck's output
    # Killed (e.g. sudo kill) or hung up: stop everything, as for Ctrl+C.
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    if os.geteuid() != 0:
        die("must run as root (use sudo)")
    counts = {"client": a.clients, "proposer": a.proposers,
              "acceptor": a.acceptors, "learner": a.learners}
    if min(counts.values()) < 1:
        die("every role needs at least one process")
    if a.name is not None and not re.fullmatch(r"[A-Za-z0-9._-]+", a.name):
        die("--name may contain only letters, digits, '.', '_' and '-'")
    return counts


def main():
    a = arg_parser(description="Run one experiment on the simulated network.").parse_args()
    counts = prepare(a)
    folder = run_folder(a.name)
    out = os.path.join(LOGS, folder)
    try:
        net = network_up(a, sum(counts.values()), out)
        complete = experiment(a, counts, net, out)
    except KeyboardInterrupt:
        say("interrupted")
        complete = False
    finally:
        net_down()
        say("network down")
    say(f"{'Done' if complete else 'INCOMPLETE'}: output in logs/{folder}/")
    sys.exit(0 if complete else 1)


def experiment(a, counts, net, out, events=(), expect=None, grace=0, quiet=False):
    """Start the processes, wait until they are done, stop them, write the
    summary; True if every learner learned every value. Ctrl+C stops the
    processes, writes the summary, and is raised again.

    For test.py: `expect` is how many values every learner must learn (default
    all of them), and `events` are faults injected during the run, dicts with
    "do" (kill, pause or start), "name" (e.g. proposer1) and "at" (when the
    first learner has learned that fraction of `expect`); a pause lasts "secs"
    seconds, and a process with a start event is started only then. The run
    ends `grace` seconds after it is done and the last event happened, so
    values learned late (e.g. twice) still show up. quiet: print only the
    events and why the run stopped, not the summary."""

    # Config: every process and its address.
    hosts, procs, host = {}, {}, 1
    for role in ORDER:
        procs[role + "s"] = {}
        for i in range(1, counts[role] + 1):
            hosts[(role, i)] = host
            procs[role + "s"][i] = [f"{net['PREFIX']}.{host}", PORT]
            host += 1
    config = {"processes": procs, "opts": a.opt, "values": a.values,
              "window": a.window, "value_size": a.value_size, "logs": out}
    cfg_path = os.path.join(out, "config.json")
    with open(cfg_path, "w") as f:
        json.dump(config, f, indent=2)

    roles = ", ".join(f"{counts[r]} {r}{'s' if counts[r] > 1 else ''}" for r in ORDER)
    if not quiet:
        say(f"Running {roles}; {a.values} values per client, window {a.window}"
            + (f", opts {' '.join(a.opt)}" if a.opt else ""))

    ready = tempfile.mkdtemp(prefix="da-ready-")
    env = dict(os.environ, DA_READY_DIR=ready)
    running = {}  # name -> Popen
    stall = None  # longest time without progress after the first kill or pause, until done
    total = a.clients * a.values
    expect = total if expect is None else expect
    pending = sorted(events, key=lambda e: e["at"])
    late = {e["name"] for e in events if e["do"] == "start"}
    killed, paused = set(), {}  # paused: name -> when to resume
    complete = stopped = False
    stop = None

    def start(role, i):
        name = f"{role}{i}"
        cmd = ["ip", "netns", "exec", f"da-h{hosts[(role, i)]}", sys.executable,
               os.path.join(ROOT, "framework", "main.py"), role, str(i), "--config", cfg_path]
        if a.debug:
            cmd.append("--debug")
        log = open(os.path.join(out, f"{name}.log"), "w")
        running[name] = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                         cwd=ROOT)

    def fire(e):
        n = e["name"]
        say(f"  {e['do']} {n}")
        if e["do"] == "start":
            role, i = re.fullmatch(r"([a-z]+)(\d+)", n).groups()
            start(role, int(i))
        elif e["do"] == "kill":
            running[n].kill()
            killed.add(n)
        elif e["do"] == "pause":
            running[n].send_signal(signal.SIGSTOP)
            paused[n] = time.monotonic() + e["secs"]

    try:
        # Start everyone; clients wait for the go signal once all are ready.
        for role in START:
            for i in range(1, counts[role] + 1):
                if f"{role}{i}" not in late:
                    start(role, i)
        deadline = time.monotonic() + 10
        while len(os.listdir(ready)) < len(running):
            dead = [n for n, p in running.items() if p.poll() is not None]
            if dead or time.monotonic() > deadline:
                for n in dead:
                    say(f"{n} exited at startup:\n{tail(os.path.join(out, n + '.log'))}")
                die("processes did not start")
            time.sleep(0.01)
        for n, p in running.items():
            if n.startswith("client"):
                p.send_signal(signal.SIGUSR1)

        # Wait until every learner (clients too) has learned all the values.
        outs = [f"{r}{i}" for r in ("client", "learner") for i in range(1, counts[r] + 1)]
        last, last_change = -1, time.monotonic()
        done_at = last_event = None
        fault_at = None  # when the first kill or pause happened
        while True:
            now = time.monotonic()
            learned = {n: count_lines(os.path.join(out, n + ".out")) for n in outs}
            while pending and max(learned.values()) >= pending[0]["at"] * expect:
                e = pending.pop(0)
                fire(e)
                last_event = now
                if e["do"] in ("kill", "pause") and fault_at is None:
                    fault_at = now
            for n, t in list(paused.items()):
                if now >= t:
                    say(f"  resume {n}")
                    running[n].send_signal(signal.SIGCONT)
                    del paused[n]
                    last_event = now
            if done_at is None and all(learned[n] >= expect for n in outs if n not in killed):
                done_at = now
            if (done_at is not None and not pending and not paused
                    and now - max(done_at, last_event or 0) >= grace):
                complete = True
                stop = "done"
                break
            dead = [n for n, p in running.items() if p.poll() is not None and n not in killed]
            if dead:
                for n in dead:
                    say(f"{n} exited:\n{tail(os.path.join(out, n + '.log'))}")
                stop = f"{', '.join(dead)} exited"
                break
            s = sum(learned.values())
            if s != last:
                if fault_at is not None and done_at is None:
                    stall = max(stall or 0, now - max(last_change, fault_at))
                last, last_change = s, now
            elif now - last_change > a.idle:
                say(f"no progress for {a.idle:g} s, stopping")
                stop = f"no progress for {a.idle:g} s"
                break
            time.sleep(0.05)
        if fault_at is not None and done_at is None:  # stopped while stuck
            stall = max(stall or 0, time.monotonic() - max(last_change, fault_at))
    except KeyboardInterrupt:
        say("interrupted, stopping")
        stopped = True
        stop = "interrupted"
    finally:
        for p in running.values():
            if p.poll() is None:
                p.send_signal(signal.SIGCONT)  # a paused process could not stop
                p.terminate()
        for p in running.values():
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
        shutil.rmtree(ready, ignore_errors=True)

    summary(out, config, counts, total, net, complete, stop, events, stall, quiet)
    if stopped:
        raise KeyboardInterrupt
    return complete


def summary(logs, config, counts, total, net, complete, stop, events, stall, quiet=False):
    """Print the results (unless quiet) and write them, with the run's
    settings, to summary.json."""
    say_ = (lambda *args: None) if quiet else say
    res = {"complete": complete, "stop": stop, "events": list(events), "stall_s": stall, "network": net,
           "processes": counts, "values": config["values"], "window": config["window"],
           "value_size": config["value_size"], "opts": config["opts"], "learned": {}}
    try:
        with open(os.path.join(logs, "netcheck.json")) as f:
            res["baseline"] = {k: v for k, v in json.load(f).items() if k != "config"}
    except (FileNotFoundError, json.JSONDecodeError):
        res["baseline"] = None
    for r in ("client", "learner"):
        for i in range(1, counts[r] + 1):
            n = count_lines(os.path.join(logs, f"{r}{i}.out"))
            res["learned"][f"{r}{i}"] = n
            say_(f"  {r}{i}: learned {n}/{total}")
    starts, ends, lats = [], [], []
    for i in range(1, counts["client"] + 1):
        try:
            with open(os.path.join(logs, f"client{i}.json")) as f:
                st = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        starts.append(st["start"])
        ends.append(st["end"])
        with open(os.path.join(logs, f"client{i}.lat")) as f:
            lats += [float(x) for x in f]
    res["requests"] = len(lats)
    if lats:
        lats.sort()
        res["latency_ms"] = {"median": statistics.median(lats), "mean": statistics.fmean(lats),
                             "p99": lats[int(len(lats) * 0.99)], "max": lats[-1]}
        say_(f"  latency: median {res['latency_ms']['median']:.2f} ms, "
              f"p99 {res['latency_ms']['p99']:.2f} ms ({len(lats)} requests)")
    if starts and all(e is not None for e in ends):
        secs = max(ends) - min(starts)
        res["duration_s"] = secs
        res["throughput"] = len(lats) / secs
        say_(f"  throughput: {res['throughput']:.0f} values/s ({len(lats)} in {secs:.2f} s)")
    with open(os.path.join(logs, "summary.json"), "w") as f:
        json.dump(res, f, indent=2)


if __name__ == "__main__":
    main()
