"""Command authority for fleet vehicles.

A vehicle is not Aegis's to command until someone grants it. This module
is the single place that decides whether a movement or tactical command
may reach an adapter, so every adapter — simulated, MAVLink, or vendor —
inherits the same rule.

The default is ``SAFE``: a freshly registered vehicle accepts no command.
That is deliberate. A vehicle appearing in the configuration must not be
flyable by accident, and a failsafe trip must be able to take authority
away as fast as it was granted.

Safety actions (abort, land, return to home) are never gated: the ability
to stop a vehicle is not a privilege that can be withheld.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class CommandAuthority(Enum):
    """Who is allowed to command this vehicle right now."""

    SAFE = "safe"
    MANUAL = "manual"
    AEGIS = "aegis"


class AuthorityDenied(RuntimeError):
    """Raised when a command is refused because Aegis lacks authority."""


@dataclass
class AuthorityRecord:
    """Current authority for one vehicle."""

    drone_id: str
    authority: CommandAuthority = CommandAuthority.SAFE
    changed_at_utc: float = field(default_factory=time.time)
    reason: str = "registered"


class AuthorityRegistry:
    """Track authority for every vehicle in the fleet."""

    def __init__(self) -> None:
        self._records: dict[str, AuthorityRecord] = {}

    # ------------------------------------------------------------------
    # registration and lookup
    # ------------------------------------------------------------------

    def register(
        self,
        drone_id: str,
        authority: CommandAuthority = CommandAuthority.SAFE,
        reason: str = "registered",
    ) -> AuthorityRecord:
        record = AuthorityRecord(
            drone_id=drone_id,
            authority=authority,
            reason=reason,
        )
        self._records[drone_id] = record
        return record

    def record(self, drone_id: str) -> AuthorityRecord | None:
        return self._records.get(drone_id)

    def get(self, drone_id: str) -> CommandAuthority:
        """Return the authority, treating an unknown vehicle as SAFE."""

        record = self._records.get(drone_id)

        if record is None:
            return CommandAuthority.SAFE

        return record.authority

    def is_commandable(self, drone_id: str) -> bool:
        return self.get(drone_id) is CommandAuthority.AEGIS

    # ------------------------------------------------------------------
    # changes
    # ------------------------------------------------------------------

    def set(
        self,
        drone_id: str,
        authority: CommandAuthority,
        reason: str = "",
    ) -> AuthorityRecord:
        """Set authority, creating the record if it is missing."""

        record = self._records.get(drone_id)

        if record is None:
            record = self.register(drone_id, authority, reason)
        else:
            record.authority = authority
            record.changed_at_utc = time.time()
            record.reason = reason

        logger.info(
            "authority for %s is now %s (%s)",
            drone_id,
            authority.value,
            reason or "no reason given",
        )

        return record

    def grant(
        self, drone_id: str, reason: str = "granted"
    ) -> AuthorityRecord:
        return self.set(drone_id, CommandAuthority.AEGIS, reason)

    def release(
        self, drone_id: str, reason: str = "released to manual"
    ) -> AuthorityRecord:
        return self.set(drone_id, CommandAuthority.MANUAL, reason)

    def take_safe(
        self, drone_id: str, reason: str = "safe"
    ) -> AuthorityRecord:
        return self.set(drone_id, CommandAuthority.SAFE, reason)

    def drop_all(self, reason: str = "safe") -> int:
        """Return every vehicle to SAFE. Returns how many changed."""

        changed = 0

        for drone_id, record in self._records.items():
            if record.authority is CommandAuthority.SAFE:
                continue

            self.set(drone_id, CommandAuthority.SAFE, reason)
            changed += 1

        return changed

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def commandable_ids(self) -> list[str]:
        return [
            drone_id
            for drone_id, record in self._records.items()
            if record.authority is CommandAuthority.AEGIS
        ]

    def snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "drone_id": record.drone_id,
                "authority": record.authority.value,
                "reason": record.reason,
                "changed_at_utc": record.changed_at_utc,
            }
            for record in self._records.values()
        ]


# Commands that may only reach a vehicle Aegis is authorized to fly.
GATED_COMMANDS = (
    "arm",
    "takeoff",
    "goto",
    "loiter",
    "track_target",
    "engage_target",
    "set_formation",
)


class AuthorityGuard:
    """Proxy that refuses gated commands for vehicles Aegis cannot fly.

    Every other attribute is delegated to the wrapped adapter, so the
    guard is transparent to controllers and telemetry readers.
    """

    def __init__(
        self,
        inner: Any,
        registry: AuthorityRegistry,
    ) -> None:
        self._inner = inner
        self._registry = registry

    @property
    def inner(self) -> Any:
        return self._inner

    # ------------------------------------------------------------------
    # enforcement
    # ------------------------------------------------------------------

    def _check(self, action: str) -> None:
        drone_id = self._inner.drone_id

        if self._registry.is_commandable(drone_id):
            return

        authority = self._registry.get(drone_id)

        logger.warning(
            "refused %s for %s: authority is %s",
            action,
            drone_id,
            authority.value,
        )

        raise AuthorityDenied(
            f"{drone_id} is not under Aegis control "
            f"(authority: {authority.value})"
        )

    # ------------------------------------------------------------------
    # gated commands
    # ------------------------------------------------------------------

    async def arm(self) -> None:
        self._check("arm")
        await self._inner.arm()

    async def takeoff(self, altitude_m: float) -> None:
        self._check("takeoff")
        await self._inner.takeoff(altitude_m)

    async def goto(
        self, x: float, y: float, z: float, speed: float
    ) -> None:
        self._check("goto")
        await self._inner.goto(x, y, z, speed)

    async def loiter(
        self, x: float, y: float, z: float, radius: float
    ) -> None:
        self._check("loiter")
        await self._inner.loiter(x, y, z, radius)

    async def track_target(self, target_id: str) -> None:
        self._check("track_target")
        await self._inner.track_target(target_id)

    async def engage_target(
        self,
        target_id: str,
        countermeasure: Any,
    ) -> None:
        self._check("engage_target")
        await self._inner.engage_target(target_id, countermeasure)

    async def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None:
        self._check("send_velocity_enu")
        await self._inner.send_velocity_enu(
            vx, vy, vz, yaw_deg
        )

    async def send_terminal_cue(self, cue: Any) -> None:
        self._check("send_terminal_cue")
        await self._inner.send_terminal_cue(cue)

    async def set_formation(
        self,
        formation: str,
        position_index: int,
        leader_id: str | None = None,
    ) -> None:
        self._check("set_formation")
        await self._inner.set_formation(
            formation, position_index, leader_id
        )

    # ------------------------------------------------------------------
    # always allowed: the ability to stop is not a privilege
    # ------------------------------------------------------------------

    async def abort(self) -> None:
        await self._inner.abort()

    async def land(self) -> None:
        await self._inner.land()

    async def return_to_home(self) -> None:
        await self._inner.return_to_home()

    async def revoke_terminal_cue(self) -> None:
        # withdrawing a cue stops a terminal loop; like abort, it must be
        # available even when authority has just been taken away
        await self._inner.revoke_terminal_cue()

    # ------------------------------------------------------------------
    # delegation
    # ------------------------------------------------------------------

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __repr__(self) -> str:
        return f"AuthorityGuard({self._inner!r})"
