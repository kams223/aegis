"""Tests for bearing-only camera contributions.

A camera has no range. It confirms identity and it tightens the
cross-range error; it never invents a position.
"""

import math

import pytest

from aegis.core.types import UnifiedTrack
from aegis.fusion.track_manager import TrackManager
from aegis.runtime.bearing import (
    angular_gate_for_sigma,
    angular_separation_deg,
    best_bearing_match,
    confirm_matching_track,
    ray_aligned_covariance,
    unit,
)

ORIGIN = (0.0, 0.0, 0.0)
EAST = (1.0, 0.0, 0.0)


def _track(track_id="T-1", x=1000.0, y=0.0, z=0.0) -> UnifiedTrack:
    return UnifiedTrack(track_id=track_id, x=x, y=y, z=z)


# ---------------------------------------------------------------------------
# angles
# ---------------------------------------------------------------------------


def test_parallel_directions_have_no_separation():
    assert angular_separation_deg(EAST, (5.0, 0.0, 0.0)) == pytest.approx(
        0.0
    )


def test_perpendicular_directions_are_ninety_degrees():
    assert angular_separation_deg(
        EAST, (0.0, 1.0, 0.0)
    ) == pytest.approx(90.0)


def test_a_zero_length_vector_has_no_direction():
    with pytest.raises(ValueError, match="zero-length"):
        unit((0.0, 0.0, 0.0))


def test_the_gate_scales_with_the_angular_sigma():
    assert angular_gate_for_sigma(
        math.radians(1.0), sigmas=3.0
    ) == pytest.approx(3.0)


# ---------------------------------------------------------------------------
# association
# ---------------------------------------------------------------------------


def test_a_track_on_the_ray_is_matched():
    match = best_bearing_match(
        ORIGIN, EAST, [_track()], max_angle_deg=2.0
    )

    assert match is not None
    assert match.track_id == "T-1"
    assert match.range_m == pytest.approx(1000.0)


def test_a_track_behind_the_camera_is_not_matched():
    behind = _track(x=-1000.0)

    assert (
        best_bearing_match(ORIGIN, EAST, [behind], max_angle_deg=2.0)
        is None
    )


def test_a_track_outside_the_gate_is_not_matched():
    # 100 m off at 1 km is about 5.7 degrees
    wide = _track(y=100.0)

    assert (
        best_bearing_match(ORIGIN, EAST, [wide], max_angle_deg=2.0)
        is None
    )
    assert (
        best_bearing_match(ORIGIN, EAST, [wide], max_angle_deg=10.0)
        is not None
    )


def test_the_closest_track_wins():
    near = _track("near", x=1000.0, y=10.0)
    far = _track("far", x=1000.0, y=40.0)

    match = best_bearing_match(
        ORIGIN, EAST, [far, near], max_angle_deg=10.0
    )

    assert match is not None
    assert match.track_id == "near"


# ---------------------------------------------------------------------------
# confirmation
# ---------------------------------------------------------------------------


def test_confirming_records_the_sensor():
    manager = TrackManager(confirmation_count=2, dt=0.1)
    manager.tracks["T-1"] = _track()

    match = confirm_matching_track(
        manager, ORIGIN, EAST, "camera_01", now_utc=5.0
    )

    assert match is not None
    assert match.track_id == "T-1"
    assert "camera_01" in manager.tracks["T-1"].contributing_sensors


def test_confirming_does_not_touch_the_estimate():
    manager = TrackManager(confirmation_count=2, dt=0.1)
    track = _track()
    track.var_x = 42.0
    manager.tracks["T-1"] = track

    confirm_matching_track(
        manager, ORIGIN, EAST, "camera_01", now_utc=5.0
    )

    assert track.x == pytest.approx(1000.0)
    assert track.var_x == pytest.approx(42.0)
    assert track.observation_count == 0


def test_confirming_nothing_is_harmless():
    manager = TrackManager(confirmation_count=2, dt=0.1)

    assert (
        confirm_matching_track(
            manager, ORIGIN, EAST, "camera_01", now_utc=5.0
        )
        is None
    )


# ---------------------------------------------------------------------------
# covariance
# ---------------------------------------------------------------------------


def test_the_covariance_is_tight_across_the_ray():
    covariance = ray_aligned_covariance(
        1000.0,
        EAST,
        along_sigma_m=30.0,
        angular_sigma_rad=0.01,
    )

    # 30 m along the ray; 1000 m * 0.01 rad = 10 m across it
    assert covariance[0][0] == pytest.approx(900.0)
    assert covariance[1][1] == pytest.approx(100.0)
    assert covariance[2][2] == pytest.approx(100.0)
    assert covariance[0][1] == pytest.approx(0.0)


def test_the_covariance_rotates_with_the_ray():
    covariance = ray_aligned_covariance(
        1000.0,
        (0.0, 1.0, 0.0),
        along_sigma_m=30.0,
        angular_sigma_rad=0.01,
    )

    assert covariance[1][1] == pytest.approx(900.0)
    assert covariance[0][0] == pytest.approx(100.0)


def test_the_covariance_is_symmetric_and_positive():
    covariance = ray_aligned_covariance(
        500.0,
        (1.0, 1.0, 1.0),
        along_sigma_m=20.0,
        angular_sigma_rad=0.02,
    )

    for i in range(3):
        for j in range(3):
            assert covariance[i][j] == pytest.approx(
                covariance[j][i]
            )

    assert covariance[0][0] > 0.0
    assert covariance[1][1] > 0.0
