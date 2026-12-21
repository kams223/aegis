"""Real-time event loop for the Aegis counter-drone system.

Orchestrates the main processing cycle: sensor polling → fusion →
track management → threat assessment → fleet task assignment →
engagement decisions → post-cycle tasking.

The loop is deliberately boring: one cycle, fixed period, no hidden
state. Every component is injected as a callback so the runtime can be
composed differently for simulation, testing, and future deployments.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Callable
from typing import Any

from aegis.core.types import (
    Detection3D,
    IffStatus,
    TrackStatus,
    UnifiedTrack,
)
from aegis.fleet.drone_interface import DroneInterface
from aegis.runtime.config import SystemConfig
from aegis.runtime.health import HealthMonitor
from aegis.sensors.base import SensorAdapter

logger = logging.getLogger(__name__)

FusionCallback = Callable[[list[Detection3D], dict[str, UnifiedTrack], float], None]
ThreatCallback = Callable[[UnifiedTrack, float], None]
EngagementCallback = Callable[
    [list[UnifiedTrack], dict[str, DroneInterface], float], None
]
PostCycleCallback = Callable[
    [list[UnifiedTrack], dict[str, DroneInterface], float], None
]
PreCycleCallback = Callable[[float], Any]


async def _maybe_await(result: Any) -> None:
    """Await *result* when a hook returned an awaitable."""
    if inspect.isawaitable(result):
        await result


class AegisRuntime:
    """Central event loop for the Aegis counter-drone system."""

    def __init__(
        self,
        config: SystemConfig | None = None,
    ) -> None:
        self.config = config or SystemConfig.default()
        self.health = HealthMonitor()

        self._sensors: dict[str, SensorAdapter] = {}
        self._drones: dict[str, DroneInterface] = {}
        self._tracks: dict[str, UnifiedTrack] = {}

        self._running = False
        self._started_utc: float = 0.0
        self._started_monotonic: float = 0.0
        self._cycle_count: int = 0
        self._cycle_durations: list[float] = []

        self._fusion_callback: FusionCallback | None = None
        self._threat_callback: ThreatCallback | None = None
        self._engagement_callback: EngagementCallback | None = None
        self._post_cycle_callback: PostCycleCallback | None = None
        self._pre_cycle_callback: PreCycleCallback | None = None

    # ------------------------------------------------------------------
    # component registration
    # ------------------------------------------------------------------

    def register_sensor(self, sensor: SensorAdapter) -> None:
        self._sensors[sensor.sensor_id] = sensor
        self.health.register(sensor.sensor_id, "sensor")
        logger.debug("registered sensor %s", sensor.sensor_id)

    def register_drone(self, drone: DroneInterface) -> None:
        self._drones[drone.drone_id] = drone
        self.health.register(drone.drone_id, "drone")
        logger.debug("registered drone %s", drone.drone_id)

    def set_fusion_callback(self, callback: FusionCallback) -> None:
        self._fusion_callback = callback

    def set_threat_callback(self, callback: ThreatCallback) -> None:
        self._threat_callback = callback

    def set_engagement_callback(self, callback: EngagementCallback) -> None:
        self._engagement_callback = callback

    def set_post_cycle_callback(self, callback: PostCycleCallback) -> None:
        """Register a hook that runs after engagement decisions.

        This is where fleet task execution and operator-policy simulation
        belong: they act on the decisions the cycle just produced.
        """
        self._post_cycle_callback = callback

    def set_pre_cycle_callback(self, callback: PreCycleCallback) -> None:
        """Register a hook that runs before sensors are polled.

        Simulation uses this to advance the world and inject ground truth
        into the sensors; a deployment would not need it.
        """
        self._pre_cycle_callback = callback

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Open all components and run until :meth:`stop` is called."""
        await self._open_all()
        await self._run_loop(duration_s=None)

    async def run_for(self, duration_s: float) -> None:
        """Open all components and run for *duration_s* seconds."""
        await self._open_all()
        await self._run_loop(duration_s=duration_s)

    async def _open_all(self) -> None:
        self._running = True
        self._started_utc = time.time()
        self._started_monotonic = time.monotonic()
        self._cycle_count = 0
        self._cycle_durations.clear()
        self.health.register("runtime", "runtime")

        for drone in self._drones.values():
            try:
                await drone.connect()
                self.health.heartbeat(drone.drone_id)

            except Exception as error:  # noqa: BLE001 - component isolation
                logger.warning(
                    "drone %s failed to connect: %s",
                    drone.drone_id,
                    error,
                )
                self.health.record_error(drone.drone_id, str(error))

        for sensor in self._sensors.values():
            try:
                await sensor.open()
                self.health.heartbeat(sensor.sensor_id)

            except Exception as error:  # noqa: BLE001 - component isolation
                logger.warning(
                    "sensor %s failed to open: %s",
                    sensor.sensor_id,
                    error,
                )
                self.health.record_error(sensor.sensor_id, str(error))

        logger.info(
            "runtime started: %d sensors, %d drones, %.1f Hz",
            len(self._sensors),
            len(self._drones),
            self.config.fusion_rate_hz,
        )

    async def stop(self) -> None:
        """Stop the loop and release every component."""
        if not self._running:
            return

        self._running = False

        for drone in self._drones.values():
            try:
                await drone.disconnect()

            except Exception as error:  # noqa: BLE001 - shutdown best effort
                logger.debug(
                    "drone %s disconnect failed: %s",
                    drone.drone_id,
                    error,
                )

        for sensor in self._sensors.values():
            try:
                await sensor.close()

            except Exception as error:  # noqa: BLE001 - shutdown best effort
                logger.debug(
                    "sensor %s close failed: %s",
                    sensor.sensor_id,
                    error,
                )

        logger.info(
            "runtime stopped after %d cycles", self._cycle_count
        )

    # ------------------------------------------------------------------
    # main cycle
    # ------------------------------------------------------------------

    async def _run_loop(self, duration_s: float | None) -> None:
        period = 1.0 / self.config.fusion_rate_hz
        deadline = (
            None
            if duration_s is None
            else time.monotonic() + duration_s
        )

        while self._running:
            if deadline is not None and time.monotonic() >= deadline:
                break

            cycle_start = time.monotonic()

            try:
                await self._run_one_cycle()

            except Exception:  # noqa: BLE001 - keep the loop alive
                logger.exception("unhandled error in fusion cycle")

            self._cycle_count += 1
            self.health.heartbeat("runtime")

            elapsed = time.monotonic() - cycle_start
            self._cycle_durations.append(elapsed)

            remaining = period - elapsed

            if remaining > 0:
                await asyncio.sleep(remaining)
            else:
                logger.warning(
                    "cycle overran its period by %.1f ms",
                    -remaining * 1000.0,
                )

    async def _run_one_cycle(self) -> None:
        now_utc = time.time()

        if self._pre_cycle_callback is not None:
            await _maybe_await(self._pre_cycle_callback(now_utc))

        all_detections = await self._poll_sensors()

        if self._fusion_callback is not None:
            self._fusion_callback(
                all_detections,
                self._tracks,
                now_utc,
            )

        active_tracks = self.get_active_tracks()

        if self._threat_callback is not None:
            for track in active_tracks:
                self._threat_callback(track, now_utc)

        if self._engagement_callback is not None:
            await _maybe_await(
                self._engagement_callback(
                    active_tracks,
                    self._drones,
                    now_utc,
                )
            )

        if self._post_cycle_callback is not None:
            await _maybe_await(
                self._post_cycle_callback(
                    active_tracks,
                    self._drones,
                    now_utc,
                )
            )

    async def _poll_sensors(self) -> list[Detection3D]:
        """Poll every sensor concurrently, isolating failures.

        Sensors are independent physical devices. One slow or broken
        sensor must not stall the fusion cycle, so each poll is bounded
        by its own timeout and its failure is recorded rather than raised.
        """

        if not self._sensors:
            return []

        timeout_s = self.config.sensor_poll_timeout_s

        results = await asyncio.gather(
            *(
                self._poll_sensor(sensor, timeout_s)
                for sensor in self._sensors.values()
            )
        )

        detections: list[Detection3D] = []

        for sensor_detections in results:
            detections.extend(sensor_detections)

        return detections

    async def _poll_sensor(
        self,
        sensor: SensorAdapter,
        timeout_s: float,
    ) -> list[Detection3D]:
        try:
            detections = await asyncio.wait_for(
                sensor.poll(), timeout=timeout_s
            )
            self.health.heartbeat(sensor.sensor_id)
            return detections

        except asyncio.TimeoutError:
            logger.warning(
                "sensor %s exceeded %.2f s poll budget",
                sensor.sensor_id,
                timeout_s,
            )
            self.health.record_error(
                sensor.sensor_id, "poll timeout"
            )
            return []

        except Exception as error:  # noqa: BLE001 - component isolation
            logger.warning(
                "sensor %s poll failed: %s", sensor.sensor_id, error
            )
            self.health.record_error(sensor.sensor_id, str(error))
            return []

    # ------------------------------------------------------------------
    # cycle statistics
    # ------------------------------------------------------------------

    @property
    def cycle_statistics(self) -> dict[str, float]:
        if not self._cycle_durations:
            return {
                "cycles": 0,
                "average_cycle_ms": 0.0,
                "max_cycle_ms": 0.0,
            }

        durations = self._cycle_durations

        return {
            "cycles": float(len(durations)),
            "average_cycle_ms": (
                sum(durations) / len(durations) * 1000.0
            ),
            "max_cycle_ms": max(durations) * 1000.0,
        }

    # ------------------------------------------------------------------
    # track access
    # ------------------------------------------------------------------

    @property
    def tracks(self) -> dict[str, UnifiedTrack]:
        return self._tracks

    def get_track(self, track_id: str) -> UnifiedTrack | None:
        return self._tracks.get(track_id)

    def get_active_tracks(self) -> list[UnifiedTrack]:
        return [
            t
            for t in self._tracks.values()
            if t.status != TrackStatus.DELETED
        ]

    def get_tracks_by_iff(self, iff: IffStatus) -> list[UnifiedTrack]:
        return [
            t
            for t in self._tracks.values()
            if t.iff_status == iff
        ]

    # ------------------------------------------------------------------
    # drone access
    # ------------------------------------------------------------------

    @property
    def drones(self) -> dict[str, DroneInterface]:
        return self._drones

    def get_drone(self, drone_id: str) -> DroneInterface | None:
        return self._drones.get(drone_id)

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def cycle_count(self) -> int:
        return self._cycle_count

    @property
    def uptime_seconds(self) -> float:
        if self._started_monotonic == 0:
            return 0.0
        return time.monotonic() - self._started_monotonic

    @property
    def sensor_count(self) -> int:
        return len(self._sensors)

    @property
    def drone_count(self) -> int:
        return len(self._drones)

    @property
    def track_count(self) -> int:
        return len(self._tracks)
