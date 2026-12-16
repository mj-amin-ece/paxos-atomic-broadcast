"""Measure latency against throughput (as root): one experiment per window size W,
all on one network.

The network is brought up and checked once (netcheck.json in the sweep's
folder); before each run, the sweep waits until nothing from the previous run
is still queued in it. Each run goes to a subfolder of the sweep's folder,
logs/<date>_<time>[_NAME]/w<W>/, like a run.py folder (with a copy of the
baseline). The sweep's folder also gets, after every run:
  sweep.json  the settings and one point per run (throughput, latency in ms
              and in multiples of the one-way delay d)
  sweep.csv   the same points, as a table
and at the end (also when interrupted):
  plot.png    latency against throughput (plot.py's defaults; run plot.py on
              the host for other options or to compare sweeps)

  sweep.py [-w 1,2,4,8,16,32,64,128] [-n auto] [run.py options...]

-n auto gives each client max(200, 20 x W) values, so that every run is
long compared with its window.
"""
import copy
import csv
import json
import os
import shutil
import sys
import time

import plot
from netcheck import queued_packets
from run import LOGS, arg_parser, die, experiment, net_down, network_up, prepare, run_folder, say

CSV_FIELDS = ("w", "n", "complete", "throughput", "lat_median_ms", "lat_p99_ms",
              "d_ms", "lat_median_d", "lat_p99_d", "folder")


def windows(s):
    try:
        ws = [int(x) for x in s.split(",")]
    except ValueError:
        raise ValueError(f"not a list of numbers: {s!r}")
    if not ws or min(ws) < 1:
        raise ValueError("windows must be at least 1")
    return ws


def point(out, w, n, sub):
    """One run's results, from its summary.json."""
    p = {"w": w, "n": n, "folder": sub, "complete": False}
    try:
        with open(os.path.join(out, sub, "summary.json")) as f:
            s = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return p
    p["complete"] = s["complete"]
    p["delay"] = s["network"].get("DELAY")
    p["throughput"] = s.get("throughput")
    p["latency_ms"] = s.get("latency_ms")
    p["d_ms"] = (s.get("baseline") or {}).get("one_way_ms")
    if p["latency_ms"] and p["d_ms"]:
        p["latency_d"] = {k: v / p["d_ms"] for k, v in p["latency_ms"].items()}
    return p


def save(out, sweep):
    with open(os.path.join(out, "sweep.json"), "w") as f:
        json.dump(sweep, f, indent=2)
    with open(os.path.join(out, "sweep.csv"), "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(CSV_FIELDS)
        for p in sweep["points"]:
            lm, ld = p.get("latency_ms") or {}, p.get("latency_d") or {}
            wr.writerow([p["w"], p["n"], p["complete"], p.get("throughput"),
                         lm.get("median"), lm.get("p99"), p.get("d_ms"),
                         ld.get("median"), ld.get("p99"), p["folder"]])


def drain(net, limit=30):
    """Wait until nothing is queued in the network: a late message of the
    previous run must not reach the next one's processes."""
    deadline = time.monotonic() + limit
    while queued_packets(net):
        if time.monotonic() > deadline:
            die(f"the network still has queued messages after {limit} s")
        time.sleep(0.1)


def main():
    ap = arg_parser(description="Run one experiment per window size, on one network; "
                    "the other options are run.py's.", conflict_handler="resolve")
    ap.add_argument("-w", "--windows", type=windows, default=[1, 2, 4, 8, 16, 32, 64, 128],
                    help="window sizes, comma-separated (default 1,2,4,...,128)")
    ap.add_argument("-n", "--values", default="auto",
                    help="values per client, or auto: max(200, 20 x W) (default)")
    a = ap.parse_args()
    if a.values != "auto" and not a.values.isdigit():
        die("-n must be a number or auto")
    counts = prepare(a)

    folder = run_folder(a.name)
    out = os.path.join(LOGS, folder)
    sweep = {"name": a.name, "windows": a.windows, "values": a.values,
             "options": {k: v for k, v in vars(a).items() if k not in ("windows", "values")},
             "points": []}
    save(out, sweep)
    started = time.monotonic()
    complete = False
    try:
        net = network_up(a, sum(counts.values()), out)
        for i, w in enumerate(a.windows, 1):
            n = max(200, 20 * w) if a.values == "auto" else int(a.values)
            sub = f"w{w}"
            say(f"=== Sweep run {i}/{len(a.windows)}: W={w}, {n} values per client ===")
            drain(net)
            os.makedirs(os.path.join(out, sub))
            shutil.copy(os.path.join(out, "netcheck.json"), os.path.join(out, sub))
            r = copy.copy(a)
            r.window, r.values = w, n
            try:
                experiment(r, counts, net, os.path.join(out, sub))
            finally:  # also when interrupted: the run's summary is written
                sweep["points"].append(point(out, w, n, sub))
                save(out, sweep)
        complete = all(p["complete"] for p in sweep["points"])
    except KeyboardInterrupt:
        say("sweep interrupted")
    finally:
        net_down()
        say("network down")

    say(f"\nSweep: {len(sweep['points'])} runs in {time.monotonic() - started:.0f} s")
    say(f"  {'W':>4}  {'values/s':>9}  {'median':>9}  {'p99':>9}  {'median/d':>8}")
    for p in sweep["points"]:
        if not p.get("latency_ms") or p.get("throughput") is None:
            say(f"  {p['w']:>4}  no results ({p['folder']}/)")
            continue
        ld = p.get("latency_d", {}).get("median")
        say(f"  {p['w']:>4}  {p['throughput']:>9.0f}  {p['latency_ms']['median']:>6.2f} ms"
            f"  {p['latency_ms']['p99']:>6.2f} ms  {'-' if ld is None else f'{ld:.2f}':>8}"
            + ("" if p["complete"] else "  INCOMPLETE"))
    try:
        plot.make([plot.load(out)], os.path.join(out, "plot.png"))
        say(f"Plot: logs/{folder}/plot.png")
    except Exception as e:  # the results are saved anyway
        say(f"no plot: {e}")
    say(f"{'Done' if complete else 'INCOMPLETE'}: sweep in logs/{folder}/")
    sys.exit(0 if complete else 1)


if __name__ == "__main__":
    main()
