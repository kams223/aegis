# Changelog

All notable changes to Aegis are documented in this file.

## [Unreleased]

### Added

- Live radar sensor (`sensors/udp_radar.py`): binds a UDP socket and
  admits every polar measurement that arrives, so a demo or a real radar
  can stream instead of replaying a file. Non-blocking drain per poll;
  malformed records are counted, not fatal.
- Gazebo demo harness (`tools/demo/`): a radar bridge that turns PX4
  vehicle positions into polar measurements, a script that flies two
  intruders toward the site, `configs/demo.json`, and a runbook mapping
  four PX4 instances to two Aegis vehicles and two intruders.
- `live` scenario: no scripted targets, for running against a real or
  simulated world where the sensor adapters supply the picture.
- `runtime/feed.py` and `tools/make_feed.py`: generate a noisy polar
  radar feed from a scenario's ground truth, so the strict ingest path
  can be exercised in a live simulation instead of only in unit tests.
- `tests/test_simulation_ingest.py`: an end-to-end run where a raw feed
  drives admission, geometry, fusion, designation, and engagement, with
  the capture replayed afterwards. It also documents a real operational
  trap: with one sensor, the default degradation thresholds keep the
  system in `REDUCED` and block designation until the configuration says
  how many sensors that site actually has.
- Camera contributions (`runtime/bearing.py`): an angular gate that
  confirms a track from a bearing, and `ray_aligned_covariance` for the
  cross-range accuracy a camera adds once a range exists.
  `TrackManager.confirm_observation` records the contributing sensor
  without touching the state estimate, so bearing-only evidence never
  double-counts the ranging sensor.
- Raw radar feed adapter (`sensors/radar_feed.py`): reads an NDJSON feed
  of polar measurements and pushes each through `RadarIngest`, so
  admission, the declared covariance, and the rigid transform run on
  data rather than in a test. It is the missing producer for the strict
  path and the template a hardware radar driver should copy. Outcomes
  are counted per status instead of being silently dropped.
- Session capture (`runtime/recorder.py`): `--record PATH` writes every
  detection in the replay adapter's own shape, with full 3×3 covariance,
  interleaved with decision events (designation, failsafe, session
  boundaries). Lines are flushed as written, and a recording failure
  disables recording instead of interrupting the flight.
- The replay loader skips non-detection lines and reads
  `covariance_3x3`, so a recorded session replays through the same path
  a hardware driver would use.
- `configs/site.example.json` and `configs/README.md`: a field
  configuration template that passes preflight, with the differences
  between the simulator, SITL, and site configurations spelled out.
- `tests/test_recorder.py`: 7 tests, including an end-to-end capture of
  a real simulation run replayed back through the adapter.
- Deployment preflight (`runtime/preflight.py`): blocking checks for
  sensors, available recordings, vehicles, the containment volume, and
  engagement governance; advisory checks for simulated vehicles,
  impossible degradation thresholds, an unset console token, and a
  missing authorising zone. `--preflight` prints the report and exits
  non-zero on a blocking failure, so it can gate a launch script.
- `tests/test_preflight.py`: 14 tests, including the two shipped
  configurations (SITL passes, the simulator config is refused for
  having no containment volume).
- Behaviour tests for the SITL findings in the MAVLink adapter: 1 Hz GCS
  heartbeat, `GLOBAL_POSITION_INT` AMSL, `NAV_TAKEOFF` targeting AMSL
  plus relative altitude with NaN lat/lon, draining inbound traffic
  before a setpoint, and `connect()` polling for a heartbeat. The
  transport tests inject the pymavlink connection, so pymavlink is still
  not required.
- Evidence ingest bridge (`runtime/ingest.py`): radar polar detections
  now cross from the strict SF-1 admission and geometry contracts into
  the operational tracker. `RadarIngest` builds the observation and
  admission request, holds the duplicate ledger, projects through
  `transform_measurement`, and converts the result into a
  `Detection3D` carrying a full 3×3 propagated covariance.
- `Detection3D.covariance_3x3` for correlated measurement error; a full
  matrix takes precedence over per-axis `covariance_m2`, which still
  takes precedence over the shared noise floor.
- Clock-domain mapping in the ingest bridge: `RadarIngest` accepts a
  `BoundedClockMapping`, maps producer time into the evaluation clock
  through `derive_radar_evidence`, and carries the acquisition interval
  on the detection. Evidence is not usable until the interval closes;
  delivery before that is deferred as `TEMPORAL_AMBIGUITY`, and a
  timestamp outside the mapping's validity is rejected rather than
  extrapolated.
- `tests/test_ingest.py`: 15 tests over projection, rotation, covariance
  propagation, clock mapping, and the refusal paths (missing elevation,
  stale, duplicate, temporal ambiguity, undeclared covariance).
- Degradation policy (`runtime/degradation.py`): sensor health maps to
  `FULL`, `REDUCED`, `MINIMAL`, or `BLIND`, and the level is consulted
  before hostile designation, new engagements, and fleet tasking. A lost
  sensor stops designation first, then engagement, then tasking. A grace
  period keeps one dropped poll from stripping authority, and every level
  change is logged.
- `degradation` configuration block: minimum sensors for engagement,
  designation, and tasking, plus the grace period.
- The run report carries the autonomy level, the healthy sensor count,
  and the reason.
- `tests/test_degradation.py` and a live sensor-loss test that asserts a
  failed radar blocks designation and engagement.
- Per-sensor measurement covariance: `Detection3D.covariance_m2` is used
  for the association gate and the filter update, so a radar that
  localises to metres and an acoustic array that localises to tens no
  longer share one noise figure. Sensors that report nothing keep the
  20 m floor.
- Replay sensor adapter (`sensors/replay.py`): NDJSON recordings drive
  fusion at real time or faster. This is the contract a hardware driver
  must satisfy — parse the protocol, convert geometry, attach an honest
  covariance — and it makes the perception side testable without
  hardware.
- `replay` is a selectable sensor adapter, with `path`, `speed`, and
  `loop` parameters.
- `tests/test_sensor_covariance.py`, `tests/test_replay_adapter.py`, and
  a recorded fixture under `tests/fixtures/replays/`.
- `operating_volume` in the runtime configuration: the volume friendly
  vehicles are authorised to fly in, driving the failsafe containment
  check. Absent means the check is disabled. An `operating` zone is
  rejected inside `geofences` so it can never feed the threat scorer.
- SITL rig under `tools/sitl/`: `run_sitl.sh` starts PX4 instances with
  Gazebo on distinct MAVLink ports, and `smoke.py` connects, proves the
  authority guard refuses while `SAFE`, grants control, arms, takes off,
  flies a square at 5 Hz setpoint rate, and returns home.
- `configs/sitl.json`: two MAVLink vehicles for SITL, bound to
  `udp:127.0.0.1:14540` and `:14541` with matching system ids.
- `tests/sitl/`, collected only when `AEGIS_SITL=1`.
- MAVLink adapter requests PX4 offboard mode before the first local
  setpoint; PX4 ignores those setpoints otherwise.
- MAVLink vehicle adapter (`fleet/adapters/mavlink.py`) for PX4 and
  ArduPilot: arm, disarm, takeoff, land, return-to-home, `goto` with a
  commanded speed, station-holding, telemetry, and NED↔ENU conversion.
  The transport sits behind a `MavlinkLink` protocol so the adapter is
  testable without pymavlink; `PyMavlinkLink` imports it lazily.
  `engage_target` raises `NotImplementedError` by design.
- `mavlink` is a selectable vehicle adapter in the runtime configuration,
  with `connection`, `source_system`, `target_system`, and
  `heartbeat_timeout_s` parameters.
- `pymavlink` added to runtime requirements and as a `mavlink` extra.
- `tests/test_mavlink_adapter.py`: 15 tests over frame conversions,
  command encoding, telemetry, the connection lifecycle, and the
  authority guard.
- Failsafe supervision (`runtime/failsafe.py`): heartbeat age, GPS fix,
  battery level, and containment in an operating volume, with base
  actions and escalation to LAND. Applying a decision drops the vehicle's
  authority to `SAFE`, aborts its engagements, and then issues the safety
  command. Runs before tasking each cycle, so an untrusted vehicle cannot
  be tasked.
- `TaskAssigner` honours command authority: a vehicle Aegis does not
  control is never selected for a task.
- Simulated adapters expose `battery_pct` and `gps_fix` so faults can be
  injected; failsafe events appear in the run report.
- `tests/test_failsafe.py` and a live fault-injection test in
  `tests/test_runtime_cli.py`.
- Command authority (`fleet/authority.py`): every vehicle starts `SAFE`
  and is wrapped in an authority guard, so movement and tactical commands
  are refused until Aegis is explicitly granted control. Safety commands
  (abort, land, return to home) are never gated. Starting a session
  grants authority; ending it returns every vehicle to `SAFE`.
- Geofence enforcement in the rules of engagement: engagement requires
  the track to be inside an `ENGAGEMENT` or `NO_FLY` volume, and a
  missing airspace model denies rather than allows. `engagement_zones_only`
  is now a policy that acts, not a field nobody reads.
- `AirspaceMonitor` is threaded through `EngagementCallback` so the ROE
  and the threat scorer share one zone model.
- `tests/test_authority.py` and `tests/test_roe_geofence.py`.
- Operator console: a token-gated API (`/console/api`) and a browser page
  at `/console`, with live tracks, fleet, engagements, approve/deny, and
  an emergency stop.
- `storage/session_repository.py`: persists runtime sessions, engagement
  records, and an append-only track-event log
  (`outputs/data/aegis_runtime_sessions.sqlite3`).
- `runtime/service.py`: `AegisService` supervises one session at a time,
  drains the runner into the database every 200 ms, and exposes a
  snapshot plus operator commands. It has no web dependency, so the whole
  supervision loop is testable without HTTP.
- `EngagementManager.all_records()` for reading the full engagement
  history.
- `tests/test_session_repository.py`, `tests/test_runtime_service.py`,
  and `tests/test_console_api.py`.
- Runtime configuration document `configs/runtime.json`, validated into
  immutable dataclasses: origin, sensor mesh, fleet, protected airspace,
  rules of engagement, fusion tuning, controller limits, and console
  binding. Invalid documents fail with the offending path.
- `runtime/composition.py`: one composition root that builds sensors,
  vehicles, controllers, and the data plane from configuration. Adding a
  sensor or a vehicle is now a configuration change.
- `--config` on `python -m aegis.runtime`.
- `pyproject.toml` with the `aegis-sim` console script.
- `tests/test_runtime_config.py` and `tests/test_composition.py`:
  loading, rejection, and data-driven composition.
- Runtime entry point: `python -m aegis.runtime` runs a complete simulated
  counter-drone loop and prints a report.
- Scripted scenarios: `intruder`, `friendly`, `mixed`, and `swarm`, with
  ground truth kept separate from perception.
- Autonomy modes (`advisory`, `supervised`, `autonomous`) and an explicit,
  logged hostile-designation policy (`none`, `zone`).
- Headless operator policies (`none`, `approve`, `deny`) that simulate the
  console and log every decision as simulated.
- Simulation runner that composes the sensor mesh, fusion, identification,
  threat assessment, fleet, tasking, and engagement lifecycle.
- JSON run reports via `--json-out`.
- Target motion models: `LinearMotion`, `CircularMotion`,
  `SinusoidalMotion`, and a seeded `RandomWalkMotion`, plus an `evasive`
  scenario that uses all three manoeuvring patterns.
- Intercept and tracking metrics, measured against scripted ground truth:
  mean and worst position error, track fragmentation (track IDs per
  object), minimum and final interceptor range, range-reached test, and
  engagement duration.
- `pre_cycle` and `post_cycle` hooks on the runtime, supporting coroutines,
  so a simulation can advance the world and execute fleet tasking.
- `SensorExtrinsics.from_look_at`, which builds a camera rotation directly
  because the Euler constructor cannot express a level ground camera.
- `GroundCameraAdapter.enu_to_pixel`, the inverse of the existing bearing
  projection.
- Simulated camera observations may carry a depth estimate rather than the
  fixed 200 m stand-in.
- Configurable interceptor speed and engagement range.
- `tests/test_runtime_cli.py`: 24 tests covering the entry point, scenario
  registry, geometry, motion models, fusion coherence, metrics, and the
  end-to-end chain.
- Historical world-model dashboard for selecting archived runs.
- Historical track statistics with stable, tentative, and weak counts.
- Historical evaluated-track filtering by quality, label, and confidence.
- Paginated historical track queries and dashboard navigation.
- Detailed inspection of individual archived tracks.
- Navigation between the latest, historical, and comparison dashboards.
- Automated tests for the historical dashboard and its static assets.

### Changed

- The unmounted `api/c2_app.py` is replaced by `api/console_routes.py`;
  every console route requires a bearer token and a missing token
  disables the console rather than opening it.
- The simulator no longer constructs its mesh or fleet in code; the eight
  hard-coded vehicle references are gone and fleet tasking dispatches by
  role from configuration.
- Runtime configuration is JSON, not the previously planned YAML, for
  consistency with `configs/pipeline.json` and to avoid a dependency.
- The dead `GeofenceZone` and `EngagementRules` duplicates are gone: one
  zone model (`AirspaceZone`) and one ROE model (`ROEConfig`) are used
  everywhere.
- The simulator forces human approval outside `autonomous` mode and never
  allows autonomous kinetic release or a fail-open timeout, regardless of
  what the document says.
- The main dashboard now links directly to historical inspection and run comparison.
- Sensor polling is concurrent, with a per-sensor timeout and failure
  isolation, so one bad sensor cannot stall the fusion cycle.
- The runtime keeps monotonic cycle statistics and a clean stop path.
- Kalman measurement noise is configurable; the previous 1 m default made
  velocity estimates jitter and threat levels flap.
- Association uses a shared measurement-noise figure expressed in metres
  instead of a magic covariance.
- Engagements complete and release the interceptor's task; completed
  engagements are no longer re-queued.
- Development dependencies now install `httpx` (not `httpx2`), `numpy`, and
  `pytest-asyncio`; `pytest.ini` runs async tests in `auto` mode.
- CI compiles every module, runs the suite, and smoke-tests the simulator.

### Fixed

- Identification no longer depends on which sensor happened to create a
  track. A track born from a sensor that carried no beacon — a radar miss,
  or an acoustic fix outside the beacon radius — stayed `UNKNOWN` for its
  whole life, and could then be designated hostile. A verified friendly
  beacon on any associated detection now promotes the track; it never
  clears an existing `HOSTILE` designation, which remains an operator
  decision.
- `tests/sim_demo.py` did not parse (`IndentationError`); it also never
  opened its sensors and approved through a detached override instance.
- Coasting tracks were excluded from association, so a single missed
  detection duplicated the track on reacquisition.
- Several detections of one object in one cycle created one track each;
  they now fold into a single track.
- The synthetic ground camera could not be oriented as a level camera.
- Track-level "already handled" checks missed queued engagements.
- Compiled `.pyc` files were tracked in Git.
- Async tests were never collected.
- The sensor tests asserted `len(detections) >= 1` against sensors whose
  detection probability is 0.95, making them fail roughly one run in
  fifteen. They now configure a certain detection.

## [0.2.0] - 2026-08-08

### Added

- Configurable SQLite world-model database path.
- SQLite repositories for pipeline runs, stages, and evaluated tracks.
- Automatic run-manifest persistence throughout pipeline execution.
- Automatic evaluated-track persistence after successful runs.
- Idempotent archived-manifest importer.
- Idempotent evaluated-track importer.
- SQLite-backed run-history service with JSON fallback.
- SQLite-backed latest-track API with CSV fallback.
- Historical per-run statistics endpoint.
- Historical per-run track-list endpoint.
- Historical individual-track endpoint.
- SQLite-backed run-comparison queries.
- Database availability and active-storage details in API health responses.
- Automated repository, importer, persistence, API, and historical-query tests.

### Changed

- The pipeline now records run state in JSON and SQLite.
- The API prefers SQLite for run history and evaluated tracks.
- The API service version is now 0.6.0.
- The dashboard receives its latest world-model data from SQLite when available.
- Completed runs expose database-track persistence status in their manifests.
- Documentation now describes SQLite storage, import tools, and historical APIs.

### Compatibility

- JSON run manifests remain generated and readable.
- Archived JSON run history remains supported as a fallback.
- Evaluated-track CSV output remains generated and readable.
- Existing JSON history and evaluated-track CSV data can be imported repeatedly without creating duplicate records.
- Older manifests without processing metrics remain readable.

## [0.1.0] - 2026-08-06

### Added

- Recorded-video ingestion.
- YOLO object detection.
- ByteTrack persistent multi-object tracking.
- Annotated tracking video.
- Frame-level track observations.
- Per-track temporal summaries.
- Stable, tentative, and weak track-quality evaluation.
- Validated JSON pipeline configuration.
- Unified offline pipeline runner.
- Processing metrics.
- Latest and archived run manifests.
- Run-performance comparison.
- Read-only FastAPI service.
- Main situational-awareness dashboard.
- Run-comparison dashboard.
- Automated tests and GitHub Actions continuous integration.

---

# Changelog

All notable changes to Aegis are documented in this file.

## [Unreleased]

### Added

- Aegis `Frame` and `FrameMetadata` contracts for source-owned images and frame metadata.
- Backend-independent `ObjectDetection`, `DetectionBatch`, `Detector`, and `TrackingSession` contracts.
- `TrackedObject`, `TrackedObjectBatch`, and `TrackingFrameOutput` contracts for tracking data, backend-box counts, and annotated images.
- `UltralyticsTrackingSession` adapter for combined YOLO inference and ByteTrack tracking.

- Historical world-model dashboard for selecting archived runs.
- Historical track statistics with stable, tentative, and weak counts.
- Historical evaluated-track filtering by quality, label, and confidence.
- Paginated historical track queries and dashboard navigation.
- Detailed inspection of individual archived tracks.
- Navigation between the latest, historical, and comparison dashboards.
- Automated tests for the historical dashboard and its static assets.

### Changed

- Recorded-video processing now consumes Aegis tracking contracts instead of raw Ultralytics result objects.
- `TrackLogger` now consumes `TrackedObjectBatch` while preserving the observation CSV schema and formatting.
- Ultralytics-specific tracking conversion and plotting are isolated inside the tracking adapter.
- Removed the unused legacy `ObjectDetector`; production tracking uses `UltralyticsTrackingSession`.

- The main dashboard now links directly to historical inspection and run comparison.

## [0.2.0] - 2026-08-08

### Added

- Configurable SQLite world-model database path.
- SQLite repositories for pipeline runs, stages, and evaluated tracks.
- Automatic run-manifest persistence throughout pipeline execution.
- Automatic evaluated-track persistence after successful runs.
- Idempotent archived-manifest importer.
- Idempotent evaluated-track importer.
- SQLite-backed run-history service with JSON fallback.
- SQLite-backed latest-track API with CSV fallback.
- Historical per-run statistics endpoint.
- Historical per-run track-list endpoint.
- Historical individual-track endpoint.
- SQLite-backed run-comparison queries.
- Database availability and active-storage details in API health responses.
- Automated repository, importer, persistence, API, and historical-query tests.

### Changed

- The pipeline now records run state in JSON and SQLite.
- The API prefers SQLite for run history and evaluated tracks.
- The API service version is now 0.6.0.
- The dashboard receives its latest world-model data from SQLite when available.
- Completed runs expose database-track persistence status in their manifests.
- Documentation now describes SQLite storage, import tools, and historical APIs.

### Compatibility

- JSON run manifests remain generated and readable.
- Archived JSON run history remains supported as a fallback.
- Evaluated-track CSV output remains generated and readable.
- Existing JSON history and evaluated-track CSV data can be imported repeatedly without creating duplicate records.
- Older manifests without processing metrics remain readable.

## [0.1.0] - 2026-08-06

### Added

- Recorded-video ingestion.
- YOLO object detection.
- ByteTrack persistent multi-object tracking.
- Annotated tracking video.
- Frame-level track observations.
- Per-track temporal summaries.
- Stable, tentative, and weak track-quality evaluation.
- Validated JSON pipeline configuration.
- Unified offline pipeline runner.
- Processing metrics.
- Latest and archived run manifests.
- Run-performance comparison.
- Read-only FastAPI service.
- Main situational-awareness dashboard.
- Run-comparison dashboard.
- Automated tests and GitHub Actions continuous integration.
