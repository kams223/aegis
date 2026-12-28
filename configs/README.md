# Configurations

Seven configurations ship, and they are not interchangeable.

| File | Purpose | Passes `--preflight`? |
|---|---|---|
| `runtime.json` | Simulator default: three sensors, two simulated vehicles | **No** — declares no operating volume |
| `sitl.json` | PX4 SITL: two MAVLink vehicles, small operating volume | Yes |
| `sitl-full.json` | Multi-vehicle SITL: sentinel/interceptor, bridges, terrain | Yes |
| `site.example.json` | Template for a real site | Yes |
| `site.json` | Bamako open-range field site with local terrain and onboard detector | Yes |
| `site-sim.json` | Bamako simulation variant using native vehicles, no PX4 required | Yes |
| `edge-companion.json` | Example standalone companion-computer edge profile | Not applicable |

## Why `runtime.json` fails preflight

It has no `operating_volume`, so the containment failsafe is disarmed.
That is correct for a pure simulation and unacceptable for a flight. The
gate exists so this difference cannot be missed by accident:

```bash
python -m aegis.runtime --preflight --config configs/site.example.json
```

## Making a site configuration

1. Copy `site.example.json` to a name that identifies the site, and keep
   it out of version control if it carries real secrets.
2. Set `origin` to the survey point the ENU frame is built on. Every
   position Aegis reports is metres east/north/up of it, so getting this
   wrong offsets the whole picture.
3. Set `operating_volume` to the volume the vehicles may occupy and
   `geofences` to the protected area. Both are polygons in metres
   relative to the origin, with altitude bounds.
4. List the vehicles with their MAVLink endpoints. `udpin:` binds and
   waits — correct for PX4 SITL and for a telemetry radio that pushes to
   Aegis. Use `udpout:` when Aegis must dial a vehicle, and
   `serial:/dev/ttyUSB0:57600` for a direct radio link.
5. Replace every IFF secret. The example values are placeholders.
6. Run `--preflight` and resolve every blocking failure before the first
   flight.

## Sensors

The example declares one simulated radar because no hardware driver
exists yet. A real site adds its sensors here, and until a driver exists
the honest options are `simulated_*` or `replay` — replaying a recording
taken earlier through the same ingest path.

When you add sensors, revisit `degradation`. The thresholds decide how
much of the picture must be intact before Aegis will designate or
engage; `sensor_grace_s` is how long a sensor may be silent before it
counts as lost.

## Bamako open-range site

`configs/site.json` configures `bamako-range-01`, an open test sector
at 12.6392 N, -8.0029 W (340 m AMSL). Its ENU operating volume is the
±1000 m square from -5 m to 150 m. A 150 m protected core sits inside an
engagement ring that extends to 800 m, and the surveyed terrain is in
`configs/terrain/site_bamako.csv` (0-18 m of relief, 30 m safety margin).
The site also mounts the trained detector path
`models/yolo11n_uav.onnx`; copy the exported weights there for live
camera inference. If the file is absent, composition logs a warning and
uses `StubDetector`, so preflight and tests remain runnable. The example
multi-site registry mounts it as `bamako-range-01`.
`configs/site-sim.json` mirrors the Bamako origin, terrain, geofences,
onboard detector, and ROE while replacing the MAVLink fleet with
`aegis_native` simulated vehicles. Select it in the console server to
exercise the same range without a flight controller or PX4. Both Bamako
configs set `min_threat_for_engagement` to `0.30`, so
`designation: zone` treats confirmed contacts inside the 800 m
engagement ring as hostile and the sentinel investigates incoming
contacts at the same threshold.

```bash
python -m aegis.runtime --preflight --config configs/site.json
AEGIS_CONFIG_PATH=configs/site-sim.json \
  python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

## Selecting the server configuration

`aegis.api.server:app` resolves its runtime configuration in this order:

1. an explicit `create_app(config_path=...)` argument;
2. `AEGIS_CONFIG_PATH` when it is non-empty;
3. `configs/site.json` when that file exists;
4. `configs/runtime.json` as the legacy fallback.

The default therefore launches the Bamako range, its terrain grid, and
the configured onboard detector. A missing or invalid path selected by
`AEGIS_CONFIG_PATH` fails server startup rather than falling back
silently. The active site and file are exposed as `site_id` and
`config_path` in `/console/api/snapshot`, and the console header shows
the `site_id` badge.

```bash
export AEGIS_CONSOLE_TOKEN="replace-with-a-secret"
python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000

# Use another shipped configuration for the same server entry point.
AEGIS_CONFIG_PATH=configs/sitl-full.json \
  python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000

AEGIS_CONFIG_PATH=configs/camera-only.json \
  python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

On PowerShell set the variable first:

```powershell
$env:AEGIS_CONFIG_PATH = "configs/sitl-full.json"
python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

## Edge companion (onboard interceptor)

`edge-companion.json` is an example deployment profile for the standalone
companion-computer daemon. The daemon does not require a full site
configuration: it consumes the C2's `MAV_CMD_USER_1` / `MAV_CMD_USER_2`
terminal cues and streams OFFBOARD velocity setpoints directly to PX4.
The example's values correspond to the CLI flags:

```bash
python -m aegis.edge \
  --mavlink udp:127.0.0.1:14540 \
  --camera 0 \
  --model yolo11n.pt \
  --intrinsics 600,600,320,240 \
  --rate-hz 50 \
  --nav-gain 4 \
  --max-speed 25
```

Omit `--camera` (or pass `--camera none`) for passive cue-only mode, in
which the daemon acknowledges cues and watches the deadman but never
commands OFFBOARD. Omitting `--model` falls back to a stub detector, so
use a real weights path for visual tracking. `--mavlink` accepts
`udp:127.0.0.1:14540` for PX4 SITL or a serial endpoint such as
`/dev/ttyTHS1:921600`.

The daemon stops streaming and commands PX4 HOLD if the C2 cue expires
(default 500 ms), PX4 telemetry or its heartbeat goes stale (250 ms), the
camera pipeline fails, or the safety pilot leaves OFFBOARD. A pilot
override latches and requires a fresh C2 cue after the pilot returns
control. `pymavlink` is needed for the live transport; the optional
Ultralytics model is only loaded when `--model` is supplied.
