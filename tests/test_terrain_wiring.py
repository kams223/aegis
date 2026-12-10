"""Terrain wired into configuration, preflight, and the fusion path."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from aegis.core.types import Detection3D
from aegis.runtime.config import SensorConfig, SystemConfig
from aegis.runtime.preflight import run_preflight
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.simulator import SimulationRunner

RIDGE = """-100,0,0
0,0,80
100,0,0
-100,100,0
0,100,80
100,100,0
-100,-100,0
0,-100,80
100,-100,0
"""


def _terrain_file(tmp_path) -> Path:
    path = tmp_path / "ridge.csv"
    path.write_text(RIDGE, encoding="utf-8")

    return path


def _document(tmp_path) -> dict:
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["terrain"] = {
        "path": str(_terrain_file(tmp_path)),
        "safety_margin_m": 25.0,
    }

    return document


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_terrain_abs_something_by_default():
    config = SystemConfig.from_file(Path("configs/runtime.json"))

    assert config.terrain is None


def test_terrain_is_parsed(tmp_path):
    config = SystemConfig.from_dict(_document(tmp_path))

    assert config.terrain is not None
    assert config.terrain.safety_margin_m == pytest.approx(25.0)


def test_a_terrain_block_needs_a_path():
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["terrain"] = {"safety_margin_m": 10.0}

    with pytest.raises(ValueError, match="terrain.path"):
        SystemConfig.from_dict(document)


# ---------------------------------------------------------------------------
# preflight
# ---------------------------------------------------------------------------


def test_a_readable_terrain_file_passes(tmp_path):
    report = run_preflight(
        SystemConfig.from_dict(_document(tmp_path))
    )

    check = next(c for c in report.checks if c.name == "terrain")

    assert check.passed is True
    assert "25 m" in check.detail


def test_a_missing_terrain_file_blocks(tmp_path):
    document = _document(tmp_path)
    document["terrain"]["path"] = str(tmp_path / "absent.csv")

    report = run_preflight(SystemConfig.from_dict(document))

    assert report.ready is False

    check = next(c for c in report.checks if c.name == "terrain")

    assert check.passed is False
    assert "not found" in check.detail


# ---------------------------------------------------------------------------
# the fusion path
# ---------------------------------------------------------------------------


def _runner(tmp_path) -> SimulationRunner:
    config = SystemConfig.from_dict(_document(tmp_path))

    sensor = SensorConfig(
        sensor_id="radar_01",
        sensor_type="radar",
        mount="ground",
        position=(-100.0, 0.0, 5.0),
        adapter=config.sensors[0].adapter,
        params=config.sensors[0].params,
    )

    scenario = Scenario(
        name="terrain",
        description="one contact beyond the ridge",
        duration_s=1.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(100.0, 0.0, 10.0),
                velocity=(0.0, 0.0, 0.0),
            )
        ],
    )

    return SimulationRunner(
        scenario,
        mode="advisory",
        operator="none",
        designate="none",
        config=replace(config, sensors=(sensor,)),
    )


def _detection(x, y, z) -> Detection3D:
    return Detection3D(
        sensor_id="radar_01",
        timestamp_utc=0.0,
        label="drone",
        confidence=0.9,
        x=x,
        y=y,
        z=z,
    )


def test_the_runner_loads_the_survey(tmp_path):
    assert _runner(tmp_path).terrain is not None


def test_a_target_behind_the_ridge_is_dropped(tmp_path):
    runner = _runner(tmp_path)

    visible = runner._visible([_detection(100.0, 0.0, 10.0)])

    assert visible == []
    assert runner.blocked_by_terrain == 1


def test_a_target_above_the_ridge_is_kept(tmp_path):
    runner = _runner(tmp_path)

    visible = runner._visible([_detection(100.0, 0.0, 200.0)])

    assert len(visible) == 1
    assert runner.blocked_by_terrain == 0
