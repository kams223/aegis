#!/usr/bin/env bash
#
# Start PX4 SITL instances for the Aegis smoke test.
#
#   PX4_DIR=~/PX4-Autopilot INSTANCES=2 tools/sitl/run_sitl.sh
#
# Instance 0 starts Gazebo; later instances join it with their own MAVLink
# ports (14540 + n) and PX4 system ids (n + 1), which is what
# configs/sitl.json expects.
#
# Written against the PX4 v1.14+ Gazebo (gz) targets. Older trees use the
# `sitl` target and gzclient; adapt MODEL and the PX4_* variables to match
# the version you have. Untested by the author — see README.md.
#
set -euo pipefail

PX4_DIR="${PX4_DIR:-$HOME/PX4-Autopilot}"
INSTANCES="${INSTANCES:-2}"
MODEL="${MODEL:-gz_x500}"
PX4_BIN="$PX4_DIR/build/px4_sitl_default/bin/px4"

if [[ ! -d "$PX4_DIR" ]]; then
    echo "PX4 checkout not found: $PX4_DIR" >&2
    echo "set PX4_DIR, or clone https://github.com/PX4/PX4-Autopilot" >&2
    exit 2
fi

if [[ ! -x "$PX4_BIN" ]]; then
    echo "PX4 is not built: $PX4_BIN" >&2
    echo "run: (cd \"$PX4_DIR\" && make px4_sitl $MODEL)" >&2
    exit 2
fi

cd "$PX4_DIR"

pids=()

cleanup() {
    echo
    echo "stopping PX4 SITL"
    for pid in "${pids[@]:-}"; do
        kill "$pid" 2>/dev/null || true
    done
}

trap cleanup INT TERM EXIT

echo "instance 0: Gazebo + vehicle 1 on udp:14540"
PX4_SIM_MODEL="$MODEL" "$PX4_BIN" -i 0 &
pids+=("$!")

# give Gazebo and the first vehicle time to publish heartbeats
sleep 5

for ((i = 1; i < INSTANCES; i++)); do
    port=$((14540 + i))
    system_id=$((i + 1))

    echo "instance $i: vehicle $system_id on udp:$port"

    PX4_GZ_MODEL="${MODEL#gz_}" \
    PX4_GZ_MODEL_POSE="0,$i" \
        "$PX4_BIN" -i "$i" &
    pids+=("$!")

    sleep 3
done

echo
echo "PX4 SITL is up. In another shell:"
echo "  python tools/sitl/smoke.py --config configs/sitl.json"
echo
echo "Ctrl+C stops every instance."

wait
