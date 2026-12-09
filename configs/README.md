# Configurations

Three configurations ship, and they are not interchangeable.

| File | Purpose | Passes `--preflight`? |
|---|---|---|
| `runtime.json` | Simulator default: three sensors, two simulated vehicles | **No** — declares no operating volume |
| `sitl.json` | PX4 SITL: two MAVLink vehicles, small operating volume | Yes |
| `site.example.json` | Template for a real site | Yes |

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
