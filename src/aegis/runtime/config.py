"""System configuration for the Aegis runtime.

The configuration is a JSON document (``configs/runtime.json``) validated
into immutable dataclasses. JSON is used rather than YAML because the
offline pipeline already configures itself this way and it needs no extra
dependency.

The document describes the whole deployed system: the ENU origin, the
sensor mesh, the fleet, the protected airspace, the rules of engagement,
fusion tuning, controller limits, and the operator console. Nothing about
the fleet or the mesh is hard-coded in the runtime any more.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aegis.core.coordinates import EnuOrigin, GeoPosition
from aegis.core.pinhole import (
    DEFAULT_ONBOARD_INTRINSICS,
    PinholeIntrinsics,
)
from aegis.core.types import Capability, IffStatus
from aegis.engagement.roe import ROEConfig
from aegis.runtime.degradation import DegradationThresholds
from aegis.threat.airspace import AirspaceZone, ZoneType
from aegis.world_model.terrain import TerrainConfig


DEFAULT_RUNTIME_CONFIG_PATH = Path("configs/runtime.json")

SUPPORTED_SCHEMA_VERSIONS = (1,)

SENSOR_ADAPTERS = (
    "simulated_radar",
    "simulated_camera",
    "simulated_acoustic",
    "simulated_rf",
    "replay",
    "radar_feed",
    "udp_radar",
    "stereo_camera",
    "adsb_feed",
)

DRONE_ADAPTERS = ("aegis_native", "mavlink")

DRONE_ROLES = ("sentinel", "interceptor", "third_party")

CAPABILITY_NAMES = tuple(
    sorted(capability.name for capability in Capability)
)

# sensor_type -> adapter used when the document omits one
IMPLIED_SENSOR_ADAPTERS = {
    "radar": "simulated_radar",
    "camera": "simulated_camera",
    "acoustic": "simulated_acoustic",
    "rf": "simulated_rf",
}


# ---------------------------------------------------------------------------
# parsing helpers
# ---------------------------------------------------------------------------


def _fail(path: str, message: str) -> None:
    raise ValueError(f"{path}: {message}")


def _section(
    raw: dict[str, Any], key: str, path: str
) -> dict[str, Any]:
    value = raw.get(key, {})

    if not isinstance(value, dict):
        _fail(f"{path}.{key}", "must be an object")

    return value


def _text(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail(path, "must be a non-empty string")

    return value


def _number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(
        value, (int, float)
    ):
        _fail(path, "must be a number")

    return float(value)


def _integer(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(path, "must be an integer")

    return value


def _vector(value: Any, path: str, length: int) -> tuple:
    if not isinstance(value, (list, tuple)) or len(value) != length:
        _fail(path, f"must be a list of {length} numbers")

    return tuple(
        _number(item, f"{path}[{index}]")
        for index, item in enumerate(value)
    )


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(path, "must be true or false")

    return value


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SensorConfig:
    """One sensor in the mesh."""

    sensor_id: str
    sensor_type: str
    mount: str
    position: tuple[float, float, float]
    adapter: str
    update_rate_hz: float = 10.0
    orientation: tuple[float, float, float] | None = None
    look_at: tuple[float, float, float] | None = None
    intrinsics: tuple[float, float, float, float] | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DroneConfig:
    """One vehicle in the fleet."""

    drone_id: str
    asset_id: str
    role: str
    adapter: str = "aegis_native"
    capabilities: tuple[str, ...] = ()
    home_position: tuple[float, float, float] = (0.0, 0.0, 0.0)
    iff_status: str = IffStatus.FRIENDLY_AEGIS.value
    iff_secret: str | None = None
    # Optional per-vehicle guidance overrides. ``None`` means use the
    # fleet-level ControllerConfig default.
    speed_mps: float | None = None
    climb_rate_mps: float | None = None
    handoff_range_m: float | None = None
    nav_gain: float | None = None
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def max_speed_mps(self) -> float | None:
        return self.speed_mps

    @property
    def max_climb_mps(self) -> float | None:
        return self.climb_rate_mps


@dataclass(frozen=True)
class OnboardCameraConfig:
    """One onboard camera bound to a vehicle in the fleet."""

    drone_id: str
    source: str
    model_path: str = "yolo11n.pt"
    intrinsics: PinholeIntrinsics = field(
        default_factory=lambda: DEFAULT_ONBOARD_INTRINSICS
    )
    min_confidence: float = 0.45
    max_age_s: float = 0.3
    detector: str = "ultralytics"
    rate_hz: float = 20.0
    mount_pitch_deg: float = 0.0


@dataclass(frozen=True)
class FusionConfig:
    """Track-filter tuning."""

    gate_threshold: float = 100.0
    confirmation_count: int = 3
    process_noise: float = 1.0
    measurement_noise_m: float = 8.0
    coast_cycles: int = 10
    deletion_cycles: int = 30


@dataclass(frozen=True)
class ControllerConfig:
    """Fleet controller limits."""

    interceptor_speed_mps: float = 28.0
    engagement_range_m: float = 12.0
    handoff_range_m: float = 50.0


@dataclass(frozen=True)
class ConsoleConfig:
    """Operator console binding."""

    host: str = "127.0.0.1"
    port: int = 8000
    token_env: str = "AEGIS_CONSOLE_TOKEN"


@dataclass(frozen=True)
class SystemConfig:
    """Complete, validated Aegis system configuration."""

    schema_version: int = 1

    # Optional human-readable site identifier. The multi-site registry
    # owns routing; this lets a loaded configuration carry the same name.
    site_id: str | None = None

    enu_origin: EnuOrigin = field(
        default_factory=lambda: EnuOrigin(
            geo=GeoPosition(lat=0.0, lon=0.0, alt=0.0)
        )
    )

    sensors: tuple[SensorConfig, ...] = ()
    drones: tuple[DroneConfig, ...] = ()
    geofences: tuple[AirspaceZone, ...] = ()

    # Optional per-drone camera perception pipelines. Absent means no
    # onboard camera is bound; existing configurations remain valid.
    onboard_cameras: dict[str, OnboardCameraConfig] = field(
        default_factory=dict
    )

    # The volume friendly vehicles are authorised to fly in. Absent means
    # the failsafe containment check is disabled.
    operating_volume: AirspaceZone | None = None

    engagement: ROEConfig = field(default_factory=ROEConfig)
    degradation: DegradationThresholds = field(
        default_factory=DegradationThresholds
    )
    terrain: TerrainConfig | None = None
    fusion: FusionConfig = field(default_factory=FusionConfig)
    controllers: ControllerConfig = field(
        default_factory=ControllerConfig
    )
    console: ConsoleConfig = field(default_factory=ConsoleConfig)

    # rates
    fusion_rate_hz: float = 10.0
    telemetry_rate_hz: float = 5.0
    health_check_interval_s: float = 5.0

    # a single unresponsive sensor must not stall the fusion cycle
    sensor_poll_timeout_s: float = 0.5

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    @classmethod
    def from_file(
        cls,
        path: Path = DEFAULT_RUNTIME_CONFIG_PATH,
    ) -> "SystemConfig":
        """Load and validate a runtime configuration document."""

        config_path = Path(path)

        if not config_path.is_file():
            raise FileNotFoundError(
                f"Runtime configuration not found: {config_path}"
            )

        try:
            with config_path.open(
                mode="r", encoding="utf-8"
            ) as config_file:
                raw = json.load(config_file)

        except json.JSONDecodeError as error:
            raise ValueError(
                f"Invalid runtime configuration JSON: {error}"
            ) from error

        if not isinstance(raw, dict):
            raise ValueError(
                "Invalid runtime configuration: the root value "
                "must be an object"
            )

        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SystemConfig":
        """Construct and validate configuration data."""

        schema_version = _integer(
            raw.get("schema_version", 1),
            "schema_version",
        )

        if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(
                f"schema_version: {schema_version} is not supported. "
                f"Supported: {list(SUPPORTED_SCHEMA_VERSIONS)}"
            )

        rates = _section(raw, "rates", "<root>")

        sensor_entries = raw.get("sensors")

        if not isinstance(sensor_entries, list) or not sensor_entries:
            _fail("sensors", "must be a non-empty list")

        drone_entries = raw.get("fleet")

        if not isinstance(drone_entries, list) or not drone_entries:
            _fail("fleet", "must be a non-empty list")

        zone_entries = raw.get("geofences", [])

        if not isinstance(zone_entries, list):
            _fail("geofences", "must be a list")

        config = cls(
            schema_version=schema_version,
            site_id=(
                None
                if raw.get("site_id") is None
                else _text(raw.get("site_id"), "site_id")
            ),
            enu_origin=_parse_origin(raw.get("origin", {})),
            sensors=tuple(
                _parse_sensor(entry, f"sensors[{index}]")
                for index, entry in enumerate(sensor_entries)
            ),
            drones=tuple(
                _parse_drone(entry, f"fleet[{index}]")
                for index, entry in enumerate(drone_entries)
            ),
            onboard_cameras=_parse_onboard_cameras(
                raw.get("onboard_cameras")
            ),
            geofences=tuple(
                _parse_zone(entry, f"geofences[{index}]")
                for index, entry in enumerate(zone_entries)
            ),
            operating_volume=_parse_operating_volume(
                raw.get("operating_volume")
            ),
            engagement=_parse_engagement(
                _section(raw, "engagement", "<root>")
            ),
            degradation=_parse_degradation(
                _section(raw, "degradation", "<root>")
            ),
            terrain=_parse_terrain(raw.get("terrain")),
            fusion=_parse_fusion(
                _section(raw, "fusion", "<root>")
            ),
            controllers=_parse_controllers(
                _section(raw, "controllers", "<root>")
            ),
            console=_parse_console(
                _section(raw, "console", "<root>")
            ),
            fusion_rate_hz=_number(
                rates.get("fusion_rate_hz", 10.0),
                "rates.fusion_rate_hz",
            ),
            telemetry_rate_hz=_number(
                rates.get("telemetry_rate_hz", 5.0),
                "rates.telemetry_rate_hz",
            ),
            health_check_interval_s=_number(
                rates.get("health_check_interval_s", 5.0),
                "rates.health_check_interval_s",
            ),
            sensor_poll_timeout_s=_number(
                rates.get("sensor_poll_timeout_s", 0.5),
                "rates.sensor_poll_timeout_s",
            ),
        )

        config.validate()
        return config

    @classmethod
    def default(cls) -> "SystemConfig":
        """Return a minimal configuration suitable for testing."""

        return cls(
            sensors=(
                SensorConfig(
                    sensor_id="radar_ground_01",
                    sensor_type="radar",
                    mount="ground",
                    position=(0.0, 0.0, 5.0),
                    adapter="simulated_radar",
                    update_rate_hz=10.0,
                ),
                SensorConfig(
                    sensor_id="camera_ground_01",
                    sensor_type="camera",
                    mount="ground",
                    position=(10.0, 0.0, 5.0),
                    adapter="simulated_camera",
                    update_rate_hz=30.0,
                    look_at=(400.0, 240.0, 85.0),
                    intrinsics=(1200.0, 1200.0, 960.0, 540.0),
                ),
            ),
            drones=(
                DroneConfig(
                    drone_id="sentinel_01",
                    asset_id="S-001",
                    role="sentinel",
                    capabilities=(
                        "EO_CAMERA",
                        "IR_CAMERA",
                        "RF_DETECTOR",
                        "ENCRYPTED_LINK",
                        "IFF_BEACON",
                    ),
                    home_position=(50.0, 0.0, 0.0),
                ),
                DroneConfig(
                    drone_id="interceptor_01",
                    asset_id="I-001",
                    role="interceptor",
                    capabilities=(
                        "EO_CAMERA",
                        "IR_CAMERA",
                        "RF_JAMMER",
                        "NET_LAUNCHER",
                        "KINETIC",
                        "ENCRYPTED_LINK",
                        "IFF_BEACON",
                    ),
                    home_position=(100.0, 0.0, 0.0),
                ),
            ),
            geofences=(
                AirspaceZone(
                    name="engagement_zone",
                    zone_type=ZoneType.ENGAGEMENT,
                    vertices=[
                        (-500.0, -500.0),
                        (500.0, -500.0),
                        (500.0, 500.0),
                        (-500.0, 500.0),
                    ],
                ),
            ),
        )

    # ------------------------------------------------------------------
    # validation
    # ------------------------------------------------------------------

    def validate(self) -> None:
        """Reject configurations the runtime cannot honour."""

        if not self.sensors:
            _fail("sensors", "at least one sensor is required")

        if not self.drones:
            _fail("fleet", "at least one vehicle is required")

        sensor_ids = [sensor.sensor_id for sensor in self.sensors]

        if len(set(sensor_ids)) != len(sensor_ids):
            _fail("sensors", "sensor_id values must be unique")

        drone_ids = [drone.drone_id for drone in self.drones]

        if len(set(drone_ids)) != len(drone_ids):
            _fail("fleet", "drone_id values must be unique")

        for drone_id in self.onboard_cameras:
            if drone_id not in drone_ids:
                _fail(
                    f"onboard_cameras.{drone_id}",
                    "must reference a vehicle in fleet",
                )

        for name, value in (
            ("fusion_rate_hz", self.fusion_rate_hz),
            ("telemetry_rate_hz", self.telemetry_rate_hz),
            ("health_check_interval_s", self.health_check_interval_s),
            ("sensor_poll_timeout_s", self.sensor_poll_timeout_s),
        ):
            if value <= 0:
                _fail(f"rates.{name}", "must be positive")

        if self.fusion.gate_threshold <= 0:
            _fail("fusion.gate_threshold", "must be positive")

        if self.fusion.confirmation_count < 1:
            _fail(
                "fusion.confirmation_count",
                "must be at least 1",
            )

        if self.fusion.measurement_noise_m <= 0:
            _fail("fusion.measurement_noise_m", "must be positive")

        if self.controllers.interceptor_speed_mps <= 0:
            _fail(
                "controllers.interceptor_speed_mps",
                "must be positive",
            )

        if self.controllers.engagement_range_m <= 0:
            _fail(
                "controllers.engagement_range_m",
                "must be positive",
            )

        if self.controllers.handoff_range_m < 0:
            _fail(
                "controllers.handoff_range_m",
                "must be zero or more",
            )

        if (
            0.0 < self.controllers.handoff_range_m
            <= self.controllers.engagement_range_m
        ):
            _fail(
                "controllers.handoff_range_m",
                "must be zero or greater than engagement_range_m",
            )

        for drone in self.drones:
            if drone.handoff_range_m is None:
                continue

            if drone.handoff_range_m < 0:
                _fail(
                    f"fleet[{drone.drone_id}].handoff_range_m",
                    "must be zero or more",
                )

            if (
                0.0 < drone.handoff_range_m
                <= self.controllers.engagement_range_m
            ):
                _fail(
                    f"fleet[{drone.drone_id}].handoff_range_m",
                    "must be zero or greater than "
                    "engagement_range_m",
                )

        if not 0.0 <= self.engagement.min_threat_for_engagement <= 1.0:
            _fail(
                "engagement.min_threat_for_engagement",
                "must be between 0 and 1",
            )

        if self.engagement.max_simultaneous_engagements < 1:
            _fail(
                "engagement.max_simultaneous_engagements",
                "must be at least 1",
            )

        if self.engagement.human_response_timeout_s <= 0:
            _fail(
                "engagement.human_response_timeout_s",
                "must be positive",
            )

        for name, value in (
            (
                "minimum_sensors_for_engagement",
                self.degradation.minimum_sensors_for_engagement,
            ),
            (
                "minimum_sensors_for_designation",
                self.degradation.minimum_sensors_for_designation,
            ),
            (
                "minimum_sensors_for_tasking",
                self.degradation.minimum_sensors_for_tasking,
            ),
        ):
            if value < 0:
                _fail(f"degradation.{name}", "must be zero or more")

        if self.degradation.sensor_grace_s < 0:
            _fail(
                "degradation.sensor_grace_s",
                "must be zero or more",
            )

        if not self.console.host.strip():
            _fail("console.host", "must be a non-empty string")

        if not 1 <= self.console.port <= 65535:
            _fail("console.port", "must be between 1 and 65535")


# ---------------------------------------------------------------------------
# section parsers
# ---------------------------------------------------------------------------


def _parse_origin(raw: Any) -> EnuOrigin:
    if not isinstance(raw, dict):
        _fail("origin", "must be an object")

    try:
        geo = GeoPosition(
            lat=_number(raw.get("lat", 0.0), "origin.lat"),
            lon=_number(raw.get("lon", 0.0), "origin.lon"),
            alt=_number(raw.get("alt", 0.0), "origin.alt"),
        )

    except ValueError as error:
        raise ValueError(f"origin: {error}") from error

    return EnuOrigin(geo=geo)


def _parse_sensor(raw: Any, path: str) -> SensorConfig:
    if not isinstance(raw, dict):
        _fail(path, "must be an object")

    sensor_type = _text(raw.get("sensor_type"), f"{path}.sensor_type")

    adapter = raw.get("adapter")

    if adapter is None:
        adapter = IMPLIED_SENSOR_ADAPTERS.get(sensor_type)

        if adapter is None:
            _fail(
                f"{path}.adapter",
                f"required for sensor_type {sensor_type!r}",
            )

    adapter = _text(adapter, f"{path}.adapter")

    if adapter not in SENSOR_ADAPTERS:
        _fail(
            f"{path}.adapter",
            f"{adapter!r} is not one of {list(SENSOR_ADAPTERS)}",
        )

    orientation = raw.get("orientation")
    look_at = raw.get("look_at")
    intrinsics = raw.get("intrinsics")

    params = raw.get("params", {})

    if not isinstance(params, dict):
        _fail(f"{path}.params", "must be an object")

    return SensorConfig(
        sensor_id=_text(raw.get("sensor_id"), f"{path}.sensor_id"),
        sensor_type=sensor_type,
        mount=_text(raw.get("mount"), f"{path}.mount"),
        adapter=adapter,
        position=_vector(
            raw.get("position"), f"{path}.position", 3
        ),
        update_rate_hz=_number(
            raw.get("update_rate_hz", 10.0),
            f"{path}.update_rate_hz",
        ),
        orientation=(
            None
            if orientation is None
            else _vector(orientation, f"{path}.orientation", 3)
        ),
        look_at=(
            None
            if look_at is None
            else _vector(look_at, f"{path}.look_at", 3)
        ),
        intrinsics=(
            None
            if intrinsics is None
            else _vector(intrinsics, f"{path}.intrinsics", 4)
        ),
        params=params,
    )


def _parse_drone(raw: Any, path: str) -> DroneConfig:
    if not isinstance(raw, dict):
        _fail(path, "must be an object")

    role = _text(raw.get("role"), f"{path}.role")

    if role not in DRONE_ROLES:
        _fail(
            f"{path}.role",
            f"{role!r} is not one of {list(DRONE_ROLES)}",
        )

    adapter = _text(
        raw.get("adapter", "aegis_native"),
        f"{path}.adapter",
    )

    if adapter not in DRONE_ADAPTERS:
        _fail(
            f"{path}.adapter",
            f"{adapter!r} is not one of {list(DRONE_ADAPTERS)}",
        )

    capabilities = raw.get("capabilities", [])

    if not isinstance(capabilities, list):
        _fail(f"{path}.capabilities", "must be a list")

    for index, capability in enumerate(capabilities):
        if capability not in CAPABILITY_NAMES:
            _fail(
                f"{path}.capabilities[{index}]",
                f"{capability!r} is not a known capability",
            )

    iff = raw.get("iff", {})

    if not isinstance(iff, dict):
        _fail(f"{path}.iff", "must be an object")

    iff_status = iff.get("status", IffStatus.FRIENDLY_AEGIS.value)

    if iff_status not in {
        status.value for status in IffStatus
    }:
        _fail(
            f"{path}.iff.status",
            f"{iff_status!r} is not a known IFF status",
        )

    params = raw.get("params", {})

    if not isinstance(params, dict):
        _fail(f"{path}.params", "must be an object")

    def optional_number(key, aliases=()):
        value = raw.get(key)

        if value is None:
            for alias in aliases:
                value = raw.get(alias)
                if value is not None:
                    break

        if value is None:
            value = params.get(key)

            if value is None:
                for alias in aliases:
                    value = params.get(alias)
                    if value is not None:
                        break

        if value is None:
            return None

        return _number(value, f"{path}.{key}")

    speed_mps = optional_number(
        "speed_mps", ("max_speed_mps",)
    )
    climb_rate_mps = optional_number(
        "climb_rate_mps", ("max_climb_mps",)
    )
    handoff_range_m = optional_number("handoff_range_m")
    nav_gain = optional_number("nav_gain")

    for field_name, value in (
        ("speed_mps", speed_mps),
        ("climb_rate_mps", climb_rate_mps),
        ("nav_gain", nav_gain),
    ):
        if value is not None and value <= 0.0:
            _fail(
                f"{path}.{field_name}",
                "must be positive",
            )

    if handoff_range_m is not None and handoff_range_m < 0.0:
        _fail(
            f"{path}.handoff_range_m",
            "must be zero or more",
        )

    normalized_params = dict(params)

    for field_name, value in (
        ("speed_mps", speed_mps),
        ("climb_rate_mps", climb_rate_mps),
        ("handoff_range_m", handoff_range_m),
        ("nav_gain", nav_gain),
    ):
        if value is not None:
            normalized_params.setdefault(field_name, value)

    return DroneConfig(
        drone_id=_text(raw.get("drone_id"), f"{path}.drone_id"),
        asset_id=_text(raw.get("asset_id"), f"{path}.asset_id"),
        role=role,
        adapter=adapter,
        capabilities=tuple(capabilities),
        home_position=_vector(
            raw.get("home", [0.0, 0.0, 0.0]),
            f"{path}.home",
            3,
        ),
        iff_status=iff_status,
        iff_secret=iff.get("secret"),
        speed_mps=speed_mps,
        climb_rate_mps=climb_rate_mps,
        handoff_range_m=handoff_range_m,
        nav_gain=nav_gain,
        params=normalized_params,
    )


def _parse_onboard_cameras(
    raw: Any,
) -> dict[str, OnboardCameraConfig]:
    if raw is None:
        return {}

    if not isinstance(raw, dict):
        _fail("onboard_cameras", "must be an object")

    cameras: dict[str, OnboardCameraConfig] = {}

    for drone_id, entry in raw.items():
        path = f"onboard_cameras.{drone_id}"

        if not isinstance(drone_id, str) or not drone_id.strip():
            _fail(path, "drone id must be a non-empty string")

        if not isinstance(entry, dict):
            _fail(path, "must be an object")

        source = entry.get("source")

        if isinstance(source, bool) or not isinstance(
            source, (str, int)
        ):
            _fail(
                f"{path}.source",
                "must be a non-empty string or an integer index",
            )

        if isinstance(source, str) and not source.strip():
            _fail(f"{path}.source", "must be a non-empty string")

        raw_intrinsics = entry.get("intrinsics")

        if raw_intrinsics is None:
            intrinsics = DEFAULT_ONBOARD_INTRINSICS
        elif not isinstance(raw_intrinsics, dict):
            _fail(f"{path}.intrinsics", "must be an object")
        else:
            try:
                intrinsics = PinholeIntrinsics(
                    fx=_number(
                        raw_intrinsics.get("fx"),
                        f"{path}.intrinsics.fx",
                    ),
                    fy=_number(
                        raw_intrinsics.get("fy"),
                        f"{path}.intrinsics.fy",
                    ),
                    cx=_number(
                        raw_intrinsics.get("cx"),
                        f"{path}.intrinsics.cx",
                    ),
                    cy=_number(
                        raw_intrinsics.get("cy"),
                        f"{path}.intrinsics.cy",
                    ),
                )
            except ValueError as error:
                raise ValueError(
                    f"{path}.intrinsics: {error}"
                ) from error

        min_confidence = _number(
            entry.get("min_confidence", 0.45),
            f"{path}.min_confidence",
        )

        if not 0.0 <= min_confidence <= 1.0:
            _fail(
                f"{path}.min_confidence",
                "must be between 0 and 1",
            )

        max_age_s = _number(
            entry.get("max_age_s", 0.3),
            f"{path}.max_age_s",
        )

        if max_age_s <= 0.0:
            _fail(f"{path}.max_age_s", "must be positive")

        camera_rate_hz = _number(
            entry.get(
                "rate_hz",
                entry.get("camera_rate_hz", 20.0),
            ),
            f"{path}.rate_hz",
        )

        if camera_rate_hz <= 0.0:
            _fail(f"{path}.rate_hz", "must be positive")

        mount_pitch_deg = _number(
            entry.get(
                "mount_pitch_deg",
                entry.get("mount_pitch", 0.0),
            ),
            f"{path}.mount_pitch_deg",
        )

        if not -180.0 <= mount_pitch_deg <= 180.0:
            _fail(
                f"{path}.mount_pitch_deg",
                "must be between -180 and 180 degrees",
            )

        cameras[drone_id] = OnboardCameraConfig(
            drone_id=drone_id,
            source=str(source),
            model_path=_text(
                entry.get("model_path", "yolo11n.pt"),
                f"{path}.model_path",
            ),
            intrinsics=intrinsics,
            min_confidence=min_confidence,
            max_age_s=max_age_s,
            detector=_text(
                entry.get("detector", "ultralytics"),
                f"{path}.detector",
            ),
            rate_hz=camera_rate_hz,
            mount_pitch_deg=mount_pitch_deg,
        )

    return cameras


def _parse_zone(
    raw: Any,
    path: str,
    force_type: ZoneType | None = None,
) -> AirspaceZone:
    if not isinstance(raw, dict):
        _fail(path, "must be an object")

    if force_type is not None:
        parsed_type = force_type

    else:
        zone_type = raw.get("zone_type")

        if zone_type == ZoneType.OPERATING.value:
            _fail(
                f"{path}.zone_type",
                "'operating' belongs in the operating_volume "
                "section, not in geofences",
            )

        try:
            parsed_type = ZoneType(zone_type)

        except ValueError as error:
            valid = [zone.value for zone in ZoneType]
            raise ValueError(
                f"{path}.zone_type: {zone_type!r} is not one of {valid}"
            ) from error

    vertices = raw.get("vertices")

    if not isinstance(vertices, list):
        _fail(f"{path}.vertices", "must be a list")

    if len(vertices) < 3:
        _fail(f"{path}.vertices", "must have at least 3 points")

    return AirspaceZone(
        name=_text(raw.get("name"), f"{path}.name"),
        zone_type=parsed_type,
        vertices=[
            _vector(vertex, f"{path}.vertices[{index}]", 2)
            for index, vertex in enumerate(vertices)
        ],
        min_altitude_m=_number(
            raw.get("min_altitude_m", 0.0),
            f"{path}.min_altitude_m",
        ),
        max_altitude_m=_number(
            raw.get("max_altitude_m", float("inf")),
            f"{path}.max_altitude_m",
        ),
        allow_designation=_boolean(
            raw.get("allow_designation", True),
            f"{path}.allow_designation",
        ),
    )


def _parse_operating_volume(raw: Any) -> AirspaceZone | None:
    """Parse the volume friendly vehicles must stay inside."""

    if raw is None:
        return None

    return _parse_zone(
        raw,
        "operating_volume",
        force_type=ZoneType.OPERATING,
    )


def _parse_engagement(raw: dict[str, Any]) -> ROEConfig:
    defaults = ROEConfig()

    return ROEConfig(
        require_human_confirmation=_boolean(
            raw.get(
                "require_human_confirmation",
                defaults.require_human_confirmation,
            ),
            "engagement.require_human_confirmation",
        ),
        human_response_timeout_s=_number(
            raw.get(
                "human_response_timeout_s",
                defaults.human_response_timeout_s,
            ),
            "engagement.human_response_timeout_s",
        ),
        max_simultaneous_engagements=_integer(
            raw.get(
                "max_simultaneous_engagements",
                defaults.max_simultaneous_engagements,
            ),
            "engagement.max_simultaneous_engagements",
        ),
        engagement_zones_only=_boolean(
            raw.get(
                "engagement_zones_only",
                defaults.engagement_zones_only,
            ),
            "engagement.engagement_zones_only",
        ),
        altitude_ceiling_kinetic_m=_number(
            raw.get(
                "altitude_ceiling_kinetic_m",
                defaults.altitude_ceiling_kinetic_m,
            ),
            "engagement.altitude_ceiling_kinetic_m",
        ),
        auto_escalate_on_timeout=_boolean(
            raw.get(
                "auto_escalate_on_timeout",
                defaults.auto_escalate_on_timeout,
            ),
            "engagement.auto_escalate_on_timeout",
        ),
        min_threat_for_engagement=_number(
            raw.get(
                "min_threat_for_engagement",
                defaults.min_threat_for_engagement,
            ),
            "engagement.min_threat_for_engagement",
        ),
        allow_kinetic_autonomous=_boolean(
            raw.get(
                "allow_kinetic_autonomous",
                defaults.allow_kinetic_autonomous,
            ),
            "engagement.allow_kinetic_autonomous",
        ),
    )


def _parse_terrain(raw: Any) -> TerrainConfig | None:
    """Parse the optional terrain block."""

    if raw is None:
        return None

    if not isinstance(raw, dict):
        _fail("terrain", "must be an object")

    path = raw.get("path")

    if not isinstance(path, str) or not path.strip():
        _fail("terrain.path", "must be a non-empty string")

    margin = _number(
        raw.get("safety_margin_m", 30.0),
        "terrain.safety_margin_m",
    )

    if margin < 0.0:
        _fail("terrain.safety_margin_m", "must be zero or more")

    return TerrainConfig(path=path, safety_margin_m=margin)


def _parse_degradation(
    raw: dict[str, Any],
) -> DegradationThresholds:
    defaults = DegradationThresholds()

    return DegradationThresholds(
        minimum_sensors_for_engagement=_integer(
            raw.get(
                "minimum_sensors_for_engagement",
                defaults.minimum_sensors_for_engagement,
            ),
            "degradation.minimum_sensors_for_engagement",
        ),
        minimum_sensors_for_designation=_integer(
            raw.get(
                "minimum_sensors_for_designation",
                defaults.minimum_sensors_for_designation,
            ),
            "degradation.minimum_sensors_for_designation",
        ),
        minimum_sensors_for_tasking=_integer(
            raw.get(
                "minimum_sensors_for_tasking",
                defaults.minimum_sensors_for_tasking,
            ),
            "degradation.minimum_sensors_for_tasking",
        ),
        sensor_grace_s=_number(
            raw.get(
                "sensor_grace_s", defaults.sensor_grace_s
            ),
            "degradation.sensor_grace_s",
        ),
    )


def _parse_fusion(raw: dict[str, Any]) -> FusionConfig:
    defaults = FusionConfig()

    return FusionConfig(
        gate_threshold=_number(
            raw.get("gate_threshold", defaults.gate_threshold),
            "fusion.gate_threshold",
        ),
        confirmation_count=_integer(
            raw.get(
                "confirmation_count", defaults.confirmation_count
            ),
            "fusion.confirmation_count",
        ),
        process_noise=_number(
            raw.get("process_noise", defaults.process_noise),
            "fusion.process_noise",
        ),
        measurement_noise_m=_number(
            raw.get(
                "measurement_noise_m",
                defaults.measurement_noise_m,
            ),
            "fusion.measurement_noise_m",
        ),
        coast_cycles=_integer(
            raw.get("coast_cycles", defaults.coast_cycles),
            "fusion.coast_cycles",
        ),
        deletion_cycles=_integer(
            raw.get("deletion_cycles", defaults.deletion_cycles),
            "fusion.deletion_cycles",
        ),
    )


def _parse_controllers(
    raw: dict[str, Any],
) -> ControllerConfig:
    defaults = ControllerConfig()

    return ControllerConfig(
        interceptor_speed_mps=_number(
            raw.get(
                "interceptor_speed_mps",
                defaults.interceptor_speed_mps,
            ),
            "controllers.interceptor_speed_mps",
        ),
        engagement_range_m=_number(
            raw.get(
                "engagement_range_m",
                defaults.engagement_range_m,
            ),
            "controllers.engagement_range_m",
        ),
        handoff_range_m=_number(
            raw.get(
                "handoff_range_m",
                defaults.handoff_range_m,
            ),
            "controllers.handoff_range_m",
        ),
    )


def _parse_console(raw: dict[str, Any]) -> ConsoleConfig:
    defaults = ConsoleConfig()

    return ConsoleConfig(
        host=_text(
            raw.get("host", defaults.host), "console.host"
        ),
        port=_integer(
            raw.get("port", defaults.port), "console.port"
        ),
        token_env=_text(
            raw.get("token_env", defaults.token_env),
            "console.token_env",
        ),
    )


# ---------------------------------------------------------------------------
# convenience
# ---------------------------------------------------------------------------

_DEFAULT_CACHE: SystemConfig | None = None


def load_default_config() -> SystemConfig:
    """Load ``configs/runtime.json`` once and cache it.

    Aegis is expected to run from the repository root, matching how the
    offline pipeline resolves ``configs/pipeline.json``.
    """

    global _DEFAULT_CACHE

    if _DEFAULT_CACHE is None:
        _DEFAULT_CACHE = SystemConfig.from_file(
            DEFAULT_RUNTIME_CONFIG_PATH
        )

    return _DEFAULT_CACHE
