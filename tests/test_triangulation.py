"""Tests for two-camera triangulation."""

import math

import pytest

from aegis.core.types import Detection3D
from aegis.fusion.engine import FusionEngine
from aegis.fusion.track_manager import TrackManager
from aegis.runtime.triangulation import (
    CameraBearing,
    to_detection,
    triangulate,
)


def _bearing(sensor_id, origin, target, sigma=0.005):
    direction = (
        target[0] - origin[0],
        target[1] - origin[1],
        target[2] - origin[2],
    )
    length = math.sqrt(sum(component * component for component in direction))

    return CameraBearing(
        sensor_id=sensor_id,
        origin=origin,
        direction=tuple(component / length for component in direction),
        sigma_rad=sigma,
        timestamp_utc=0.0,
    )


TARGET = (0.0, 100.0, 50.0)


def _pair(**kwargs):
    return triangulate(
        _bearing("camera_a", (-100.0, 100.0, 0.0), TARGET),
        _bearing("camera_b", (100.0, 100.0, 0.0), TARGET),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# the good case
# ---------------------------------------------------------------------------


def test_two_rays_meet_at_the_target():
    result = _pair()

    assert result.status == "triangulated"
    assert result.position is not None

    x, y, z = result.position

    assert x == pytest.approx(TARGET[0], abs=1e-6)
    assert y == pytest.approx(TARGET[1], abs=1e-6)
    assert z == pytest.approx(TARGET[2], abs=1e-6)

    assert result.range_a_m == pytest.approx(math.sqrt(12500.0))
    assert result.residual_m == pytest.approx(0.0, abs=1e-6)
    assert result.angle_deg == pytest.approx(
        math.degrees(math.acos(-0.6)), abs=1e-3
    )


def test_the_result_carries_a_real_covariance():
    result = _pair()

    covariance = result.covariance

    assert covariance is not None

    trace = sum(covariance[i][i] for i in range(3))

    assert trace > 0.0
    assert covariance[0][0] > 0.0

    for i in range(3):
        for j in range(3):
            assert covariance[i][j] == pytest.approx(
                covariance[j][i]
            )

    assert "COVARIANCE_LINEARISED" in result.restrictions


def test_a_distant_target_has_a_larger_error_than_a_near_one():
    """Cross-range error grows with range; that is the whole problem."""

    near = triangulate(
        _bearing("camera_a", (-100.0, 100.0, 0.0), (0.0, 100.0, 50.0)),
        _bearing("camera_b", (100.0, 100.0, 0.0), (0.0, 100.0, 50.0)),
    )
    far = triangulate(
        _bearing("camera_a", (-100.0, 100.0, 0.0), (0.0, 400.0, 50.0)),
        _bearing("camera_b", (100.0, 100.0, 0.0), (0.0, 400.0, 50.0)),
    )

    assert near.ok and far.ok

    near_trace = sum(near.covariance[i][i] for i in range(3))
    far_trace = sum(far.covariance[i][i] for i in range(3))

    assert far_trace > near_trace


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------


def test_parallel_rays_are_refused():
    result = triangulate(
        CameraBearing(
            "camera_a", (0.0, 0.0, 0.0), (0.0, 1.0, 0.0), 0.005, 0.0
        ),
        CameraBearing(
            "camera_b", (100.0, 0.0, 0.0), (0.0, 1.0, 0.0), 0.005, 0.0
        ),
    )

    assert result.status == "refused"
    assert "°" in result.reason


def test_an_intersection_behind_a_camera_is_refused():
    # camera_a faces north; the target is south of it
    result = triangulate(
        CameraBearing(
            "camera_a", (0.0, 0.0, 0.0), (0.0, 1.0, 0.0), 0.005, 0.0
        ),
        CameraBearing(
            "camera_b", (100.0, -100.0, 0.0), (-1.0, 0.0, 0.0), 0.005, 0.0
        ),
    )

    assert result.status == "refused"
    assert "behind" in result.reason


def test_an_intersection_beyond_the_range_limit_is_refused():
    result = _pair(max_range_m=50.0)

    assert result.status == "refused"
    assert "beyond" in result.reason


def test_one_sensor_cannot_triangulate_with_itself():
    bearing = _bearing("camera_a", (-100.0, 100.0, 0.0), TARGET)

    result = triangulate(bearing, bearing)

    assert result.status == "refused"
    assert "same sensor" in result.reason


def test_skew_rays_report_a_residual():
    """Rays that do not meet still give a midpoint, and say how far apart."""

    a = _bearing("camera_a", (-100.0, 100.0, 0.0), TARGET)

    # the second camera is aimed off the target's plane, so the rays are
    # skew rather than meeting somewhere behind the error
    b = _bearing("camera_b", (100.0, 100.0, 0.0), (0.0, 160.0, 100.0))

    result = triangulate(a, b)

    assert result.ok
    assert result.residual_m > 1.0


# ---------------------------------------------------------------------------
# into the tracker
# ---------------------------------------------------------------------------


def test_a_triangulated_point_becomes_a_detection():
    result = _pair()

    detection = to_detection(
        result,
        sensor_id="stereo_pair_01",
        timestamp_utc=12.0,
        label="drone",
    )

    assert detection is not None
    assert detection.x == pytest.approx(TARGET[0], abs=1e-6)
    assert detection.covariance_3x3 is not None
    assert detection.metadata["source"] == "triangulation"


def test_a_refused_triangulation_produces_no_detection():
    result = _pair(max_range_m=50.0)

    assert (
        to_detection(result, sensor_id="x", timestamp_utc=0.0) is None
    )


def test_the_tracked_position_follows_the_triangulation():
    manager = TrackManager(confirmation_count=2, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    for step in range(4):
        result = _pair()
        detection = to_detection(
            result,
            sensor_id="stereo_pair_01",
            timestamp_utc=float(step),
        )

        assert isinstance(detection, Detection3D)
        engine.process_cycle([detection], float(step))

    assert len(manager.tracks) == 1

    track = next(iter(manager.tracks.values()))

    assert track.x == pytest.approx(TARGET[0], abs=0.5)
    assert "stereo_pair_01" in track.contributing_sensors
