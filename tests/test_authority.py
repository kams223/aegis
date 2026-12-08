"""Tests for command authority.

Authority is the gate between a decision and a vehicle, so these test the
refusals as carefully as the permissions.
"""

import pytest

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
)
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.authority import (
    AuthorityDenied,
    AuthorityGuard,
    AuthorityRegistry,
    CommandAuthority,
)


def _guarded():
    registry = AuthorityRegistry()
    registry.register("interceptor_01")

    drone = AegisNativeDrone(
        "interceptor_01",
        "I-001",
        DroneRole.INTERCEPTOR,
        Capability.RF_JAMMER,
        home_x=10.0,
        home_y=20.0,
    )

    return AuthorityGuard(drone, registry), registry, drone


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------


def test_new_vehicle_is_safe_by_default():
    guard, registry, _ = _guarded()

    assert registry.get("interceptor_01") is CommandAuthority.SAFE
    assert registry.is_commandable("interceptor_01") is False


def test_unknown_vehicle_is_not_commandable():
    registry = AuthorityRegistry()

    assert registry.get("ghost") is CommandAuthority.SAFE
    assert registry.is_commandable("ghost") is False


def test_grant_and_release():
    _, registry, _ = _guarded()

    registry.grant("interceptor_01", "operator")
    assert registry.is_commandable("interceptor_01") is True
    assert registry.commandable_ids() == ["interceptor_01"]

    registry.release("interceptor_01", "pilot took control")
    assert registry.is_commandable("interceptor_01") is False

    record = registry.record("interceptor_01")

    assert record is not None
    assert record.reason == "pilot took control"


def test_drop_all_returns_every_vehicle_to_safe():
    registry = AuthorityRegistry()

    for drone_id in ("a", "b", "c"):
        registry.register(drone_id)

    registry.grant("a")
    registry.grant("c")

    assert registry.drop_all("emergency") == 2
    assert registry.commandable_ids() == []
    assert registry.drop_all("again") == 0


# ---------------------------------------------------------------------------
# guard refusals
# ---------------------------------------------------------------------------


async def test_safe_vehicle_refuses_movement():
    guard, _, _ = _guarded()

    with pytest.raises(AuthorityDenied):
        await guard.goto(1.0, 2.0, 3.0, 5.0)


async def test_manual_vehicle_refuses_aegis_commands():
    guard, registry, _ = _guarded()

    registry.release("interceptor_01", "pilot took control")

    with pytest.raises(AuthorityDenied):
        await guard.loiter(0.0, 0.0, 10.0, 5.0)


async def test_every_gated_command_is_refused():
    guard, _, _ = _guarded()

    calls = [
        guard.arm(),
        guard.takeoff(10.0),
        guard.goto(0.0, 0.0, 0.0, 1.0),
        guard.loiter(0.0, 0.0, 0.0, 1.0),
        guard.track_target("T-1"),
        guard.engage_target(
            "T-1", CountermeasureType.RF_JAM
        ),
        guard.set_formation("line", 0),
    ]

    for call in calls:
        with pytest.raises(AuthorityDenied):
            await call


# ---------------------------------------------------------------------------
# guard permissions
# ---------------------------------------------------------------------------


async def test_granted_vehicle_accepts_movement():
    guard, registry, drone = _guarded()

    registry.grant("interceptor_01", "session start")

    await guard.goto(1.0, 2.0, 3.0, 5.0)

    assert drone._target_position == (1.0, 2.0, 3.0)


async def test_safety_actions_are_never_gated():
    guard, _, _ = _guarded()

    # authority is still SAFE here
    await guard.abort()
    await guard.land()
    await guard.return_to_home()

    telemetry = await guard.get_telemetry()

    assert telemetry.drone_id == "interceptor_01"


def test_guard_delegates_identity_and_internal_position():
    guard, _, _ = _guarded()

    assert guard.drone_id == "interceptor_01"
    assert guard.asset_id == "I-001"
    assert guard.role is DroneRole.INTERCEPTOR
    assert guard.has_capability(Capability.RF_JAMMER)

    # controllers still read the adapter's private position
    assert hasattr(guard, "_x")
    assert guard._x == 10.0
