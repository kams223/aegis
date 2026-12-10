"""Two calibrated cameras, one position.

Each camera produces a bearing from a pixel and its calibration; the pair
is triangulated into a `Detection3D` that fusion can track. Nothing here
detects anything — a detector (YOLO, an ONNX model, a ROS node) supplies
pixel boxes or points, and this turns them into geometry.

The optical convention is the one the rest of Aegis uses: +x right, +y
down, +z forward, with focal lengths and principal point in pixels. A
rectified image is assumed; distortion is the calibration's problem, not
this module's.

A bearing is not a measurement of position, so no detection is emitted
until two cameras agree on where the object is.
"""

from __future__ import annotations

import json
import math
import socket
import time
from dataclasses import dataclass

from aegis.core.types import Detection3D, SensorInfo
from aegis.runtime.triangulation import (
    CameraBearing,
    triangulate,
    to_detection,
)
from aegis.sensors.base import SensorAdapter

Matrix3 = tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]


@dataclass(frozen=True)
class CameraCalibration:
    """One camera's intrinsics and pose in the shared ENU frame."""

    sensor_id: str
    fx_px: float
    fy_px: float
    cx_px: float
    cy_px: float
    rotation_optical_to_enu: Matrix3
    translation_m: tuple[float, float, float]
    sigma_rad: float = 0.003

    def bearing(
        self, u_px: float, v_px: float, timestamp_utc: float
    ) -> CameraBearing:
        """Pixel → unit direction in ENU."""

        if self.fx_px <= 0.0 or self.fy_px <= 0.0:
            raise ValueError("focal lengths must be positive")

        x_opt = (u_px - self.cx_px) / self.fx_px
        y_opt = (v_px - self.cy_px) / self.fy_px
        z_opt = 1.0

        length = math.sqrt(
            x_opt * x_opt + y_opt * y_opt + z_opt * z_opt
        )

        ray = (
            x_opt / length,
            y_opt / length,
            z_opt / length,
        )

        rotation = self.rotation_optical_to_enu

        direction = tuple(
            sum(rotation[row][column] * ray[column] for column in range(3))
            for row in range(3)
        )

        return CameraBearing(
            sensor_id=self.sensor_id,
            origin=self.translation_m,
            direction=direction,
            sigma_rad=self.sigma_rad,
            timestamp_utc=timestamp_utc,
        )


class _PixelSource:
    """A UDP socket carrying pixel detections from one camera."""

    def __init__(
        self, calibration: CameraCalibration, host: str, port: int
    ) -> None:
        self.calibration = calibration
        self.host = host
        self.port = port
        self.socket: socket.socket | None = None
        self.latest: CameraBearing | None = None
        self.dropped = 0

    def open(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        sock.bind((self.host, self.port))
        self.socket = sock

    def close(self) -> None:
        if self.socket is not None:
            self.socket.close()
            self.socket = None

    @property
    def bound_port(self) -> int:
        if self.socket is None:
            return self.port
        return int(self.socket.getsockname()[1])

    def drain(self) -> None:
        if self.socket is None:
            return

        while True:
            try:
                payload, _ = self.socket.recvfrom(65535)
            except BlockingIOError:
                return
            except OSError:
                return

            for record in _parse(payload):
                try:
                    self.latest = self.calibration.bearing(
                        float(record["u_px"]),
                        float(record["v_px"]),
                        float(record.get("timestamp_utc", time.time())),
                    )
                except (KeyError, TypeError, ValueError):
                    self.dropped += 1


class StereoCameraAdapter(SensorAdapter):
    """Emits triangulated detections from a pair of calibrated cameras."""

    def __init__(
        self,
        sensor_id: str,
        left: CameraCalibration,
        right: CameraCalibration,
        *,
        left_endpoint: tuple[str, int] = ("127.0.0.1", 14700),
        right_endpoint: tuple[str, int] = ("127.0.0.1", 14701),
        pairing_tolerance_s: float = 0.25,
        max_range_m: float = 3000.0,
        min_angle_deg: float = 5.0,
        mount: str = "ground",
    ) -> None:
        super().__init__(sensor_id, "camera", mount)

        self._left = _PixelSource(left, *left_endpoint)
        self._right = _PixelSource(right, *right_endpoint)
        self._tolerance = pairing_tolerance_s
        self._max_range_m = max_range_m
        self._min_angle_deg = min_angle_deg
        self._healthy = False

        self.outcomes: dict[str, int] = {"triangulated": 0, "refused": 0}
        self.last_refusal = ""

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        self._left.open()
        self._right.open()
        self._healthy = True

    async def close(self) -> None:
        self._left.close()
        self._right.close()
        self._healthy = False

    # ------------------------------------------------------------------
    # stream
    # ------------------------------------------------------------------

    async def poll(self) -> list[Detection3D]:
        if not self._healthy:
            return []

        self._left.drain()
        self._right.drain()

        left = self._left.latest
        right = self._right.latest

        if left is None or right is None:
            return []

        if abs(left.timestamp_utc - right.timestamp_utc) > self._tolerance:
            self.outcomes["refused"] += 1
            self.last_refusal = "bearings are too far apart in time"
            return []

        result = triangulate(
            left,
            right,
            min_angle_deg=self._min_angle_deg,
            max_range_m=self._max_range_m,
        )

        if not result.ok:
            self.outcomes["refused"] += 1
            self.last_refusal = result.reason
            return []

        detection = to_detection(
            result,
            sensor_id=self._sensor_id,
            timestamp_utc=0.5
            * (left.timestamp_utc + right.timestamp_utc),
            label="drone",
            confidence=0.5,
        )

        if detection is None:
            return []

        self.outcomes["triangulated"] += 1

        return [detection]

    # ------------------------------------------------------------------
    # metadata
    # ------------------------------------------------------------------

    @property
    def ports(self) -> tuple[int, int]:
        return (
            self._left.bound_port,
            self._right.bound_port,
        )

    def get_info(self) -> SensorInfo:
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type=self._sensor_type,
            mount=self._mount,
            position=self._left.calibration.translation_m,
            update_rate_hz=0.0,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


def _parse(payload: bytes) -> list[dict]:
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
