"""Tests for the evidence-to-tracker bridge.

The bridge has to be boringly strict: it either produces a detection with
a declared covariance, or it says why not.
"""

import math

import numpy as np
import pytest

from aegis.core.types import Detection3D
from aegis.fusion.association import measurement_covariance
from aegis.fusion.clock_mapping import BoundedClockMapping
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
        clock_mapping=overrides.pop("clock_mapping", None),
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


# ---------------------------------------------------------------------------
# clock domains
# ---------------------------------------------------------------------------


def _mapping(offset=5.0, bound=0.0, valid=(0.0, 1000.0)):
    return BoundedClockMapping(
        "device:radar_01:boot",
        "aegis:run",
        scale=1.0,
        offset_seconds=offset,
        valid_from_source_seconds=valid[0],
        valid_until_source_seconds=valid[1],
        error_bound_seconds=bound,
    )


def test_clock_mapping_shifts_the_timestamp_into_the_evaluation_domain():
    result = _ingest(clock_mapping=_mapping(), time_s=100.0)

    assert result.ok is True

    detection = result.detection

    # producer said 100; the mapping puts that at 105 in the run clock
    assert detection.timestamp_utc == pytest.approx(105.0)
    assert detection.metadata["acquisition_interval"] == (
        pytest.approx(105.0),
        pytest.approx(105.0),
    )


def test_clock_error_bound_widens_the_acquisition_interval():
    result = _ingest(
        clock_mapping=_mapping(bound=0.5), time_s=100.0
    )

    assert result.ok is True

    detection = result.detection
    lower, upper = detection.metadata["acquisition_interval"]

    assert lower == pytest.approx(104.5)
    assert upper == pytest.approx(105.5)
    assert detection.timestamp_utc == pytest.approx(105.0)


def test_delivery_before_the_interval_closes_is_deferred():
    result = _ingest(
        clock_mapping=_mapping(bound=0.5),
        time_s=100.0,
        available_at_s=104.6,
    )

    assert result.status == "deferred"
    assert result.detection is None

    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert "TEMPORAL_AMBIGUITY" in codes


def test_timestamp_outside_the_mapping_is_rejected():
    result = _ingest(
        clock_mapping=_mapping(valid=(0.0, 150.0)),
        time_s=200.0,
    )

    assert result.status == "rejected"
    assert result.detection is None

    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert "CLOCK_MAPPING" in codes


def test_mapping_must_target_the_evaluation_domain():
    with pytest.raises(ValueError, match="evaluation domain"):
        RadarIngest(
            "radar_01",
            "sim-1",
            clock_domain="other:run",
            clock_mapping=_mapping(),
        )
