"""Drone abstraction layer for the Aegis counter-drone system.

Every drone — Aegis-native Sentinel/Interceptor or third-party — must
implement DroneInterface. This allows the fleet manager to command
heterogeneous drones through a uniform API.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    DroneTelemetry,
    SensorInfo,
)
from aegis.fleet.models import TerminalPursuitCue


class DroneInterface(ABC):
    """Abstract interface that every drone in the fleet must satisfy.

    Subclasses implement the communication protocol (Aegis native,
    MAVLink, DJI SDK, etc.) while presenting a uniform API to the
    fleet manager.
    """

    def __init__(
        self,
        drone_id: str,
        asset_id: str,
        role: DroneRole,
        capabilities: Capability = Capability.NONE,
    ) -> None:
        self._drone_id = drone_id
        self._asset_id = asset_id
        self._role = role
        self._capabilities = capabilities

    # ------------------------------------------------------------------
    # identity
    # ------------------------------------------------------------------

    @property
    def drone_id(self) -> str:
        return self._drone_id

    @property
    def asset_id(self) -> str:
        return self._asset_id

    @property
    def role(self) -> DroneRole:
        return self._role

    @property
    def capabilities(self) -> Capability:
        return self._capabilities

    def has_capability(self, capability: Capability) -> bool:
        return bool(self._capabilities & capability)

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    @abstractmethod
    async def connect(self) -> None:
        """Establish communication with the drone."""
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """Tear down communication."""
        ...

    # ------------------------------------------------------------------
    # telemetry (drone → aegis)
    # ------------------------------------------------------------------

    @abstractmethod
    async def get_telemetry(self) -> DroneTelemetry:
        """Return the latest telemetry snapshot from this drone."""
        ...

    @abstractmethod
    async def get_onboard_sensors(self) -> list[SensorInfo]:
        """Return metadata for sensors mounted on this drone."""
        ...

    # ------------------------------------------------------------------
    # basic commands (aegis → drone)
    # ------------------------------------------------------------------

    @abstractmethod
    async def arm(self) -> None:
        """Arm the drone (motors to idle)."""
        ...

    @abstractmethod
    async def disarm(self) -> None:
        """Disarm the drone (motors off)."""
        ...

    @abstractmethod
    async def takeoff(self, altitude_m: float) -> None:
        """Take off and hover at *altitude_m* above launch point."""
        ...

    @abstractmethod
    async def land(self) -> None:
        """Land at the current position."""
        ...

    @abstractmethod
    async def return_to_home(self) -> None:
        """Return to the configured home position and land."""
        ...

    @abstractmethod
    async def goto(
        self,
        x: float,
        y: float,
        z: float,
        speed: float,
    ) -> None:
        """Fly to a waypoint in ENU coordinates at *speed* m/s."""
        ...

    @abstractmethod
    async def loiter(
        self,
        x: float,
        y: float,
        z: float,
        radius: float,
    ) -> None:
        """Orbit point (x, y, z) at *radius* metres."""
        ...

    # ------------------------------------------------------------------
    # tactical commands
    # ------------------------------------------------------------------

    @abstractmethod
    async def track_target(self, target_id: str) -> None:
        """Continuously pursue the specified fused track.

        The drone receives updated track positions from the fusion
        engine and adjusts its intercept path accordingly.
        """
        ...

    @abstractmethod
    async def engage_target(
        self,
        target_id: str,
        countermeasure: CountermeasureType,
    ) -> None:
        """Execute the prescribed countermeasure against *target_id*."""
        ...

    @abstractmethod
    async def abort(self) -> None:
        """Immediately abort the current mission and hover in place."""
        ...

    @abstractmethod
    async def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None:
        """Command a velocity in ENU (m/s), optionally with a yaw in degrees."""
        ...

    @abstractmethod
    async def send_terminal_cue(
        self, cue: TerminalPursuitCue
    ) -> None:
        """Hand a terminal pursuit cue to the vehicle's onboard edge."""
        ...

    @abstractmethod
    async def revoke_terminal_cue(self) -> None:
        """Withdraw any terminal pursuit cue from the onboard edge."""
        ...

    # ------------------------------------------------------------------
    # formation (for swarm coordination)
    # ------------------------------------------------------------------

    @abstractmethod
    async def set_formation(
        self,
        formation: str,
        position_index: int,
        leader_id: str | None = None,
    ) -> None:
        """Join a formation at the specified slot."""
        ...

    # ------------------------------------------------------------------
    # status helpers
    # ------------------------------------------------------------------

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        ...

    @property
    @abstractmethod
    def current_state(self) -> DroneState:
        ...