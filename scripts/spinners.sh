#!/usr/bin/env bash
# Keep every vCPU busy so that timers fire on time.
#
#   spinners.sh start | stop | status
#   spinners.sh run CMD... | interrupt
#
# In a VM, an idle vCPU halts and waits for the host to wake it up at its
# next timer. Hosts may deliver that wake-up late (macOS coalesces timers:
# a 5 ms sleep takes ~20 ms), and then netem delays are wrong. One busy loop
# per vCPU keeps them from halting. The loops run under SCHED_IDLE: they get
# a CPU only when nothing else wants it.
#
# run.py starts them when its network uses them (SPIN=on, chosen by net.sh).
# `run` runs CMD and stops the spinners when CMD ends, whatever happens: they
# only use CPU during a run. da.py runs every command this way. `interrupt`
# sends SIGINT to the command of the current `run` (da.py uses it on Ctrl+C:
# multipass does not pass the signal on to the VM).
set -euo pipefail

PIDS=/run/da-spin.pids
RUN=/run/da-run.pid

running() {
  [[ -f $PIDS ]] || return 1
  for p in $(cat $PIDS); do
    [[ -d /proc/$p ]] && return 0
  done
  return 1
}

start() {
  [[ $EUID -eq 0 ]] || { echo "spinners.sh: must run as root (use sudo)" >&2; exit 1; }
  running && return 0
  : > $PIDS
  for ((i = 0; i < $(nproc); i++)); do
    setsid chrt --idle 0 python3 -c 'while True: pass' < /dev/null > /dev/null 2>&1 &
    echo $! >> $PIDS
  done
}

stop() {
  [[ -f $PIDS ]] || return 0
  kill $(cat $PIDS) 2>/dev/null || true
  rm -f $PIDS
}

case ${1:-} in
  start)
    start
    echo "spinners started ($(nproc), SCHED_IDLE)"
    ;;
  stop)
    stop
    echo "spinners stopped"
    ;;
  run)
    shift
    [[ $# -ge 1 ]] || { echo "spinners.sh: run needs a command" >&2; exit 1; }
    echo $$ > $RUN
    # CMD (run.py, netcheck.py) may start them: stop them at the end.
    trap 'stop; rm -f $RUN' EXIT
    trap 'exit 130' INT TERM HUP
    rc=0
    "$@" || rc=$?
    exit $rc
    ;;
  interrupt)
    if [[ -f $RUN ]]; then
      pkill -INT -P "$(cat $RUN)" || true
      for ((i = 0; i < 50; i++)); do
        [[ -f $RUN ]] || exit 0
        sleep 0.1
      done
    fi
    stop
    ;;
  status)
    if running; then echo "spinners running"; else echo "spinners not running"; fi
    ;;
  *)
    awk 'NR > 1 && !/^#/ {exit} NR > 1 {sub(/^# ?/, ""); print}' "$0"; exit 1 ;;
esac
