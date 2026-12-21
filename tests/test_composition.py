"""Tests for building a system from configuration."""

import json

import pytest

from aegis.core.types import DroneRole, IffStatus
from aegis.fleet.adapters.mavlink import MAVLinkDrone
from aegis.runtime.composition import build_system
from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
from aegis.sensors.ground.acoustic import SimulatedAcousticArray
from aegis.sensors.ground.camera import SimulatedGroundCamera
from aegis.sensors.ground.radar import SimulatedGroundRadar


def _document() -> dict:
    return json.loads(
        DEFAULT_RUNTIME_CONFIG_PATH.read_text(encoding="utf-8")
    )


def _build(mutator=None):
    document = _document()

    if mutator is not None:
        mutator(document)

    return build_system(SystemConfig.from_dict(document))


# ---------------------------------------------------------------------------
# the shipped configuration
# ---------------------------------------------------------------------------


def test_builds_the_configured_mesh():
    system = _build()

    sensor_ids = [sensor.sensor_id for sensor in system.sensors]

    assert sensor_ids == ["radar_01", "camera_01", "acoustic_01"]
    assert isinstance(system.sensors[0], SimulatedGroundRadar)
    assert isinstance(system.sensors[1], SimulatedGroundCamera)
    assert isinstance(system.sensors[2], SimulatedAcousticArray)


def test_builds_the_configured_fleet():
    system = _build()

    assert set(system.drones) == {"sentinel_01", "interceptor_01"}

    assert system.drones["sentinel_01"].role is DroneRole.SENTINEL
    assert (
        system.drones["interceptor_01"].role
        is DroneRole.INTERCEPTOR
    )


def test_registry_contains_fleet_identities():
    system = _build()

    for drone_id in system.drones:
        record = system.registry.get(drone_id)

        assert record is not None
        assert record.iff_status is IffStatus.FRIENDLY_AEGIS
        assert record.shared_secret


def test_airspace_contains_the_configured_zone():
    system = _build()

    zone_names = [zone.name for zone in system.airspace.zones]

    assert zone_names == ["protected"]


def test_patrol_sector_is_applied():
    system = _build()

    # SentinelController exposes no public accessor for sectors
    sectors = system.sentinel_controller._patrol_sectors

    assert sectors["sentinel_01"] == (200.0, -100.0, 120.0)


def test_controller_limits_come_from_configuration():
    system = _build()

    assert (
        system.interceptor_controller.engagement_speed_mps
        == pytest.approx(28.0)
    )
    assert (
        system.interceptor_controller.engagement_range_m
        == pytest.approx(12.0)
    )
    assert (
        system.interceptor_controller.handoff_range_m
        == pytest.approx(50.0)
    )


# ---------------------------------------------------------------------------
# data-driven behaviour
# ---------------------------------------------------------------------------


def test_adding_an_interceptor_is_configuration_only():
    def mutate(document):
        extra = dict(document["fleet"][1])
        extra["drone_id"] = "interceptor_02"
        extra["asset_id"] = "I-002"
        extra["home"] = [250.0, -150.0, 0.0]
        extra["iff"] = {
            "status": "friendly_aegis",
            "secret": "sim-interceptor-2-secret",
        }
        document["fleet"].append(extra)

    system = _build(mutate)

    assert len(system.drones) == 3

    interceptors = system.drones_by_role(DroneRole.INTERCEPTOR)

    assert len(interceptors) == 2
    assert system.registry.get("interceptor_02") is not None


def test_adding_a_sensor_is_configuration_only():
    def mutate(document):
        extra = dict(document["sensors"][0])
        extra["sensor_id"] = "radar_02"
        extra["position"] = [0.0, 500.0, 10.0]
        document["sensors"].append(extra)

    system = _build(mutate)

    assert len(system.sensors) == 4
    assert "radar_02" in system.sensor_configs


def test_mavlink_vehicle_is_supported():
    def mutate(document):
        document["fleet"][0]["adapter"] = "mavlink"
        document["fleet"][0]["params"]["connection"] = (
            "udp:127.0.0.1:14541"
        )
        document["fleet"][0]["params"]["target_system"] = 2

    system = _build(mutate)

    sentinel = system.drones["sentinel_01"]

    assert isinstance(sentinel.inner, MAVLinkDrone)
    assert sentinel.role is DroneRole.SENTINEL
    assert sentinel.inner._target_system == 2


def test_removing_a_vehicle_frees_its_role():
    def mutate(document):
        document["fleet"] = [
            drone
            for drone in document["fleet"]
            if drone["role"] != "interceptor"
        ]

    system = _build(mutate)

    assert system.drones_by_role(DroneRole.INTERCEPTOR) == []
    assert len(system.drones) == 1


# ---------------------------------------------------------------------------
# rejection at build time
# ---------------------------------------------------------------------------


def test_camera_without_intrinsics_is_rejected():
    def mutate(document):
        camera = next(
            sensor
            for sensor in document["sensors"]
            if sensor["adapter"] == "simulated_camera"
        )
        camera.pop("intrinsics")

    with pytest.raises(ValueError, match="intrinsics"):
        _build(mutate)


def test_invalid_configuration_is_rejected_by_builder():
    def mutate(document):
        document["sensors"] = []

    with pytest.raises(ValueError, match="sensors"):
        _build(mutate)
