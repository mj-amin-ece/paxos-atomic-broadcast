"""Run the project on the experiment VM, from macOS, Windows or Linux.

  python3 da.py setup          create and start the VM (needs multipass), install
                               what the runs need
  python3 da.py run CMD...     copy the project to the VM, run CMD there as root,
                               then move the VM's logs/ into ./logs
  python3 da.py delete         delete the VM

Options (before the command):
  --native     run on this machine instead (Ubuntu 24.04 with sudo); no VM

Example:
  python3 da.py run python3 scripts/run.py --delay 5ms --jitter 1ms
"""
import argparse
import io
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
VM = "da-paxos"
REMOTE = "/home/ubuntu/paxos"
SKIP = {"logs", ".git", "__pycache__", ".DS_Store", ".venv"}
TEXT = {".sh", ".py", ".gp", ".json", ".md", ".txt", ".log"}


def die(msg):
    sys.exit(f"da.py: {msg}")


def multipass(*args, check=True, **kw):
    exe = shutil.which("multipass")
    if exe is None:
        die("multipass not found: install it from https://multipass.run")
    return subprocess.run([exe, *args], check=check, **kw)


def vm_state(vm):
    r = multipass("info", vm, "--format", "csv", check=False, capture_output=True, text=True)
    if r.returncode != 0:
        return None
    rows = r.stdout.strip().splitlines()
    header, values = rows[0].split(","), rows[1].split(",")
    return dict(zip(header, values)).get("State")


def setup(vm):
    state = vm_state(vm)
    if state is None:
        print(f"Creating VM {vm} (Ubuntu 24.04, 4 CPUs, 4 GB)...")
        multipass("launch", "24.04", "--name", vm, "--cpus", "4", "--memory", "4G", "--disk", "10G")
    elif state != "Running":
        print(f"Starting VM {vm}...")
        multipass("start", vm)
    provision(vm)
    print(f"VM {vm} is running.")


def provision(vm):
    """Packages the runs need in the VM (sweep.py's plots), also in a VM made
    before they were needed."""
    check = multipass("exec", vm, "--", "python3", "-c", "import matplotlib",
                      check=False, capture_output=True)
    if check.returncode != 0:
        print("Installing matplotlib in the VM...")
        # Output captured, not sent to DEVNULL: multipass exec hangs if its
        # stdout is /dev/null.
        r = multipass("exec", vm, "--", "bash", "-c",
                      "sudo apt-get update -q && sudo DEBIAN_FRONTEND=noninteractive "
                      "apt-get install -y -q python3-matplotlib",
                      check=False, capture_output=True, text=True)
        if r.returncode != 0:
            die(f"could not install matplotlib in the VM:\n{r.stdout[-2000:]}{r.stderr[-2000:]}")


def make_tarball(path):
    """Project as a tarball: LF line endings for text files, executable scripts."""
    with tarfile.open(path, "w:gz") as tar:
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
            for name in sorted(filenames):
                if name in SKIP:
                    continue
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
                with open(full, "rb") as f:
                    data = f.read()
                if os.path.splitext(name)[1] in TEXT:
                    data = data.replace(b"\r\n", b"\n")
                info = tarfile.TarInfo(rel)
                info.size = len(data)
                info.mode = 0o755 if name.endswith((".sh", ".py")) else 0o644
                tar.addfile(info, io.BytesIO(data))


def transfer(vm, src, dst):
    """multipass transfer, run from the file's folder: on Windows a path like
    C:\\x would be taken for the VM named C."""
    if src.startswith(vm + ":"):
        local = dst
        multipass("transfer", src, os.path.basename(local), cwd=os.path.dirname(local))
    else:
        multipass("transfer", os.path.basename(src), dst, cwd=os.path.dirname(src))


def sync(vm):
    if vm_state(vm) != "Running":
        die(f"VM {vm} is not running (python3 da.py setup)")
    with tempfile.TemporaryDirectory() as tmp:
        tgz = os.path.join(tmp, "paxos.tgz")
        make_tarball(tgz)
        transfer(vm, tgz, f"{vm}:/home/ubuntu/paxos.tgz")
    multipass("exec", vm, "--", "bash", "-c",
              f"mkdir -p {REMOTE} && tar xzf ~/paxos.tgz -C {REMOTE} && rm ~/paxos.tgz")


def run(vm, cmd, native):
    # Spinners (if the network uses them) run only while CMD runs.
    line = shlex.join(["bash", "scripts/spinners.sh", "run", *cmd])
    if native:
        r = subprocess.run(["sudo", "bash", "-c", line], cwd=ROOT)
    else:
        sync(vm)
        try:
            r = multipass("exec", vm, "--", "bash", "-c", f"cd {REMOTE} && sudo {line}", check=False)
        except KeyboardInterrupt:
            # Ctrl+C stops multipass here, not CMD in the VM: stop it there too.
            print("\nda.py: interrupted, stopping the command in the VM", file=sys.stderr)
            multipass("exec", vm, "--", "sudo", "bash", f"{REMOTE}/scripts/spinners.sh", "interrupt")
            fetch(vm)
            return 130
        fetch(vm)
    return r.returncode


def fetch(vm):
    """Move the VM's logs/ into ./logs: new run folders are added, files with
    the same name replaced, nothing else touched. The VM's copy
    is removed only once it is here."""
    multipass("exec", vm, "--", "bash", "-c",
              f"cd {REMOTE} && mkdir -p logs && sudo tar czf ~/logs.tgz logs && sudo chown ubuntu ~/logs.tgz")
    with tempfile.TemporaryDirectory() as tmp:
        tgz = os.path.join(tmp, "logs.tgz")
        transfer(vm, f"{vm}:/home/ubuntu/logs.tgz", tgz)
        with tarfile.open(tgz) as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(ROOT, filter="data")
            else:
                tar.extractall(ROOT)
    multipass("exec", vm, "--", "bash", "-c", f"sudo rm -rf {REMOTE}/logs ~/logs.tgz")


def main():
    ap = argparse.ArgumentParser(
        description="Run the project on the experiment VM.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--native", action="store_true")
    ap.add_argument("command", choices=["setup", "run", "delete"])
    ap.add_argument("args", nargs=argparse.REMAINDER)
    a = ap.parse_args()

    if a.native and platform.system() != "Linux":
        die("--native works on Linux only")
    if a.native and a.command != "run":
        die(f"'{a.command}' is for the VM; with --native there is no VM (and logs are already in ./logs)")

    if a.command == "setup":
        setup(VM)
    elif a.command == "run":
        if not a.args:
            die("run needs a command")
        sys.exit(run(VM, a.args, a.native))
    elif a.command == "delete":
        multipass("delete", "--purge", VM)


if __name__ == "__main__":
    main()
