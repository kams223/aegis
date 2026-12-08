# SITL rig

Run Aegis against **PX4 software-in-the-loop** with Gazebo, so the MAVLink
adapter is exercised against a real autopilot implementation without any
hardware.

> **Status: unexecuted by the author.** These files were written against
> the PX4 SITL conventions and the MAVLink spec, but PX4, Gazebo, and
> pymavlink are not installed where they were written, so nothing here has
> ever run. Treat the first attempt as a debugging session, not a
> verification.

## What you get

| File | Purpose |
|---|---|
| `run_sitl.sh` | Starts N PX4 instances against an existing `PX4-Autopilot` checkout |
| `smoke.py` | Connect, prove the guard refuses while SAFE, grant, arm, take off, fly a square, RTL |
| `../../configs/sitl.json` | Aegis pointing at the two SITL vehicles |
| `../../tests/sitl/` | Gated integration tests |

There is deliberately **no container recipe**. The PX4 simulation images
change tag and entrypoint between releases, and shipping an unverified
compose file would look like a working path when it is not. If you want
one, build it against the PX4 version you actually run.

## Vehicle map

| Vehicle | MAVLink endpoint | PX4 instance | System id |
|---|---|---|---|
| `interceptor_01` | `udp:127.0.0.1:14540` | 0 | 1 |
| `sentinel_01` | `udp:127.0.0.1:14541` | 1 | 2 |

Aegis connects as a MAVLink client on those ports with `source_system`
255 and the matching `target_system`.

## Prerequisites

- A built PX4 checkout: `(cd "$PX4_DIR" && make px4_sitl gz_x500)`.
- Gazebo compatible with that PX4 version.
- `pip install -r requirements.txt` — this includes `pymavlink`.
- Ports 14540, 14541, and 14550–14551 free.

## Run it

```bash
export PX4_DIR="$HOME/PX4-Autopilot"
tools/sitl/run_sitl.sh          # Gazebo + two vehicles, Ctrl+C to stop
```

In another shell:

```bash
python tools/sitl/smoke.py --config configs/sitl.json
```

`smoke.py` prints each transition and exits non-zero if the sequence does
not progress: `2` for a missing configuration, `1` for a link or flight
failure. It is the first thing to run — if it fails, the problem is the
link or the adapter, not the rest of Aegis.

Gated tests:

```bash
AEGIS_SITL=1 python -m pytest tests/sitl -v
```

`tests/sitl` is only collected when `AEGIS_SITL=1`, so an ordinary test
run never depends on a simulator being up. There is no CI job for it:
GitHub-hosted runners have no PX4 or Gazebo, and a job that always fails
is worse than no job. Run it locally or on a runner you control.

## What the smoke sequence checks

1. **Connect** — a heartbeat arrives within the adapter timeout.
2. **Refuse** — a command while the vehicle is `SAFE` raises
   `AuthorityDenied`. This is asserted, not assumed.
3. **Grant and arm** — authority moves to `AEGIS`, then the vehicle arms.
4. **Takeoff** — the script waits for altitude rather than trusting the
   command.
5. **Square** — four waypoints at 15 m, exercising ENU→NED both ways.
   Setpoints are streamed at 5 Hz because PX4 leaves offboard mode if they
   stop for more than about half a second.
6. **RTL** — control returns to the autopilot.

## Known unknowns

These are what the first real run should confirm, in order. Each is a
place where the spec is clear but implementations differ.

1. **Offboard entry** — the adapter sends `MAV_CMD_DO_SET_MODE` with
   PX4's custom main mode 6. ArduPilot uses different numbering, and PX4
   may require the mode request to repeat until acknowledged.
2. **Setpoint streaming** — PX4 drops out of offboard mode in ~0.5 s
   without setpoints. The controllers stream every cycle, and `smoke.py`
   streams at 5 Hz; anything slower will drift.
3. **`MAV_CMD_NAV_TAKEOFF` param 7 as altitude** — correct per spec, but
   PX4 may prefer climbing from the current altitude.
4. **`type_mask`** for `SET_POSITION_TARGET_LOCAL_NED` — position, plus
   yaw when given.
5. **`LOCAL_POSITION_NED` availability** at connect time; it needs a local
   origin, which PX4 establishes shortly after boot.
6. **`DO_CHANGE_SPEED`** with param 1 = 1 (groundspeed).
7. **Port and system-id numbering** per instance, which changed between
   PX4 releases.

## Safety

SITL flies nothing, but the smoke script arms a vehicle and commands
movement. Do not point it at a port where a real aircraft is connected.
The authority guard makes that harder to do by accident — vehicles start
`SAFE` and only an explicit grant releases them — but it cannot tell a
simulator from hardware.
