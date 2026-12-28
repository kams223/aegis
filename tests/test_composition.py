"""Tests for building a system from configuration."""

import json
import math
from pathlib import Path

import pytest

from aegis.core.types import DroneRole, IffStatus
from aegis.fleet.adapters.mavlink import MAVLinkDrone
from aegis.fleet.fleet_manager import TaskType
from aegis.perception.detector import StubDetector
from aegis.runtime.composition import build_system
from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
from aegis.runtime.preflight import run_preflight
from aegis.runtime.scenario import Scenario, SimTarget, get_scenario
from aegis.runtime.simulator import SimulationRunner
from aegis.runtime.sites import SiteRegistry
from aegis.sensors.ground.acoustic import SimulatedAcousticArray
from aegis.sensors.ground.camera import SimulatedGroundCamera
from aegis.sensors.ground.radar import SimulatedGroundRadar
from aegis.world_model.terrain import TerrainGrid

SITE = Path("configs/site.json")
SITE_SIM = Path("configs/site-sim.json")
BAMAKO_SWARM = Path("configs/bamako-swarm.json")
BAMAKO_SWARM_SIM = Path("configs/bamako-swarm-sim.json")
SITE_REGISTRY = Path("configs/sites.example.json")


def _document() -> dict:
    return json.loads(
        DEFAULT_RUNTIME_CONFIG_PATH.read_text(encoding="utf-8")
    )


def _site_document() -> dict:
    return json.loads(SITE.read_text(encoding="utf-8"))


def _build(mutator=None):
    document = _document()

    if mutator is not None:
        mutator(document)

    return build_system(SystemConfig.from_dict(document))


def _bamako_ring_scenario() -> Scenario:
    """An UNKNOWN contact already inside the 800 m engagement ring."""

    return Scenario(
        name="bamako-zone-designation",
        description=(
            "One uncooperative contact entering the engagement ring"
        ),
        duration_s=3.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(700.0, 300.0, 85.0),
                velocity=(-10.0, -4.0, 0.0),
            )
        ],
    )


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
# the Bamako field site
# ---------------------------------------------------------------------------


def test_bamako_site_configuration_is_preflight_ready():
    config = SystemConfig.from_file(SITE)
    report = run_preflight(config)

    assert report.ready is True
    assert report.blocking_failures == ()
    assert report.warnings == ()

    assert config.site_id == "bamako-range-01"

    geo = config.enu_origin.geo

    assert (geo.lat, geo.lon, geo.alt) == pytest.approx(
        (12.6392, -8.0029, 340.0)
    )

    volume = config.operating_volume

    assert volume is not None
    assert volume.min_altitude_m == pytest.approx(-5.0)
    assert volume.max_altitude_m == pytest.approx(150.0)
    assert {
        (float(x), float(y)) for x, y in volume.vertices
    } == {
        (-1000.0, -1000.0),
        (1000.0, -1000.0),
        (1000.0, 1000.0),
        (-1000.0, 1000.0),
    }

    zones = {zone.name: zone for zone in config.geofences}
    no_fly = zones["bamako_core_asset_no_fly"]
    engagement = zones["bamako_engagement_ring_150_800"]

    assert no_fly.zone_type.value == "no_fly"
    assert no_fly.contains(100.0, 0.0, 50.0) is True
    assert no_fly.contains(300.0, 0.0, 50.0) is False

    assert engagement.zone_type.value == "engagement"
    assert engagement.contains(0.0, 0.0, 50.0) is False
    assert engagement.contains(500.0, 0.0, 50.0) is True
    assert engagement.contains(900.0, 0.0, 50.0) is False

    # The ring's outer and inner arcs are the configured 800 m / 150 m.
    radii = [
        math.hypot(x, y) for x, y in engagement.vertices
    ]

    assert min(radii) == pytest.approx(150.0, abs=0.01)
    assert max(radii) == pytest.approx(800.0, abs=0.01)

    fleet = {drone.drone_id: drone for drone in config.drones}

    assert set(fleet) == {"sentinel_1", "interceptor_1"}
    assert fleet["sentinel_1"].role == "sentinel"
    assert fleet["interceptor_1"].role == "interceptor"
    assert tuple(
        fleet["sentinel_1"].params["patrol_sector"]
    ) == pytest.approx((0.0, 150.0, 55.0))
    assert config.controllers.handoff_range_m == pytest.approx(50.0)
    assert (
        config.controllers.engagement_range_m
        == pytest.approx(12.0)
    )

    assert set(config.onboard_cameras) == {
        "sentinel_1",
        "interceptor_1",
    }

    for camera in config.onboard_cameras.values():
        assert camera.model_path == "models/yolo11n_uav.onnx"
        intrinsics = camera.intrinsics

        assert (
            intrinsics.fx,
            intrinsics.fy,
            intrinsics.cx,
            intrinsics.cy,
        ) == pytest.approx((600.0, 600.0, 320.0, 240.0))

    assert config.terrain is not None
    assert config.terrain.path == "configs/terrain/site_bamako.csv"
    assert config.terrain.safety_margin_m == pytest.approx(30.0)

    terrain = TerrainGrid.from_file(config.terrain.path)
    samples = [
        terrain.height_at(x, y)
        for x in (-1000.0, -500.0, 0.0, 500.0, 1000.0)
        for y in (-1000.0, -500.0, 0.0, 500.0, 1000.0)
    ]

    assert all(height is not None for height in samples)
    assert min(samples) == pytest.approx(0.0)
    assert max(samples) == pytest.approx(18.0)

    assert config.engagement.require_human_confirmation is True
    assert config.engagement.allow_kinetic_autonomous is False
    assert config.engagement.auto_escalate_on_timeout is False
    assert config.engagement.engagement_zones_only is True
    assert config.engagement.min_threat_for_engagement == pytest.approx(
        0.30
    )


def test_bamako_sim_site_uses_native_vehicles():
    config = SystemConfig.from_file(SITE_SIM)
    report = run_preflight(config)

    assert report.ready is True
    assert config.site_id == "bamako-range-01"
    assert config.terrain is not None
    assert config.terrain.path == "configs/terrain/site_bamako.csv"

    assert {
        drone.drone_id: drone.adapter for drone in config.drones
    } == {
        "sentinel_1": "aegis_native",
        "interceptor_1": "aegis_native",
    }
    assert all(
        camera.model_path == "models/yolo11n_uav.onnx"
        for camera in config.onboard_cameras.values()
    )

    sentinel = next(
        drone
        for drone in config.drones
        if drone.drone_id == "sentinel_1"
    )

    assert sentinel.params["patrol_sector"] == [
        0.0,
        150.0,
        55.0,
    ]
    assert config.engagement.min_threat_for_engagement == pytest.approx(
        0.30
    )


async def test_bamako_sim_zone_designation_queues_supervised_engagement():
    config = SystemConfig.from_file(SITE_SIM)

    runner = SimulationRunner(
        _bamako_ring_scenario(),
        mode="supervised",
        operator="none",
        designate="zone",
        config=config,
    )

    report = await runner.run(2.0)

    assert report.iff_counts.get("hostile", 0) >= 1
    assert report.engagement_states.get("awaiting_human", 0) >= 1

    records = runner.components.engagements.all_records()

    assert records
    assert records[0].engagement_id == "ENG-0001"
    assert records[0].state.value == "awaiting_human"
    assert any(
        pending.engagement_id == "ENG-0001"
        for pending in runner.operator_console.get_pending()
    )
    assert any(
        track.iff_status is IffStatus.HOSTILE
        for track in runner.components.track_manager.tracks.values()
    )
    assert config.engagement.require_human_confirmation is True


async def test_bamako_sim_sentinel_investigates_above_threshold():
    config = SystemConfig.from_file(SITE_SIM)

    runner = SimulationRunner(
        _bamako_ring_scenario(),
        mode="supervised",
        operator="none",
        designate="none",
        config=config,
    )

    report = await runner.run(2.0)

    task = runner.components.fleet.get_task("sentinel_1")

    assert task is not None
    assert task.task_type is TaskType.INVESTIGATE
    assert task.target_id is not None
    assert report.iff_counts.get("unknown", 0) == 1
    assert report.engagement_states == {}


@pytest.mark.parametrize(
    ("path", "adapter"),
    (
        (BAMAKO_SWARM, "mavlink"),
        (BAMAKO_SWARM_SIM, "aegis_native"),
    ),
)
def test_bamako_swarm_configurations_are_preflight_ready(
    path, adapter,
):
    config = SystemConfig.from_file(path)
    report = run_preflight(config)

    assert report.ready is True
    assert config.site_id == "bamako-swarm"

    assert config.enu_origin.geo.lat == pytest.approx(12.6392)
    assert config.enu_origin.geo.lon == pytest.approx(-8.0029)
    assert config.enu_origin.geo.alt == pytest.approx(340.0)
    assert config.terrain is not None
    assert config.terrain.path == "configs/terrain/site_bamako.csv"
    assert config.terrain.safety_margin_m == pytest.approx(30.0)

    assert config.engagement.max_simultaneous_engagements == 3
    assert config.engagement.min_threat_for_engagement == (
        pytest.approx(0.30)
    )
    assert config.engagement.require_human_confirmation is True
    assert config.engagement.allow_kinetic_autonomous is False

    ring = next(
        zone
        for zone in config.geofences
        if zone.zone_type.value == "engagement"
    )

    assert ring.allow_designation is True
    assert config.controllers.handoff_range_m == pytest.approx(100.0)
    assert config.controllers.engagement_range_m == pytest.approx(12.0)
    assert config.controllers.interceptor_speed_mps == pytest.approx(
        45.0
    )

    fleet = {drone.drone_id: drone for drone in config.drones}

    assert set(fleet) == {
        "sentinel_1",
        "sentinel_2",
        "interceptor_1",
        "interceptor_2",
        "interceptor_3",
    }
    assert fleet["sentinel_1"].role == "sentinel"
    assert fleet["sentinel_2"].role == "sentinel"
    assert fleet["sentinel_1"].adapter == adapter
    assert all(
        fleet[drone_id].role == "interceptor"
        for drone_id in (
            "interceptor_1",
            "interceptor_2",
            "interceptor_3",
        )
    )
    assert all(
        drone.adapter == adapter for drone in config.drones
    )

    guidance = {
        "interceptor_1": (45.0, 25.0, 100.0, 4.5),
        "interceptor_2": (38.0, 20.0, 0.0, None),
        "interceptor_3": (42.0, 22.0, 75.0, 4.2),
    }

    for drone_id, expected in guidance.items():
        drone = fleet[drone_id]
        speed, climb, handoff, nav_gain = expected

        assert drone.speed_mps == pytest.approx(speed)
        assert drone.max_speed_mps == pytest.approx(speed)
        assert drone.climb_rate_mps == pytest.approx(climb)
        assert drone.max_climb_mps == pytest.approx(climb)
        assert drone.handoff_range_m == pytest.approx(handoff)
        assert drone.params["speed_mps"] == pytest.approx(speed)
        assert drone.params["max_speed_mps"] == pytest.approx(speed)
        assert drone.params["climb_rate_mps"] == pytest.approx(climb)
        assert drone.params["handoff_range_m"] == pytest.approx(
            handoff
        )

        if nav_gain is None:
            assert drone.nav_gain is None
        else:
            assert drone.nav_gain == pytest.approx(nav_gain)
            assert drone.params["nav_gain"] == pytest.approx(
                nav_gain
            )

    if adapter == "mavlink":
        ports = sorted(
            int(drone.params["connection"].rsplit(":", 1)[1])
            for drone in config.drones
        )

        assert ports == [14540, 14541, 14542, 14543, 14544]
    else:
        assert all(
            "connection" not in drone.params
            for drone in config.drones
        )

    expected_cameras = {
        "sentinel_1": (25.0, -30.0),
        "sentinel_2": (12.0, -30.0),
        "interceptor_1": (25.0, 0.0),
        "interceptor_3": (12.0, 0.0),
    }

    assert set(config.onboard_cameras) == set(expected_cameras)
    assert "interceptor_2" not in config.onboard_cameras

    for drone_id, (rate, pitch) in expected_cameras.items():
        camera = config.onboard_cameras[drone_id]

        assert camera.rate_hz == pytest.approx(rate)
        assert camera.mount_pitch_deg == pytest.approx(pitch)
        assert camera.model_path == "models/yolo11n_uav.onnx"


def test_bullet_edge_profile_matches_primary_interceptor():
    profile = json.loads(
        Path("configs/edge-bullet.json").read_text(
            encoding="utf-8"
        )
    )

    assert profile["rate_hz"] == pytest.approx(50.0)
    assert profile["nav_gain"] == pytest.approx(4.5)
    assert profile["max_speed_mps"] == pytest.approx(45.0)
    assert profile["deadman_timeout_s"] == pytest.approx(0.5)
    assert profile["model"] == "models/yolo11n_uav.onnx"


def test_bamako_swarm_simulation_wires_vehicle_guidance():
    config = SystemConfig.from_file(BAMAKO_SWARM_SIM)
    components = build_system(config)
    controller = components.interceptor_controller

    assert {
        drone_id: (
            pipeline.camera_rate_hz,
            pipeline.mount_pitch_deg,
        )
        for drone_id, pipeline in (
            components.onboard_cameras.items()
        )
    } == {
        "sentinel_1": (25.0, -30.0),
        "sentinel_2": (12.0, -30.0),
        "interceptor_1": (25.0, 0.0),
        "interceptor_3": (12.0, 0.0),
    }

    expected = {
        "interceptor_1": (45.0, 25.0, 100.0, 4.5),
        "interceptor_2": (38.0, 20.0, 0.0, 4.0),
        "interceptor_3": (42.0, 22.0, 75.0, 4.2),
    }

    for drone_id, values in expected.items():
        speed, climb, handoff, nav_gain = values
        inner = components.drones[drone_id].inner

        assert inner.max_speed_mps == pytest.approx(speed)
        assert inner.climb_rate_mps == pytest.approx(climb)
        assert inner.nav_gain == pytest.approx(nav_gain)
        assert controller.handoff_range_for(
            drone_id
        ) == pytest.approx(handoff)
        assert controller.engagement_speed_for(
            drone_id
        ) == pytest.approx(speed)


async def test_bamako_swarm_simulation_engages_three_threats():
    config = SystemConfig.from_file(BAMAKO_SWARM_SIM)

    runner = SimulationRunner(
        get_scenario("swarm"),
        mode="supervised",
        operator="approve",
        designate="zone",
        config=config,
    )

    assert set(runner.components.drones) == {
        "sentinel_1",
        "sentinel_2",
        "interceptor_1",
        "interceptor_2",
        "interceptor_3",
    }
    assert runner.components.sentinel_controller._patrol_sectors == {
        "sentinel_1": (0.0, 200.0, 60.0),
        "sentinel_2": (180.0, -150.0, 50.0),
    }

    report = await runner.run(10.0)
    records = runner.components.engagements.all_records()

    assert len(records) == 3
    assert {record.interceptor_id for record in records} == {
        "interceptor_1",
        "interceptor_2",
        "interceptor_3",
    }
    assert sum(report.engagement_states.values()) == 3
    assert report.iff_counts.get("hostile", 0) >= 3


def test_bamako_site_terrain_sets_the_altitude_floor():
    config = SystemConfig.from_file(SITE)

    runner = SimulationRunner(
        Scenario(
            name="bamako-floor",
            description="reach the terrain altitude floor",
            duration_s=1.0,
            targets=[],
        ),
        mode="advisory",
        operator="none",
        designate="none",
        config=config,
    )

    terrain = runner.terrain

    assert terrain is not None
    assert terrain.bounds == (-1000.0, -1000.0, 1000.0, 1000.0)

    controller = runner.components.interceptor_controller

    assert controller.terrain is terrain
    assert controller.safety_margin_m == pytest.approx(30.0)

    ground = terrain.height_at(0.0, 0.0)

    assert ground == pytest.approx(9.0)
    assert controller._above_terrain(
        0.0, 0.0, 0.0
    ) == pytest.approx(39.0)
    assert controller._above_terrain(
        0.0, 0.0, 100.0
    ) == pytest.approx(100.0)


def test_bamako_site_mounts_in_the_multi_site_registry():
    registry = SiteRegistry.from_file(SITE_REGISTRY)

    assert "bamako-range-01" in registry.ids
    assert registry.config_path("bamako-range-01") == SITE.resolve()

    registered = registry.load("bamako-range-01")

    assert registered.enu_origin.geo.lat == pytest.approx(12.6392)
    assert registered.terrain is not None


def test_a_missing_local_model_falls_back_to_the_stub(tmp_path):
    document = _site_document()
    missing_model = tmp_path / "missing.onnx"

    for camera in document["onboard_cameras"].values():
        camera["model_path"] = str(missing_model)

    components = build_system(SystemConfig.from_dict(document))

    assert set(components.onboard_cameras) == {
        "sentinel_1",
        "interceptor_1",
    }
    assert all(
        isinstance(pipeline.detector, StubDetector)
        for pipeline in components.onboard_cameras.values()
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
