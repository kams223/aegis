"""Tests for the stereo camera adapter.

Pixel detections in, triangulated positions out. The projection helper
here is the inverse of the adapter's own math, so these tests check the
round trip rather than restating the formula.
"""

import asyncio
import json
import socket

import pytest

from aegis.sensors.stereo_camera import (
    CameraCalibration,
    StereoCameraAdapter,
)

IDENTITY = (
    (1.0, 0.0, 0.0),
    (0.0, 1.0, 0.0),
    (0.0, 0.0, 1.0),
)

TARGET = (0.0, 100.0, 50.0)


def _calibration(sensor_id, position, rotation=IDENTITY):
    return CameraCalibration(
        sensor_id=sensor_id,
        fx_px=1000.0,
        fy_px=1000.0,
        cx_px=640.0,
        cy_px=360.0,
        rotation_optical_to_enu=rotation,
        translation_m=position,
        sigma_rad=0.002,
    )


def _project(calibration: CameraCalibration, target) -> tuple[float, float]:
    """Inverse of the adapter's pixel → bearing math."""

    offset = (
        target[0] - calibration.translation_m[0],
        target[1] - calibration.translation_m[1],
        target[2] - calibration.translation_m[2],
    )

    rotation = calibration.rotation_optical_to_enu

    # R is orthonormal, so the transpose is the inverse
    optical = tuple(
        sum(rotation[row][column] * offset[row] for row in range(3))
        for column in range(3)
    )

    assert optical[2] > 0.0, "target must be in front of the camera"

    u_px = calibration.fx_px * optical[0] / optical[2] + calibration.cx_px
    v_px = calibration.fy_px * optical[1] / optical[2] + calibration.cy_px

    return u_px, v_px


async def _adapter(**kwargs) -> StereoCameraAdapter:
    adapter = StereoCameraAdapter(
        "stereo_01",
        _calibration("camera_a", (-100.0, 100.0, 0.0)),
        _calibration("camera_b", (100.0, 100.0, 0.0)),
        left_endpoint=("127.0.0.1", 0),
        right_endpoint=("127.0.0.1", 0),
        **kwargs,
    )
    await adapter.open()

    return adapter


def _send(port: int, records) -> None:
    payload = "\n".join(
        json.dumps(record) for record in records
    ).encode("utf-8")

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.sendto(payload, ("127.0.0.1", port))


async def _deliver() -> None:
    await asyncio.sleep(0.05)


def _detection(calibration, target, timestamp):
    u_px, v_px = _project(calibration, target)

    return {
        "timestamp_utc": timestamp,
        "u_px": u_px,
        "v_px": v_px,
        "label": "drone",
        "confidence": 0.9,
    }


# ---------------------------------------------------------------------------
# the good case
# ---------------------------------------------------------------------------


async def test_two_views_of_one_target_produce_a_detection():
    adapter = await _adapter()

    try:
        left_port, right_port = adapter.ports

        _send(
            left_port,
            [
                _detection(
                    adapter._left.calibration, TARGET, 1000.0
                )
            ],
        )
        _send(
            right_port,
            [
                _detection(
                    adapter._right.calibration, TARGET, 1000.0
                )
            ],
        )
        await _deliver()

        detections = await adapter.poll()

        assert len(detections) == 1

        detection = detections[0]

        assert detection.x == pytest.approx(TARGET[0], abs=0.5)
        assert detection.y == pytest.approx(TARGET[1], abs=0.5)
        assert detection.z == pytest.approx(TARGET[2], abs=0.5)
        assert detection.covariance_3x3 is not None
        assert detection.metadata["source"] == "triangulation"
        assert adapter.outcomes["triangulated"] == 1

    finally:
        await adapter.close()


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------


async def test_one_view_alone_produces_nothing():
    adapter = await _adapter()

    try:
        left_port, _ = adapter.ports

        _send(
            left_port,
            [
                _detection(
                    adapter._left.calibration, TARGET, 1000.0
                )
            ],
        )
        await _deliver()

        assert await adapter.poll() == []

    finally:
        await adapter.close()


async def test_views_apart_in_time_are_refused():
    adapter = await _adapter(pairing_tolerance_s=0.25)

    try:
        left_port, right_port = adapter.ports

        _send(
            left_port,
            [
                _detection(
                    adapter._left.calibration, TARGET, 1000.0
                )
            ],
        )
        _send(
            right_port,
            [
                _detection(
                    adapter._right.calibration, TARGET, 1002.0
                )
            ],
        )
        await _deliver()

        assert await adapter.poll() == []
        assert "time" in adapter.last_refusal

    finally:
        await adapter.close()


async def test_parallel_views_are_refused():
    adapter = await _adapter()

    try:
        left_port, right_port = adapter.ports
        far_target = (0.0, 3000.0, 50.0)

        _send(
            left_port,
            [
                _detection(
                    adapter._left.calibration, far_target, 1000.0
                )
            ],
        )
        _send(
            right_port,
            [
                _detection(
                    adapter._right.calibration, far_target, 1000.0
                )
            ],
        )
        await _deliver()

        assert await adapter.poll() == []
        assert "°" in adapter.last_refusal

    finally:
        await adapter.close()


async def test_a_camera_without_calibration_emits_nothing():
    adapter = StereoCameraAdapter(
        "stereo_bad",
        _calibration("camera_a", (-100.0, 100.0, 0.0)),
        CameraCalibration(
            sensor_id="camera_b",
            fx_px=0.0,
            fy_px=0.0,
            cx_px=640.0,
            cy_px=360.0,
            rotation_optical_to_enu=IDENTITY,
            translation_m=(100.0, 100.0, 0.0),
        ),
        left_endpoint=("127.0.0.1", 0),
        right_endpoint=("127.0.0.1", 0),
    )

    await adapter.open()

    try:
        left_port, right_port = adapter.ports

        _send(
            left_port,
            [
                _detection(
                    adapter._left.calibration, TARGET, 1000.0
                )
            ],
        )
        _send(
            right_port,
            [{"timestamp_utc": 1000.0, "u_px": 640.0, "v_px": 360.0}],
        )
        await _deliver()

        assert await adapter.poll() == []

    finally:
        await adapter.close()
