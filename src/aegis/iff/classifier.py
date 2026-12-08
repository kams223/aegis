"""IFF classifier — determines friend/foe status for each track.

Decision tree:
  1. Crypto-authenticated beacon? → FRIENDLY_AEGIS
  2. Registered transponder / ADS-B? → FRIENDLY_REGISTERED
  3. In authorized airspace?       → NEUTRAL
  4. No match                      → UNKNOWN (investigate)
"""

from aegis.core.types import Detection3D, IffStatus, UnifiedTrack
from aegis.iff.crypto_beacon import verify_beacon
from aegis.iff.registry import FriendlyRegistry


class IffClassifier:
    """Assign IFF status to tracks based on registries and beacons."""

    def __init__(self, friendly_registry: FriendlyRegistry) -> None:
        self._registry = friendly_registry

    def classify_track(
        self,
        track: UnifiedTrack,
    ) -> IffStatus:
        """Determine the IFF status of one track."""
        # if already classified as friendly by registration, keep it
        if track.iff_status in (
            IffStatus.FRIENDLY_AEGIS,
            IffStatus.FRIENDLY_REGISTERED,
        ):
            return track.iff_status

        # check friendly registry by ID
        record = self._registry.get(track.track_id)
        if record is not None:
            return record.iff_status

        # default: unknown (will be investigated by sentinel)
        return IffStatus.UNKNOWN

    def classify_detection(
        self,
        detection: Detection3D,
    ) -> IffStatus:
        """Classify a new detection before track creation."""
        # check for crypto beacon in metadata
        beacon = detection.metadata.get("beacon")
        if beacon and isinstance(beacon, str):
            for record in self._registry._records.values():
                if record.shared_secret is None:
                    continue
                valid, drone_id, _ = verify_beacon(
                    beacon, record.shared_secret
                )
                if valid and drone_id is not None:
                    return IffStatus.FRIENDLY_AEGIS

        # check ADS-B cooperative
        is_cooperative = detection.metadata.get("is_cooperative", False)
        icao = detection.metadata.get("icao_address")
        if is_cooperative and icao:
            record = self._registry.find_by_icao(str(icao))
            if record:
                return IffStatus.FRIENDLY_REGISTERED
            return IffStatus.NEUTRAL

        return IffStatus.UNKNOWN

    def mark_hostile(self, track: UnifiedTrack) -> None:
        """Explicitly mark a track as hostile after investigation."""
        track.iff_status = IffStatus.HOSTILE