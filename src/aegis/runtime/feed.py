"""Generate a raw radar feed from a scenario's ground truth.

The output is what a ground radar *would have measured*: polar
measurements with realistic noise, one per line, in the shape
``sensors/radar_feed.py`` reads. Feed that through ``radar_feed`` and the
whole strict path runs — admission, declared covariance, rigid transform
— instead of injecting finished detections.

This is a simulation aid, not a sensor model: it uses straight-line
target motion, and it does not model clutter, missed detections,
multipath, or Doppler ambiguity.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

from aegis.runtime.scenario import Scenario, SimTarget

DEFAULT_START_UTC = 1_700_000_000.0


def write_polar_feed(
    scenario: Scenario,
    path: Path,
    *,
    duration_s: float | None = None,
    rate_hz: float = 10.0,
    sensor_position: tuple[float, float, float] = (
        0.0,
        0.0,
        10.0,
    ),
    range_sigma_m: float = 5.0,
    angular_sigma_deg: float = 0.3,
    seed: int = 1234,
    start_utc: float = DEFAULT_START_UTC,
) -> Path:
    """Write one polar measurement per target per tick."""

    duration = (
        scenario.duration_s if duration_s is None else duration_s
    )

    if duration <= 0:
        raise ValueError("duration must be positive")

    if rate_hz <= 0:
        raise ValueError("rate_hz must be positive")

    feed_path = Path(path)
    feed_path.parent.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed)
    angular_sigma = math.radians(angular_sigma_deg)

    steps = int(round(duration * rate_hz))
    written = 0

    with feed_path.open(mode="w", encoding="utf-8") as handle:
        for step in range(steps):
            t = step / rate_hz

            for target in scenario.targets:
                record = _measure(
                    target,
                    t,
                    sensor_position=sensor_position,
                    rng=rng,
                    range_sigma_m=range_sigma_m,
                    angular_sigma=angular_sigma,
                    timestamp_utc=start_utc + t,
                )

                if record is None:
                    continue

                handle.write(
                    json.dumps(record, sort_keys=True) + "\n"
                )
                written += 1

    if written == 0:
        raise ValueError(
            "the scenario produced no measurable targets"
        )

    return feed_path


def _measure(
    target: SimTarget,
    t: float,
    *,
    sensor_position: tuple[float, float, float],
    rng: random.Random,
    range_sigma_m: float,
    angular_sigma: float,
    timestamp_utc: float,
) -> dict | None:
    x, y, z = _position_at(target, t)

    dx = x - sensor_position[0]
    dy = y - sensor_position[1]
    dz = z - sensor_position[2]

    slant = math.sqrt(dx * dx + dy * dy + dz * dz)

    if slant < 1.0:
        return None

    azimuth = math.atan2(dy, dx)
    elevation = math.asin(max(-1.0, min(1.0, dz / slant)))

    return {
        "timestamp_utc": float(timestamp_utc),
        "range_m": max(
            0.0, slant + rng.gauss(0.0, range_sigma_m)
        ),
        "azimuth_rad": _wrap(azimuth + rng.gauss(0.0, angular_sigma)),
        "elevation_rad": _clamp(
            elevation + rng.gauss(0.0, angular_sigma),
            -math.pi / 2,
            math.pi / 2,
        ),
        "label": target.label,
        "confidence": 0.9,
    }


def _position_at(
    target: SimTarget, t: float
) -> tuple[float, float, float]:
    """Straight-line position, ignoring any manoeuvre model."""

    x, y, z = target.position
    vx, vy, vz = target.velocity

    return (x + vx * t, y + vy * t, z + vz * t)


def _wrap(angle: float) -> float:
    wrapped = (angle + math.pi) % (2.0 * math.pi) - math.pi

    # the contract is [-pi, pi)
    return -math.pi if wrapped >= math.pi else wrapped


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
