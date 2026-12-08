"""Integration tests against a running PX4 SITL instance.

Run with a simulator up:

    AEGIS_SITL=1 python -m pytest tests/sitl -v

These are the only tests in the repository that talk to an autopilot.
They are also the first place the MAVLink adapter meets a real
implementation of the protocol rather than a recording fake.
"""

import os
from pathlib import Path

import pytest

from aegis.fleet.authority import AuthorityDenied
from aegis.runtime.composition import build_system
from aegis.runtime.config import SystemConfig

CONFIG_PATH = Path(
    os.environ.get("AEGIS_SITL_CONFIG", "configs/sitl.json")
)

# SITL is slower to converge than a simulation; give transitions room.
TRANSITION_TIMEOUT_S = 60.0


@pytest.fixture
def system():
    if not CONFIG_PATH.is_file():
        pytest.skip(f"missing SITL configuration: {CONFIG_PATH}")

    return build_system(SystemConfig.from_file(CONFIG_PATH))


def _mavlink_vehicles(system) -> dict:
    return {
        drone_id: guarded
        for drone_id, guarded in system.drones.items()
        if system.drone_configs[drone_id].adapter == "mavlink"
    }


@pytest.fixture
async def connected(system):
    """Connect every MAVLink vehicle and release their ports afterwards."""

    vehicles = _mavlink_vehicles(system)

    if not vehicles:
        pytest.skip("no mavlink vehicles configured")

    for guarded in vehicles.values():
        await guarded.connect()

    try:
        yield system, vehicles

    finally:
        for guarded in vehicles.values():
            await guarded.disconnect()


# ---------------------------------------------------------------------------
# link
# ---------------------------------------------------------------------------


async def test_every_vehicle_publishes_telemetry(connected):
    system, vehicles = connected

    assert vehicles

    for drone_id, guarded in vehicles.items():
        telemetry = await guarded.get_telemetry()

        assert telemetry.drone_id == drone_id
        assert telemetry.battery_pct >= 0.0
        assert telemetry.gps_fix >= 0


# ---------------------------------------------------------------------------
# authority
# ---------------------------------------------------------------------------


async def test_commands_are_refused_before_grant(connected):
    _, vehicles = connected

    for guarded in vehicles.values():
        with pytest.raises(AuthorityDenied):
            await guarded.arm()


async def test_granting_authority_allows_arming(connected):
    system, vehicles = connected

    drone_id = next(iter(vehicles))
    guarded = vehicles[drone_id]

    system.authority.grant(drone_id, "sitl test")

    # arming is allowed now; we do not wait for it here
    await guarded.arm()


# ---------------------------------------------------------------------------
# flight
# ---------------------------------------------------------------------------


async def test_takeoff_and_land(connected):
    """The expensive one: arm, climb, and come back down."""

    import asyncio
    import time

    system, vehicles = connected

    drone_id = next(iter(vehicles))
    guarded = vehicles[drone_id]

    system.authority.grant(drone_id, "sitl takeoff test")

    await guarded.arm()

    deadline = time.monotonic() + TRANSITION_TIMEOUT_S

    while time.monotonic() < deadline:
        if (await guarded.get_telemetry()).is_armed:
            break
        await asyncio.sleep(0.5)

    else:
        pytest.fail("vehicle did not arm")

    await guarded.takeoff(10.0)

    deadline = time.monotonic() + TRANSITION_TIMEOUT_S

    while time.monotonic() < deadline:
        if (await guarded.get_telemetry()).z > 5.0:
            break
        await asyncio.sleep(0.5)

    else:
        pytest.fail("vehicle did not climb")

    await guarded.land()
