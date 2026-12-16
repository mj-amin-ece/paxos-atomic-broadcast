"""Check what the learners (clients included) of a run learned, in their .out
files (test.py runs these checks after every test):

  V  validity     every value learned was submitted
  U  exactly once no learner learns a value twice
  A  agreement    learners learn the values in the same order: of any two
                  .out files, one is the beginning of the other
  L  liveness     every learner learned every value
  S  single value (Synod) every learner learned exactly one value

A run's folder is checked for V, U, A and L; a sweep's folder, run by run.
Runs on the host too (plain Python).

  check.py FOLDER...
"""
import json
import os
import sys

NAMES = {"V": "validity", "U": "exactly once", "A": "agreement",
         "L": "liveness", "S": "single value"}


def read_out(path):
    try:
        with open(path) as f:
            return [line.strip() for line in f]
    except FileNotFoundError:
        return []


def parse(line):
    """'1 5' -> (1, 5); None if malformed."""
    try:
        c, s = line.split()
        return int(c), int(s)
    except ValueError:
        return None


def check(folder, checks="VUAL", exclude=()):
    """Run the checks on a run's folder: {check: None if it passed, else the
    first violation}. Processes in `exclude` (e.g. killed ones) are not
    required to learn every value (L, S), but their output must be valid."""
    with open(os.path.join(folder, "config.json")) as f:
        cfg = json.load(f)
    clients, n = len(cfg["processes"]["clients"]), cfg["values"]
    names = [f"{g[:-1]}{i}" for g in ("clients", "learners")
             for i in sorted(cfg["processes"][g], key=int)]
    outs = {name: read_out(os.path.join(folder, name + ".out")) for name in names}
    required = [name for name in names if name not in exclude]
    res = {}

    if "V" in checks:
        res["V"] = None
        for name, lines in outs.items():
            bad = next((k for k, l in enumerate(lines)
                        if (r := parse(l)) is None or not (1 <= r[0] <= clients and 0 <= r[1] < n)), None)
            if bad is not None:
                res["V"] = f"{name} line {bad + 1}: {lines[bad]!r} was never submitted"
                break

    if "U" in checks:
        res["U"] = None
        for name, lines in outs.items():
            seen = {}
            for k, l in enumerate(lines):
                if l in seen:
                    res["U"] = f"{name} line {k + 1}: {l} again (first at line {seen[l] + 1})"
                    break
                seen[l] = k
            if res["U"]:
                break

    if "A" in checks:
        res["A"] = None
        ref = max(names, key=lambda name: len(outs[name]))
        for name in names:
            k = next((k for k, (x, y) in enumerate(zip(outs[name], outs[ref])) if x != y), None)
            if k is not None:
                res["A"] = f"{name} line {k + 1}: {outs[name][k]}, {ref} has {outs[ref][k]}"
                break

    if "L" in checks:
        res["L"] = None
        everything = {(c, s) for c in range(1, clients + 1) for s in range(n)}
        for name in required:
            missing = everything - {parse(l) for l in outs[name]}
            if missing:
                res["L"] = (f"{name} learned {len(everything) - len(missing)} of "
                            f"{len(everything)} values; missing e.g. {' '.join(map(str, min(missing)))}")
                break

    if "S" in checks:
        res["S"] = None
        for name in required:
            if len(outs[name]) != 1:
                res["S"] = f"{name} learned {len(outs[name])} values"
                break
    return res


def report(res, indent="  "):
    for c, msg in res.items():
        print(f"{indent}{c} {NAMES[c]:<12} {'OK' if msg is None else 'FAIL: ' + msg}")


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    ok = True
    for folder in sys.argv[1:]:
        if os.path.exists(os.path.join(folder, "sweep.json")):
            runs = sorted((d for d in os.listdir(folder)
                           if os.path.exists(os.path.join(folder, d, "config.json"))),
                          key=lambda d: (len(d), d))
            runs = [os.path.join(folder, d) for d in runs]
        else:
            runs = [folder]
        for run in runs:
            if not os.path.exists(os.path.join(run, "config.json")):
                sys.exit(f"check.py: {run} is not a run's or a sweep's folder")
            print(run)
            res = check(run)
            report(res)
            ok = ok and all(m is None for m in res.values())
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
