"""Pre-run check of the simulated network (as root, after `net.sh up`;
run.py runs it before every run).

1. Timers: sleeps must be accurate, or netem delays are wrong. In VMs,
   spinners keep the vCPUs awake (see spinners.sh); if a check fails
   without them (e.g. on a host that was not detected as a VM), they are
   started here and the checks run again. If that fixes it, the network
   is switched to SPIN=on, and the run keeps them.
2. Latency: UDP round trips between two hosts, compared with 2 x delay.
3. Bandwidth: one host sends as fast as it can, compared with the rate.

The measured values are the performance baseline, written as JSON.

  netcheck.py [--out logs/netcheck.json]
"""
import argparse
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time

STATE = "/run/da-net.env"
SPIN_PIDS = "/run/da-spin.pids"
SPINNERS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spinners.sh")
PORT = 9999
PING_COUNT = 200
BLAST_SECS = 2.0  # length of the bandwidth test at the configured rate
PAYLOAD = 1400
WIRE_OVERHEAD = 42  # Ethernet + IP + UDP headers, as counted by netem


def parse_time(s):
    """'5ms' -> seconds"""
    m = re.fullmatch(r"([\d.]+)(us|ms|s)?", s)
    if not m:
        raise ValueError(f"bad time {s!r}")
    return float(m[1]) * {"us": 1e-6, "ms": 1e-3, "s": 1, None: 1e-6}[m[2]]


def parse_rate(s):
    """'10mbit' -> bits per second"""
    m = re.fullmatch(r"([\d.]+)(bit|kbit|mbit|gbit)?", s.lower())
    if not m:
        raise ValueError(f"bad rate {s!r}")
    return float(m[1]) * {"bit": 1, "kbit": 1e3, "mbit": 1e6, "gbit": 1e9, None: 1}[m[2]]


# --- Helpers run inside the namespaces ---

def echo(addr):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(addr)
    while True:
        msg, src = s.recvfrom(2048)
        s.sendto(msg, src)


def ping(addr, count):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(1)
    rtts, lost = [], 0
    for i in range(count):
        t = time.perf_counter()
        s.sendto(str(i).encode(), addr)
        try:
            while s.recv(2048) != str(i).encode():
                pass
            rtts.append(time.perf_counter() - t)
        except socket.timeout:
            lost += 1
    print(json.dumps({"rtts": rtts, "lost": lost}))


def sink(addr, secs):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(addr)
    s.settimeout(secs + 2)
    first = last = None
    n = 0
    try:
        while True:
            s.recv(65536)
            last = time.perf_counter()
            if first is None:
                first = last
            else:
                n += 1  # packets after the first one, over [first, last]
            s.settimeout(0.5)
    except socket.timeout:
        pass
    span = (last - first) if n else 0
    print(json.dumps({"packets": n, "secs": span}))


def blast(addr, count):
    """Send count packets as fast as possible. netem does not push back on
    the sender, so sending for a fixed time would queue far more than the
    link can carry in that time."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    data = b"x" * PAYLOAD
    for _ in range(count):
        s.sendto(data, addr)


# --- Checks run in the root namespace ---

def in_ns(host, *args):
    return [
        "ip", "netns", "exec", f"da-h{host}",
        sys.executable, os.path.abspath(__file__), *args,
    ]


def queued_packets(cfg):
    """Packets waiting in the qdiscs of all links (leftovers of earlier runs)."""
    total = 0
    for i in range(1, int(cfg["N"]) + 1):
        for cmd in (["tc", "-s", "qdisc", "show", "dev", f"da-v{i}"],
                    ["ip", "netns", "exec", f"da-h{i}", "tc", "-s", "qdisc", "show", "dev", "eth0"]):
            out = subprocess.run(cmd, capture_output=True, text=True).stdout
            total += sum(int(p) for p in re.findall(r"backlog \S+ (\d+)p", out))
    return total


def check_idle(cfg):
    for _ in range(20):
        n = queued_packets(cfg)
        if n == 0:
            return True
        time.sleep(0.1)
    print(f"  network busy: {n} packets still queued (is something still running?"
          " `net.sh up` again resets the network) -> FAIL")
    return False


def timer_overshoot():
    """Worst median overshoot (s) of 1, 5 and 20 ms sleeps."""
    worst = 0
    for d in (0.001, 0.005, 0.02):
        xs = []
        for _ in range(20):
            t = time.perf_counter()
            time.sleep(d)
            xs.append(time.perf_counter() - t - d)
        worst = max(worst, statistics.median(xs))
    return worst


def spinners_running():
    try:
        pids = open(SPIN_PIDS).read().split()
    except FileNotFoundError:
        return False
    return any(os.path.exists(f"/proc/{p}") for p in pids)


def start_spinners():
    subprocess.run(["bash", SPINNERS, "start"], check=True, stdout=subprocess.DEVNULL)
    time.sleep(0.5)


def stop_spinners():
    subprocess.run(["bash", SPINNERS, "stop"], check=True, stdout=subprocess.DEVNULL)


def set_spin_on():
    lines = [l for l in open(STATE).read().splitlines() if not l.startswith("SPIN=")]
    with open(STATE, "w") as f:
        f.write("\n".join(lines + ["SPIN=on"]) + "\n")


def check_timers():
    over = timer_overshoot()
    ok = over <= 0.0005
    print(f"  timers: sleeps overshoot by {over * 1e3:.2f} ms -> {'OK' if ok else 'FAIL'}")
    return {"timer_overshoot_ms": over * 1e3, "timers_ok": ok}


def check_latency(cfg):
    dst = (f"{cfg['PREFIX']}.2", PORT)
    srv = subprocess.Popen(in_ns(2, "--echo", f"{dst[0]}:{dst[1]}"))
    try:
        time.sleep(0.3)
        out = subprocess.run(in_ns(1, "--ping", f"{dst[0]}:{dst[1]}", str(PING_COUNT)),
                             capture_output=True, text=True, check=True).stdout
    finally:
        srv.kill()
        srv.wait()
    res = json.loads(out)
    rtts = sorted(res["rtts"])
    if not rtts:
        print("  latency: no replies -> FAIL")
        return {"latency_ok": False}
    med = statistics.median(rtts)
    p99 = rtts[int(len(rtts) * 0.99)]
    expected = 2 * parse_time(cfg["DELAY"])
    ok = res["lost"] == 0 or cfg["LOSS"] not in ("0", "0%")
    ok = ok and abs(med - expected) <= 0.0005 + 0.1 * expected
    print(f"  latency: RTT median {med * 1e3:.2f} ms, p99 {p99 * 1e3:.2f} ms, "
          f"lost {res['lost']}/{PING_COUNT} (expected {expected * 1e3:.2f} ms) "
          f"-> {'OK' if ok else 'FAIL'}")
    return {"rtt_median_ms": med * 1e3, "rtt_p99_ms": p99 * 1e3,
            "one_way_ms": med * 1e3 / 2, "ping_lost": res["lost"],
            "rtt_expected_ms": expected * 1e3, "latency_ok": ok}


def check_bandwidth(cfg):
    if cfg["RATE"] == "0":
        print("  bandwidth: no rate limit set, skipped")
        return {"bandwidth_ok": True}
    expected = parse_rate(cfg["RATE"])
    count = int(1.2 * BLAST_SECS * expected / ((PAYLOAD + WIRE_OVERHEAD) * 8))
    dst = f"{cfg['PREFIX']}.2:{PORT}"
    srv = subprocess.Popen(in_ns(2, "--sink", dst, str(BLAST_SECS)),
                           stdout=subprocess.PIPE, text=True)
    time.sleep(0.3)
    subprocess.run(in_ns(1, "--blast", dst, str(count)), check=True)
    res = json.loads(srv.communicate()[0])
    bps = res["packets"] * (PAYLOAD + WIRE_OVERHEAD) * 8 / res["secs"] if res["secs"] else 0
    ok = abs(bps - expected) <= 0.1 * expected
    print(f"  bandwidth: {bps / 1e6:.2f} Mbit/s (expected {expected / 1e6:.2f}) "
          f"-> {'OK' if ok else 'FAIL'}")
    return {"bandwidth_mbit": bps / 1e6, "bandwidth_expected_mbit": expected / 1e6,
            "bandwidth_ok": ok}


def main():
    helpers = {"--echo": echo, "--ping": ping, "--sink": sink, "--blast": blast}
    if len(sys.argv) > 1 and sys.argv[1] in helpers:
        host, port = sys.argv[2].split(":")
        extra = [float(a) if "." in a else int(a) for a in sys.argv[3:]]
        helpers[sys.argv[1]]((host, int(port)), *extra)
        return

    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(description="Check the simulated network.")
    ap.add_argument("--out", default="logs/netcheck.json")
    a = ap.parse_args()

    if os.geteuid() != 0:
        sys.exit("netcheck: must run as root (use sudo)")
    try:
        cfg = dict(line.strip().split("=", 1) for line in open(STATE) if "=" in line)
    except FileNotFoundError:
        sys.exit("netcheck: network is down (run scripts/net.sh up N first)")

    print(f"Network: {cfg['N']} hosts, delay {cfg['DELAY']} jitter {cfg['JITTER']} "
          f"rate {cfg['RATE']} loss {cfg['LOSS']} duplicate {cfg.get('DUPLICATE', '0')}")
    res = {"config": cfg}
    if not check_idle(cfg):
        sys.exit(1)
    res |= check_timers()
    res |= check_latency(cfg)
    # Late timers can come and go with the host's load, so a failure of
    # either check (not only the timer one) is a reason to try spinners.
    if not (res["timers_ok"] and res["latency_ok"]) and not spinners_running():
        print("  starting spinners and checking again")
        start_spinners()
        res |= check_timers()
        res |= check_latency(cfg)
        if res["timers_ok"] and res["latency_ok"]:
            set_spin_on()
            print("  spinners fixed it: the run uses them")
        else:
            stop_spinners()
    res["spinners"] = spinners_running()
    print(f"  spinners: {'running' if res['spinners'] else 'off'}")
    res |= check_bandwidth(cfg)
    res["ok"] = res["timers_ok"] and res["latency_ok"] and res["bandwidth_ok"]

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(res, f, indent=2)
    print(f"{'OK' if res['ok'] else 'FAILED'}: baseline written to {a.out}")
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
