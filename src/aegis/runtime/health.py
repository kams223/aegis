"""Health monitoring and watchdog for the Aegis runtime.

Tracks the health of all sensors, drones, and system components,
providing aggregated status for the C2 interface.
"""

import time
from dataclasses import dataclass, field

from aegis.core.types import DroneState


@dataclass
class ComponentHealth:
    """Health record for a single system component."""

    component_id: str
    component_type: str  # "sensor", "drone", "fusion", "runtime"
    is_healthy: bool = True
    last_heartbeat_utc: float = field(default_factory=time.time)
    error_count: int = 0
    last_error: str | None = None
    uptime_seconds: float = 0.0


class HealthMonitor:
    """Aggregate health tracking for all Aegis components."""

    def __init__(self) -> None:
        self._components: dict[str, ComponentHealth] = {}
        self._started_at = time.time()
        self._global_status = True

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------

    def register(
        self,
        component_id: str,
        component_type: str,
    ) -> ComponentHealth:
        health = ComponentHealth(
            component_id=component_id,
            component_type=component_type,
        )
        self._components[component_id] = health
        return health

    def unregister(self, component_id: str) -> None:
        self._components.pop(component_id, None)

    # ------------------------------------------------------------------
    # heartbeats
    # ------------------------------------------------------------------

    def heartbeat(self, component_id: str) -> None:
        component = self._components.get(component_id)
        if component is None:
            return
        component.last_heartbeat_utc = time.time()
        component.is_healthy = True
        component.uptime_seconds = (
            component.last_heartbeat_utc - self._started_at
        )

    def record_error(
        self,
        component_id: str,
        error_message: str,
    ) -> None:
        component = self._components.get(component_id)
        if component is None:
            return
        component.is_healthy = False
        component.error_count += 1
        component.last_error = error_message

    # ------------------------------------------------------------------
    # aggregate status
    # ------------------------------------------------------------------

    @property
    def is_healthy(self) -> bool:
        if not self._components:
            return True
        return all(
            c.is_healthy for c in self._components.values()
        )

    @property
    def component_count(self) -> int:
        return len(self._components)

    @property
    def healthy_count(self) -> int:
        return sum(
            1 for c in self._components.values() if c.is_healthy
        )

    @property
    def unhealthy_count(self) -> int:
        return self.component_count - self.healthy_count

    def get_unhealthy(self) -> list[ComponentHealth]:
        return [
            c
            for c in self._components.values()
            if not c.is_healthy
        ]

    def get_all(self) -> list[ComponentHealth]:
        return list(self._components.values())

    @property
    def uptime_seconds(self) -> float:
        return time.time() - self._started_at