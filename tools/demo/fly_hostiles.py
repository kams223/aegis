"""Fly the intruder vehicles for the Gazebo demo.

The intruders are ordinary MAVLink vehicles: this commands them to take
off and fly toward the site, so the radar bridge has something to see.
It uses the same adapter Aegis uses, without the authority guard — these
vehicles are not Aegis's to command, they are the problem.

    python tools/demo/fly_hostiles.py \
        --vehicles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543 \
        --altitude 40 --range 300
"""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "src")
)

from aegis.core.types import DroneRole
from aegis.fleet.adapters.mavlink import MAVLinkDrone


async def fly_vehicle(
    drone: MAVLinkDrone,
    *,
    altitude_m: float,
    target: tuple[float, float],
    speed_mps: float,
) -> None:
    await drone.connect()

    telemetry = await drone.get_telemetry()

    print(
        f"[{drone.drone_id}] connected at "
        f"({telemetry.x:.0f}, {telemetry.y:.0f}, {telemetry.z:.0f})"
    )

    await drone.arm()

    for _ in range(200):
        if (await drone.get_telemetry()).is_armed:
            break
        await asyncio.sleep(0.1)

    await drone.takeoff(altitude_m)
    await asyncio.sleep(4.0)

    print(
        f"[{drone.drone_id}] inbound to "
        f"({target[0]:.0f}, {target[1]:.0f})"
    )

    # keep commanding the goal; PX4 leaves offboard without setpoints
    for _ in range(1200):
        await drone.goto(target[0], target[1], altitude_m, speed_mps)
        await asyncio.sleep(0.2)


def _target(angle_deg: float, range_m: float) -> tuple[float, float]:
    angle = math.radians(angle_deg)

    return (
        range_m * math.cos(angle),
        range_m * math.sin(angle),
    )


async def run(arguments) -> int:
    drones = [
        MAVLinkDrone(
            drone_id=f"intruder-{index + 1}",
            asset_id=f"X-{index + 1}",
            role=DroneRole.THIRD_PARTY,
            connection=endpoint,
            source_system=254,
            heartbeat_timeout_s=10.0,
        )
        for index, endpoint in enumerate(arguments.vehicles)
    ]

    tasks = []

    for index, drone in enumerate(drones):
        angle = arguments.spread_deg * index

        tasks.append(
            asyncio.create_task(
                fly_vehicle(
                    drone,
                    altitude_m=arguments.altitude,
                    target=_target(
                        angle, -arguments.range
                    ),
                    speed_mps=arguments.speed,
                )
            )
        )

    try:
        await asyncio.gather(*tasks)

    except asyncio.CancelledError:
        pass

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/demo/fly_hostiles.py",
        description="Fly the intruder vehicles for the demo.",
    )

    parser.add_argument(
        "--vehicles",
        nargs="+",
        required=True,
        metavar="ENDPOINT",
        help="MAVLink endpoints of the intruders",
    )
    parser.add_argument(
        "--altitude",
        type=float,
        default=40.0,
        metavar="METRES",
        help="cruise altitude (default: 40)",
    )
    parser.add_argument(
        "--range",
        type=float,
        default=300.0,
        metavar="METRES",
        help="how far out to aim, in metres (default: 300)",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=8.0,
        metavar="MPS",
        help="cruise speed (default: 8)",
    )
    parser.add_argument(
        "--spread-deg",
        type=float,
        default=45.0,
        metavar="DEGREES",
        help="bearing between intruders (default: 45)",
    )

    arguments = parser.parse_args(argv)

    try:
        return asyncio.run(run(arguments))

    except KeyboardInterrupt:
        print("\nstopping intruders")
        return 0

    except ConnectionError as error:
        print(
            f"FAILED: {error}\n"
            "Are the intruder PX4 instances running?",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
