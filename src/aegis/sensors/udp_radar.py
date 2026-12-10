"""A live radar feed over UDP.

``radar_feed`` replays a file. A demo — or a real radar — needs a stream.
This adapter binds a UDP socket and treats every datagram as one or more
JSON lines, each a polar measurement:

    {"timestamp_utc": 1700000000.0, "range_m": 1200.0,
     "azimuth_rad": 0.35, "elevation_rad": 0.05,
     "label": "drone", "confidence": 0.8}

Each record goes through ``RadarIngest``, so admission, the declared
covariance, and the rigid transform all run on live data. Nothing is
buffered waiting for a complete message: a datagram either parses into
records or it is counted as dropped.

The socket is non-blocking and drained per poll, so a burst of traffic
delays the fusion cycle by the time it takes to parse, never by the time
it takes to wait.
"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

from aegis.core.types import Detection3D, SensorInfo
from aegis.radar.contracts import RadarPolarDetectionMeasurement
from aegis.runtime.ingest import IDENTITY_3, RadarIngest
from aegis.sensors.base import SensorAdapter

DEFAULT_SENSOR_VARIANCE = (25.0, 3.0e-5, 3.0e-5, 1.0)
DEFAULT_PROJECTED_COVARIANCE = (
    (25.0, 0.0, 0.0),
    (0.0, 25.0, 0.0),
    (0.0, 0.0, 25.0),
)


class UdpRadarAdapter(SensorAdapter):
    """Emits detections from polar measurements arriving over UDP."""

    def __init__(
        self,
        sensor_id: str,
        *,
        host: str = "127.0.0.1",
        port: int = 14600,
        sensor_type: str = "radar",
        mount: str = "ground",
        rotation: tuple[tuple[float, float, float], ...] = IDENTITY_3,
        translation_m: tuple[float, float, float] = (0.0, 0.0, 0.0),
        sensor_variance: tuple[float, ...] = DEFAULT_SENSOR_VARIANCE,
        projected_covariance: tuple[
            tuple[float, ...], ...
        ] = DEFAULT_PROJECTED_COVARIANCE,
        frame_id: str = "enu:site",
        clock_domain: str = "aegis:run",
        max_age_seconds: float | None = 2.0,
        max_range_m: float = 5000.0,
        source_session_id: str = "udp-radar",
    ) -> None:
        super().__init__(sensor_id, sensor_type, mount)

        self.host = host
        self.port = port
        self._rotation = rotation
        self._translation_m = translation_m
        self._sensor_variance = tuple(
            float(value) for value in sensor_variance
        )
        self._projected_covariance = tuple(
            tuple(float(value) for value in row)
            for row in projected_covariance
        )
        self._frame_id = frame_id
        self._clock_domain = clock_domain
        self._max_age_seconds = max_age_seconds
        self._max_range_m = float(max_range_m)
        self._source_session_id = source_session_id

        self._socket: socket.socket | None = None
        self._healthy = False
        self._ingest: RadarIngest | None = None
        self._sequence = 0

        self.outcomes: dict[str, int] = {}
        self.dropped = 0
        self.out_of_range = 0

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    @property
    def bound_port(self) -> int:
        """The port actually in use; resolves an ephemeral bind."""

        if self._socket is None:
            return self.port

        return int(self._socket.getsockname()[1])

    async def open(self) -> None:
        sock = socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM
        )
        sock.setblocking(False)
        sock.bind((self.host, self.port))

        self._socket = sock
        self._healthy = True
        self.outcomes = {}
        self.dropped = 0
        self.out_of_range = 0
        self._sequence = 0

        self._ingest = RadarIngest(
            self._sensor_id,
            self._source_session_id,
            frame_id=self._frame_id,
            clock_domain=self._clock_domain,
            max_age_seconds=self._max_age_seconds,
        )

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

        while True:
            try:
                payload, _ = self._socket.recvfrom(65535)

            except BlockingIOError:
                break

            except OSError:
                self._healthy = False
                break

            for record in _parse(payload):
                detection = self._admit(record)

                if detection is not None:
                    detections.append(detection)

        return detections

    def _admit(self, record: dict) -> Detection3D | None:
        if self._ingest is None:
            return None

        self._sequence += 1

        try:
            measurement = RadarPolarDetectionMeasurement(
                range_m=float(record["range_m"]),
                azimuth_rad=float(record["azimuth_rad"]),
                elevation_rad=_optional(record.get("elevation_rad")),
                radial_velocity_mps=_optional(
                    record.get("radial_velocity_mps")
                ),
            )

        except (KeyError, TypeError, ValueError):
            self.dropped += 1
            return None

        # A radar has a range. A measurement outside it is a fault in the
        # producer, not something to hand the tracker as a teleport: one
        # bad frame must not be able to invent hundreds of tracks.
        if measurement.range_m > self._max_range_m:
            self.out_of_range += 1
            return None

        result = self._ingest.ingest(
            observation_id=str(
                record.get("observation_id", self._sequence)
            ),
            measurement=measurement,
            time_s=float(record["timestamp_utc"]),
            sensor_variance=self._variance_for(measurement),
            projected_covariance=self._projected_covariance,
            rotation=self._rotation,
            translation_m=self._translation_m,
            label=str(record.get("label", "unknown")),
            confidence=float(record.get("confidence", 0.5)),
        )

        self.outcomes[result.status] = (
            self.outcomes.get(result.status, 0) + 1
        )

        return result.detection

    def _variance_for(
        self, measurement: RadarPolarDetectionMeasurement
    ) -> tuple[float, ...]:
        axes = 2

        if measurement.elevation_rad is not None:
            axes += 1

        if measurement.radial_velocity_mps is not None:
            axes += 1

        variance = list(self._sensor_variance[:axes])

        while len(variance) < axes:
            variance.append(
                self._sensor_variance[-1]
                if self._sensor_variance
                else 1.0
            )

        return tuple(variance)

    # ------------------------------------------------------------------
    # metadata
    # ------------------------------------------------------------------

    @property
    def max_range_m(self) -> float:
        return self._max_range_m

    def get_info(self) -> SensorInfo:
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type=self._sensor_type,
            mount=self._mount,
            position=self._translation_m,
            update_rate_hz=0.0,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


# ----------------------------------------------------------------------
# wire format
# ----------------------------------------------------------------------


def _parse(payload: bytes) -> list[dict]:
    """Split one datagram into records, keeping the ones that parse."""

    try:
        text = payload.decode("utf-8")

    except UnicodeDecodeError:
        return []

    records = []

    for line in text.splitlines():
        stripped = line.strip()

        if not stripped:
            continue

        try:
            record = json.loads(stripped)

        except json.JSONDecodeError:
            continue

        if isinstance(record, dict):
            records.append(record)

    return records


def _optional(value) -> float | None:
    return None if value is None else float(value)


def feed_path_hint(path: Path) -> str:
    """Readable hint for logs when a file feed is used instead."""

    return f"radar_feed reads {path}; udp_radar listens instead"
