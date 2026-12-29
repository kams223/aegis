# Aegis

[![Aegis Tests](https://github.com/kams223/aegis/actions/workflows/tests.yml/badge.svg)](https://github.com/kams223/aegis/actions/workflows/tests.yml)

Aegis is an autonomous counter-drone (C-UAS) system. It detects uncooperative drones with a heterogeneous sensor mesh, fuses those observations into precise three-dimensional tracks, assesses them, and dispatches its own drones — Sentinels to investigate and confirm, Interceptors to pursue and neutralize.

The intended end-to-end loop is fully autonomous: **sense → fuse → localize → identify → assess → assign → investigate → intercept → counter → confirm → audit.**

> **Status: research prototype, simulation-only.**
> No live sensors are connected, no physical effector is driven, and no engagement can leave the process. Every capability below is marked *implemented*, *simulated*, or *planned*. Treat this README as the target architecture and the status table as the truth about the code.

> **Legacy documentation:** the offline perception and tracking pipeline is documented in [docs/OFFLINE_PIPELINE.md](docs/OFFLINE_PIPELINE.md).

> **Field hardware reference:** the five-drone Bamako assembly, BEC power budgets, PX4 parameters, bench safety, and systemd units are documented in [docs/HARDWARE_BRINGUP.md](docs/HARDWARE_BRINGUP.md). This is an assembly/field-safety reference; it does not change the software-only effector boundary.

---

## Contents

- [Mission](#mission)
- [Operating modes](#operating-modes)
- [System architecture](#system-architecture)
- [Multi-sensor detection](#multi-sensor-detection)
- [Sensor fusion and localization](#sensor-fusion-and-localization)
- [Identification and IFF](#identification-and-iff)
- [Threat assessment](#threat-assessment)
- [Drone support model](#drone-support-model)
- [Sentinel drones](#sentinel-drones)
- [Interceptor drones](#interceptor-drones)
- [Engagement and effectors](#engagement-and-effectors)
- [Operator console and audit](#operator-console-and-audit)
- [Offline validation pipeline](#offline-validation-pipeline)
- [Repository layout](#repository-layout)
- [Installation](#installation)
- [Running the system](#running-the-system)
- [Configuration](#configuration)
- [Status](#status)
- [Safety requirements](#safety-requirements)
- [Legal and regulatory constraints](#legal-and-regulatory-constraints)
- [Limitations](#limitations)
- [Known gaps](#known-gaps)
- [Roadmap](#roadmap)
- [Tests](#tests)

---

## Mission

Aegis defends a defined volume of airspace against drones that are unauthorized, uncooperative, or unidentified.

The system is built around one closed loop:

1. **Detect** — ground and airborne sensors watch the airspace continuously.
2. **Locate** — every observation is transformed into one shared 3D world frame (local ENU, metres).
3. **Fuse** — observations of the same object are combined into a single track with an estimated position, velocity, and covariance.
4. **Identify** — friendly drones are recognized by cryptographic beacon or registration; everything else is classified by observable characteristics.
5. **Assess** — threat is scored from identification, airspace context, trajectory, and behavior.
6. **Assign** — the fleet assigns the cheapest asset that can resolve the track.
7. **Investigate** — a Sentinel closes on the track to confirm identity and refine its position.
8. **Intercept** — an Interceptor receives the refined track, flies an intercept, and executes the selected countermeasure.
9. **Confirm** — the outcome is observed, recorded, and audited.

**Non-goals.** Aegis is not an air-traffic-control system, not a certified aviation product, not a general-purpose weapons platform, and not designed for use against manned aircraft. It is a defensive C-UAS research system operated under an explicit rules-of-engagement envelope.

## Operating modes

Autonomy is a configured property, not a single switch. Three modes are defined:

| Mode | Behavior | Default |
|---|---|---|
| **Advisory** | Detect, fuse, identify, and score only. No tasking, no engagement. | |
| **Supervised** | System assigns and proposes engagements; a human operator approves each one. | **✔** |
| **Autonomous** | System assigns and engages inside the approved ROE envelope without per-engagement approval. | |

Supervised is the default and the only mode that should be used until the safety requirements in [Safety requirements](#safety-requirements) are met. Autonomous mode is a policy setting (`require_human_confirmation = False`), not a separate build — so enabling it is a deliberate, reviewable act.

Kinetic countermeasures are additionally gated by their own policy flag and are never autonomous under the default configuration.

## System architecture

```text
                 ┌───────────────────── sensor mesh ─────────────────────┐
                 │ ground radar · EO/IR camera · RF monitor · acoustic   │
                 │ array · ADS-B receiver · drone mini-radar · RF sniffer │
                 │ · gimbal camera                                       │
                 └───────────────────────────┬───────────────────────────┘
                                             │ Detection3D
                                             v
                                  sensor registry + health
                                             │
                                             v
                          coordinate transforms → shared ENU frame
                                             │
                                             v
                    fusion: Kalman prediction · association · gating
                                             │
                                             v
                   unified tracks  TENTATIVE → CONFIRMED → COASTING
                                             │
                        ┌────────────────────┼────────────────────┐
                        v                    v                    v
                       IFF            airspace monitor      trajectory model
                        └────────────────────┼────────────────────┘
                                             v
                                    threat assessment
                                             │
                                             v
                                   fleet task assignment
                        ┌────────────────────┴────────────────────┐
                        v                                         v
              Sentinels                            Interceptors
         patrol · investigate ·                  pursue · engage ·
         confirm identity · relay                confirm outcome
                        │                                         │
                        └────────────────┬────────────────────────┘
                                         v
                              engagement lifecycle
                        ROE gate → approval → effector
                                         │
                                         v
                    operator console · console API · audit records
```

The two loops that matter operationally:

- **Detection loop** runs at the fusion rate (default 10 Hz) and is fully automatic.
- **Tasking loop** runs on the same cycle, but the *engagement* step is gated by policy and, in the default mode, by a human.

## Multi-sensor detection

Every sensor implements one contract (`SensorAdapter`): `open()`, `poll() → list[Detection3D]`, `get_info()`, `health_check()`. Adding a new modality means writing one adapter — nothing downstream changes.

| Modality | What it contributes | Adapter |
|---|---|---|
| Ground radar | Range, azimuth, elevation → 3D position; long range, all-weather | `sensors/ground/radar.py` |
| EO/IR camera | Bearing, classification features, visual confirmation | `sensors/ground/camera.py` |
| RF monitor | Presence and bearing of control/video links; protocol hints | `sensors/ground/rf_monitor.py` |
| Acoustic array | TDoA bearings; passive, works on RF-silent drones | `sensors/ground/acoustic.py` |
| ADS-B receiver | Cooperative identification of registered aircraft | `sensors/ground/adsb.py` |
| Drone mini-radar | Short-range detection from a Sentinel's vantage point | `sensors/drone_mounted/mini_radar.py` |
| Drone RF sniffer | Close-in RF characterization during investigation | `sensors/drone_mounted/rf_sniffer.py` |
| Gimbal camera | High-resolution bearing and identification at standoff | `sensors/drone_mounted/gimbal_camera.py` |
| Recorded replay | Any of the above, replayed from an NDJSON recording | `sensors/replay.py` |
| Raw radar feed | Polar measurements replayed through admission and geometry | `sensors/radar_feed.py` |

Sensor placement, mounting, and rate are described by `SensorExtrinsics` (position + yaw/pitch/roll) so that ground and airborne sensors share one geometry model. A drone-mounted sensor's extrinsics update from telemetry as the drone flies.

Sensor health is tracked centrally (`runtime/health.py`); a failing sensor degrades the picture rather than stopping it.

**Current state:** every adapter exists with a simulated backend that produces detections from injected ground-truth positions. The hardware-facing production classes are stubs that return no detections.

## Sensor fusion and localization

Fusion is what turns many imperfect observations into one usable track.

- **Shared frame.** All geometry resolves to local ENU metres relative to a configured origin, with WGS84 conversion for interoperability (`core/coordinates.py`).
- **Motion model.** A 6-state constant-velocity Kalman filter per track `[x, y, z, vx, vy, vz]`, with process and measurement noise configurable (`fusion/kalman.py`).
- **Association.** Detections are gated by squared Mahalanobis distance, then assigned to tracks one-to-one (`fusion/association.py`).
- **Track lifecycle.** `TENTATIVE → CONFIRMED → COASTING → DELETED`, with configurable confirmation count, coast allowance, and deletion timeout (`fusion/track_manager.py`).
- **Track state.** Each track carries position, velocity, per-axis covariance, label and label confidence, IFF status, threat score, observation count, first/last seen, and the set of contributing sensors.
- **Multi-sensor contribution.** A track accumulates evidence from every sensor that observes it; the highest-confidence label wins and sensors are added to the contributing set.

Positional uncertainty is a first-class output, not an afterthought: the covariance is reported per track and is consumed by the trajectory model and by the operator display.

## Identification and IFF

Every track is placed in one of five states before it can be acted on:

| Status | Meaning | Engagement implication |
|---|---|---|
| `FRIENDLY_AEGIS` | Aegis-native drone with a valid cryptographic beacon | Never engaged |
| `FRIENDLY_REGISTERED` | Third-party drone with a registered transponder / ADS-B identity | Never engaged |
| `NEUTRAL` | Cooperative aircraft in authorized airspace | Not engaged; monitored |
| `UNKNOWN` | No identification available | Investigation required |
| `HOSTILE` | Confirmed threat after investigation | Eligible for engagement |

Aegis-native drones continuously broadcast an HMAC-SHA256-signed heartbeat (identity, timestamp, position, nonce) with a short validity window, so a friendly cannot be spoofed by replaying an old beacon (`iff/crypto_beacon.py`). The friendly registry holds native assets and third-party registrations, including ICAO addresses and authorized operating zones (`iff/registry.py`).

**The rule that governs the rest of the system:** persistence and confidence never establish identity. A track becomes `HOSTILE` only through explicit identification logic — never because it has been seen many times, and never because it is moving fast.

## Threat assessment

Threat is a weighted composite over independent factors, each of which also produces a human-readable rationale (`threat/scorer.py`):

| Factor | Weight | Source |
|---|---|---|
| Identification | 0.30 | IFF status |
| Airspace violation | 0.25 | Polygon zones with altitude bounds; severity by zone type and proximity (`threat/airspace.py`) |
| Trajectory | 0.20 | Closest approach, closing rate, speed, loitering, vertical flight (`threat/trajectory.py`) |
| Size / payload | 0.15 | Drone classifier (`threat/classifier.py`) |
| Behavior | 0.10 | Velocity and track maturity |

The composite maps to `NONE / LOW / MEDIUM / HIGH / CRITICAL`. Each assessment carries a summary and per-factor rationales so an operator can see *why* a track scored as it did — a score nobody can explain is not usable in a supervisory loop.

## Drone support model

Aegis is designed for heterogeneous fleets. Anything that implements `DroneInterface` can be part of it.

**The contract** (`fleet/drone_interface.py`) is a uniform command surface:

- lifecycle: `connect`, `disconnect`, `arm`, `disarm`, `takeoff`, `land`, `return_to_home`
- movement: `goto(x, y, z, speed)`, `loiter(x, y, z, radius)`
- tactical: `track_target(target_id)`, `engage_target(target_id, countermeasure)`, `abort`
- formation: `set_formation(formation, index, leader_id)`
- telemetry: `get_telemetry()`, `get_onboard_sensors()`, `current_state`, `is_connected`

**Aegis-native drones** are one adapter among several: they speak the Aegis control link and expose a simulation backend today (`fleet/adapters/aegis_native.py`). The simulation backend models flight dynamics, waypoint progress, takeoff/land transitions, and returns plausible telemetry.

**MAVLink vehicles** join through `fleet/adapters/mavlink.py`, which covers PX4 and ArduPilot: arm, takeoff, `goto`, station-holding, return-to-home, land, and telemetry, all converted between Aegis ENU metres and MAVLink NED. It is selected per vehicle in configuration:

```json
{
  "drone_id": "interceptor_02",
  "adapter": "mavlink",
  "capabilities": ["RF_JAMMER", "NET_LAUNCHER"],
  "params": {
    "connection": "udp:127.0.0.1:14541",
    "target_system": 2
  }
}
```

Its `engage_target` raises `NotImplementedError`. Aegis authorizes a commit and hands off; it does not actuate a countermeasure. That is a product boundary, not an unfinished method.

DJI and other vendor adapters are still planned; they implement the same contract.

**Roles are configuration, not hardware.** A drone's role (`SENTINEL`, `INTERCEPTOR`, `THIRD_PARTY`) and its `Capability` flags decide what the task assigner will ask of it. A capable third-party drone can be an interceptor; an Aegis-native drone can be a sensor platform.

| Capability flag | Effect |
|---|---|
| `EO_CAMERA`, `IR_CAMERA`, `RADAR`, `RF_DETECTOR`, `LIDAR` | Can be tasked to sense and investigate |
| `RF_JAMMER`, `NET_LAUNCHER`, `KINETIC` | Can be tasked to engage, with the matching countermeasure |
| `IFF_BEACON`, `ENCRYPTED_LINK`, `GPS_DENIED_NAV` | Trust and resilience features |

Mixing vendors is expected: the fleet manager, task assigner, and controllers never branch on drone type.

**Command authority comes first.** Every vehicle is wrapped in an
authority guard (`fleet/authority.py`) when the system is built, and
starts `SAFE` — a vehicle appearing in the configuration is not flyable
until something grants control:

| Authority | Movement and tactical commands | Safety commands |
|---|---|---|
| `SAFE` | refused | `abort`, `land`, `return_to_home` always work |
| `MANUAL` | refused — a pilot has the sticks | always work |
| `AEGIS` | permitted | always work |

Starting a session is the act that grants `AEGIS`, ending it drops every
vehicle back to `SAFE`. A refused command raises `AuthorityDenied` and is
logged, so a controller that was never authorized is a visible error
rather than a silent no-op. Because the guard sits between the
controllers and the adapter, a new MAVLink or vendor adapter inherits the
rule without implementing it.

**Failsafe runs before tasking.** Every cycle, `runtime/failsafe.py`
reads each vehicle's telemetry and decides whether Aegis still trusts it:

| Condition | Base action | Escalates to |
|---|---|---|
| Heartbeat lost > 2 s | RTL | LAND |
| GPS fix below minimum | HOLD | RTL, then LAND |
| Battery ≤ 30% | WARN (flag only) | HOLD, then RTL |
| Battery ≤ 20% | RTL | LAND |
| Battery ≤ 10% | LAND | — |
| Outside the operating volume | RTL | LAND |

The most severe active condition wins. A condition that persists escalates
one step every 5 s, capped at LAND; clearing it resets the vehicle. When
an action fires, the vehicle's authority is dropped to `SAFE` first, its
engagements are aborted, and then the safety command is issued — all three
are things the authority guard permits while `SAFE`, by design. Because
the check runs before the engagement callback, a vehicle that failed its
health check cannot be tasked in that cycle.

Containment is configured with a top-level `operating_volume` block — a
polygon with altitude bounds, the same shape as a geofence:

```json
"operating_volume": {
  "name": "site_alpha",
  "vertices": [[-200, -200], [200, -200], [200, 200], [-200, 200]],
  "min_altitude_m": 0.0,
  "max_altitude_m": 60.0
}
```

Leave it out and the containment check is disabled; `configs/sitl.json`
declares one, `configs/runtime.json` does not. An `operating` zone is
rejected inside `geofences` — it is not a threat zone and must not feed
the threat scorer.

**System health gates what Aegis may attempt.** `runtime/degradation.py`
turns sensor health into an autonomy level, re-evaluated before every
decision cycle:

| Level | Trigger | Permitted |
|---|---|---|
| `FULL` | every configured sensor healthy | everything |
| `REDUCED` | at least one sensor lost | tasking; **no new hostile designation**; engagements need human review |
| `MINIMAL` | below the engagement minimum | investigation only; no new engagements |
| `BLIND` | no healthy sensors | nothing is tasked |

A sensor must stay unhealthy for `sensor_grace_s` before it counts as
lost, so a single dropped poll does not strip the system's authority. The
level and its reason appear in every run report, and a level change is
logged. The rule this enforces is that a thinner picture must never
produce more aggressive behaviour.

**Deployment gate.** Before a real airframe is handed over, the
configuration has to pass preflight:

```bash
python -m aegis.runtime --preflight --config configs/site.json
```

It exits non-zero when a blocking check fails, so it can gate a launch
script rather than rely on someone reading output.

| Blocking | Advisory |
|---|---|
| No sensors, or a replay recording that is missing | Simulated vehicles in the fleet |
| No vehicles | Engagement threshold above the sensor count |
| No `operating_volume` — containment disarmed | Console token unset |
| Autonomous kinetic release, fail-open timeout, or human confirmation disabled | No engagement or no-fly zone (ROE fails closed) |

`configs/sitl.json` passes. `configs/runtime.json` is refused: it declares
no containment volume, which is correct for a simulator configuration and
wrong for a field one.

**Recording a session.** `--record` writes every detection and every
decision as NDJSON, in the same shape the replay adapter reads:

```bash
python -m aegis.runtime --scenario intruder --record session.ndjson
```

Detections keep their full 3×3 covariance, so a recording can be fed back
through the ingest path with no conversion step. Decision events —
designations, failsafe actions, session boundaries — interleave with them
and the replay loader skips them. Lines are flushed as they are written,
so losing the aircraft does not cost the evidence leading up to it, and a
recording failure disables recording without interrupting the flight.

**Where evidence enters the tracker.** `runtime/ingest.py` is the single
crossing between the strict evidence contracts and the fast tracking path.
A radar detection goes through `admit_batch` — which demands an explicit
basis, a validated covariance, and a known delivery time — then through
`transform_measurement`, which projects it into the ENU frame and
propagates the declared covariance exactly. What comes out is one
`Detection3D` carrying a full 3×3 covariance.

It refuses rather than improvises:

| Condition | Result |
|---|---|
| No elevation angle | `deferred` (`MISSING_ELEVATION`) — no point is invented |
| No declared Cartesian covariance | `deferred` — the tracker never falls back to a shared floor on the evidence path |
| Older than `max_age_seconds` | `deferred` (`STALE_MEASUREMENT`) |
| Same observation twice | `duplicate` — the ledger is held per sensor |
| Foreign clock, no mapping | `deferred` (`CLOCK_MAPPING_REQUIRED`) |

A sensor whose clock is not the run clock supplies a
`BoundedClockMapping`. The detection then carries its **acquisition
interval** rather than a single instant, and the evidence is not
considered available until that interval closes — delivery earlier than
that is deferred as `TEMPORAL_AMBIGUITY` instead of being assumed. A
timestamp outside the mapping's validity window is rejected outright
rather than extrapolated.

The simulator keeps producing `Detection3D` directly; this path is for
real drivers, where the difference between "I measured it" and "I guessed
it" has to survive the whole chain.

`sensors/radar_feed.py` drives it today from a recording of polar
measurements, and is the template a hardware driver should copy: read the
protocol, build a `RadarPolarDetectionMeasurement`, and let admission and
geometry do the rest. Measurements that cannot be admitted are counted by
outcome (`transformed`, `deferred`, `rejected`) rather than silently
dropped.

To run that path in simulation, generate a feed from a scenario's ground
truth and point a `radar_feed` sensor at it:

```bash
python tools/make_feed.py --scenario intruder --duration 30 \
    --out feeds/intruder.ndjson
```

The generator adds range and bearing noise, so the run exercises
admission, the declared covariance, and the rigid transform rather than
replaying clean geometry.

**What a camera can honestly contribute.** A single camera measures a
direction, not a position, so `runtime/bearing.py` gives it two jobs that
do not require inventing a range:

- **confirmation** — if the ray passes within an angular gate of a track,
  the camera is recorded as a contributing sensor on that track. The
  state estimate is untouched, because using the radar's own position as
  a camera measurement would count the same evidence twice;
- **cross-range accuracy** — once a range exists, the camera's angle
  tightens the error across the ray while the ranging sensor keeps the
  error along it. `ray_aligned_covariance` returns that 3×3 in ENU.

Two bearings do intersect, but the resulting covariance is not linear.
Aegis does not estimate a position from rays alone, and says so rather
than pretending otherwise.

## Sentinel drones

Sentinels are the eyes of the fleet. They do not engage.

- **Patrol** assigned sectors at altitude, orbiting a defined point.
- **Investigate** an `UNKNOWN` track: fly to a standoff distance, bring onboard sensors to bear, and gather identifying evidence.
- **Confirm** identity — sensor imagery, RF signature, beacon presence — and update the track's classification.
- **Relay** precise, low-uncertainty positions to the fusion engine, which is what allows an interceptor to be vectored accurately.
- **Hand off** confirmed hostiles to interceptors.

The handoff is the point of the split: a Sentinel's close-range observation collapses the target's positional covariance, so the interceptor does not have to search. `fleet/sentinel_controller.py` implements patrol and investigate behaviour; the classification update is driven by the IFF layer.

## Interceptor drones

Interceptors are the effectors of the fleet. They receive an assignment, not a coordinate.

1. Receive an engagement order naming the track and the selected countermeasure.
2. Maintain continuous track updates from fusion.
3. Compute and fly a lead-pursuit intercept, updating as the target maneuvers.
4. Execute the countermeasure when inside effective range.
5. Report the outcome, which is written to the engagement record.

`fleet/interceptor_controller.py` implements the pursue-and-engage loop in simulation. `fleet/swarm_coordinator.py` handles multi-threat assignment, formation geometry (`line`, `vee`, `stack`), and friendly-vs-friendly deconfliction.

**Current state:** the intercept geometry and tasking are implemented; the final `engage_target` call reaches a simulation stub, and the "confirmed" outcome is set by the controller rather than observed from a sensor. Real kill/defeat confirmation is not implemented.

## Engagement and effectors

Engagements follow a strict, auditable lifecycle (`engagement/manager.py`):

```text
QUEUED → AWAITING_HUMAN → APPROVED → IN_PROGRESS → SUCCESS
                                   ↘             ↘ FAILED
                                    ABORTED (operator deny, kill switch, target lost)
```

**Rules of engagement** (`engagement/roe.py`) are evaluated before every queue:

| Policy | Meaning | Default |
|---|---|---|
| `min_threat_for_engagement` | Minimum threat score to consider action | 0.5 |
| `max_simultaneous_engagements` | Concurrency cap | 3 |
| `require_human_confirmation` | Every engagement needs operator approval | **true** |
| `human_response_timeout_s` | How long an approval request waits | 30 s |
| `auto_escalate_on_timeout` | What a timeout does | **false** (abort) |
| `engagement_zones_only` | Actions restricted to designated zones | true |
| `altitude_ceiling_kinetic_m` | Kinetic ceiling | 500 m |
| `allow_kinetic_autonomous` | Kinetic without human approval | **false** |

**Countermeasure selection** (`engagement/countermeasures.py`) chooses per target and per interceptor capability: RF jamming as the baseline, net capture for slow low-altitude targets, kinetic for high-speed or critical threats when the interceptor carries it. Each class also exposes an effectiveness estimate so the operator can see the expected outcome before approving.

**Effectors** (`engagement/effectors/`) implement one interface — `arm`, `disarm`, `activate(params)`, `abort`, `is_ready`, `remaining_uses` — with per-class state (`IDLE / ARMED / ACTIVE / COOLDOWN / ERROR`) and magazine accounting. Three classes are defined: RF jammer, net launcher, kinetic. All three are simulation stubs; no hardware driver exists.

**Operator control** (`engagement/human_override.py`): approve, deny, inspect pending requests, and an emergency `kill_all()` that aborts every active and pending engagement and is reachable from the console.

## Operator console and audit

The console is a supervised service over one live session. `runtime/service.py`
owns the running simulator and exposes the state and commands an operator
needs; `api/console_routes.py` is a thin HTTP shell over it.

Start the server, set the token, then open `/console`:

```bash
export AEGIS_CONSOLE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

- Console — <http://localhost:8000/console>
- API documentation — <http://localhost:8000/docs>

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/console/api/snapshot` | Tracks, tactical fleet fields, zones, engagements, health, session state |
| GET | `/console/api/vehicles/{drone_id}/camera/frame` | Latest annotated JPEG seeker frame (or `?format=json` metadata + base64 preview) |
| GET | `/console/api/sessions` | Recorded sessions, newest first |
| GET | `/console/api/sessions/{id}` | One session |
| GET | `/console/api/sessions/{id}/engagements` | Persisted engagements for a session |
| GET | `/console/api/sessions/{id}/events` | Persisted track events for a session |
| POST | `/console/api/session/start` | Start a scenario session |
| POST | `/console/api/engagements/{id}/approve` | Operator approves an engagement |
| POST | `/console/api/engagements/{id}/deny` | Operator denies an engagement |
| POST | `/console/api/emergency-stop` | Abort all engagements and stop the runtime |

**Authentication is mandatory on every route, including the read-only
ones**, because the snapshot is the full air picture. The bearer token is
read from the environment variable named by `console.token_env`
(`AEGIS_CONSOLE_TOKEN` by default); if it is unset the console answers
`503` rather than opening up. A missing secret fails closed.

**Every session is persisted** to `outputs/data/aegis_runtime_sessions.sqlite3`:
one row per session with its scenario, mode, operators, configuration
fingerprint, and outcome; one row per engagement, updated as it moves
through its lifecycle; and an append-only track-event log recording
`confirmed`, `designated`, `engaged`, and `deleted`. Stop the process
mid-engagement and the record survives — that is what makes the
engagement path auditable after the fact.

The world-model API and its dashboards described under
[Offline validation pipeline](#offline-validation-pipeline) are served
from the same process.

**Not yet implemented:** WebSocket streaming (the console polls snapshots at
2 Hz and the selected seeker preview at 4 Hz),
and retention — session rows accumulate. The world-model API remains
unauthenticated and should stay on loopback.

## Offline validation pipeline

Detection quality has to be measurable, so the repository keeps a complete offline path alongside the live system:

```bash
python -m aegis.pipeline.run_pipeline --config configs/pipeline.json
```

It runs three stages — detection and tracking over a recorded video, per-track summarization, track-quality evaluation — and produces:

```text
outputs/videos/aegis_tracking_output.mp4      annotated video
outputs/data/aegis_track_observations.csv     one row per track per frame
outputs/data/aegis_track_summaries.csv        one row per track
outputs/data/aegis_track_quality.csv          stable / tentative / weak
outputs/data/aegis_processing_metrics.json    throughput and timing
outputs/data/aegis_run_manifest.json          latest run, auditable
outputs/data/runs/<run-id>.json               archived run history
outputs/data/aegis_world_model.sqlite3        run, stage, and track records
```

Run manifests record a run ID, schema version, timestamps, the config path, input metadata, a SHA-256 fingerprint of the input video, model and tracker settings, stage results, quality counts, and performance metrics. Archived manifests are preserved per run, so any result can be reproduced and compared later.

This path is what makes the perception layer testable without launching drones. It is also the regression harness for sensor-adapter and tracker changes.

## Repository layout

```text
aegis/
├── configs/
│   └── pipeline.json              offline pipeline configuration
├── src/aegis/
│   ├── core/                      types, ENU/WGS84 transforms, pinhole model
│   ├── sensors/                   sensor contract, registry, ground + drone-mounted adapters
│   │   ├── ground/
│   │   └── drone_mounted/
│   ├── fusion/                    Kalman filter, association, track manager, fusion engine
│   ├── iff/                       crypto beacon, friendly registry, classifier
│   ├── threat/                    scorer, classifier, airspace monitor, trajectory model
│   ├── fleet/                     drone contract, fleet manager, task assigner,
│   │   │                          sentinel + interceptor controllers, swarm coordinator
│   │   └── adapters/              Aegis-native and third-party drone adapters
│   ├── engagement/                lifecycle manager, ROE, countermeasure selection,
│   │   │                          human override, engagement callback
│   │   └── effectors/             effector interface and RF / net / kinetic stubs
│   ├── runtime/                   event loop, system configuration, health monitor
│   ├── api/                       world-model API, console API, dashboards
│   ├── perception/                YOLO detection + ByteTrack over recorded video
│   ├── pipeline/                  offline stage runner, manifests, comparison
│   ├── world_model/               summaries, quality evaluation, track logging
│   ├── storage/                   SQLite repositories and importers
│   └── visualization/
├── tests/                         unit, API, pipeline, and integration tests
├── pytest.ini
├── requirements.txt
└── requirements-dev.txt
```

## Installation

The reference environment is Windows 11 → WSL2 → Ubuntu 24.04.

```bash
cd /home/ali/Projects/aegis
python3 -m venv /home/ali/venvs/aegis
source /home/ali/venvs/aegis/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
export PYTHONPATH="/home/ali/Projects/aegis/src"
```

Verify the numerical stack:

```bash
python -c "import numpy, cv2, torch, ultralytics; print(numpy.__version__, cv2.__version__, torch.__version__)"
```

`numpy` is required by the fusion and transform layers. OpenCV, PyTorch, and Ultralytics are only needed for the offline video pipeline.

Optionally install the package itself, which also provides the
`aegis-sim` console script:

```bash
python -m pip install -e .
aegis-sim --scenario intruder
```

## Running the system

**Tests**

```bash
export PYTHONPATH="$PWD/src"
python -m pytest -v
```

**Offline pipeline** (recorded video)

```bash
python -m aegis.pipeline.run_pipeline --config configs/pipeline.json
```

**SITL (PX4 + Gazebo)**

```bash
tools/sitl/run_sitl.sh                                    # two vehicles
python tools/sitl/smoke.py --config configs/sitl.json     # fly a smoke sequence
```

`configs/sitl.json` points Aegis at two simulated vehicles on
`udp:127.0.0.1:14540` and `:14541`. The smoke script connects, proves the
authority guard refuses a command while the vehicle is `SAFE`, grants
control, arms, takes off, flies a square, and returns home. It streams
setpoints at 5 Hz because PX4 leaves offboard mode without them.

`tests/sitl` is collected only when `AEGIS_SITL=1`, so an ordinary test run
never depends on a simulator. See [tools/sitl/README.md](tools/sitl/README.md)
for prerequisites and the list of things the first real run must confirm —
**this path has never been executed**, so treat it as scaffolding.

**Gazebo demo — the whole job, watchable**

```bash
INSTANCES=4 tools/sitl/run_sitl.sh                 # world + 4 vehicles
python tools/demo/fly_hostiles.py --vehicles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543
python tools/demo/radar_bridge.py --hostiles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543
python -m aegis.runtime --config configs/demo.json --scenario live \
    --operator approve --designate zone --record demo.ndjson
```

Two intruders approach, a ground radar sees them, Aegis tracks and
identifies them, declares them hostile inside the protected volume, and
flies the interceptor out. `tools/demo/README.md` has the full runbook,
the port map, and what each stage should print.

There is no radar in Gazebo, so `radar_bridge.py` reads the intruders'
true positions over MAVLink and emits polar measurements to the
`udp_radar` sensor — the same interface a real radar would use. That is
the honest seam: flight and decisions are real, the sensor is a bridge.

**API and dashboards**

```bash
python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

- World-model dashboard — <http://localhost:8000/dashboard/>
- Historical inspection — <http://localhost:8000/dashboard/history.html>
- Run comparison — <http://localhost:8000/dashboard/compare.html>
- API documentation — <http://localhost:8000/docs>

**Simulator** (the main entry point)

```bash
python -m aegis.runtime --scenario intruder
```

This is the reference way to exercise the system. It builds a complete
loop — sensor mesh, fusion, identification, threat assessment, fleet
tasking, engagement — against scripted ground truth, and prints a report.
Nothing physical is touched.

```bash
# full chain, with both operator decisions made explicitly and logged
python -m aegis.runtime --scenario intruder --designate zone --operator approve

# observation only: no tasking, no engagement
python -m aegis.runtime --scenario swarm --mode advisory

# write the run report as JSON
python -m aegis.runtime --scenario mixed --json-out outputs/data/sim.json
```

| Option | Purpose |
|---|---|
| `--scenario` | `intruder`, `friendly`, `mixed`, `swarm`, `evasive` |
| `--mode` | `advisory` (observe), `supervised` (approve each engagement, default), `autonomous` (no per-engagement approval) |
| `--designate` | `none` (unidentified tracks are investigated only, default) or `zone` (declare uncooperative contacts inside the protected airspace hostile, logged per track) |
| `--operator` | `none` (approvals stay pending, default), `approve` / `deny` — a headless stand-in for a person at the console |
| `--duration` | run time in simulated seconds |
| `--json-out` | write the run report as JSON |
| `--log-level` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

Kinetic countermeasures are never autonomous in the simulator, whatever
the mode: `allow_kinetic_autonomous` is fixed off and the default fleet
carries an RF jammer and a net launcher.

Two properties are worth checking by running the two scenarios side by
side. `--scenario friendly --designate zone --operator approve` produces
a `friendly_aegis` track and **no engagement**, because the beacon
authenticates it. `--scenario swarm` produces three tracks, and only as
many engagements as the single interceptor can service.

**Motion models.** `intruder`, `friendly`, `mixed`, and `swarm` fly
straight lines, which flatters both the tracker and the threat scorer.
`evasive` does not: one contact weaves while closing, one loiters in a
slow circle, and one moves as a bounded random walk. The models are
`SinusoidalMotion`, `CircularMotion`, `RandomWalkMotion`, and
`LinearMotion` in `runtime/scenario.py`, and the random walk is seeded so
a run still reproduces.

**Metrics.** Every run is measured against the ground truth it was built
from, so the report states numbers instead of impressions:

```text
tracking           3 objects, 1.00 tracks/object, 4.3 m mean error
ENG-0001           net_capture  min range 58.6 m    range reached yes  duration 7.1 s
```

- **Mean position error** — how close the fused track stayed to the real
  object, in metres. Requires no calibrated camera and no ground-truth
  labels beyond the scenario itself.
- **Fragmentation** — track IDs per physical object. `1.00` means the
  tracker never lost and reacquired; anything above that is a tracking
  failure the status counts hide.
- **Intercept** — minimum and final interceptor-to-target range, whether
  the engagement range was actually reached, and the time from approval
  to completion.

These mirror the metrics the Autonomous Intercept Drone project reports
(relative distance convergence, hit radius) but are expressed in metres
and ground truth rather than image pixels, because Aegis has no seeker
camera.

**Script-level integration checks.** These drive the same components
without the runtime wrapper:

```bash
python tests/test_e2e_kill_chain.py      # detect → identify → assess → engage → confirm
python tests/test_phase7_c2.py           # C2 wiring and emergency abort
python tests/sim_demo.py                 # legacy scripted demo (deprecated)
```

## Configuration

Two configuration surfaces exist:

- **Live runtime** — `configs/runtime.json`, loaded by `SystemConfig.from_file` and validated into immutable dataclasses. It describes the ENU origin, the sensor mesh, the fleet, the protected airspace, the rules of engagement, fusion tuning, controller limits, and the console binding. Adding a sensor or a vehicle is a configuration change, not a code change; the composition root in `runtime/composition.py` maps each entry to an adapter.
- **Offline pipeline** — `configs/pipeline.json`: input video, model, tracker, confidence threshold, inference size, device, output paths, quality thresholds. All output paths must be unique; missing or invalid values fail fast with a clear message.

Configuration is JSON rather than YAML because the offline pipeline already works that way and it needs no extra dependency.

Validation is strict and path-aware — a bad document fails with the offending location:

```text
fleet[0].capabilities[1]: 'PHASER' is not a known capability
geofences[0].vertices: must have at least 3 points
schema_version: 99 is not supported. Supported: [1]
```

Select a different document per run:

```bash
python -m aegis.runtime --config configs/runtime.json --scenario intruder
```

Example pipeline configuration:

```json
{
  "input": { "video_path": "data/videos/test.mp4" },
  "model": {
    "model_path": "yolo11n.pt",
    "tracker_config": "bytetrack.yaml",
    "confidence_threshold": 0.35,
    "image_size": 640,
    "device": "cpu"
  },
  "output": {
    "video_path": "outputs/videos/aegis_tracking_output.mp4",
    "observations_path": "outputs/data/aegis_track_observations.csv",
    "summaries_path": "outputs/data/aegis_track_summaries.csv",
    "quality_path": "outputs/data/aegis_track_quality.csv",
    "processing_metrics_path": "outputs/data/aegis_processing_metrics.json"
  },
  "quality": {
    "minimum_stable_observations": 5,
    "minimum_stable_duration": 0.2,
    "minimum_stable_confidence": 0.5
  }
}
```

## Status

| Subsystem | State | Notes |
|---|---|---|
| Core types, ENU/WGS84 transforms, pinhole model | **Implemented** | Unit tested |
| Sensor contract, registry, health | **Implemented** | |
| Ground sensor adapters (radar, camera, RF, acoustic, ADS-B) | **Simulated** | Production backends return no detections |
| Drone-mounted sensors (mini-radar, RF sniffer, gimbal) | **Simulated** | |
| Camera extrinsics for a level ground camera | **Implemented** | `SensorExtrinsics.from_look_at`; the Euler constructor cannot express one |
| Kalman filter, track lifecycle | **Implemented** | Measurement noise is configurable; the old 1 m default made velocity estimates jitter |
| Detection association | **Partial** | Greedy, not optimal; coasting tracks are now re-associated |
| Cross-sensor track merging | **Partial** | Detections in one cycle fold into one track; a sensor that reports `covariance_m2` gets its own association gate and filter weight, the rest share a 20 m floor |
| Replay sensor adapter | **Implemented** | NDJSON recordings drive fusion at real time or faster; this is the contract a hardware driver must satisfy |
| IFF beacon and registry | **Implemented** | Beacon verification tested end to end in the simulator |
| Track-level friendly matching | **Partial** | Works via beacon on the detection; registry lookup by track ID still cannot match |
| Threat scoring | **Implemented (heuristic)** | Size and payload are inferred from speed, not measured |
| Fleet manager, task assigner | **Implemented** | Availability is released when an engagement completes |
| Command authority | **Implemented** | Vehicles start `SAFE`; movement commands are refused until Aegis is granted control, and safety commands are never gated |
| Failsafe supervision | **Implemented** | Heartbeat, GPS, battery, and containment checks; escalation to LAND; authority dropped and engagements aborted before the safety command |
| Degradation policy | **Implemented** | Sensor health maps to `FULL`/`REDUCED`/`MINIMAL`/`BLIND`; consulted before designation, engagement, and tasking |
| Evidence ingest bridge | **Implemented; driven by `radar_feed`** | Radar polar → `admit_batch` → `transform_measurement` → `Detection3D`; refuses rather than fabricating geometry or accuracy |
| Deployment preflight | **Implemented** | `--preflight` refuses a configuration with no containment volume, no sensors, or loosened engagement governance |
| Session capture | **Implemented** | `--record` writes detections and decisions as NDJSON that the replay adapter reads back |
| Camera contribution | **Partial** | A bearing confirms a track and tightens cross-range error once a range exists; no position is estimated from a single ray |
| Live Gazebo demo | **Implemented, unproven end to end** | `udp_radar` sensor, radar bridge, intruder flight script, and `configs/demo.json`; the orchestration has not been run |
| MAVLink vehicle adapter | **Implemented, untested on hardware** | PX4/ArduPilot commands and telemetry with explicit ENU↔NED conversion; `engage_target` raises by design |
| Sentinel controller | **Implemented** | Standoff investigate; confirmation deferred to IFF |
| Interceptor controller | **Simulated** | Engagement speed and range are configurable; the outcome is still set by the controller |
| Engagement lifecycle and ROE | **Implemented** | Policy evaluation unit tested; completed engagements are not re-queued |
| Effectors (RF, net, kinetic) | **Interface only** | No hardware driver; the simulator calls the drone adapter, not an effector |
| Runtime event loop | **Implemented** | Entry point `python -m aegis.runtime`; concurrent sensor polling with per-sensor timeouts |
| Runtime configuration | **Implemented** | `configs/runtime.json`, validated on load; fleet, mesh, zones, ROE, and controller limits are data |
| Operator console | **Implemented** | Token-gated API and page; sessions, engagements, and track events persisted to SQLite |
| Swarm formation and deconfliction | **Partial** | Geometry implemented; `set_formation` on drones is a no-op |
| Offline pipeline, world model, SQLite, dashboards | **Implemented** | The mature, well-tested part of the codebase |

## Safety requirements

Autonomy in this domain carries a failure mode that no amount of testing removes: a misidentification that results in action against something that is not a threat. The following are treated as requirements, not features. Each must hold before autonomous mode is considered.

| Requirement | Why | Code status |
|---|---|---|
| **Identification before action** — `UNKNOWN` is never engageable | Persistence is not identity | **Enforced** in the runtime: an unidentified track is investigated only, and hostility requires an explicit designation (zoned policy or operator action), logged per track |
| **No fail-open oversight** — a timeout aborts, never approves | Silence must not become consent | **Partial**: the runtime forces `auto_escalate_on_timeout` off, but `ROEEngine` still contains an auto-approve path a direct caller could enable |
| **Geofence enforcement** — actions only inside authorized zones | Prevents action over civilians and outside jurisdiction | **Enforced** in `ROEEngine`: engagement requires the track to be inside an `ENGAGEMENT` or `NO_FLY` volume, and a missing airspace model denies rather than allows |
| **Kinetic requires explicit human release** | Irreversible and lethal | **Enforced** by default; one flag disables it |
| **Measured vs. inferred separation** — inferred attributes cannot select a weapon class | A speed-based guess must not choose a lethal effect | **Not implemented** |
| **Effector interlocks** — arm, range check, magazine, abort | Prevents unintended or repeated actuation | **Interface only** |
| **Emergency stop** — one action aborts everything | The operator must always be able to stop it | **Implemented** |
| **Complete audit trail** — every decision and rationale persisted | Accountability and post-incident review | **Partial**: sessions, engagements, and track events are persisted; failsafe events are logged but not yet stored |
| **Operator authority** — deny always available and always effective | Human judgement overrides the system | **Implemented** |
| **Vehicle failsafe** — lost link, lost GPS, low battery, geofence breach | A vehicle Aegis cannot trust must not stay in the fight | **Implemented**: a base action per condition, escalation to LAND, authority dropped to `SAFE`, and that vehicle's engagements aborted |
| **Degradation policy** — sensor loss reduces autonomy, never increases it | Uncertainty must not increase aggression | **Implemented**: `FULL → REDUCED → MINIMAL → BLIND`, consulted before designation, engagement, and tasking |

Two failure modes deserve explicit mention because they are common in systems like this:

- **False-positive convergence.** A flock of birds, a manned aircraft, or a friendly with a failed beacon must degrade toward *investigate*, never toward *engage*. The burden of proof sits on the engagement, not on the target.
- **Automation complacency.** An operator who approves everything is not a safeguard. Approval latency, approval rate, and override rate should be monitored as safety indicators.

## Legal and regulatory constraints

Counter-UAS activity is heavily regulated and the rules differ by country. Before operating anything beyond simulation:

- **Radio interference** (jamming, spoofing) is generally restricted to authorized government actors and is illegal for private parties in most jurisdictions.
- **Kinetic action** against aircraft is, in most legal systems, reserved to state authority under defined conditions.
- **Airspace and aviation law** governs operating your own drones and constrains interference with others.
- **Spectrum law** governs transmit power, bands, and licensing.
- **Privacy and surveillance law** applies to camera, RF, and acoustic collection.
- **Export control** may apply to the system and its components.

Confirm the applicable authority, licensing, and rules of engagement for your jurisdiction before any live deployment. This repository does not grant any of them.

## Limitations

- Everything runs against simulated sensors; the MAVLink adapter has never been flown against a real autopilot.
- The drone classifier infers size and payload from speed; micro and mini classes are unreachable and payload is never measured.
- Detection association is greedy rather than optimal.
- Cross-sensor merging folds same-cycle detections into one track. Sensors that report `covariance_m2` get their own gate and filter weight; the rest share a 20 m noise floor, so an RF bearing without range will still spawn stray tracks.
- Threat weights are hand-set heuristics, not calibrated against labelled incident data.
- Effective range, engagement geometry, and countermeasure effectiveness are unvalidated assumptions.
- The offline detector is a general-purpose pretrained model; labels may be wrong and confidence is not semantic accuracy.
- Movement in the offline pipeline is measured in image pixels; the camera is not calibrated.
- Processing is offline rather than real time; CPU inference is slower than source frame rate.
- Archived run data has no retention policy.
- The world-model API is unauthenticated; only the operator console routes are token-gated. Keep both on loopback.

## Known gaps

Defects found during review that are still open, recorded here so they
are not lost:

- Track IDs are generated (`T-<timestamp>-<suffix>`) and cannot match the friendly registry, which is keyed by drone ID. Friendly identification therefore depends on the beacon carried by the detection, not on registry lookup at track level.
- `interceptor_controller` marks an engagement `SUCCESS` immediately after issuing `engage_target`, without confirmation from a sensor.
- `engagement/effectors` defines `RFJammer`, `NetLauncher`, and `KineticEffector` twice, in two modules, and nothing in `src/` instantiates them.
- `fusion/fusion_engine.py` defines a second, unrelated `FusionEngine`; `fusion/test_fusion.py` is a script that executes on import.
- Several modules reach into private drone attributes (`_x`, `_y`, `_z`) instead of telemetry.
- `engagement.callback` updates the track's engagement state only to `QUEUED`; the record moves on, the track does not.
- Sensor health is recorded, reported, and now constrains behaviour through the degradation policy; there is no automatic *repair*, so a lost sensor stays lost until it recovers.
- The console polls snapshots at 2 Hz and seeker previews at 4 Hz; WebSocket streaming is not implemented.
- Runtime session rows accumulate without a retention policy.
- `tests/sim_demo.py` is a legacy script: it now runs, but it duplicates the simulator and keeps a scripted designation shortcut.

Fixed in recent passes: the `sim_demo.py` syntax error, async test
collection, the `httpx`/`httpx2` mismatch, tracked `.pyc` files, coasting
tracks being excluded from association, whole-cycle duplicate track
births, the impossible level-camera extrinsics, the 1 m Kalman
measurement-noise default, and the hard-coded fleet and mesh in the
runtime (now configuration-driven).

## Roadmap

**Correctness of the picture**

- Cross-sensor track initiation and merging: per-sensor measurement covariance instead of one shared figure.
- Optimal assignment instead of greedy.
- Measured attributes: range-gated size estimation, RF fingerprinting, calibrated camera geometry.
- Track-level IFF matching and beacon expiry handling.

**Trust and safety**

- Fail-closed approval timeouts; remove the auto-escalate path.
- Real effector interlocks, arm/range/magazine checks, and outcome observation.
- Persistent, tamper-evident engagement audit log.
- Degradation policy: sensor loss reduces autonomy rather than increasing it.

**Fleet and integration**

- MAVLink/PX4 adapter; vendor adapters for third-party interceptors.
- Authentication and authorization on the world-model API.
- Websocket streaming and session retention for the console.
- Health-driven degradation policy: sensor loss reduces autonomy.

**Validation**

- Recorded multi-sensor datasets with labelled ground truth.
- Detection and identification metrics: precision, recall, confusion, time-to-confirm.
- Scenario regression suite covering birds, manned aircraft, and beacon failure.

## Tests

```bash
export PYTHONPATH="$PWD/src"
python -m pytest -v
```

Async tests run under `pytest-asyncio` in `auto` mode, configured in
`pytest.ini`. CI installs `requirements-dev.txt`, compiles every module
(`compileall`), runs the suite, and smoke-tests the simulator entry
point.

Focused runs:

```bash
python -m pytest tests/test_runtime_cli.py -v
python -m pytest tests/test_pipeline.py tests/test_pipeline_config.py -v
python -m pytest tests/test_api.py tests/test_historical_track_api.py -v
python -m pytest tests/test_run_manifest.py tests/test_run_comparison.py -v
```

`tests/test_runtime_cli.py` covers the simulator end to end: a
designated intruder is engaged and resolved, a beacon-authenticated
friendly is never engaged, advisory mode produces no engagements, and
the loop stops when asked. It also pins the two fusion properties that
make a multi-sensor picture usable — one object seen by several sensors
is one track, and a coasting track is reacquired rather than duplicated.

The phase scripts also run standalone, without pytest:

```bash
python tests/test_phase1_core.py     # core types, coordinates, runtime skeleton
python tests/test_phase2_sensors.py  # sensor mesh
python tests/test_phase3_fusion.py   # fusion, IFF, beacon
python tests/test_phase4_threat.py   # threat assessment
python tests/test_phase5_fleet.py    # fleet and tasking
python tests/test_phase6_engagement.py # engagement, ROE, effectors
python tests/test_phase7_c2.py       # C2 wiring, emergency abort
python tests/test_e2e_kill_chain.py  # full chain
```

Full model inference is excluded from CI because it requires model weights, a recorded video, and substantially more processing time.
