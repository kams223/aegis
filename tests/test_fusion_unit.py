"""Tests for the legacy weighted-fusion helper.

These were originally a top-level script under ``aegis.fusion``; they now
run as ordinary pytest tests against the legacy ``FusionEngine`` helper.
"""

import pytest

from aegis.fusion.fusion_engine import FusionEngine
from aegis.sensors.simulated_sensor import SimulatedSensor


def test_weighted_fusion_uses_measurement_weights():
    first = SimulatedSensor("camera_01").read()
    second = SimulatedSensor("thermal_01").read()

    fusion = FusionEngine()
    fusion.add_measurement(first, weight=0.8)
    fusion.add_measurement(second, weight=0.4)

    result = fusion.fuse()

    expected = (
        first.data["value"] * 0.8
        + second.data["value"] * 0.4
    ) / 1.2

    assert result is not None
    assert result["fused_value"] == pytest.approx(expected)
    assert result["confidence"] == pytest.approx(1.2)
    assert result["sensor_count"] == 2


def test_empty_fusion_returns_none():
    assert FusionEngine().fuse() is None
