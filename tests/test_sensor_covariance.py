"""Tests for per-sensor measurement covariance.

One shared noise figure for the whole mesh is a lie: a radar localises to
metres and an acoustic array to tens. These tests pin the behaviour that
lets a detection report its own accuracy.
"""

import numpy as np
import pytest

from aegis.core.types import Detection3D
from aegis.fusion.association import (
    ASSOCIATION_MEASUREMENT_SIGMA_M,
    measurement_covariance,
)
from aegis.fusion.engine import FusionEngine
from aegis.fusion.track_manager import TrackManager


def _detection(x=0.0, y=0.0, z=50.0, covariance=None):
    return Detection3D(
        sensor_id="sensor_01",
        timestamp_utc=0.0,
        label="drone",
        confidence=0.9,
        x=x,
        y=y,
        z=z,
        covariance_m2=covariance,
    )


# ---------------------------------------------------------------------------
# the helper
# ---------------------------------------------------------------------------


def test_missing_covariance_falls_back_to_the_mesh_figure():
    covariance = measurement_covariance(_detection())

    expected = ASSOCIATION_MEASUREMENT_SIGMA_M ** 2

    assert covariance.shape == (3, 3)
    assert covariance[0, 0] == pytest.approx(expected)
    assert covariance[1, 1] == pytest.approx(expected)
    assert covariance[0, 1] == pytest.approx(0.0)


def test_reported_covariance_is_used_verbatim():
    covariance = measurement_covariance(
        _detection(covariance=(4.0, 9.0, 16.0))
    )

    assert covariance[0, 0] == pytest.approx(4.0)
    assert covariance[1, 1] == pytest.approx(9.0)
    assert covariance[2, 2] == pytest.approx(16.0)


def test_invalid_covariance_is_rejected():
    with pytest.raises(ValueError, match="three variances"):
        measurement_covariance(
            _detection(covariance=(4.0, 9.0))
        )

    with pytest.raises(ValueError, match="positive"):
        measurement_covariance(
            _detection(covariance=(4.0, 0.0, 9.0))
        )


# ---------------------------------------------------------------------------
# the gate
# ---------------------------------------------------------------------------


def _converged_engine() -> tuple[TrackManager, FusionEngine]:
    manager = TrackManager(confirmation_count=2, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    # converge with *tight* measurements, otherwise a 40 m jump still
    # falls inside a gate widened by the mesh-wide noise floor
    for step in range(6):
        engine.process_cycle(
            [
                _detection(
                    x=100.0 + step,
                    y=100.0,
                    covariance=(1.0, 1.0, 1.0),
                )
            ]
        )

    return manager, engine


def test_a_confident_detection_outside_the_gate_is_not_absorbed():
    manager, engine = _converged_engine()

    assert len(manager.tracks) == 1

    # 40 m away, claiming 1 m accuracy: this cannot be the same object
    engine.process_cycle(
        [_detection(x=140.0, y=100.0, covariance=(1.0, 1.0, 1.0))]
    )

    assert len(manager.tracks) == 2


def test_an_uncertain_detection_inside_the_gate_is_absorbed():
    manager, engine = _converged_engine()

    # the same 40 m offset, but the sensor admits 100 m of uncertainty
    engine.process_cycle(
        [
            _detection(
                x=140.0,
                y=100.0,
                covariance=(10000.0, 10000.0, 10000.0),
            )
        ]
    )

    assert len(manager.tracks) == 1


# ---------------------------------------------------------------------------
# the update
# ---------------------------------------------------------------------------


def _variance_after_one_update(covariance) -> float:
    manager = TrackManager(confirmation_count=2, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    engine.process_cycle([_detection(x=100.0, y=100.0)])
    engine.process_cycle(
        [_detection(x=104.0, y=100.0, covariance=covariance)]
    )

    track = next(iter(manager.tracks.values()))

    return track.var_x


def test_a_confident_measurement_narrows_the_estimate_more():
    tight = _variance_after_one_update((1.0, 1.0, 1.0))
    loose = _variance_after_one_update((400.0, 400.0, 400.0))

    assert np.isfinite(tight)
    assert tight < loose
