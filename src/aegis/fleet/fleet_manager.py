"""Fleet manager — tracks all drones, their state, health, and tasks.

Maintains the authoritative view of every drone in the Aegis fleet:
Sentinels, Interceptors, and registered third-party drones.
"""

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import Enum

from aegis.core.types import (
    Capability,
    DroneRole,
    DroneState,
    UnifiedTrack,
)
from aegis.fleet.drone_interface import DroneInterface


class TaskType(Enum):
    PATROL = "patrol"
    INVESTIGATE = "investigate"
    TRACK = "track"
    ENGAGE = "engage"
    RETURN_HOME = "return_home"
    IDLE = "idle"


@dataclass
class DroneTask:
    """Active task assigned to a drone."""

    task_type: TaskType
    target_id: str | None = None  # track_id for INVESTIGATE/TRACK/ENGAGE
    assigned_at_utc: float = field(default_factory=time.time)
    priority: int = 0  # higher = more urgent
    parameters: dict = field(default_factory=dict)


@dataclass
class FleetStatus:
    """Aggregate fleet status snapshot."""

    total_drones: int = 0
    sentinels: int = 0
    interceptors: int = 0
    third_party: int = 0
    airborne: int = 0
    available_sentinels: int = 0
    available_interceptors: int = 0
    engaged: int = 0
    returning: int = 0
    errors: int = 0


class FleetManager:
    """Central fleet state and task manager."""

    def __init__(self) -> None:
        self._drones: dict[str, DroneInterface] = {}
        self._tasks: dict[str, DroneTask] = {}  # drone_id → task

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------

    def register(self, drone: DroneInterface) -> None:
        self._drones[drone.drone_id] = drone

    def unregister(self, drone_id: str) -> None:
        self._drones.pop(drone_id, None)
        self._tasks.pop(drone_id, None)

    def get(self, drone_id: str) -> DroneInterface | None:
        return self._drones.get(drone_id)

    # ------------------------------------------------------------------
    # task management
    # ------------------------------------------------------------------

    def assign_task(
        self,
        drone_id: str,
        task_type: TaskType,
        target_id: str | None = None,
        priority: int = 0,
        **params,
    ) -> None:
        self._tasks[drone_id] = DroneTask(
            task_type=task_type,
            target_id=target_id,
            priority=priority,
            parameters=params,
        )

    def clear_task(self, drone_id: str) -> None:
        self._tasks.pop(drone_id, None)

    def get_task(self, drone_id: str) -> DroneTask | None:
        return self._tasks.get(drone_id)

    def has_task(self, drone_id: str) -> bool:
        return drone_id in self._tasks

    def find_task_by_target(self, target_id: str) -> DroneTask | None:
        for task in self._tasks.values():
            if task.target_id == target_id:
                return task
        return None

    # ------------------------------------------------------------------
    # availability queries
    # ------------------------------------------------------------------

    def get_available_sentinels(self) -> list[str]:
        """Sentinel drones that are idle or patrolling (can be reassigned)."""
        available: list[str] = []
        for did, drone in self._drones.items():
            if drone.role != DroneRole.SENTINEL:
                continue
            task = self._tasks.get(did)
            if task is None or task.task_type in (
                TaskType.PATROL,
                TaskType.IDLE,
            ):
                available.append(did)
        return available

    def get_available_interceptors(self) -> list[str]:
        """Interceptor drones ready for engagement."""
        available: list[str] = []
        for did, drone in self._drones.items():
            if drone.role != DroneRole.INTERCEPTOR:
                continue
            task = self._tasks.get(did)
            if task is None or task.task_type in (TaskType.IDLE,):
                available.append(did)
        return available

    def get_drones_by_role(self, role: DroneRole) -> list[str]:
        return [
            did
            for did, d in self._drones.items()
            if d.role == role
        ]

    def get_drones_by_capability(
        self, capability: Capability
    ) -> list[str]:
        return [
            did
            for did, d in self._drones.items()
            if d.has_capability(capability)
        ]

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    def get_status(self) -> FleetStatus:
        status = FleetStatus()
        status.total_drones = len(self._drones)

        for drone in self._drones.values():
            if drone.role == DroneRole.SENTINEL:
                status.sentinels += 1
            elif drone.role == DroneRole.INTERCEPTOR:
                status.interceptors += 1
            else:
                status.third_party += 1

            if drone.current_state in (
                DroneState.ENGAGING,
            ):
                status.engaged += 1
            elif drone.current_state in (
                DroneState.RETURNING,
                DroneState.LANDING,
            ):
                status.returning += 1
            elif drone.current_state == DroneState.ERROR:
                status.errors += 1

        status.available_sentinels = len(
            self.get_available_sentinels()
        )
        status.available_interceptors = len(
            self.get_available_interceptors()
        )

        return status

    @property
    def all_drones(self) -> dict[str, DroneInterface]:
        return dict(self._drones)

    @property
    def drone_count(self) -> int:
        return len(self._drones)