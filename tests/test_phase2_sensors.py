"""Phase 2 smoke tests: sensor mesh, registry, transforms, simulated sensors."""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.coordinates import EnuOrigin, GeoPosition
from aegis.core.pinhole import PinholeIntrinsics
from aegis.core.types import IffStatus
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.registry import SensorRegistry
from aegis.sensors.ground.radar import SimulatedGroundRadar
from aegis.sensors.ground.camera import SimulatedGroundCamera
from aegis.sensors.ground.rf_monitor import SimulatedGroundRFMonitor
from aegis.sensors.ground.acoustic import SimulatedAcousticArray
from aegis.sensors.ground.adsb import SimulatedADSBReceiver
from aegis.sensors.drone_mounted.gimbal_camera import SimulatedGimbalCamera
from aegis.sensors.drone_mounted.mini_radar import SimulatedMiniRadar
from aegis.sensors.drone_mounted.rf_sniffer import SimulatedRFSniffer
def test_transforms():
    ex = SensorExtrinsics(
        position=(100.0, 200.0, 10.0),
        yaw_deg=90.0, pitch_deg=0.0, roll_deg=0.0,
    )
    pt = ex.sensor_to_enu((10.0, 0.0, 0.0))
    assert abs(pt[0] - 100.0) < 0.01
    assert pt[1] > 200.0
    pt_back = ex.enu_to_sensor(pt)
    assert abs(pt_back[0] - 10.0) < 0.01
    print("  PASS test_transforms")


def test_registry():
    reg = SensorRegistry()
    ex = SensorExtrinsics(position=(0, 0, 0))
    radar = SimulatedGroundRadar("radar_01", ex)
    cam = SimulatedGroundCamera(
        "cam_01", ex, PinholeIntrinsics(800, 800, 960, 540)
    )
    reg.register(radar)
    reg.register(cam)
    assert reg.count() == 2
    assert reg.count_by_type("radar") == 1
    assert reg.count_by_type("camera") == 1
    # sensors default to unhealthy until opened
    assert reg.healthy_count() == 0
    summary = reg.summary()
    assert summary["total_sensors"] == 2
    print("  PASS test_registry")
async def test_ground_radar():
    ex = SensorExtrinsics(position=(0, 0, 5))
    radar = SimulatedGroundRadar(
        "radar_01", ex, detection_probability=1.0
    )
    await radar.open()
    radar.inject_targets([(500, 300, 50), (1000, -200, 80)])
    dets = await radar.poll()
    assert len(dets) >= 1
    for d in dets:
        assert d.sensor_id == "radar_01"
    await radar.close()
    print("  PASS test_ground_radar")


async def test_ground_camera():
    intrinsics = PinholeIntrinsics(800, 800, 960, 540)
    ex = SensorExtrinsics(position=(0, 0, 10), yaw_deg=45)
    cam = SimulatedGroundCamera("cam_01", ex, intrinsics)
    await cam.open()
    cam.inject_observation(u=960, v=540, label="drone", confidence=0.9)
    dets = await cam.poll()
    assert len(dets) == 1
    assert dets[0].label == "drone"
    await cam.close()
    print("  PASS test_ground_camera")


async def test_ground_rf():
    ex = SensorExtrinsics(position=(0, 0, 5))
    rf = SimulatedGroundRFMonitor("rf_01", ex)
    await rf.open()
    rf.inject_targets([(300, 200, 30)])
    dets = await rf.poll()
    assert len(dets) >= 1
    assert "protocol" in dets[0].metadata
    await rf.close()
    print("  PASS test_ground_rf")


async def test_ground_acoustic():
    ex = SensorExtrinsics(position=(0, 0, 2))
    ac = SimulatedAcousticArray("acoustic_01", ex)
    await ac.open()
    ac.inject_targets([(200, 150, 40)])
    dets = await ac.poll()
    assert len(dets) >= 1
    assert "bearing_deg" in dets[0].metadata
    await ac.close()
    print("  PASS test_ground_acoustic")


async def test_adsb():
    ex = SensorExtrinsics(position=(0, 0, 0))
    origin = EnuOrigin(geo=GeoPosition(0, 0, 0))
    adsb = SimulatedADSBReceiver("adsb_01", ex, origin)
    await adsb.open()
    adsb.inject_aircraft("ABC123", "UAL123", 0.001, 0.001, 5000)
    dets = await adsb.poll()
    assert len(dets) >= 1
    assert dets[0].metadata["is_cooperative"] is True
    await adsb.close()
    print("  PASS test_adsb")


async def test_drone_mounted():
    intrinsics = PinholeIntrinsics(600, 600, 640, 480)
    drone_ex = SensorExtrinsics(position=(200, 100, 50), yaw_deg=30)

    gimbal = SimulatedGimbalCamera("drone_cam", "sentinel_01", intrinsics)
    gimbal.update_extrinsics(drone_ex)
    await gimbal.open()
    gimbal.inject_observation(u=320, v=240)
    dets = await gimbal.poll()
    assert len(dets) == 1
    await gimbal.close()

    radar = SimulatedMiniRadar(
        "mini_radar", "sentinel_01", detection_probability=1.0
    )
    radar.update_extrinsics(drone_ex)
    await radar.open()
    radar.inject_targets([(250, 150, 60)])
    dets = await radar.poll()
    assert len(dets) >= 1
    await radar.close()

    sniffer = SimulatedRFSniffer("rf_sniff", "sentinel_01")
    sniffer.update_extrinsics(drone_ex)
    await sniffer.open()
    sniffer.inject_targets([(250, 150, 60)])
    dets = await sniffer.poll()
    assert len(dets) >= 1
    assert "protocol" in dets[0].metadata
    await sniffer.close()

    print("  PASS test_drone_mounted")


async def main():
    print("Aegis Phase 2 Sensor Mesh Tests")
    print("=" * 40)
    test_transforms()
    test_registry()
    await test_ground_radar()
    await test_ground_camera()
    await test_ground_rf()
    await test_ground_acoustic()
    await test_adsb()
    await test_drone_mounted()
    print("=" * 40)
    print("ALL PHASE 2 TESTS PASSED")


if __name__ == "__main__":
    asyncio.run(main())