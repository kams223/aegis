"""The demo camera bridge's projection, against the adapter it feeds.

The bridge projects a point into pixels; the stereo adapter turns pixels
back into bearings. This is the round trip: if they agree, an oracle feed
puts the target where the cameras actually see it.
"""

import importlib.util
import math
from pathlib import Path

import pytest

from aegis.sensors.stereo_camera import CameraCalibration

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "tools" / "demo" / "camera_bridge.py"


def _bridge():
    spec = importlib.util.spec_from_file_location(
        "camera_bridge", BRIDGE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def _calibrations():
    return _bridge().load_calibrations("configs/camera-only.json")


def _adapter_calibration(params: dict) -> CameraCalibration:
    return CameraCalibration(
        sensor_id=params.get("sensor_id", "camera"),
        fx_px=params["fx_px"],
        fy_px=params["fy_px"],
        cx_px=params["cx_px"],
        cy_px=params["cy_px"],
        rotation_optical_to_enu=params.get("rotation")
        or ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        translation_m=tuple(params["translation_m"]),
        sigma_rad=params.get("sigma_rad", 0.003),
    )


def test_the_config_loads_both_cameras():
    calibrations = _calibrations()

    assert calibrations["left"]["port"] == 14700
    assert calibrations["right"]["port"] == 14701


def test_a_target_projects_to_both_cameras():
    calibrations = _calibrations()
    target = (0.0, 300.0, 60.0)

    records = _bridge().records_for(
        target, calibrations, timestamp_utc=1.0
    )

    assert len(records) == 2
    assert {entry["port"] for entry in records} == {14700, 14701}


def test_the_projection_round_trips_through_the_adapter():
    """Pixels → bearing must point back at the point that made them."""

    calibrations = _calibrations()
    target = (0.0, 300.0, 60.0)

    for name in ("left", "right"):
        params = calibrations[name]
        pixel = _bridge().project(params, target)

        assert pixel is not None

        bearing = _adapter_calibration(params).bearing(
            pixel[0], pixel[1], 0.0
        )

        to_target = (
            target[0] - params["translation_m"][0],
            target[1] - params["translation_m"][1],
            target[2] - params["translation_m"][2],
        )
        length = math.sqrt(sum(c * c for c in to_target))

        cosine = sum(
            bearing.direction[i] * to_target[i] / length
            for i in range(3)
        )

        assert cosine == pytest.approx(1.0, abs=1e-9)


def test_a_target_behind_a_camera_projects_to_nothing():
    calibrations = _calibrations()

    # below the camera plane: optical z is negative
    behind = _bridge().project(calibrations["left"], (-200.0, 0.0, 0.0))

    assert behind is None


def test_noise_moves_the_pixel_but_not_the_camera():
    calibrations = _calibrations()
    target = (0.0, 300.0, 60.0)

    import random

    clean = _bridge().records_for(
        target, calibrations, timestamp_utc=1.0
    )
    noisy = _bridge().records_for(
        target,
        calibrations,
        timestamp_utc=1.0,
        noise_px=2.0,
        rng=random.Random(3),
    )

    assert [entry["port"] for entry in clean] == [
        entry["port"] for entry in noisy
    ]

    assert any(
        abs(one["record"]["u_px"] - two["record"]["u_px"]) > 0.0
        for one, two in zip(clean, noisy)
    )
