"""ADS-B: cooperative traffic, as a sensor.

dump1090 publishes JSON of aircraft it hears. This adapter turns each one
into a `Detection3D` in the site's ENU frame, with a covariance derived
from the reported integrity (NIC), because an ADS-B position is not
equally good everywhere.

Being heard on 1090 MHz means an aircraft is *cooperative*, not that it
is friendly. These detections carry `cooperative: True` and no beacon, so
fusion leaves them `UNKNOWN` until a person or a registry says otherwise.
"""

from __future__ import annotations

import json
import socket
import time
from dataclasses import dataclass
from typing import Any

from aegis.core.coordinates import EnuOrigin, GeoPosition, geo_to_enu
from aegis.core.types import Detection3D, SensorInfo
from aegis.sensors.base import SensorAdapter

DEFAULT_PORT = 30003
DEFAULT_MAX_RANGE_M = 50_000.0

# ADS-B integrity (NIC) to a horizontal position sigma, in metres.
NIC_TO_SIGMA_M = {
    11: 7.5,
    10: 25.0,
    9: 75.0,
    8: 185.0,
    7: 370.0,
    6: 1111.0,
    5: 1852.0,
    4: 3704.0,
}
DEFAULT_SIGMA_M = 10_000.0


def sigma_for_nic(nic: int | None) -> float:
    if nic is None:
        return DEFAULT_SIGMA_M

    return NIC_TO_SIGMA_M.get(int(nic), DEFAULT_SIGMA_M)


@dataclass(frozen=True)
class AdsbContact:
    icao: str
    callsign: str
    lat: float
    lon: float
    altitude_m: float
    ground_speed_mps: float | None
    track_deg: float | None
    nic: int | None


class AdsbFeedAdapter(SensorAdapter):
    """Reads dump1090 JSON over UDP (or TCP) and emits detections."""

    def __init__(
        self,
        sensor_id: str,
        origin: EnuOrigin,
        *,
        host: str = "127.0.0.1",
        port: int = DEFAULT_PORT,
        protocol: str = "udp",
        mount: str = "ground",
        max_range_m: float = DEFAULT_MAX_RANGE_M,
    ) -> None:
        super().__init__(sensor_id, "adsb", mount)

        self.origin = origin
        self.host = host
        self.port = port
        self.protocol = protocol
        self.max_range_m = max_range_m

        self._socket: socket.socket | None = None
        self._healthy = False

        self.outcomes = {
            "reported": 0,
            "positioned": 0,
            "no_position": 0,
            "out_of_range": 0,
        }

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        if self.protocol == "tcp":
            sock = socket.create_connection((self.host, self.port))
            sock.setblocking(False)

        else:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setblocking(False)
            sock.bind((self.host, self.port))

        self._socket = sock
        self._healthy = True

    async def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

        self._healthy = False

    # ------------------------------------------------------------------
    # stream
    # ------------------------------------------------------------------

    async def poll(self) -> list[Detection3D]:
        if not self._healthy or self._socket is None:
            return []

        detections: list[Detection3D] = []

        for payload in self._drain():
            for contact in parse_contacts(payload):
                detection = self._to_detection(contact)

                if detection is not None:
                    detections.append(detection)

        return detections

    def _drain(self):
        assert self._socket is not None

        while True:
            try:
                data, _ = self._socket.recvfrom(65535)

            except (BlockingIOError, OSError):
                return

            yield data

    def _to_detection(
        self, contact: AdsbContact
    ) -> Detection3D | None:
        self.outcomes["reported"] += 1

        try:
            enu = geo_to_enu(
                GeoPosition(
                    lat=contact.lat,
                    lon=contact.lon,
                    alt=contact.altitude_m,
                ),
                self.origin,
            )

        except ValueError:
            self.outcomes["no_position"] += 1
            return None

        self.outcomes["positioned"] += 1

        if (enu.east**2 + enu.north**2) ** 0.5 > self.max_range_m:
            self.outcomes["out_of_range"] += 1
            return None

        sigma = sigma_for_nic(contact.nic)
        horizontal = sigma * sigma
        vertical = (sigma * 1.5) ** 2

        return Detection3D(
            sensor_id=self._sensor_id,
            timestamp_utc=time.time(),
            label="aircraft",
            confidence=0.9,
            x=enu.east,
            y=enu.north,
            z=enu.up,
            covariance_3x3=(
                (horizontal, 0.0, 0.0),
                (0.0, horizontal, 0.0),
                (0.0, 0.0, vertical),
            ),
            metadata={
                "cooperative": True,
                "icao": contact.icao,
                "callsign": contact.callsign,
                "nic": contact.nic,
            },
        )

    # ------------------------------------------------------------------
    # metadata
    # ------------------------------------------------------------------

    def get_info(self) -> SensorInfo:
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type=self._sensor_type,
            mount=self._mount,
            position=(0.0, 0.0, 0.0),
            update_rate_hz=0.0,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


def parse_contacts(payload: bytes) -> list[AdsbContact]:
    """Read one dump1090 message, keeping aircraft with a position."""

    try:
        document = json.loads(payload.decode("utf-8"))

    except (UnicodeDecodeError, json.JSONDecodeError):
        return []

    if not isinstance(document, dict):
        return []

    aircraft = document.get("aircraft")

    if not isinstance(aircraft, list):
        return []

    contacts: list[AdsbContact] = []

    for entry in aircraft:
        if not isinstance(entry, dict):
            continue

        lat = entry.get("lat")
        lon = entry.get("lon")

        if lat is None or lon is None:
            continue

        altitude = entry.get("alt_baro")

        if altitude is None:
            altitude = entry.get("alt_geom")

        if altitude is None or not isinstance(altitude, (int, float)):
            continue

        ground_speed = entry.get("gs")
        track = entry.get("track")

        contacts.append(
            AdsbContact(
                icao=str(entry.get("hex", "")).strip() or "unknown",
                callsign=str(entry.get("flight", "")).strip(),
                lat=float(lat),
                lon=float(lon),
                # dump1090 reports barometric altitude in feet
                altitude_m=float(altitude) * 0.3048,
                ground_speed_mps=(
                    None
                    if not isinstance(ground_speed, (int, float))
                    else float(ground_speed) * 0.514444
                ),
                track_deg=(
                    None
                    if not isinstance(track, (int, float))
                    else float(track)
                ),
                nic=(
                    int(entry["nic"])
                    if isinstance(entry.get("nic"), (int, float))
                    else None
                ),
            )
        )

    return contacts
