"""Fly one SITL vehicle through a smoke sequence.

    python tools/sitl/smoke.py --config configs/sitl.json

Connect, prove the authority guard refuses while SAFE, grant control, arm,
take off, fly a square, and return home. It is the first thing to run
against a live PX4 instance: if it fails, the problem is the link or the
adapter, not the rest of Aegis.

Setpoints are streamed at 5 Hz while moving. PX4 drops out of offboard
mode if they stop for more than about half a second, which is exactly how
the fleet controllers behave during tasking.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "src")
)

from aegis.fleet.authority import AuthorityDenied
from aegis.runtime.composition import build_system
from aegis.runtime.config import SystemConfig

DEFAULT_CONFIG = Path("configs/sitl.json")

SETPOINT_HZ = 5.0
SQUARE_M = 30.0
CRUISE_MPS = 5.0


async def _wait_for(predicate, timeout_s: float, label: str) -> None:
    deadline = time.monotonic() + timeout_s

    while time.monotonic() < deadline:
        if await predicate():
            return

        await asyncio.sleep(0.2)

    raise TimeoutError(f"timed out waiting for {label}")


async def _is_armed(drone) -> bool:
    return (await drone.get_telemetry()).is_armed


def _above(drone, metres: float):
    async def predicate() -> bool:
        return (await drone.get_telemetry()).z >= metres

    return predicate


async def _stream_to(
    guarded,
    x: float,
    y: float,
    z: float,
    seconds: float,
) -> None:
    """Keep commanding a point, the way a controller would."""

    deadline = time.monotonic() + seconds

    while time.monotonic() < deadline:
        await guarded.goto(x, y, z, CRUISE_MPS)
        await asyncio.sleep(1.0 / SETPOINT_HZ)


async def fly(
    config_path: Path,
    drone_id: str | None,
    altitude: float,
    timeout_s: float,
) -> int:
    config = SystemConfig.from_file(config_path)
    system = build_system(config)

    target = drone_id or _first_mavlink_vehicle(system)

    if target is None:
        print(
            "no mavlink vehicle in the configuration",
            file=sys.stderr,
        )
        return 2

    guarded = system.drones[target]
    drone = guarded.inner
    authority = system.authority

    print(f"[{target}] connecting")
    await drone.connect()

    telemetry = await drone.get_telemetry()

    print(
        f"[{target}] connected "
        f"pos=({telemetry.x:.1f}, {telemetry.y:.1f}, "
        f"{telemetry.z:.1f}) fix={telemetry.gps_fix} "
        f"battery={telemetry.battery_pct:.0f}%"
    )

    # 1. the guard must refuse while the vehicle is SAFE
    try:
        await guarded.arm()
        print(
            f"[{target}] FAILED: command accepted while SAFE",
            file=sys.stderr,
        )
        return 1

    except AuthorityDenied:
        print(f"[{target}] SAFE refused a command, as designed")

    # 2. grant authority, then arm and climb
    authority.grant(target, "sitl smoke")

    async def _arm_and_check() -> bool:
        await guarded.arm()
        return await _is_armed(drone)

    await _wait_for(_arm_and_check, timeout_s, "armed")
    print(f"[{target}] armed")

    await guarded.takeoff(altitude)
    await _wait_for(
        _above(drone, altitude * 0.5),
        timeout_s,
        "takeoff",
    )
    print(f"[{target}] airborne above {altitude * 0.5:.0f} m")

    # 3. fly the square
    for name, (x, y) in (
        ("north", (0.0, SQUARE_M)),
        ("east", (SQUARE_M, SQUARE_M)),
        ("south", (SQUARE_M, 0.0)),
        ("home", (0.0, 0.0)),
    ):
        await _stream_to(guarded, x, y, altitude, seconds=3.0)
        print(f"[{target}] waypoint {name} ({x:.0f}, {y:.0f})")

    # 4. hand back to the autopilot
    await guarded.return_to_home()
    print(f"[{target}] returning home")

    telemetry = await drone.get_telemetry()

    print(
        f"[{target}] final "
        f"pos=({telemetry.x:.1f}, {telemetry.y:.1f}, "
        f"{telemetry.z:.1f})"
    )

    await drone.disconnect()

    return 0


def _first_mavlink_vehicle(system) -> str | None:
    for drone_id, spec in system.drone_configs.items():
        if spec.adapter == "mavlink":
            return drone_id

    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/sitl/smoke.py",
        description=(
            "Fly one vehicle against a running PX4 SITL instance."
        ),
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"runtime configuration (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--drone",
        default=None,
        help="vehicle id (default: first mavlink vehicle)",
    )
    parser.add_argument(
        "--altitude",
        type=float,
        default=15.0,
        help="takeoff altitude in metres (default: 15)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=90.0,
        help="seconds to wait for each flight transition",
    )

    arguments = parser.parse_args(argv)

    if not arguments.config.is_file():
        print(
            f"configuration not found: {arguments.config}",
            file=sys.stderr,
        )
        return 2

    try:
        return asyncio.run(
            fly(
                config_path=arguments.config,
                drone_id=arguments.drone,
                altitude=arguments.altitude,
                timeout_s=arguments.timeout,
            )
        )

    except TimeoutError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1

    except ConnectionError as error:
        print(
            f"FAILED: {error}\n"
            "Is PX4 SITL running and publishing heartbeats?",
            file=sys.stderr,
        )
        return 1

    except Exception:  # noqa: BLE001 - report and exit non-zero
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
