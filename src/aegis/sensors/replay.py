"""Replay a recorded detection stream through the sensor interface.

This is the bridge between hardware and the fusion layer. A recording is
NDJSON — one JSON object per line, one detection each:

    {"timestamp_utc": 1700000000.0, "x": 120.0, "y": 40.0, "z": 85.0,
     "label": "drone", "confidence": 0.82,
     "covariance_m2": [16.0, 16.0, 9.0]}

Positions are already in the shared ENU frame, so a recording is what a
real driver must produce: parse the protocol, convert geometry, attach an
honest covariance. Nothing downstream can tell a replay from a radar.

Pacing: records are emitted relative to the first record's timestamp, so a
recording replays correctly whatever date it was captured on. ``speed=1.0``
is real time, ``speed=5.0`` is five times faster, and ``speed=0`` emits
everything immediately for tests.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from aegis.core.types import Detection3D, SensorInfo
from aegis.sensors.base import SensorAdapter


@dataclass(frozen=True)
class ReplayRecord:
    """One recorded detection."""

    timestamp_utc: float
    x: float
    y: float
    z: float
    label: str = "unknown"
    confidence: float = 0.5
    covariance_m2: tuple[float, float, float] | None = None
    covariance_3x3: (
        tuple[
            tuple[float, float, float],
            tuple[float, float, float],
            tuple[float, float, float],
        ]
        | None
    ) = None
    sensor_id: str | None = None


REQUIRED_FIELDS = ("timestamp_utc", "x", "y", "z")


def load_recording(path: Path) -> list[ReplayRecord]:
    """Parse an NDJSON recording, sorted by timestamp."""

    recording_path = Path(path)

    if not recording_path.is_file():
        raise FileNotFoundError(
            f"Recording not found: {recording_path}"
        )

    records: list[ReplayRecord] = []

    with recording_path.open(
        mode="r", encoding="utf-8"
    ) as handle:
        for line_number, line in enumerate(handle, start=1):
            stripped = line.strip()

            if not stripped:
                continue

            try:
                payload = json.loads(stripped)

            except json.JSONDecodeError as error:
                raise ValueError(
                    f"{recording_path}:{line_number}: invalid JSON "
                    f"({error.msg})"
                ) from error

            if not isinstance(payload, dict):
                raise ValueError(
                    f"{recording_path}:{line_number}: each line must "
                    "be a JSON object"
                )

            # A session capture interleaves events with detections; only
            # the detections matter here.
            kind = payload.get("type")

            if kind is not None and kind != "detection":
                continue

            missing = [
                field
                for field in REQUIRED_FIELDS
                if field not in payload
            ]

            if missing:
                raise ValueError(
                    f"{recording_path}:{line_number}: missing "
                    f"{', '.join(missing)}"
                )

            covariance = payload.get("covariance_m2")

            if covariance is not None:
                if (
                    not isinstance(covariance, list)
                    or len(covariance) != 3
                ):
                    raise ValueError(
                        f"{recording_path}:{line_number}: "
                        "covariance_m2 must be three variances"
                    )

                covariance = tuple(
                    float(value) for value in covariance
                )

            matrix = payload.get("covariance_3x3")

            if matrix is not None:
                if (
                    not isinstance(matrix, list)
                    or len(matrix) != 3
                    or any(
                        not isinstance(row, list) or len(row) != 3
                        for row in matrix
                    )
                ):
                    raise ValueError(
                        f"{recording_path}:{line_number}: "
                        "covariance_3x3 must be a 3x3 matrix"
                    )

                matrix = tuple(
                    tuple(float(value) for value in row)
                    for row in matrix
                )

            records.append(
                ReplayRecord(
                    timestamp_utc=float(payload["timestamp_utc"]),
                    x=float(payload["x"]),
                    y=float(payload["y"]),
                    z=float(payload["z"]),
                    label=str(payload.get("label", "unknown")),
                    confidence=float(
                        payload.get("confidence", 0.5)
                    ),
                    covariance_m2=covariance,
                    covariance_3x3=matrix,
                    sensor_id=payload.get("sensor_id"),
                )
            )

    records.sort(key=lambda record: record.timestamp_utc)

    return records


class ReplayAdapter(SensorAdapter):
    """Emits recorded detections as if they were arriving live."""

    def __init__(
        self,
        sensor_id: str,
        recording_path: Path,
        sensor_type: str = "radar",
        mount: str = "ground",
        speed: float = 1.0,
        loop: bool = False,
    ) -> None:
        super().__init__(sensor_id, sensor_type, mount)

        self.recording_path = Path(recording_path)
        self._speed = float(speed)
        self._loop = bool(loop)

        self._records: list[ReplayRecord] = []
        self._cursor = 0
        self._origin_utc = 0.0
        self._opened_monotonic = 0.0
        self._healthy = False

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        self._records = load_recording(self.recording_path)
        self._cursor = 0
        self._origin_utc = (
            self._records[0].timestamp_utc if self._records else 0.0
        )
        self._opened_monotonic = time.monotonic()
        self._healthy = True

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

            detections.append(self._to_detection(record))
            self._cursor += 1

        return detections

    def _to_detection(self, record: ReplayRecord) -> Detection3D:
        return Detection3D(
            sensor_id=record.sensor_id or self._sensor_id,
            timestamp_utc=time.time(),
            label=record.label,
            confidence=record.confidence,
            x=record.x,
            y=record.y,
            z=record.z,
            covariance_m2=record.covariance_m2,
            covariance_3x3=record.covariance_3x3,
            metadata={
                "replay": True,
                "recorded_timestamp_utc": record.timestamp_utc,
                "sensor_type": self._sensor_type,
            },
        )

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
            # positions arrive in ENU already; the harness supplies the
            # extrinsics for the sensor that produced the recording
            position=(0.0, 0.0, 0.0),
            update_rate_hz=0.0,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy
