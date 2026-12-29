# SITL rig

Aegis has three SITL paths:

1. **Full WSL2 PX4 + Gazebo** — three PX4 vehicles, the 50 Hz companion
   daemon, sensor bridges, hostile flight, and the C2 runtime.
2. **Lightweight local MAVLink** - `launch_multi_sitl.py --sim-px4`
   replaces PX4/Gazebo with `sim_px4.py` endpoints while keeping the
   MAVLink fanout, bridges, edge daemons, and C2 topology. It is the
   recommended rehearsal path for the 5-drone Bamako swarm on a laptop.
3. **Zero-Gazebo local emulation** — the same MAVLink/UDP process
   topology with lightweight simulated PX4 endpoints. This is the path
   exercised by CI and the end-to-end tests.

The zero-Gazebo path is automated; the full PX4/Gazebo path requires a
local PX4 build and is not run by CI.

## Quickstart: WSL2 + Gazebo

Prerequisites:

- WSL2 with a built PX4 checkout, for example
  `(cd "$PX4_DIR" && make px4_sitl gz_x500)`.
- Gazebo (`gz`) on `PATH`.
- `pip install -r requirements-dev.txt` (includes `pymavlink`).

From the repository root:

```bash
export PX4_DIR="$HOME/PX4-Autopilot"

# Headless: physics only, recommended when WSLg/OpenGL stalls.
python tools/sitl/launch_multi_sitl.py \
    --px4-dir "$PX4_DIR" --headless

# GUI: source the WSLg environment, then launch without --headless.
source tools/sitl/wsl2_gazebo_env.sh
python tools/sitl/launch_multi_sitl.py --px4-dir "$PX4_DIR"
```

`wsl2_gazebo_env.sh` contains the WSL2 graphics defaults:
`GALLIUM_DRIVER=d3d12`, a default `MESA_D3D12_DEFAULT_ADAPTER_NAME`,
`GZ_SIM_RESOURCE_PATH`, and `GZ_IP=127.0.0.1`. Override the adapter name
if WSLg exposes a different D3D12 device. `--headless` sets `HEADLESS=1`
and unsets `DISPLAY`.

The default configuration still launches `sentinel_1`, `interceptor_1`,
and `hostile_1`. The launcher now derives the fleet, bridge ports, and
hostile count from `--config`; point it at `configs/bamako-swarm.json` to
launch the two-sentinel, three-interceptor Bamako fleet.

### Lightweight 5-drone rehearsal (`--sim-px4`)

```bash
# Endpoints + bridges + aegis.edge + Aegis C2
python tools/sitl/launch_multi_sitl.py --sim-px4 \
    --config configs/bamako-swarm.json

# Endpoints + bridges + aegis.edge only; drive C2 from a second terminal
python tools/sitl/launch_multi_sitl.py --sim-px4 --no-runtime \
    --config configs/bamako-swarm.json
```

`--sim-px4` starts one `sim_px4.py` endpoint per configured friendly
vehicle and hostile. They connect to the launcher-owned fanout proxy in
`--connect` mode, so the public `14540..` UDP ports remain owned by the
proxy while each consumer gets its dedicated port. The Bamako plan uses:

- `sentinel_1` / `sentinel_2` runtime `14640` / `14641`;
- `interceptor_1` runtime `14642` plus the 50 Hz edge daemon on `14645`;
- `interceptor_2` runtime `14643` only (ground-guided, `handoff_range_m: 0.0`);
- `interceptor_3` runtime `14644` plus the 25 Hz edge daemon on `14646`.

`interceptor_1` uses `nav_gain: 4.5` and `max_speed: 45`; `interceptor_3`
uses `nav_gain: 4.2` and `max_speed: 42`. The launcher reads each value
from the vehicle entry or its `params`. Hostile upstream ports continue
at `14545..`, and the default is three intruders when the config allows
at least three simultaneous engagements (`--num-hostiles` overrides it).

`--sim-px4` also passes the configured WGS84 origin to the simulated
endpoints, bridges, and edge daemons, so `GLOBAL_POSITION_INT` from the
lightweight vehicles lands in the same ENU frame as the radar and camera
bridges. `--no-runtime` writes the fanout runtime config and prints the
second-terminal command, including `AEGIS_MAVLINK_UDP_LISTEN=1`, for
`uvicorn aegis.api.server:app`. The embedded runtime defaults to
`--operator approve --designate zone`, so zone-enabled configs exercise
the full engagement chain; pass `--designate none` for investigation-only
rehearsals.

The launcher starts, in order:

- `sentinel_1` first, without `PX4_GZ_STANDALONE`, so it owns the single
  Gazebo server;
- `interceptor_1` and `hostile_1` with `PX4_GZ_STANDALONE=1`, each after
  `--gz-boot-delay` seconds, so they join the running Gazebo world;
- a passive MAVLink heartbeat check on ports `14540`/`14541`/`14542`,
  bounded by `--heartbeat-timeout` (default `45` seconds); once all three
  are ready it sends `COM_OF_LOSS_T=5.0` and `COM_LOW_BAT_ACT=0` to each
  PX4 instance before closing the readiness listeners;
- a bidirectional in-process MAVLink fanout proxy on `14540`/`14541`/
  `14542`, with one dedicated local port per consumer;
- `camera_bridge.py` and `radar_bridge.py` for the ground sensors;
- `fly_hostiles.py`, which flies `hostile_1` inbound;
- `python -m aegis.edge` as the interceptor companion daemon;
- `python -m aegis.runtime` with a generated copy of
  `configs/sitl-full.json` whose fleet links use the dedicated ports,
  running for `--duration` seconds (default `120`) before exiting with
  its summary report.

Useful flags:

```bash
python tools/sitl/launch_multi_sitl.py --dry-run --headless
python tools/sitl/launch_multi_sitl.py --dry-run --sim-px4 \
    --config configs/bamako-swarm.json
python tools/sitl/launch_multi_sitl.py --px4-dir "$PX4_DIR" \
    --gz-boot-delay 8 --heartbeat-timeout 60
python tools/sitl/launch_multi_sitl.py --px4-dir "$PX4_DIR" --duration 180
python tools/sitl/launch_multi_sitl.py --px4-dir "$PX4_DIR" --camera-only
python tools/sitl/launch_multi_sitl.py --sim-px4 \
    --config configs/bamako-swarm.json --num-hostiles 2
```

`--dry-run` prints the full command plan, Gazebo joiner environment, and
port mapping without starting anything. `--gz-boot-delay` (default `5`
seconds) spaces the standalone Gazebo joiners. `--heartbeat-timeout`
(default `45` seconds) aborts startup before bridges or the runtime are
launched if any PX4 endpoint never emits a MAVLink `HEARTBEAT`.
`--duration` (default `120` seconds) is passed to `aegis.runtime` so the
run exits cleanly with its summary after the requested simulated time.
`--camera-only` omits the radar bridge. The default edge camera source for
this SITL launch is `simulated` (a truth-based optical projection); set
`--edge-camera` to a real camera URL or `none` for passive cue-only mode.

The SITL operating volume is a `[-1000, 1000] m` polygon with
`min_altitude_m: -5.0` and `max_altitude_m: 150.0`. The small negative
ground tolerance keeps pad telemetry (`z = 0`, possibly a few centimetres
below due to EKF noise) inside the volume during arming and takeoff, while
still containing the `sentinel_1` and `interceptor_1` spawn points.

`configs/sitl-full.json` keeps the `600,600,320,240` calibration for both
vehicles in its `onboard_cameras` metadata with `source: "none"`. The C2
does not open a camera from those entries; the launcher passes the
interceptor calibration to `aegis.edge`, and the sentinel uses the C2
simulated gimbal bearing during the SITL run.

## Port map

The proxy binds the PX4-facing ports and gives each consumer a private
local port. Every PX4 packet is rebroadcast to all local consumers for
that vehicle; commands from those consumers are forwarded back to PX4's
source address. This prevents multiple bridges/daemons from stealing or
contending for the same `udp:127.0.0.1:1454X` socket. Consumer processes
run with `AEGIS_MAVLINK_UDP_LISTEN=1`, which makes their same `udp:`
connection strings bind their private local ports. C2 addresses terminal
`MAV_CMD_USER_1`/`USER_2` grants to companion component `191`
(`MAV_COMP_ID_ONBOARD_COMPUTER`); the edge link accepts component `191`
or broadcast component `0`.

| Endpoint | Purpose |
|---|---|
| `14540` | `sentinel_1` PX4-facing (heartbeat barrier + proxy upstream) |
| `14541` | `interceptor_1` PX4-facing (heartbeat barrier + proxy upstream) |
| `14542` | `hostile_1` PX4-facing (heartbeat barrier + proxy upstream) |
| `14640` | fanout -> `aegis.runtime` sentinel link |
| `14641` | fanout -> `aegis.runtime` interceptor link |
| `14642` | fanout -> `aegis.edge` interceptor link |
| `14643` | fanout -> `fly_hostiles.py` hostile link |
| `14644` | fanout -> `radar_bridge.py` hostile link |
| `14645` | fanout -> `camera_bridge.py` hostile link |
| `14600` | UDP radar feed into `radar_01` |
| `14700` / `14701` | Stereo camera feeds into `stereo_01` |
| `8000` | Operator console API |

The table shows the default `sitl-full.json` allocation. For
`bamako-swarm.json` the friendly upstreams are `14540..14544`, runtime
links are `14640..14644`, the two edge links are `14645`/`14646`, hostile
upstreams start at `14545`, and hostile consumer links start at `14647`
(three ports per hostile). The launcher computes the allocation rather
than hard-coding it.

The Aegis C2 configuration uses `udp:` client endpoints. The companion
daemon is a second MAVLink client on the interceptor port; on Windows the
pymavlink UDP setup disables its duplicate-destination-port bind so both
clients can attach to one local endpoint.

## Zero-Gazebo fast path

Requires no PX4 or Gazebo binaries:

```bash
python tools/sitl/e2e_verify.py --mode both
```

This starts simulated PX4 MAVLink endpoints over real localhost UDP,
runs the real companion daemon, runs an `AegisService` session with
`configs/sitl-full.json`, and verifies:

1. radar detection, sentinel camera lock, and `HOSTILE` promotion;
2. manual engagement approval and interceptor `MID_COURSE`;
3. `MAV_CMD_USER_1`, `OFFBOARD`, and 50 Hz velocity setpoints until the
   12 m envelope (`SUCCESS`);
4. deadman expiry mid-terminal, `OFFBOARD -> AUTO.LOITER` (HOLD), and no
   further velocity setpoints.

The equivalent pytest entry point is:

```bash
pytest tests/test_multi_sitl_e2e.py
```

## Troubleshooting

**Port conflicts** — check all SITL ports before launching:

```bash
ss -lunp | grep -E '1454[0-2]|14600|1470[01]|8000'
```

The launcher stops all children on `SIGINT`/`SIGTERM` and sweeps any
surviving members of each child process group. If a previous run was
killed hard, remove the stale processes explicitly:

```bash
pgrep -af 'px4|gz sim'
pkill -TERM -f 'build/px4_sitl_default/bin/px4'
pkill -TERM -f 'gz sim -s'
```

**Gazebo stalls or crashes on WSL2** — use `--headless` first. If GUI is
required, run `source tools/sitl/wsl2_gazebo_env.sh` and confirm the
D3D12 adapter name. A wrong `MESA_D3D12_DEFAULT_ADAPTER_NAME` will make
Mesa fall back to software or fail to create a context.

**Camera bridge frame rate** — the bridge defaults to 10 Hz and is
independent of the 20 Hz ground camera model. Reduce other load or run
headless if the bridge cannot keep up; check that the stereo camera sensor
ports `14700/14701` and radar port `14600` are not held by another
process. The bridge stands in for the detector using target truth, so its
rate is bounded by its own loop, not by YOLO inference.

**PX4/Gazebo not installed** — use `python tools/sitl/e2e_verify.py`;
it verifies the MAVLink/UDP control stack without either binary.

**Only one MAVLink client reaches PX4** — verify the connection string is
`udp:` (this client dialect) rather than a legacy `udpin:` listener. The
C2 and companion share the interceptor endpoint; using `udpin:` would
make them compete to bind the same port.

## Legacy single-vehicle smoke

`run_sitl.sh` and `smoke.py` remain for a one-vehicle sanity check against
`configs/sitl.json`:

```bash
PX4_DIR="$HOME/PX4-Autopilot" tools/sitl/run_sitl.sh
python tools/sitl/smoke.py --config configs/sitl.json
```

`run_sitl.sh` starts two PX4 instances; `smoke.py` connects, proves the
authority guard refuses while SAFE, grants control, arms, takes off, flies
a square, and returns home. Set `AEGIS_SITL=1` to collect the gated
`tests/sitl` integration tests when a live rig is available.
