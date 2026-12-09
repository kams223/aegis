# Gazebo demo

Watch Aegis do the whole job in a simulated world: a ground radar sees
two intruders coming in, Aegis tracks them, identifies them as drones,
declares them hostile inside the protected volume, and flies an
interceptor out to them.

## Topology

Four PX4 SITL instances in one Gazebo world. Aegis commands the first
two; the last two are the problem.

| PX4 instance | MAVLink port | Sysid | Role |
|---|---|---|---|
| 0 | 14540 | 1 | `sentinel_01` — Aegis |
| 1 | 14541 | 2 | `interceptor_01` — Aegis |
| 2 | 14542 | 3 | `intruder-1` |
| 3 | 14543 | 4 | `intruder-2` |

There is no radar in Gazebo, so `radar_bridge.py` stands in for one: it
reads the intruders' positions over MAVLink and emits noisy polar
measurements to Aegis's `udp_radar` sensor. That is the same interface a
real radar would use.

## Run it

**Terminal 1 — the world**

```bash
INSTANCES=4 PX4_DIR="$HOME/PX4-Autopilot" tools/sitl/run_sitl.sh
```

**Terminal 2 — fly the intruders in**

```bash
python tools/demo/fly_hostiles.py \
    --vehicles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543 \
    --altitude 40 --range 300 --speed 8
```

They take off, then fly toward the site on two bearings 45° apart.

**Terminal 3 — the radar**

```bash
python tools/demo/radar_bridge.py \
    --hostiles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543 \
    --target 127.0.0.1:14600 --rate 10
```

It prints once a second: `10 records/s | intruder-1: (280, -120, 40) | …`

**Terminal 4 — Aegis**

```bash
python -m aegis.runtime --preflight --config configs/demo.json
python -m aegis.runtime --config configs/demo.json \
    --scenario live --operator approve --designate zone \
    --duration 120 --record demo.ndjson
```

## What you should see

In terminal 4, in order:

1. `track T-… threat NONE`, then `threat LOW` as confirmation builds —
   the track needs three detections before Aegis believes it.
2. `SIMULATED OPERATOR DESIGNATION: … declared hostile` once the
   intruder is inside the protected volume and the threat score passes
   `min_threat_for_engagement`.
3. `SIMULATED OPERATOR APPROVAL for ENG-…` — the engagement is queued
   and approved.
4. In Gazebo, `interceptor_01` takes off and flies at the intruder.
5. `engagements success=1` (or `range reached yes` in the report).

Then `demo.ndjson` holds the whole session — detections with their
covariances, the designation, the engagement — and replays through the
replay adapter.

## What is real and what is not

| Real | Faked |
|---|---|
| PX4 flight, arming, offboard setpoints, RTL | The radar (a bridge reading true positions) |
| Aegis fusion, tracking, IFF, threat, ROE | The intruders' intent (a scripted approach) |
| Authority, failsafe, degradation, recording | The approval step (see below) |

**The approval is a policy flag, not a click.** `--operator approve`
auto-approves inside the headless runner. Wiring the browser console to
a live MAVLink session is not done yet; today the console serves the
simulated `AegisService`, not this runner. Use `--operator deny` to watch
the same approach be detected and *not* engaged — that comparison is the
point of the demo.

## If nothing happens

- **No tracks**: check terminal 3 prints records. If it says `waiting`,
  the bridge is not receiving positions — the intruders are not armed or
  the ports are wrong.
- **Tracks, no designation**: the intruder has not entered the protected
  volume yet, or the threat score is under `min_threat_for_engagement`.
  Look for `threat LOW`.
- **`NOT READY` from preflight**: fix it. That is what the gate is for.
- **Engagement queued but nothing flies**: the interceptor is not
  connected; Aegis logs `no MAVLink heartbeat`.
