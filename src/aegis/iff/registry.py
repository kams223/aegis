"""Friendly drone registry for the IFF system.

Maintains the authoritative list of all known friendly drones —
both Aegis native (Sentinels + Interceptors) and registered
third-party drones with known transponder IDs.
"""

import hashlib
import hmac
import time
from dataclasses import dataclass, field

from aegis.core.types import DroneRole, IffStatus


@dataclass
class FriendlyRecord:
    """One entry in the friendly registry."""

    drone_id: str
    asset_id: str
    role: DroneRole
    iff_status: IffStatus  # FRIENDLY_AEGIS or FRIENDLY_REGISTERED
    registered_at_utc: float = field(default_factory=time.time)

    # crypto (Aegis native only)
    shared_secret: str | None = None  # HMAC key

    # ADS-B / transponder (third-party)
    icao_address: str | None = None
    transponder_id: str | None = None

    # geofence: expected operating area
    authorized_zones: list[str] = field(default_factory=list)


class FriendlyRegistry:
    """Authoritative registry of all known friendly drones."""

    def __init__(self) -> None:
        self._records: dict[str, FriendlyRecord] = {}

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------

    def register(
        self,
        drone_id: str,
        asset_id: str,
        role: DroneRole,
        iff_status: IffStatus,
        shared_secret: str | None = None,
        icao_address: str | None = None,
        transponder_id: str | None = None,
        authorized_zones: list[str] | None = None,
    ) -> FriendlyRecord:
        record = FriendlyRecord(
            drone_id=drone_id,
            asset_id=asset_id,
            role=role,
            iff_status=iff_status,
            shared_secret=shared_secret,
            icao_address=icao_address,
            transponder_id=transponder_id,
            authorized_zones=authorized_zones or [],
        )
        self._records[drone_id] = record
        return record

    def unregister(self, drone_id: str) -> None:
        self._records.pop(drone_id, None)

    # ------------------------------------------------------------------
    # lookup
    # ------------------------------------------------------------------

    def get(self, drone_id: str) -> FriendlyRecord | None:
        return self._records.get(drone_id)

    def find_by_icao(self, icao_address: str) -> FriendlyRecord | None:
        for record in self._records.values():
            if record.icao_address == icao_address:
                return record
        return None

    def find_by_transponder(
        self, transponder_id: str
    ) -> FriendlyRecord | None:
        for record in self._records.values():
            if record.transponder_id == transponder_id:
                return record
        return None

    @property
    def all_friendly_ids(self) -> set[str]:
        return set(self._records.keys())

    def count(self) -> int:
        return len(self._records)

    def count_by_role(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self._records.values():
            counts[r.role.value] = counts.get(r.role.value, 0) + 1
        return counts