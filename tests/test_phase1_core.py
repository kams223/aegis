"""Phase 1 smoke tests for the Aegis counter-drone core infrastructure."""

import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.coordinates import (
    GeoPosition,
    EnuOrigin,
    geo_to_enu,
    enu_to_geo,
)
from aegis.core.types import (
    Capability,
    CountermeasureType,
    Detection3D,
    DroneRole,
    DroneState,
    DroneTelemetry,
    EngagementState,
    IffStatus,
    SensorInfo,
    ThreatAssessment,
    ThreatLevel,
    TrackStatus,
    UnifiedTrack,
    Velocity3D,
)
from aegis.sensors.base import SimulatedSensorAdapter
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.runtime.config import SystemConfig
from aegis.runtime.health import HealthMonitor
from aegis.runtime.event_loop import AegisRuntime
def test_coordinates():
    origin = EnuOrigin(geo=GeoPosition(lat=0.0, lon=0.0, alt=0.0))
    geo = GeoPosition(lat=0.001, lon=0.001, alt=100.0)
    enu = geo_to_enu(geo, origin)
    assert 100 < enu.east < 120, f"east={enu.east}"
    assert 100 < enu.north < 120, f"north={enu.north}"
    assert enu.up == 100.0
    geo2 = enu_to_geo(enu, origin)
    assert abs(geo2.lat - geo.lat) < 1e-8
    assert abs(geo2.lon - geo.lon) < 1e-8
    print("  PASS test_coordinates")


def test_types():
    v = Velocity3D(vx=3.0, vy=4.0, vz=0.0)
    assert v.speed == 5.0
    t = UnifiedTrack(track_id="T-001")
    assert t.status == TrackStatus.TENTATIVE
    assert Capability.EO_CAMERA in (Capability.EO_CAMERA | Capability.IR_CAMERA)
    print("  PASS test_types")


def test_sensor_base():
    class TestSensor(SimulatedSensorAdapter):
        async def _generate(self):
            return []
    sensor = TestSensor("s1", "radar", "ground", (0, 0, 0))
    assert sensor.sensor_id == "s1"
    print("  PASS test_sensor_base")


def test_drone_interface():
    drone = AegisNativeDrone(
        drone_id="sentinel_01",
        asset_id="S-001",
        role=DroneRole.SENTINEL,
        capabilities=Capability.EO_CAMERA | Capability.IFF_BEACON,
        home_x=0.0, home_y=0.0, home_z=0.0,
    )
    assert drone.drone_id == "sentinel_01"
    assert drone.role == DroneRole.SENTINEL
    assert drone.has_capability(Capability.EO_CAMERA)
    assert not drone.has_capability(Capability.KINETIC)
    assert drone.current_state == DroneState.IDLE
    print("  PASS test_drone_interface")


def test_system_config():
    config = SystemConfig.default()
    assert len(config.sensors) == 2
    assert config.drones[0].role == "sentinel"
    assert config.fusion_rate_hz == 10.0
    print("  PASS test_system_config")


def test_health_monitor():
    hm = HealthMonitor()
    hm.register("radar_01", "sensor")
    hm.register("sentinel_01", "drone")
    assert hm.component_count == 2
    hm.record_error("radar_01", "connection lost")
    assert hm.healthy_count == 1
    assert len(hm.get_unhealthy()) == 1
    hm.heartbeat("radar_01")
    assert hm.is_healthy
    print("  PASS test_health_monitor")


def test_runtime():
    rt = AegisRuntime()
    track = UnifiedTrack(track_id="T-001")
    rt._tracks["T-001"] = track
    assert rt.track_count == 1
    assert len(rt.get_active_tracks()) == 1
    track.status = TrackStatus.DELETED
    assert len(rt.get_active_tracks()) == 0
    print("  PASS test_runtime")


if __name__ == "__main__":
    print("Aegis Phase 1 Smoke Tests")
    print("=" * 40)
    test_coordinates()
    test_types()
    test_sensor_base()
    test_drone_interface()
    test_system_config()
    test_health_monitor()
    test_runtime()
    print("=" * 40)
    print("ALL PHASE 1 TESTS PASSED")