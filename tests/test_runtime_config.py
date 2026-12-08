"""Tests for the runtime configuration document."""

import json
from pathlib import Path

import pytest

from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)


def _document() -> dict:
    return json.loads(
        DEFAULT_RUNTIME_CONFIG_PATH.read_text(encoding="utf-8")
    )


def _load(mutator) -> SystemConfig:
    document = _document()
    mutator(document)
    return SystemConfig.from_dict(document)


# ---------------------------------------------------------------------------
# the shipped document
# ---------------------------------------------------------------------------


def test_shipped_configuration_loads():
    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    assert config.schema_version == 1
    assert len(config.sensors) == 3
    assert len(config.drones) == 2
    assert len(config.geofences) == 1
    assert config.fusion_rate_hz == pytest.approx(10.0)

    # the generic simulator config does not confine its vehicles
    assert config.operating_volume is None


def test_sitl_configuration_declares_an_operating_volume():
    config = SystemConfig.from_file(Path("configs/sitl.json"))

    volume = config.operating_volume

    assert volume is not None
    assert volume.zone_type.value == "operating"
    assert len(volume.vertices) == 4
    assert volume.max_altitude_m == pytest.approx(60.0)


def test_shipped_configuration_describes_the_mesh():
    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    sensor_ids = [sensor.sensor_id for sensor in config.sensors]

    assert sensor_ids == ["radar_01", "camera_01", "acoustic_01"]

    adapters = {sensor.adapter for sensor in config.sensors}

    assert adapters == {
        "simulated_radar",
        "simulated_camera",
        "simulated_acoustic",
    }

    camera = next(
        sensor
        for sensor in config.sensors
        if sensor.sensor_id == "camera_01"
    )

    assert camera.intrinsics is not None
    assert camera.look_at is not None
    assert len(camera.intrinsics) == 4


def test_shipped_configuration_describes_the_fleet():
    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    roles = {drone.drone_id: drone.role for drone in config.drones}

    assert roles == {
        "sentinel_01": "sentinel",
        "interceptor_01": "interceptor",
    }

    assert all(
        drone.adapter == "aegis_native" for drone in config.drones
    )
    assert all(drone.iff_secret for drone in config.drones)


def test_shipped_engagement_policy_fails_safe():
    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    assert config.engagement.require_human_confirmation is True
    assert config.engagement.auto_escalate_on_timeout is False
    assert config.engagement.allow_kinetic_autonomous is False
    assert config.engagement.engagement_zones_only is True


def test_shipped_zone_is_a_protected_volume():
    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    zone = config.geofences[0]

    assert zone.name == "protected"
    assert zone.zone_type.value == "no_fly"
    assert len(zone.vertices) == 4


def test_default_configuration_is_minimal():
    config = SystemConfig.default()

    assert len(config.sensors) == 2
    assert config.drones[0].role == "sentinel"
    assert config.fusion_rate_hz == 10.0

    config.validate()


# ---------------------------------------------------------------------------
# rejection
# ---------------------------------------------------------------------------


def test_missing_file_raises():
    with pytest.raises(FileNotFoundError):
        SystemConfig.from_file(Path("configs/no-such-runtime.json"))


def test_missing_sensors_rejected():
    def mutate(document):
        document.pop("sensors")

    with pytest.raises(ValueError, match="sensors"):
        _load(mutate)


def test_missing_fleet_rejected():
    def mutate(document):
        document.pop("fleet")

    with pytest.raises(ValueError, match="fleet"):
        _load(mutate)


def test_duplicate_sensor_ids_rejected():
    def mutate(document):
        document["sensors"][1]["sensor_id"] = document["sensors"][0][
            "sensor_id"
        ]

    with pytest.raises(ValueError, match="unique"):
        _load(mutate)


def test_duplicate_drone_ids_rejected():
    def mutate(document):
        document["fleet"][1]["drone_id"] = document["fleet"][0][
            "drone_id"
        ]

    with pytest.raises(ValueError, match="unique"):
        _load(mutate)


def test_unknown_sensor_adapter_rejected():
    def mutate(document):
        document["sensors"][0]["adapter"] = "magic_radar"

    with pytest.raises(ValueError, match="adapter"):
        _load(mutate)


def test_unknown_drone_adapter_rejected():
    def mutate(document):
        document["fleet"][0]["adapter"] = "betaflight"

    with pytest.raises(ValueError, match="adapter"):
        _load(mutate)


def test_unknown_capability_rejected():
    def mutate(document):
        document["fleet"][0]["capabilities"].append("PHASER")

    with pytest.raises(ValueError, match="capability"):
        _load(mutate)


def test_unknown_role_rejected():
    def mutate(document):
        document["fleet"][0]["role"] = "overlord"

    with pytest.raises(ValueError, match="role"):
        _load(mutate)


def test_zone_needs_three_vertices():
    def mutate(document):
        document["geofences"][0]["vertices"] = [[0.0, 0.0], [1.0, 1.0]]

    with pytest.raises(ValueError, match="at least 3"):
        _load(mutate)


def test_operating_zone_cannot_be_smuggled_into_geofences():
    def mutate(document):
        document["geofences"][0]["zone_type"] = "operating"

    with pytest.raises(ValueError, match="operating_volume"):
        _load(mutate)


def test_operating_volume_is_parsed():
    def mutate(document):
        document["operating_volume"] = {
            "name": "ops",
            "vertices": [
                [-100.0, -100.0],
                [100.0, -100.0],
                [100.0, 100.0],
                [-100.0, 100.0],
            ],
            "max_altitude_m": 120.0,
        }

    config = _load(mutate)

    assert config.operating_volume is not None
    assert config.operating_volume.name == "ops"
    assert config.operating_volume.zone_type.value == "operating"
    assert config.operating_volume.max_altitude_m == pytest.approx(
        120.0
    )


def test_operating_volume_needs_three_vertices():
    def mutate(document):
        document["operating_volume"] = {
            "name": "ops",
            "vertices": [[0.0, 0.0], [1.0, 1.0]],
        }

    with pytest.raises(ValueError, match="at least 3"):
        _load(mutate)


def test_unknown_zone_type_rejected():
    def mutate(document):
        document["geofences"][0]["zone_type"] = "quarantine"

    with pytest.raises(ValueError, match="zone_type"):
        _load(mutate)


def test_unknown_schema_version_rejected():
    def mutate(document):
        document["schema_version"] = 99

    with pytest.raises(ValueError, match="schema_version"):
        _load(mutate)


def test_non_positive_rates_rejected():
    def mutate(document):
        document["rates"]["fusion_rate_hz"] = 0.0

    with pytest.raises(ValueError, match="fusion_rate_hz"):
        _load(mutate)


def test_invalid_fusion_rate_rejected():
    def mutate(document):
        document["rates"]["fusion_rate_hz"] = "fast"

    with pytest.raises(ValueError, match="fusion_rate_hz"):
        _load(mutate)


def test_engagement_threshold_out_of_range_rejected():
    def mutate(document):
        document["engagement"]["min_threat_for_engagement"] = 1.5

    with pytest.raises(ValueError, match="min_threat_for_engagement"):
        _load(mutate)


def test_console_port_must_be_valid():
    def mutate(document):
        document["console"]["port"] = 70000

    with pytest.raises(ValueError, match="console.port"):
        _load(mutate)
