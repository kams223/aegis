"""Replay a raw radar feed through admission and geometry.

``ReplayAdapter`` injects detections that have already been through the
evidence path. This adapter starts one step earlier: it reads recorded
*polar* measurements and pushes each of them through ``RadarIngest``, so
admission, the declared covariance, and the rigid transform all run
again.

It is also the template a hardware radar driver should copy. The feed is
NDJSON, one measurement per line:

    {"timestamp_utc": 1700000000.0, "range_m": 1200.0,
     "azimuth_rad": 0.35, "elevation_rad": 0.05,
     "label": "drone", "confidence": 0.8}

Geometry and both covariances are configuration, not data: a radar does
not know where it is bolted or how well it localises.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from aegis.core.types import Detection3D, SensorInfo
from aegis.radar.contracts import RadarPolarDetectionMeasurement
from aegis.runtime.ingest import IDENTITY_3, RadarIngest
from aegis.sensors.base import SensorAdapter

REQUIRED_FIELDS = ("timestamp_utc", "range_m", "azimuth_rad")

DEFAULT_SENSOR_VARIANCE = (9.0, 0.0025, 0.0025, 1.0)
DEFAULT_PROJECTED_COVARIANCE = (
    (25.0, 0.0, 0.0),
    (0.0, 25.0, 0.0),
    (0.0, 0.0, 25.0),
)


@dataclass(frozen=True)
class RawRadarRecord:
    """One recorded polar measurement, before admission."""

    timestamp_utc: float
    range_m: float
    azimuth_rad: float
    elevation_rad: float | None = None
    radial_velocity_mps: float | None = None
    label: str = "unknown"
    confidence: float = 0.5
    sensor_id: str | None = None


def load_feed(path: Path) -> list[RawRadarRecord]:
    """Parse a raw radar feed, sorted by timestamp."""

    feed_path = Path(path)

    if not feed_path.is_file():
        raise FileNotFoundError(f"Radar feed not found: {feed_path}")

    records: list[RawRadarRecord] = []

    with feed_path.open(mode="r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            stripped = line.strip()

            if not stripped:
                continue

            try:
                payload = json.loads(stripped)

            except json.JSONDecodeError as error:
                raise ValueError(
                    f"{feed_path}:{line_number}: invalid JSON "
                    f"({error.msg})"
                ) from error

            if not isinstance(payload, dict):
                raise ValueError(
                    f"{feed_path}:{line_number}: each line must be "
                    "a JSON object"
                )

            missing = [
                field
                for field in REQUIRED_FIELDS
                if field not in payload
            ]

            if missing:
                raise ValueError(
                    f"{feed_path}:{line_number}: missing "
                    f"{', '.join(missing)}"
                )

            records.append(
                RawRadarRecord(
                    timestamp_utc=float(payload["timestamp_utc"]),
                    range_m=float(payload["range_m"]),
                    azimuth_rad=float(payload["azimuth_rad"]),
                    elevation_rad=_optional_float(
                        payload.get("elevation_rad")
                    ),
                    radial_velocity_mps=_optional_float(
                        payload.get("radial_velocity_mps")
                    ),
                    label=str(payload.get("label", "unknown")),
                    confidence=float(
                        payload.get("confidence", 0.5)
                    ),
                    sensor_id=payload.get("sensor_id"),
                )
            )

    records.sort(key=lambda record: record.timestamp_utc)

    return records


def _optional_float(value) -> float | None:
    return None if value is None else float(value)


class RadarFeedAdapter(SensorAdapter):
    """Emits detections produced by admitting a recorded polar feed."""

    def __init__(
        self,
        sensor_id: str,
        feed_path: Path,
        *,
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
        speed: float = 1.0,
        loop: bool = False,
        max_age_seconds: float | None = 2.0,
        source_session_id: str = "radar-feed",
    ) -> None:
        super().__init__(sensor_id, sensor_type, mount)

        self.feed_path = Path(feed_path)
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
        self._speed = float(speed)
        self._loop = bool(loop)
        self._max_age_seconds = max_age_seconds
        self._source_session_id = source_session_id

        self._records: list[RawRadarRecord] = []
        self._cursor = 0
        self._origin_utc = 0.0
        self._opened_monotonic = 0.0
        self._healthy = False
        self._ingest: RadarIngest | None = None

        # how many measurements were admitted, deferred, or rejected
        self.outcomes: dict[str, int] = {}

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        self._records = load_feed(self.feed_path)
        self._cursor = 0
        self._origin_utc = (
            self._records[0].timestamp_utc if self._records else 0.0
        )
        self._opened_monotonic = time.monotonic()
        self._healthy = True

        # a fresh ledger per opening: replaying the same feed twice is a
        # new session, not a duplicate of the previous one
        self._ingest = RadarIngest(
            self._sensor_id,
            self._source_session_id,
            frame_id=self._frame_id,
            clock_domain=self._clock_domain,
            max_age_seconds=self._max_age_seconds,
        )

        self.outcomes = {}

    async def close(self) -> None:
        self._healthy = False

    # ------------------------------------------------------------------
    # stream
    # ------------------------------------------------------------------

    async def poll(self) -> list[Detection3D]:
        if not self._healthy or not self._records:
            return []

        if self._cursor >= len(self._records):
            if not self._loop:
                return []

            self._cursor = 0
            self._opened_monotonic = time.monotonic()

        elapsed = time.monotonic() - self._opened_monotonic

        detections: list[Detection3D] = []

        while self._cursor < len(self._records):
            record = self._records[self._cursor]

            if self._speed > 0.0:
                due_at = (
                    record.timestamp_utc - self._origin_utc
                ) / self._speed

                if elapsed < due_at:
                    break

            detection = self._admit(record)

            if detection is not None:
                detections.append(detection)

            self._cursor += 1

        return detections

    def _admit(
        self, record: RawRadarRecord
    ) -> Detection3D | None:
        if self._ingest is None:
            return None

        measurement = RadarPolarDetectionMeasurement(
            range_m=record.range_m,
            azimuth_rad=record.azimuth_rad,
            elevation_rad=record.elevation_rad,
            radial_velocity_mps=record.radial_velocity_mps,
        )

        result = self._ingest.ingest(
            observation_id=f"{self._sensor_id}/{self._cursor}",
            measurement=measurement,
            time_s=record.timestamp_utc,
            sensor_variance=self._variance_for(measurement),
            projected_covariance=self._projected_covariance,
            rotation=self._rotation,
            translation_m=self._translation_m,
            label=record.label,
            confidence=record.confidence,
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
    def exhausted(self) -> bool:
        return self._cursor >= len(self._records)

    @property
    def record_count(self) -> int:
        return len(self._records)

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
