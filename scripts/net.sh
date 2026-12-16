#!/usr/bin/env bash
# Simulated network: one network namespace per process, all on one bridge.
#
#   net.sh up N [--delay 5ms] [--jitter 1ms] [--rate 10mbit] [--loss 0%]
#               [--duplicate 0%] [--spin auto|on|off]
#   net.sh down
#   net.sh status
#
# Host i is namespace da-h$i with address 10.213.0.$i (i = 1..N).
# Delay, jitter, loss and duplication apply where packets enter a host, so every receiver
# sees its own delay (and messages from different senders can be reordered).
# Rate limits each host's outgoing link: a host sending k copies pays k times.
# In a VM, spinners keep the vCPUs awake during runs, so that timers (and
# netem delays) are accurate; see spinners.sh. --spin auto (the default)
# uses them in VMs only. net.sh only records the choice; run.py starts
# them, and `net.sh down` (or the end of the da.py command) stops them.
# Must run as root, on Ubuntu 24.04 (VM or native).
set -euo pipefail

PREFIX=10.213.0
BR=da-br0
STATE=/run/da-net.env
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# Packets queued per link. netem does not block a fast sender, it queues:
# this bounds memory use and queueing delay; beyond it, packets are dropped.
QLIMIT=100000

die() { echo "net.sh: $*" >&2; exit 1; }

mac() { printf '02:da:00:00:00:%02x' "$1"; }

check_env() {
  [[ $EUID -eq 0 ]] || die "must run as root (use sudo)"
  for t in ip tc sysctl modprobe; do
    command -v $t >/dev/null || die "missing '$t' (sudo apt install iproute2 kmod)"
  done
  modprobe sch_netem 2>/dev/null || true
  ip link add da-probe type dummy 2>/dev/null || die "cannot create network devices"
  if ! tc qdisc add dev da-probe root netem delay 1ms 2>/dev/null; then
    ip link del da-probe
    die "the kernel has no netem support (sudo apt install linux-modules-extra-\$(uname -r))"
  fi
  ip link del da-probe
}

down() {
  bash "$HERE/spinners.sh" stop > /dev/null
  for ns in $(ip netns list | awk '/^da-h[0-9]+/ {print $1}'); do
    ip netns pids "$ns" | xargs -r kill -9 2>/dev/null || true
  done
  # Delete the veth pairs explicitly: deleting a namespace removes them
  # asynchronously, and a quick `up` would then find them still there.
  for v in $(ip -o link show | awk -F'[ :@]+' '$2 ~ /^da-v[0-9]+$/ {print $2}'); do
    ip link del "$v"
  done
  for ns in $(ip netns list | awk '/^da-h[0-9]+/ {print $1}'); do
    ip netns del "$ns"
  done
  ip link del $BR 2>/dev/null || true
  rm -f $STATE
}

up() {
  local n=$1; shift
  [[ $n =~ ^[0-9]+$ ]] && (( n >= 2 && n <= 250 )) || die "N must be between 2 and 250"
  local delay=0 jitter=0 rate=0 loss=0 duplicate=0 spin=auto
  while [[ $# -gt 0 ]]; do
    case $1 in
      --delay) delay=$2; shift 2 ;;
      --jitter) jitter=$2; shift 2 ;;
      --rate) rate=$2; shift 2 ;;
      --loss) loss=$2; shift 2 ;;
      --duplicate) duplicate=$2; shift 2 ;;
      --spin) spin=$2; shift 2 ;;
      *) die "unknown option $1" ;;
    esac
  done
  [[ $jitter == 0 || $delay != 0 ]] || die "--jitter needs --delay"
  [[ $spin =~ ^(auto|on|off)$ ]] || die "--spin must be auto, on or off"
  if [[ $spin == auto ]]; then
    if systemd-detect-virt -q 2>/dev/null; then spin=on; else spin=off; fi
  fi

  check_env
  down

  # Room for bursts in the receive buffers (raise only, never lower).
  for k in rmem_max wmem_max; do
    (( $(sysctl -n net.core.$k) >= 16777216 )) || sysctl -qw net.core.$k=16777216
  done

  ip link add $BR type bridge
  # If br_netfilter is loaded (e.g. by Docker), keep iptables out of the bridge.
  ip link set $BR type bridge nf_call_iptables 0 nf_call_ip6tables 0 nf_call_arptables 0 2>/dev/null || true
  ip link set $BR up

  local rx=()
  if [[ $delay != 0 ]]; then
    rx+=(delay "$delay")
    [[ $jitter == 0 ]] || rx+=("$jitter" distribution normal)
  fi
  [[ $loss == 0 || $loss == 0% ]] || rx+=(loss "$loss")
  [[ $duplicate == 0 || $duplicate == 0% ]] || rx+=(duplicate "$duplicate")

  for ((i = 1; i <= n; i++)); do
    local ns=da-h$i
    ip netns add $ns
    # No IPv6: no background traffic on the simulated links.
    ip netns exec $ns sysctl -qw net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1
    ip link add da-v$i type veth peer name eth0 netns $ns
    ip -n $ns link set eth0 address "$(mac $i)"
    ip -n $ns addr add $PREFIX.$i/24 dev eth0
    ip -n $ns link set lo up
    ip -n $ns link set eth0 up
    ip link set da-v$i master $BR up
    if (( ${#rx[@]} )); then
      tc qdisc add dev da-v$i root netem "${rx[@]}" limit "$QLIMIT"
    fi
    if [[ $rate != 0 ]]; then
      ip netns exec $ns tc qdisc add dev eth0 root netem rate "$rate" limit "$QLIMIT"
    fi
  done

  # Static ARP entries: no ARP traffic or first-packet delays.
  for ((i = 1; i <= n; i++)); do
    for ((j = 1; j <= n; j++)); do
      (( i == j )) || ip -n da-h$i neigh replace $PREFIX.$j lladdr "$(mac $j)" dev eth0 nud permanent
    done
  done

  printf 'N=%s\nPREFIX=%s\nDELAY=%s\nJITTER=%s\nRATE=%s\nLOSS=%s\nDUPLICATE=%s\nSPIN=%s\n' \
    "$n" "$PREFIX" "$delay" "$jitter" "$rate" "$loss" "$duplicate" "$spin" > $STATE
  [[ $spin == off ]] || spin="on (during runs)"
  echo "network up: $n hosts ($PREFIX.1-$n), delay $delay jitter $jitter rate $rate loss $loss duplicate $duplicate, spinners $spin"
}

status() {
  [[ -f $STATE ]] || { echo "network down"; return; }
  cat $STATE
  bash "$HERE/spinners.sh" status
  tc qdisc show dev da-v1 | head -1
  ip netns exec da-h1 tc qdisc show dev eth0 | head -1
}

case ${1:-} in
  up) shift; [[ $# -ge 1 ]] || die "usage: net.sh up N [options]"; up "$@" ;;
  down) [[ $EUID -eq 0 ]] || die "must run as root (use sudo)"; down; echo "network down" ;;
  status) status ;;
  *) awk 'NR > 1 && !/^#/ {exit} NR > 1 {sub(/^# ?/, ""); print}' "$0"; exit 1 ;;
esac
