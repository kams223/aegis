"""Camera-only operation, and what a radar adds.

A site can run on cameras alone, but only if it has two of them: one
camera is a bearing, not a position. These tests pin the configuration
rules and the accuracy difference, so "add radar to make it more
accurate" is a measured statement rather than a claim.
"""

import json
import math
from pathlib import Path

import pytest

from aegis.runtime.bearing import ray_aligned_covariance
from aegis.runtime.config import SystemConfig
from aegis.runtime.preflight import run_preflight
from aegis.runtime.triangulation import CameraBearing, triangulate

CAMERA_ONLY = Path("configs/camera-only.json")


def _load(path=CAMERA_ONLY, mutate=None) -> SystemConfig:
    document = json.loads(Path(path).read_text(encoding="utf-8"))

    if mutate is not None:
        mutate(document)

    return SystemConfig.from_dict(document)


def _check(report, name):
    return next(
        check for check in report.checks if check.name == name
    )


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_a_camera_only_site_is_ready_to_fly():
    report = run_preflight(_load())

    assert report.ready is True
    assert report.blocking_failures == ()

    # there is no radar, and the gate says so without blocking
    mix = _check(report, "sensor_mix")

    assert mix.passed is False
    assert mix.blocking is False
    assert "camera-only" in mix.detail


def test_a_stereo_pair_is_validated():
    assert _check(run_preflight(_load()), "stereo").passed is True


def test_a_half_calibrated_stereo_pair_is_blocking():
    def mutate(document):
        del document["sensors"][0]["params"]["right"]

    report = run_preflight(_load(mutate=mutate))

    assert report.ready is False
    assert "right" in _check(report, "stereo").detail


def test_a_single_camera_cannot_localise():
    """One camera is a bearing; the gate refuses to pretend otherwise."""

    def mutate(document):
        document["sensors"] = [
            {
                "sensor_id": "camera_01",
                "sensor_type": "camera",
                "mount": "ground",
                "adapter": "simulated_camera",
                "position": [0.0, 0.0, 6.0],
                "update_rate_hz": 10.0,
                "params": {},
            }
        ]

    report = run_preflight(_load(mutate=mutate))

    assert report.ready is False

    localisation = _check(report, "localisation")

    assert localisation.passed is False
    assert "bearing" in localisation.detail


def test_a_radar_site_passes_the_sensor_mix_advisory():
    report = run_preflight(_load(Path("configs/sitl.json")))

    assert _check(report, "sensor_mix").passed is True


# ---------------------------------------------------------------------------
# what the radar buys
# ---------------------------------------------------------------------------


def _trace(matrix) -> float:
    return sum(matrix[i][i] for i in range(3))


def test_a_radar_beats_cameras_where_triangulation_degrades():
    """The geometry, not a pipeline run: a 5 m range fixes what angles cannot."""

    # far enough that the triangulation baseline no longer holds it
    target = (0.0, 3000.0, 80.0)

    left = CameraBearing(
        sensor_id="camera_left",
        origin=(-200.0, 0.0, 6.0),
        direction=_unit(
            (
                target[0] + 200.0,
                target[1],
                target[2] - 6.0,
            )
        ),
        sigma_rad=0.002,
        timestamp_utc=0.0,
    )
    right = CameraBearing(
        sensor_id="camera_right",
        origin=(200.0, 0.0, 6.0),
        direction=_unit(
            (
                target[0] - 200.0,
                target[1],
                target[2] - 6.0,
            )
        ),
        sigma_rad=0.002,
        timestamp_utc=0.0,
    )

    camera_only = triangulate(left, right)

    assert camera_only.ok is True

    # a radar at the left position, 5 m range sigma, 0.3 degree bearing
    radar = ray_aligned_covariance(
        camera_only.range_a_m,
        left.direction,
        along_sigma_m=5.0,
        angular_sigma_rad=math.radians(0.3),
    )

    assert _trace(radar) < _trace(camera_only.covariance)


def _unit(vector):
    length = math.sqrt(sum(component * component for component in vector))

    return tuple(component / length for component in vector)
