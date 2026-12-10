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
    --target 127.0.0.1:14600 --rate 10 \
    --origin 47.397742,8.545594,488.0
```

It prints once a second: `10 records/s | intruder-1: (280, -120, 40) [global] | …`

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

## Frames and ranges

Every vehicle has to be expressed in the **same** ENU frame as the
`origin` in `configs/demo.json`. `LOCAL_POSITION_NED` is not that frame:
each PX4 instance counts from its own EKF origin, so two vehicles sharing
one Gazebo world can still report positions kilometres apart.

`radar_bridge.py` therefore prefers `GLOBAL_POSITION_INT` and converts
lat/lon/AMSL through `--origin`. Its once-a-second line tags each vehicle
`[global]` or `[local]`; if you see `[local]`, the numbers are not
comparable and ranges will be wrong.

`udp_radar` also enforces `max_range_m` (2000 m in `configs/demo.json`).
A measurement beyond that is counted in `out_of_range` and dropped rather
than handed to the tracker.

This is worth more than it sounds. The first live run used per-vehicle
local positions, which put both intruders 19–30 km away and teleporting
at roughly 200 km/s. The association gate refused to match them — which
is the gate doing its job — and the tracker produced 147 tracks from 288
detections. The resulting cycle overrun then tripped the heartbeat
failsafe on `sentinel_01`. The gate was right; the input was wrong.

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

## Camera-only run (P6)

The cameras need pixel detections. `camera_bridge.py` supplies them.

**Terminal 3** — replace the radar bridge with the camera bridge:

```bash
python tools/demo/camera_bridge.py \
    --hostiles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543 \
    --config configs/camera-only.json \
    --origin 47.397742,8.545594,488.0 \
    --noise-px 0.5
```

**Terminal 4** — Aegis runs the camera-only site:

```bash
python -m aegis.runtime --preflight --config configs/camera-only.json
python -m aegis.runtime --config configs/camera-only.json \
    --scenario live --operator none --designate none --duration 120
```

With `--operator none` and `--designate none` Aegis does nothing on its
own: you send the sentinel to investigate, lock the track, and engage the
interceptor from the console (`AEGIS_OPERATOR_NAME` set, then the buttons
in the tracks table).

### Modes

`--mode oracle` (default) reads the intruders' MAVLink positions and
projects them into both camera images. It stands in for a detector: the
geometry is real, the detection is not. This is the mode the tests cover.

`--mode gz` would read Gazebo camera images and run
`perception.detector` on them. It needs a working gz image transport and
a model runtime, and has **never been run**. The bridge refuses it
explicitly rather than pretending.

### What to expect

Tracks appear from cameras only, with a `sensor_mix` advisory already
saying accuracy falls off with distance. If tracks are jittery, raise
`--noise-px` realism by lowering it; if nothing appears, check the
intruders are above the cameras' horizon (the cameras look along +z, the
`translation_m` z is their height).
