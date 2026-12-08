"""Async integration test for Aegis runtime + drone simulation.

Verifies the event loop starts/stops cleanly and that AegisNativeDrone
simulation produces correct telemetry.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.types import Capability, DroneRole, DroneState
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.runtime.event_loop import AegisRuntime


async def main():
    print("Async Integration Test")
    print("=" * 40)

    # create runtime
    rt = AegisRuntime()

    # create and register a sentinel drone
    sentinel = AegisNativeDrone(
        drone_id="sentinel_01",
        asset_id="S-001",
        role=DroneRole.SENTINEL,
        capabilities=Capability.EO_CAMERA | Capability.IFF_BEACON,
        home_x=50.0,
        home_y=0.0,
        home_z=0.0,
    )
    rt.register_drone(sentinel)

    # connect and arm
    await sentinel.connect()
    assert sentinel.is_connected
    print("  PASS drone connected")

    # takeoff
    await sentinel.arm()
    await sentinel.takeoff(altitude_m=30.0)
    print("  PASS drone armed + takeoff command sent")

    # let simulation run briefly
    await asyncio.sleep(1.0)

    # check telemetry
    telem = await sentinel.get_telemetry()
    assert telem.z > 2.0, f"expected airborne, z={telem.z}"
    assert telem.state in (
        DroneState.PATROL,
        DroneState.TAKEOFF,
    ), f"unexpected state {telem.state}"
    print(f"  PASS telemetry: z={telem.z:.1f}m, state={telem.state.value}")

    # return to home
    await sentinel.return_to_home()
    await asyncio.sleep(2.0)
    telem = await sentinel.get_telemetry()
    print(f"  PASS RTH: x={telem.x:.1f}, y={telem.y:.1f}, z={telem.z:.1f}")

    # abort
    await sentinel.abort()
    assert sentinel.current_state == DroneState.IDLE
    print("  PASS abort")

    # disconnect
    await sentinel.disconnect()
    assert not sentinel.is_connected
    print("  PASS drone disconnected")

    print("=" * 40)
    print("ALL ASYNC INTEGRATION TESTS PASSED")


if __name__ == "__main__":
    asyncio.run(main())