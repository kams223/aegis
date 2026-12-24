"""Simulation fidelity: flight inertia and countermeasure effects."""

import pytest

from aegis.core.types import DroneRole
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.simulator import SimulationRunner


def _drone(**kwargs) -> AegisNativeDrone:
    return AegisNativeDrone(
        drone_id="d",
        asset_id="A",
        role=DroneRole.INTERCEPTOR,
        **kwargs,
    )


def _speed(drone: AegisNativeDrone) -> float:
    return (
        drone._vx * drone._vx
        + drone._vy * drone._vy
        + drone._vz * drone._vz
    ) ** 0.5


# ---------------------------------------------------------------------------
# flight dynamics
# ---------------------------------------------------------------------------


def test_velocity_ramps_up_instead_of_snapping():
    drone = _drone(max_accel_mps2=10.0)
    drone._target_position = (1000.0, 0.0, 50.0)
    drone._target_speed = 20.0

    drone._sim_step(0.1)

    # one step at 10 m/s² is 1 m/s, not the commanded 20 m/s
    assert _speed(drone) == pytest.approx(1.0, abs=0.05)

    for _ in range(50):
        drone._sim_step(0.1)

    assert _speed(drone) >= 19.0


def test_the_climb_rate_is_limited():
    drone = _drone(
        max_accel_mps2=100.0, max_climb_mps=3.0
    )
    drone._target_position = (0.0, 0.0, 500.0)
    drone._target_speed = 20.0

    for _ in range(30):
        drone._sim_step(0.1)
        assert drone._vz <= 3.0 + 1e-6

    assert drone._vz == pytest.approx(3.0, abs=0.1)


def test_the_descent_rate_is_limited():
    drone = _drone(
        max_accel_mps2=100.0, max_descent_mps=2.0
    )
    drone._z = 100.0
    drone._target_position = (0.0, 0.0, 0.0)
    drone._target_speed = 20.0

    for _ in range(30):
        drone._sim_step(0.1)
        assert drone._vz >= -2.0 - 1e-6

    assert drone._vz == pytest.approx(-2.0, abs=0.1)


def test_wind_drifts_an_airborne_vehicle():
    drone = _drone(wind_mps=(2.0, 0.0, 0.0))
    drone._z = 50.0

    drone._sim_step(0.1)

    assert drone._x == pytest.approx(0.2)


def test_wind_does_not_push_a_grounded_vehicle():
    drone = _drone(wind_mps=(2.0, 0.0, 0.0))
    drone._z = 0.0

    drone._sim_step(0.1)

    assert drone._x == pytest.approx(0.0)


def test_arrival_holds_station():
    drone = _drone(max_accel_mps2=20.0)
    drone._x = 0.0
    drone._target_position = (0.1, 0.0, 0.0)
    drone._target_speed = 8.0

    for _ in range(40):
        drone._sim_step(0.1)

    assert drone._target_position is None
    assert _speed(drone) < 0.5


def test_motor_response_lags_the_velocity_command():
    fast = _drone(
        max_accel_mps2=100.0, motor_time_constant_s=0.05
    )
    slow = _drone(
        max_accel_mps2=100.0, motor_time_constant_s=2.0
    )

    for drone in (fast, slow):
        drone._target_position = (1000.0, 0.0, 50.0)
        drone._target_speed = 20.0
        drone._sim_step(0.1)

    assert _speed(fast) > _speed(slow)
    assert _speed(fast) == pytest.approx(10.0, abs=0.3)
    assert _speed(slow) == pytest.approx(1.0, abs=0.3)


def test_drag_slows_the_vehicle():
    clean = _drone(drag_coefficient=0.0)
    draggy = _drone(drag_coefficient=0.01)

    for drone in (clean, draggy):
        drone._z = 50.0
        drone._vx = 30.0
        drone._sim_step(0.1)

    assert abs(draggy._vx) < abs(clean._vx)


def test_turning_is_rate_and_acceleration_limited():
    drone = _drone(
        max_accel_mps2=20.0,
        max_yaw_rate_dps=90.0,
        max_yaw_accel_dps2=180.0,
        yaw_time_constant_s=0.2,
    )
    drone._z = 50.0
    drone._vx = 10.0
    drone._target_position = (0.0, 1000.0, 50.0)
    drone._target_speed = 10.0

    drone._sim_step(0.1)

    # the flight path has turned, but the heading lags far behind the
    # 90 degrees between the two legs
    assert 0.0 < drone._heading < 20.0

    for _ in range(80):
        drone._sim_step(0.1)

    assert drone._heading == pytest.approx(90.0, abs=15.0)


async def test_attitude_tilts_toward_acceleration_and_reports_it():
    drone = _drone(
        max_accel_mps2=15.0,
        max_tilt_deg=35.0,
        attitude_time_constant_s=0.15,
    )
    drone._z = 50.0
    drone._target_position = (1000.0, 0.0, 50.0)
    drone._target_speed = 20.0

    drone._sim_step(0.1)

    # lagged, not at the 35 degree limit yet
    assert 0.0 < drone._pitch_deg < 35.0
    assert abs(drone._roll_deg) < 1e-6

    for _ in range(5):
        drone._sim_step(0.1)

    assert drone._pitch_deg > 30.0

    telemetry = await drone.get_telemetry()

    assert telemetry.pitch == pytest.approx(drone._pitch_deg)
    assert telemetry.roll == pytest.approx(drone._roll_deg)


# ---------------------------------------------------------------------------
# countermeasure effects
# ---------------------------------------------------------------------------


def test_a_effect_lands_only_once_and_stops_the_target():
    target = SimTarget(
        name="t",
        label="drone",
        position=(0.0, 0.0, 50.0),
        velocity=(5.0, 0.0, 0.0),
    )

    assert target.apply_effect("jammed") is True
    assert target.apply_effect("destroyed") is False
    assert target.neutralized

    target.advance(1.0)

    assert target.position == (0.0, 0.0, 50.0)
    assert target.speed == 0.0


def test_a_destroyed_target_leaves_the_sensed_picture():
    alive = SimTarget(
        name="alive", label="drone", position=(0.0, 0.0, 50.0)
    )
    dead = SimTarget(
        name="dead", label="drone", position=(10.0, 0.0, 50.0)
    )
    dead.apply_effect("destroyed")

    scenario = Scenario(
        name="s",
        description="d",
        duration_s=1.0,
        targets=[alive, dead],
    )

    assert [t.name for t in scenario.observable_targets] == [
        "alive"
    ]
    assert scenario.positions == [(0.0, 0.0, 50.0)]


async def test_an_engagement_applies_its_effect_to_the_target():
    scenario = Scenario(
        name="test-close-intruder",
        description="intruder inside the zone",
        duration_s=8.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(150.0, 100.0, 70.0),
                velocity=(-6.0, -4.0, 0.0),
            )
        ],
    )

    runner = SimulationRunner(
        scenario,
        mode="supervised",
        operator="approve",
        designate="zone",
    )

    report = await runner.run(8.0)

    target = runner.scenario.targets[0]

    assert report.engagement_states.get("success") == 1
    assert target.neutralized
    assert target.effect in ("jammed", "captured", "destroyed")
    # the effect the selector picked is the one recorded against the target
    assert report.effects == {target.effect: 1}
