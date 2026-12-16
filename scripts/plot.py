"""Plot latency against throughput for one or more sweeps (sweep.py's folders).

sweep.py plots each sweep at its end (in the VM), to <sweep>/plot.png. Run
this on your machine, where the logs are, to compare sweeps or change the
plot a little; it needs matplotlib. For other plots, use sweep.csv.

  plot.py logs/SWEEP [logs/SWEEP2 ...] [-o FILE] [--label NAME]... [--title T]
          [--stat median|p99|both] [--unit d|ms] [--xmax X] [--ymax Y]

One line per sweep, one point per window size W (labeled with W if there is
only one sweep). Latency is in multiples of the one-way delay d measured by
the network check (so 3 = three message delays), or in ms. The output format
follows the file's extension (png, pdf, svg, ...). Default file:
<sweep>/plot.png for one sweep, logs/plots/<name>_vs_<name>....png for several.
"""
import argparse
import json
import os
import sys

try:
    import matplotlib
    import matplotlib.pyplot as plt
except ImportError:  # sweep.py imports this module without it too
    matplotlib = plt = None

LOGS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")

COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300")
MARKERS = ("o", "s", "D", "^", "v", "P")


def load(folder):
    """A sweep as a dict: its name and its complete runs ('points', sorted by W).
    Each point has w, throughput (values/s), latency_ms and latency_d
    ({median, mean, p99, max}), d_ms and delay (the network's --delay)."""
    with open(os.path.join(folder, "sweep.json")) as f:
        sw = json.load(f)
    pts = [p for p in sw["points"] if p["complete"] and p.get("throughput")]
    return {"name": sw.get("name") or os.path.basename(os.path.normpath(folder)),
            "points": sorted(pts, key=lambda p: p["w"]), "skipped": len(sw["points"]) - len(pts)}


def draw(ax, sweeps, stat="median", unit="d", show_w=True):
    """Draw the sweeps on a matplotlib Axes: stat is median, p99 or both
    (p99 dashed); unit is d or ms."""
    stats = ("median", "p99") if stat == "both" else (stat,)
    for i, s in enumerate(sweeps):
        color, marker = COLORS[i % len(COLORS)], MARKERS[i % len(MARKERS)]
        xs = [p["throughput"] for p in s["points"]]
        for st in stats:
            ys = [p["latency_d" if unit == "d" else "latency_ms"][st] for p in s["points"]]
            label = s["name"] + (f" ({st})" if len(stats) > 1 else "")
            ax.plot(xs, ys, color=color, marker=marker, markersize=6, linewidth=2,
                    linestyle="--" if st == "p99" and len(stats) > 1 else "-", label=label)
            if show_w and st == stats[0]:
                for p, x, y in zip(s["points"], xs, ys):
                    ax.annotate(f"W={p['w']}", (x, y), textcoords="offset points",
                                xytext=(-6, 4), ha="right", fontsize=8, color="#6b6a63")
    ax.set_xlabel("throughput (values/s)")
    what = "latency" if len(stats) > 1 else f"{stats[0]} latency"
    ax.set_ylabel(f"{what} (multiples of the one-way delay d)" if unit == "d" else f"{what} (ms)")
    ax.set_xlim(left=0)
    ax.grid(True, color="#e4e3dd", linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    if len(sweeps) > 1 or len(stats) > 1:
        ax.legend(frameon=False)


def make(sweeps, out, stat="median", unit=None, title=None, xmax=None, ymax=None):
    """Plot the sweeps (from load()) to the file out; the options are plot.py's."""
    if plt is None:
        raise RuntimeError("matplotlib is not installed (see 'Setup' in README.md)")
    with_d = all(p.get("latency_d") and p.get("delay") not in ("0", None)
                 for s in sweeps for p in s["points"])
    unit = unit or ("d" if with_d else "ms")
    if unit == "d" and not with_d:
        raise ValueError("--unit d needs a network with --delay in every sweep")
    matplotlib.use("Agg")
    fig, ax = plt.subplots(figsize=(7, 4.5), layout="constrained")
    draw(ax, sweeps, stat, unit, show_w=len(sweeps) == 1)
    ax.set_ylim(bottom=0)
    if xmax:
        ax.set_xlim(right=xmax)
    if ymax:
        ax.set_ylim(top=ymax)
    if title:
        ax.set_title(title)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    fig.savefig(out, dpi=200)
    plt.close(fig)


def default_out(folders, sweeps):
    if len(folders) == 1:
        return os.path.join(folders[0], "plot.png")
    names = "_vs_".join(s["name"] for s in sweeps)
    return os.path.join(LOGS, "plots", "".join(c if c.isalnum() or c in "._-" else "-"
                                               for c in names) + ".png")


def main():
    ap = argparse.ArgumentParser(description="Plot latency against throughput for sweeps.")
    ap.add_argument("sweeps", nargs="+", help="sweep folders (with sweep.json)")
    ap.add_argument("-o", "--out", help="output file; its extension gives the format "
                    "(default: <sweep>/plot.png, or logs/plots/... for several sweeps)")
    ap.add_argument("--label", action="append", default=[],
                    help="name of a sweep in the legend, in order (default: its --name)")
    ap.add_argument("--title")
    ap.add_argument("--stat", default="median", choices=("median", "p99", "both"))
    ap.add_argument("--unit", choices=("d", "ms"),
                    help="latency unit (default d, or ms if a network has no delay)")
    ap.add_argument("--xmax", type=float, help="end of the throughput axis")
    ap.add_argument("--ymax", type=float, help="end of the latency axis")
    a = ap.parse_args()

    sweeps = []
    for folder in a.sweeps:
        try:
            sweeps.append(load(folder))
        except FileNotFoundError:
            sys.exit(f"plot.py: {folder} has no sweep.json (is it a sweep's folder?)")
    if len(a.label) > len(sweeps):
        sys.exit("plot.py: more --label than sweeps")
    for s, label in zip(sweeps, a.label):
        s["name"] = label
    for s in sweeps:
        if s["skipped"]:
            print(f"{s['name']}: {s['skipped']} incomplete run(s) left out")
    out = a.out or default_out(a.sweeps, sweeps)
    try:
        make(sweeps, out, a.stat, a.unit, a.title, a.xmax, a.ymax)
    except (RuntimeError, ValueError) as e:
        sys.exit(f"plot.py: {e}")
    print(f"Plot written to {os.path.relpath(out)}")


if __name__ == "__main__":
    main()
