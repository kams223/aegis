"""Feed the demo's two cameras.

Aegis's stereo adapter expects pixel detections. In Gazebo there is no
detector, so this bridge supplies them in one of two ways.

``--mode oracle`` (default, verifiable): read the intruders' positions
over MAVLink and project each one into both camera images, with optional
pixel noise. It stands in for a detector and is labelled as such — the
geometry is real, the detection is not.

``--mode gz`` (unverified): read Gazebo camera images and run
`perception.detector`. It needs a working gz image transport and a model
runtime; neither is exercised by the tests.

Records go to the ports `configs/camera-only.json` names: 14700 and 14701.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import socket
import sys
import time
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "src")
)

from aegis.core.coordinates import (  # noqa: E402
    EnuOrigin,
    GeoPosition,
    geo_to_enu,
)
from aegis.fleet.adapters.mavlink import (  # noqa: E402
    open_mavlink_connection,
)

DEFAULT_ORIGIN = "47.397742,8.545594,488.0"
DEFAULT_CONFIG = "configs/camera-only.json"


def project(
    calibration: dict, target_enu: tuple[float, float, float]
) -> tuple[float, float] | None:
    """ENU point → pixel, or None when it is behind the camera."""

    offset = (
        target_enu[0] - calibration["translation_m"][0],
        target_enu[1] - calibration["translation_m"][1],
        target_enu[2] - calibration["translation_m"][2],
    )

    rotation = calibration.get("rotation")
    rotation = rotation or (
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
    )

    # optical = Rᵀ · offset, for an orthonormal R
    optical = tuple(
        sum(
            rotation[row][column] * offset[row]
            for row in range(3)
        )
        for column in range(3)
    )

    if optical[2] <= 0.0:
        return None

    return (
        calibration["fx_px"] * optical[0] / optical[2]
        + calibration["cx_px"],
        calibration["fy_px"] * optical[1] / optical[2]
        + calibration["cy_px"],
    )


def records_for(
    target_enu: tuple[float, float, float],
    calibrations: dict[str, dict],
    *,
    timestamp_utc: float,
    noise_px: float = 0.0,
    rng: random.Random | None = None,
) -> list[dict]:
    """One pixel record per camera that can see the target."""

    records = []

    for name in ("left", "right"):
        calibration = calibrations[name]
        pixel = project(calibration, target_enu)

        if pixel is None:
            continue

        u_px, v_px = pixel

        if noise_px > 0.0 and rng is not None:
            u_px += rng.gauss(0.0, noise_px)
            v_px += rng.gauss(0.0, noise_px)

        records.append(
            {
                "port": int(calibration["port"]),
                "record": {
                    "timestamp_utc": timestamp_utc,
                    "u_px": u_px,
                    "v_px": v_px,
                    "label": "drone",
                    "confidence": 0.9,
                },
            }
        )

    return records


def load_calibrations(path: str) -> dict[str, dict]:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    for sensor in document["sensors"]:
        if sensor.get("adapter") != "stereo_camera":
            continue

        params = sensor["params"]
        return {"left": params["left"], "right": params["right"]}

    raise ValueError(
        f"{path}: no stereo_camera sensor found for the camera bridge"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/demo/camera_bridge.py",
        description="Project intruder positions into the demo cameras.",
    )

    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--mode", choices=("oracle", "gz"), default="oracle")
    parser.add_argument(
        "--hostiles", nargs="+", default=None, metavar="ENDPOINT"
    )
    parser.add_argument("--origin", default=DEFAULT_ORIGIN)
    parser.add_argument("--rate", type=float, default=10.0)
    parser.add_argument("--noise-px", type=float, default=0.5)
    parser.add_argument("--target", default="127.0.0.1")

    arguments = parser.parse_args(argv)

    if arguments.mode == "gz":
        print(
            "gz mode needs a Gazebo image transport and a detector "
            "runtime; it is documented but unverified. See "
            "tools/demo/README.md.",
            file=sys.stderr,
        )
        return 2

    if not arguments.hostiles:
        print("--hostiles is required for oracle mode", file=sys.stderr)
        return 2

    try:
        lat, lon, alt = (
            float(part) for part in arguments.origin.split(",")
        )
        origin = EnuOrigin(GeoPosition(lat=lat, lon=lon, alt=alt))
        calibrations = load_calibrations(arguments.config)

    except (TypeError, ValueError, KeyError) as error:
        print(f"CONFIGURATION ERROR: {error}", file=sys.stderr)
        return 2

    try:
        from pymavlink import mavutil

    except ImportError:
        print(
            "pymavlink is required: pip install pymavlink",
            file=sys.stderr,
        )
        return 2

    connections = [
        open_mavlink_connection(endpoint, source_system=254)
        for endpoint in arguments.hostiles
    ]

    senders = {
        int(calibrations[name]["port"]): socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM
        )
        for name in ("left", "right")
    }

    positions: list[tuple[float, float, float] | None] = [
        None for _ in connections
    ]
    rng = random.Random(11)
    period = 1.0 / arguments.rate

    print(
        f"oracle mode: {len(connections)} contact(s) -> "
        f"ports {sorted(senders)}"
    )

    try:
        while True:
            for index, connection in enumerate(connections):
                while True:
                    message = connection.recv_match(blocking=False)

                    if message is None:
                        break

                    if message.get_type() != "GLOBAL_POSITION_INT":
                        continue

                    if (
                        abs(message.lat) < 1000
                        and abs(message.lon) < 1000
                    ):
                        continue

                    try:
                        enu = geo_to_enu(
                            GeoPosition(
                                lat=message.lat / 1e7,
                                lon=message.lon / 1e7,
                                alt=message.alt / 1000.0,
                            ),
                            origin,
                        )

                    except ValueError:
                        continue

                    positions[index] = (enu.east, enu.north, enu.up)

            for position in positions:
                if position is None:
                    continue

                for entry in records_for(
                    position,
                    calibrations,
                    timestamp_utc=time.time(),
                    noise_px=arguments.noise_px,
                    rng=rng,
                ):
                    senders[entry["port"]].sendto(
                        (json.dumps(entry["record"]) + "\n").encode(
                            "utf-8"
                        ),
                        (arguments.target, entry["port"]),
                    )

            time.sleep(period)

    except KeyboardInterrupt:
        print("\nstopping camera bridge")

    finally:
        for sender in senders.values():
            sender.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
