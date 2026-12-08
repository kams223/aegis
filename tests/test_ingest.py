"""Tests for the evidence-to-tracker bridge.

The bridge has to be boringly strict: it either produces a detection with
a declared covariance, or it says why not.
"""

import math

import numpy as np
import pytest

from aegis.core.types import Detection3D
from aegis.fusion.association import measurement_covariance
from aegis.radar.contracts import RadarPolarDetectionMeasurement
from aegis.runtime.ingest import IDENTITY_3, RadarIngest

DIAGONAL = (
    (4.0, 0.0, 0.0),
    (0.0, 1.0, 0.0),
    (0.0, 0.0, 1.0),
)

QUARTER_TURN = (
    (0.0, -1.0, 0.0),
    (1.0, 0.0, 0.0),
    (0.0, 0.0, 1.0),
)


def _ingest(**overrides):
    ingest = RadarIngest(
        "radar_01",
        "sim-1",
        max_age_seconds=overrides.pop("max_age_seconds", 2.0),
    )

    measurement = RadarPolarDetectionMeasurement(
        range_m=overrides.pop("range_m", 100.0),
        azimuth_rad=overrides.pop("azimuth_rad", 0.0),
        elevation_rad=overrides.pop("elevation_rad", 0.0),
    )

    arguments = {
        "observation_id": "obs-1",
        "measurement": measurement,
        "time_s": 1_700_000_000.0,
        "sensor_variance": (9.0, 0.01, 0.01),
        "projected_covariance": DIAGONAL,
    }
    arguments.update(overrides)

    return ingest.ingest(**arguments)


# ---------------------------------------------------------------------------
# the happy path
# ---------------------------------------------------------------------------


def test_radar_detection_becomes_a_track_point():
    result = _ingest(translation_m=(0.0, 0.0, 10.0))

    assert result.status == "transformed"
    assert result.ok is True

    detection = result.detection

    assert detection.sensor_id == "radar_01"
    assert detection.x == pytest.approx(100.0)
    assert detection.y == pytest.approx(0.0)
    assert detection.z == pytest.approx(10.0)
    assert detection.covariance_3x3 is not None
    assert detection.covariance_3x3[0][0] == pytest.approx(4.0)
    assert detection.metadata["frame"] == "enu:site"


def test_rotation_maps_sensor_axes_into_the_enu_frame():
    # 90 degrees about z: boresight (+x) points along ENU +y
    result = _ingest(rotation=QUARTER_TURN)

    assert result.ok is True

    detection = result.detection

    assert detection.x == pytest.approx(0.0)
    assert detection.y == pytest.approx(100.0)


def test_thirty_degrees_of_azimuth_is_projected_honestly():
    result = _ingest(azimuth_rad=math.radians(30.0))

    assert result.ok is True

    detection = result.detection

    assert detection.x == pytest.approx(100.0 * math.cos(math.radians(30.0)))
    assert detection.y == pytest.approx(100.0 * math.sin(math.radians(30.0)))


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------


def test_missing_elevation_is_deferred_not_fabricated():
    result = _ingest(elevation_rad=None, sensor_variance=(9.0, 0.01))

    assert result.status == "deferred"
    assert result.detection is None
    assert result.diagnostics

    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert "MISSING_ELEVATION" in codes


def test_stale_evidence_is_deferred():
    result = _ingest(
        time_s=1000.0,
        available_at_s=1002.0,
        max_age_seconds=0.5,
    )

    assert result.status == "deferred"
    assert result.detection is None

    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert "STALE_MEASUREMENT" in codes


def test_replayed_observation_is_a_duplicate():
    ingest = RadarIngest("radar_01", "sim-1")

    measurement = RadarPolarDetectionMeasurement(
        range_m=100.0, azimuth_rad=0.0, elevation_rad=0.0
    )

    def run():
        return ingest.ingest(
            "obs-1",
            measurement,
            time_s=1_700_000_000.0,
            sensor_variance=(9.0, 0.01, 0.01),
            projected_covariance=DIAGONAL,
        )

    assert run().status == "transformed"
    assert run().status == "duplicate"


def test_variance_count_must_match_the_measured_axes():
    with pytest.raises(ValueError, match="components"):
        _ingest(sensor_variance=(9.0, 0.01))


# ---------------------------------------------------------------------------
# covariance survives the transform
# ---------------------------------------------------------------------------


def test_rotating_propagates_correlated_error():
    angle = math.radians(45.0)
    rotation = (
        (math.cos(angle), -math.sin(angle), 0.0),
        (math.sin(angle), math.cos(angle), 0.0),
        (0.0, 0.0, 1.0),
    )

    result = _ingest(rotation=rotation, projected_covariance=DIAGONAL)

    assert result.ok is True

    covariance = result.detection.covariance_3x3

    # 4 m² along x and 1 m² along y, rotated 45 degrees
    assert covariance[0][0] == pytest.approx(2.5)
    assert covariance[1][1] == pytest.approx(2.5)
    assert covariance[0][1] == pytest.approx(1.5)
    assert covariance[1][0] == pytest.approx(1.5)


def test_the_tracker_uses_the_full_covariance():
    matrix = (
        (2.0, 0.5, 0.0),
        (0.5, 3.0, 0.0),
        (0.0, 0.0, 1.0),
    )

    detection = Detection3D(
        sensor_id="radar_01",
        timestamp_utc=0.0,
        label="drone",
        confidence=0.8,
        x=0.0,
        y=0.0,
        z=50.0,
        covariance_3x3=matrix,
    )

    returned = measurement_covariance(detection)

    assert np.allclose(returned, np.asarray(matrix))


def test_a_full_matrix_wins_over_per_axis_variances():
    detection = Detection3D(
        sensor_id="radar_01",
        timestamp_utc=0.0,
        label="drone",
        confidence=0.8,
        x=0.0,
        y=0.0,
        z=50.0,
        covariance_m2=(100.0, 100.0, 100.0),
        covariance_3x3=(
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
        ),
    )

    assert measurement_covariance(detection)[0][0] == pytest.approx(1.0)
