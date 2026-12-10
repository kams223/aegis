"""The interceptor must not be commanded into the ground."""

from pathlib import Path

import pytest

from aegis.fleet.interceptor_controller import InterceptorController
from aegis.world_model.terrain import TerrainGrid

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


def _grid(tmp_path) -> TerrainGrid:
    path = tmp_path / "ridge.csv"
    path.write_text(RIDGE, encoding="utf-8")

    return TerrainGrid.from_file(path)


def _controller(terrain=None, margin: float = 30.0):
    controller = InterceptorController.__new__(InterceptorController)
    controller.terrain = terrain
    controller.safety_margin_m = margin

    return controller


def test_without_a_survey_nothing_is_clamped():
    controller = _controller()

    assert controller._above_terrain(0.0, 0.0, 5.0) == pytest.approx(
        5.0
    )


def test_a_descent_into_a_ridge_is_lifted(tmp_path):
    controller = _controller(_grid(tmp_path))

    # the ridge is 80 m at (0, 0); the command is for 10 m
    assert controller._above_terrain(0.0, 0.0, 10.0) == pytest.approx(
        110.0
    )


def test_a_command_above_the_floor_is_untouched(tmp_path):
    controller = _controller(_grid(tmp_path))

    assert controller._above_terrain(
        0.0, 0.0, 200.0
    ) == pytest.approx(200.0)


def test_the_margin_is_configurable(tmp_path):
    controller = _controller(_grid(tmp_path), margin=60.0)

    assert controller._above_terrain(0.0, 0.0, 10.0) == pytest.approx(
        140.0
    )


def test_outside_the_survey_the_command_stands(tmp_path):
    controller = _controller(_grid(tmp_path))

    assert controller._above_terrain(
        900.0, 900.0, 10.0
    ) == pytest.approx(10.0)


def test_flat_ground_lifts_a_below_ground_command(tmp_path):
    path = tmp_path / "flat.csv"
    path.write_text(
        "-100,-100,0\n0,-100,0\n100,-100,0\n"
        "-100,0,0\n0,0,0\n100,0,0\n"
        "-100,100,0\n0,100,0\n100,100,0\n",
        encoding="utf-8",
    )
    controller = _controller(TerrainGrid.from_file(path))

    assert controller._above_terrain(0.0, 0.0, -20.0) == pytest.approx(
        30.0
    )


def test_the_runner_hands_its_survey_to_the_controller(tmp_path):
    import json
    from dataclasses import replace

    from aegis.runtime.config import SensorConfig, SystemConfig
    from aegis.runtime.scenario import Scenario, SimTarget
    from aegis.runtime.simulator import SimulationRunner

    corridor = tmp_path / "corridor.csv"
    corridor.write_text(RIDGE, encoding="utf-8")

    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["terrain"] = {
        "path": str(corridor),
        "safety_margin_m": 25.0,
    }

    config = SystemConfig.from_dict(document)
    sensor = SensorConfig(
        sensor_id="radar_01",
        sensor_type="radar",
        mount="ground",
        position=(0.0, 0.0, 5.0),
        adapter=config.sensors[0].adapter,
        params=config.sensors[0].params,
    )

    runner = SimulationRunner(
        Scenario(
            name="t",
            description="d",
            duration_s=1.0,
            targets=[
                SimTarget(
                    name="c",
                    label="drone",
                    position=(0.0, 100.0, 50.0),
                    velocity=(0.0, 0.0, 0.0),
                )
            ],
        ),
        mode="advisory",
        operator="none",
        designate="none",
        config=replace(config, sensors=(sensor,)),
    )

    controller = runner.components.interceptor_controller

    assert controller.terrain is not None
    assert controller.safety_margin_m == pytest.approx(25.0)
