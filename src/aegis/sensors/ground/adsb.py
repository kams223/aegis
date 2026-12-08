"""ADS-B receiver sensor adapter.

Decodes ADS-B (Automatic Dependent Surveillance-Broadcast) messages
from aircraft transponders. Provides WGS84 positions converted to
ENU via the configured origin.

ADS-B is a cooperative system — only aircraft with active transponders
are detected. Useful for distinguishing civilian from non-cooperative
drones (which typically lack ADS-B).

Production stub + simulation backend.
"""

import math
import random
import time

from aegis.core.coordinates import EnuOrigin, GeoPosition, geo_to_enu
from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class ADSBReceiver(SensorAdapter):
    """ADS-B ground receiver — production stub."""

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        enu_origin: EnuOrigin,
        update_rate_hz: float = 1.0,
    ) -> None:
        super().__init__(sensor_id, "adsb", "ground")
        self._extrinsics = extrinsics
        self._enu_origin = enu_origin
        self._update_rate = update_rate_hz
        self._healthy = False

    async def open(self) -> None:
        self._healthy = True

    async def close(self) -> None:
        self._healthy = False

    async def poll(self) -> list[Detection3D]:
        return []

    def get_info(self) -> SensorInfo:
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type="adsb",
            mount="ground",
            position=tuple(self._extrinsics.position.tolist()),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


class SimulatedADSBReceiver(ADSBReceiver):
    """Simulated ADS-B receiver for testing.

    Injects friendly/civilian aircraft positions for IFF testing.
    """

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        enu_origin: EnuOrigin,
        position_noise_m: float = 10.0,
        update_rate_hz: float = 1.0,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            extrinsics=extrinsics,
            enu_origin=enu_origin,
            update_rate_hz=update_rate_hz,
        )
        self._position_noise = position_noise_m
        self._aircraft: list[dict] = []

    def inject_aircraft(
        self,
        icao_address: str,
        callsign: str,
        lat: float,
        lon: float,
        alt_m: float,
    ) -> None:
        """Inject a known aircraft position for this cycle."""
        self._aircraft.append(
            {
                "icao": icao_address,
                "callsign": callsign,
                "lat": lat,
                "lon": lon,
                "alt": alt_m,
            }
        )

    async def poll(self) -> list[Detection3D]:
        if not self._healthy:
            return []

        detections: list[Detection3D] = []
        now = time.time()

        for ac in self._aircraft:
            geo = GeoPosition(
                lat=ac["lat"], lon=ac["lon"], alt=ac["alt"]
            )
            enu = geo_to_enu(geo, self._enu_origin)

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label="aircraft",
                    confidence=0.99,
                    x=enu.east + random.gauss(0, self._position_noise),
                    y=enu.north
                    + random.gauss(0, self._position_noise),
                    z=enu.up + random.gauss(0, self._position_noise),
                    metadata={
                        "icao_address": ac["icao"],
                        "callsign": ac["callsign"],
                        "is_cooperative": True,
                        "sensor_type": "adsb",
                    },
                )
            )

        self._aircraft.clear()
        return detections