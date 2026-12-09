"""Turn PX4 vehicle positions into a polar radar feed.

In a Gazebo demo there is no radar. This bridge stands in for one: it
reads the position of each hostile vehicle over MAVLink and emits noisy
polar measurements to Aegis's ``udp_radar`` sensor, as if a ground radar
were watching them.

    python tools/demo/radar_bridge.py \
        --hostiles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543 \
        --target 127.0.0.1:14600

It is a bridge, not a sensor model: no clutter, no missed detections, no
Doppler. What it does prove is that the whole chain — admission,
geometry, fusion, designation, engagement — runs on live positions rather
than on a scripted scenario.

Every vehicle is assumed to share Aegis's ENU origin. In one SITL world
that holds; with separate origins you would need the offsets.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import socket
import sys
import time

DEFAULT_RATE_HZ = 10.0
DEFAULT_SOURCE_SYSTEM = 254


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/demo/radar_bridge.py",
        description=(
            "Read hostile vehicle positions over MAVLink and emit "
            "polar radar measurements to Aegis."
        ),
    )

    parser.add_argument(
        "--hostiles",
        nargs="+",
        required=True,
        metavar="ENDPOINT",
        help="MAVLink endpoints of the intruders, e.g. udpin:0.0.0.0:14542",
    )
    parser.add_argument(
        "--target",
        default="127.0.0.1:14600",
        metavar="HOST:PORT",
        help="where Aegis's udp_radar is listening (default: 127.0.0.1:14600)",
    )
    parser.add_argument(
        "--radar",
        default="0,0,10",
        metavar="X,Y,Z",
        help="ground radar position in ENU metres (default: 0,0,10)",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=DEFAULT_RATE_HZ,
        metavar="HZ",
        help=f"measurement rate (default: {DEFAULT_RATE_HZ:g})",
    )
    parser.add_argument(
        "--range-sigma",
        type=float,
        default=5.0,
        metavar="METRES",
        help="range noise standard deviation (default: 5)",
    )
    parser.add_argument(
        "--angular-sigma",
        type=float,
        default=0.3,
        metavar="DEGREES",
        help="bearing noise standard deviation (default: 0.3)",
    )
    parser.add_argument(
        "--labels",
        nargs="+",
        default=None,
        help="one label per hostile, in the same order",
    )

    arguments = parser.parse_args(argv)

    try:
        radar = tuple(
            float(part) for part in arguments.radar.split(",")
        )

        if len(radar) != 3:
            raise ValueError("--radar needs x,y,z")

        host, port_text = arguments.target.rsplit(":", 1)
        port = int(port_text)

    except ValueError as error:
        print(f"ARGUMENT ERROR: {error}", file=sys.stderr)
        return 2

    try:
        from pymavlink import mavutil

    except ImportError:
        print(
            "pymavlink is required: pip install pymavlink",
            file=sys.stderr,
        )
        return 2

    labels = arguments.labels or [
        f"hostile-{index + 1}"
        for index in range(len(arguments.hostiles))
    ]

    if len(labels) != len(arguments.hostiles):
        print(
            "--labels needs one entry per hostile",
            file=sys.stderr,
        )
        return 2

    connections = []
    positions: list[tuple[float, float, float] | None] = []

    for endpoint in arguments.hostiles:
        try:
            connections.append(
                mavutil.mavlink_connection(
                    endpoint,
                    source_system=DEFAULT_SOURCE_SYSTEM,
                )
            )

        except Exception as error:  # noqa: BLE001
            print(
                f"could not connect to {endpoint}: {error}",
                file=sys.stderr,
            )
            return 2

        positions.append(None)

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rng = random.Random(7)
    angular_sigma = math.radians(arguments.angular_sigma)
    period = 1.0 / arguments.rate

    print(
        f"radar at {radar}, {len(connections)} hostile(s) -> {host}:{port}"
    )

    last_report = 0.0

    try:
        while True:
            for index, connection in enumerate(connections):
                while True:
                    message = connection.recv_match(
                        type="LOCAL_POSITION_NED", blocking=False
                    )

                    if message is None:
                        break

                    # NED (north, east, down) -> ENU (east, north, up)
                    positions[index] = (
                        float(message.y),
                        float(message.x),
                        -float(message.z),
                    )

            now = time.time()
            emitted = 0

            for index, position in enumerate(positions):
                if position is None:
                    continue

                dx = position[0] - radar[0]
                dy = position[1] - radar[1]
                dz = position[2] - radar[2]

                slant = math.sqrt(dx * dx + dy * dy + dz * dz)

                if slant < 1.0:
                    continue

                record = {
                    "timestamp_utc": now,
                    "range_m": max(
                        0.0, slant + rng.gauss(0.0, arguments.range_sigma)
                    ),
                    "azimuth_rad": _wrap(
                        math.atan2(dy, dx)
                        + rng.gauss(0.0, angular_sigma)
                    ),
                    "elevation_rad": _clamp(
                        math.asin(
                            max(-1.0, min(1.0, dz / slant))
                        )
                        + rng.gauss(0.0, angular_sigma),
                        -math.pi / 2,
                        math.pi / 2,
                    ),
                    "label": labels[index],
                    "confidence": 0.9,
                    "observation_id": f"{labels[index]}/{int(now * 1000)}"
                    "/{index}",
                }

                sender.sendto(
                    (json.dumps(record) + "\n").encode("utf-8"),
                    (host, port),
                )
                emitted += 1

            if now - last_report >= 1.0:
                last_report = now
                _report(labels, positions, emitted)

            time.sleep(period)

    except KeyboardInterrupt:
        print("\nstopping radar bridge")

    finally:
        sender.close()

    return 0


def _report(labels, positions, emitted) -> None:
    parts = []

    for label, position in zip(labels, positions):
        if position is None:
            parts.append(f"{label}: waiting")
        else:
            parts.append(
                f"{label}: "
                f"({position[0]:.0f}, {position[1]:.0f}, "
                f"{position[2]:.0f})"
            )

    print(f"{emitted} records/s | " + " | ".join(parts))


def _wrap(angle: float) -> float:
    wrapped = (angle + math.pi) % (2.0 * math.pi) - math.pi

    return -math.pi if wrapped >= math.pi else wrapped


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


if __name__ == "__main__":
    raise SystemExit(main())
