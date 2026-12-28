"""Build a runnable Aegis system from a validated configuration.

This module is the single composition root. It maps configuration
entries to concrete adapters and wires the data plane — sensors, fusion,
identification, threat assessment, fleet, controllers — so that adding a
vehicle or a sensor is a configuration change rather than a code change.

Policy wiring (rules of engagement, engagement callback) is deliberately
left to the caller: the simulator overrides the human-approval setting
from its autonomy mode, and a deployed service will do the same.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from aegis.core.pinhole import PinholeIntrinsics
from aegis.core.types import Capability, DroneRole, IffStatus
from aegis.engagement.countermeasures import CountermeasureSelector
from aegis.engagement.manager import EngagementManager
from aegis.engagement.roe import ROEConfig
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.adapters.mavlink import MAVLinkDrone
from aegis.fleet.authority import AuthorityGuard, AuthorityRegistry
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.fleet_manager import FleetManager
from aegis.fleet.interceptor_controller import InterceptorController
from aegis.fleet.sentinel_controller import SentinelController
from aegis.fleet.task_assigner import TaskAssigner
from aegis.fusion.engine import FusionEngine
from aegis.fusion.track_manager import TrackManager
from aegis.fusion.transforms import SensorExtrinsics
from aegis.iff.classifier import IffClassifier
from aegis.iff.registry import FriendlyRegistry
from aegis.perception import detector as detector_module
from aegis.perception.detector import build_detector
from aegis.perception.onboard_camera import OnboardCameraPipeline
from aegis.runtime.config import DroneConfig, SensorConfig, SystemConfig
from aegis.sensors.base import SensorAdapter
from aegis.sensors.ground.acoustic import SimulatedAcousticArray
from aegis.sensors.ground.camera import SimulatedGroundCamera
from aegis.sensors.ground.radar import SimulatedGroundRadar
from aegis.sensors.ground.rf_monitor import SimulatedGroundRFMonitor
from aegis.sensors.radar_feed import (
    DEFAULT_PROJECTED_COVARIANCE,
    DEFAULT_SENSOR_VARIANCE,
    IDENTITY_3,
    RadarFeedAdapter,
)
from aegis.sensors.replay import ReplayAdapter
from aegis.sensors.adsb_feed import AdsbFeedAdapter
from aegis.sensors.stereo_camera import (
    CameraCalibration,
    StereoCameraAdapter,
)
from aegis.sensors.udp_radar import (
    DEFAULT_PROJECTED_COVARIANCE as UDP_PROJECTED_COVARIANCE,
    DEFAULT_SENSOR_VARIANCE as UDP_SENSOR_VARIANCE,
    UdpRadarAdapter,
)
from aegis.threat.airspace import AirspaceMonitor
from aegis.threat.scorer import ThreatScorer


ROLE_TO_DRONE_ROLE = {
    "sentinel": DroneRole.SENTINEL,
    "interceptor": DroneRole.INTERCEPTOR,
    "third_party": DroneRole.THIRD_PARTY,
}

logger = logging.getLogger(__name__)

_DEFAULT_BUILD_DETECTOR = build_detector


def _resolve_detector_factory():
    """Honour test/production patches to either detector-factory import."""

    if build_detector is not _DEFAULT_BUILD_DETECTOR:
        return build_detector

    return detector_module.build_detector


@dataclass
class SystemComponents:
    """The wired data plane of one Aegis system."""

    config: SystemConfig

    registry: FriendlyRegistry
    iff: IffClassifier
    track_manager: TrackManager
    fusion: FusionEngine
    airspace: AirspaceMonitor
    scorer: ThreatScorer

    fleet: FleetManager
    authority: AuthorityRegistry
    drones: dict[str, DroneInterface] = field(default_factory=dict)
    drone_configs: dict[str, DroneConfig] = field(
        default_factory=dict
    )

    sensors: list[SensorAdapter] = field(default_factory=list)
    sensor_configs: dict[str, SensorConfig] = field(
        default_factory=dict
    )

    sentinel_controller: SentinelController | None = None
    interceptor_controller: InterceptorController | None = None
    onboard_cameras: dict[str, OnboardCameraPipeline] = field(
        default_factory=dict
    )

    engagements: EngagementManager | None = None
    assigner: TaskAssigner | None = None
    selector: CountermeasureSelector | None = None

    @property
    def roe(self) -> ROEConfig:
        return self.config.engagement

    @property
    def engagement_manager(self) -> EngagementManager | None:
        """Alias for ``engagements`` used by controller wiring."""

        return self.engagements

    @property
    def onboard_camera_pipelines(
        self,
    ) -> dict[str, OnboardCameraPipeline]:
        """Alias exposing the per-drone camera pipelines."""

        return self.onboard_cameras

    def drones_by_role(
        self, role: DroneRole
    ) -> list[DroneInterface]:
        return [
            drone
            for drone in self.drones.values()
            if drone.role is role
        ]


def build_extrinsics(spec: SensorConfig) -> SensorExtrinsics:
    """Build sensor geometry from configuration."""

    if spec.look_at is not None:
        return SensorExtrinsics.from_look_at(
            position=spec.position,
            target=spec.look_at,
        )

    yaw, pitch, roll = spec.orientation or (0.0, 0.0, 0.0)

    return SensorExtrinsics(
        position=spec.position,
        yaw_deg=yaw,
        pitch_deg=pitch,
        roll_deg=roll,
    )


def build_sensor(
    spec: SensorConfig,
    extrinsics: SensorExtrinsics,
    origin=None,
) -> SensorAdapter:
    """Instantiate the adapter named by a sensor entry."""

    params = spec.params

    if spec.adapter == "simulated_radar":
        return SimulatedGroundRadar(
            sensor_id=spec.sensor_id,
            extrinsics=extrinsics,
            max_range_m=float(params.get("max_range_m", 5000.0)),
            range_noise_m=float(params.get("range_noise_m", 5.0)),
            angle_noise_deg=float(
                params.get("angle_noise_deg", 0.5)
            ),
            update_rate_hz=spec.update_rate_hz,
            detection_probability=float(
                params.get("detection_probability", 0.95)
            ),
        )

    if spec.adapter == "simulated_camera":
        if spec.intrinsics is None:
            raise ValueError(
                f"sensor {spec.sensor_id!r}: the camera adapter "
                "requires intrinsics [fx, fy, cx, cy]"
            )

        fx, fy, cx, cy = spec.intrinsics

        return SimulatedGroundCamera(
            sensor_id=spec.sensor_id,
            extrinsics=extrinsics,
            intrinsics=PinholeIntrinsics(
                fx=fx, fy=fy, cx=cx, cy=cy
            ),
            image_width=int(params.get("image_width", 1920)),
            image_height=int(params.get("image_height", 1080)),
            pixel_noise=float(params.get("pixel_noise", 3.0)),
            update_rate_hz=spec.update_rate_hz,
        )

    if spec.adapter == "simulated_acoustic":
        return SimulatedAcousticArray(
            sensor_id=spec.sensor_id,
            extrinsics=extrinsics,
            bearing_noise_deg=float(
                params.get("bearing_noise_deg", 5.0)
            ),
            range_noise_pct=float(
                params.get("range_noise_pct", 0.3)
            ),
            max_range_m=float(params.get("max_range_m", 500.0)),
            update_rate_hz=spec.update_rate_hz,
        )

    if spec.adapter == "simulated_rf":
        return SimulatedGroundRFMonitor(
            sensor_id=spec.sensor_id,
            extrinsics=extrinsics,
            bearing_noise_deg=float(
                params.get("bearing_noise_deg", 2.0)
            ),
            update_rate_hz=spec.update_rate_hz,
        )

    if spec.adapter == "replay":
        recording = params.get("path")

        if not recording:
            raise ValueError(
                f"sensor {spec.sensor_id!r}: the replay adapter "
                "requires params.path"
            )

        return ReplayAdapter(
            sensor_id=spec.sensor_id,
            recording_path=Path(recording),
            sensor_type=spec.sensor_type,
            mount=spec.mount,
            speed=float(params.get("speed", 1.0)),
            loop=bool(params.get("loop", False)),
        )

    if spec.adapter == "radar_feed":
        feed = params.get("path")

        if not feed:
            raise ValueError(
                f"sensor {spec.sensor_id!r}: the radar_feed adapter "
                "requires params.path"
            )

        rotation = params.get("rotation")
        projected = params.get("projected_covariance")

        return RadarFeedAdapter(
            sensor_id=spec.sensor_id,
            feed_path=Path(feed),
            sensor_type=spec.sensor_type,
            mount=spec.mount,
            rotation=(
                IDENTITY_3
                if rotation is None
                else tuple(
                    tuple(float(value) for value in row)
                    for row in rotation
                )
            ),
            translation_m=tuple(
                float(value)
                for value in params.get(
                    "translation_m", (0.0, 0.0, 0.0)
                )
            ),
            sensor_variance=tuple(
                float(value)
                for value in params.get(
                    "sensor_variance", DEFAULT_SENSOR_VARIANCE
                )
            ),
            projected_covariance=(
                DEFAULT_PROJECTED_COVARIANCE
                if projected is None
                else tuple(
                    tuple(float(value) for value in row)
                    for row in projected
                )
            ),
            frame_id=str(params.get("frame_id", "enu:site")),
            clock_domain=str(
                params.get("clock_domain", "aegis:run")
            ),
            speed=float(params.get("speed", 1.0)),
            loop=bool(params.get("loop", False)),
            max_age_seconds=params.get("max_age_seconds", 2.0),
        )

    if spec.adapter == "udp_radar":
        rotation = params.get("rotation")
        projected = params.get("projected_covariance")

        return UdpRadarAdapter(
            sensor_id=spec.sensor_id,
            host=str(params.get("host", "127.0.0.1")),
            port=int(params.get("port", 14600)),
            sensor_type=spec.sensor_type,
            mount=spec.mount,
            rotation=(
                IDENTITY_3
                if rotation is None
                else tuple(
                    tuple(float(value) for value in row)
                    for row in rotation
                )
            ),
            translation_m=tuple(
                float(value)
                for value in params.get(
                    "translation_m", (0.0, 0.0, 0.0)
                )
            ),
            sensor_variance=tuple(
                float(value)
                for value in params.get(
                    "sensor_variance", UDP_SENSOR_VARIANCE
                )
            ),
            projected_covariance=(
                UDP_PROJECTED_COVARIANCE
                if projected is None
                else tuple(
                    tuple(float(value) for value in row)
                    for row in projected
                )
            ),
            frame_id=str(params.get("frame_id", "enu:site")),
            clock_domain=str(
                params.get("clock_domain", "aegis:run")
            ),
            max_age_seconds=params.get("max_age_seconds", 2.0),
            max_range_m=float(params.get("max_range_m", 5000.0)),
        )

    if spec.adapter == "stereo_camera":
        left = params.get("left")
        right = params.get("right")

        if not left or not right:
            raise ValueError(
                f"sensor {spec.sensor_id!r}: stereo_camera needs "
                "params.left and params.right calibrations"
            )

        return StereoCameraAdapter(
            sensor_id=spec.sensor_id,
            left=_camera_calibration(left),
            right=_camera_calibration(right),
            left_endpoint=(
                str(left.get("host", "127.0.0.1")),
                int(left.get("port", 14700)),
            ),
            right_endpoint=(
                str(right.get("host", "127.0.0.1")),
                int(right.get("port", 14701)),
            ),
            pairing_tolerance_s=float(
                params.get("pairing_tolerance_s", 0.25)
            ),
            max_range_m=float(params.get("max_range_m", 3000.0)),
            min_angle_deg=float(params.get("min_angle_deg", 5.0)),
        )

    if spec.adapter == "adsb_feed":
        if origin is None:
            raise ValueError(
                f"sensor {spec.sensor_id!r}: adsb_feed needs the "
                "site origin to place contacts in ENU"
            )

        return AdsbFeedAdapter(
            sensor_id=spec.sensor_id,
            origin=origin,
            host=str(params.get("host", "127.0.0.1")),
            port=int(params.get("port", 30003)),
            protocol=str(params.get("protocol", "udp")),
            mount=spec.mount,
            max_range_m=float(params.get("max_range_m", 50_000.0)),
        )

    raise ValueError(
        f"sensor {spec.sensor_id!r}: unsupported adapter "
        f"{spec.adapter!r}"
    )


def build_drone(
    spec: DroneConfig,
    registry: FriendlyRegistry,
) -> DroneInterface:
    """Instantiate the adapter named by a fleet entry."""

    role = ROLE_TO_DRONE_ROLE[spec.role]

    capabilities = Capability.NONE

    for name in spec.capabilities:
        capabilities |= Capability[name]

    if spec.adapter == "mavlink":
        drone = MAVLinkDrone(
            drone_id=spec.drone_id,
            asset_id=spec.asset_id,
            role=role,
            capabilities=capabilities,
            connection=str(
                spec.params.get(
                    "connection", "udp:127.0.0.1:14540"
                )
            ),
            source_system=int(
                spec.params.get("source_system", 1)
            ),
            target_system=int(
                spec.params.get("target_system", 1)
            ),
            target_component=int(
                spec.params.get("target_component", 1)
            ),
            heartbeat_timeout_s=float(
                spec.params.get("heartbeat_timeout_s", 3.0)
            ),
            minimum_gps_fix=int(
                spec.params.get("minimum_gps_fix", 0)
            ),
            max_plausible_speed_mps=float(
                spec.params.get(
                    "max_plausible_speed_mps", 60.0
                )
            ),
        )

        registry.register(
            drone_id=spec.drone_id,
            asset_id=spec.asset_id,
            role=role,
            iff_status=IffStatus(spec.iff_status),
            shared_secret=spec.iff_secret,
        )

        return drone

    if spec.adapter != "aegis_native":
        raise ValueError(
            f"drone {spec.drone_id!r}: unsupported adapter "
            f"{spec.adapter!r}"
        )

    drone = AegisNativeDrone(
        drone_id=spec.drone_id,
        asset_id=spec.asset_id,
        role=role,
        capabilities=capabilities,
        home_x=spec.home_position[0],
        home_y=spec.home_position[1],
        home_z=spec.home_position[2],
        max_accel_mps2=float(
            spec.params.get("max_accel_mps2", 15.0)
        ),
        max_speed_mps=float(
            spec.speed_mps
            if spec.speed_mps is not None
            else spec.params.get(
                "max_speed_mps",
                spec.params.get("speed_mps", 25.0),
            )
        ),
        nav_gain=float(
            spec.nav_gain
            if spec.nav_gain is not None
            else spec.params.get("nav_gain", 4.0)
        ),
        max_climb_mps=float(
            # Native simulation default; site configs may override it.
            spec.climb_rate_mps
            if spec.climb_rate_mps is not None
            else spec.params.get(
                "max_climb_mps",
                spec.params.get("climb_rate_mps", 12.0),
            )
        ),
        max_descent_mps=float(
            spec.params.get("max_descent_mps", 6.0)
        ),
        wind_mps=tuple(
            float(value)
            for value in spec.params.get(
                "wind_mps", (0.0, 0.0, 0.0)
            )
        ),
        motor_time_constant_s=float(
            spec.params.get("motor_time_constant_s", 0.2)
        ),
        drag_coefficient=float(
            spec.params.get("drag_coefficient", 0.002)
        ),
        max_tilt_deg=float(
            spec.params.get("max_tilt_deg", 35.0)
        ),
        attitude_time_constant_s=float(
            spec.params.get("attitude_time_constant_s", 0.15)
        ),
        max_yaw_rate_dps=float(
            spec.params.get("max_yaw_rate_dps", 120.0)
        ),
        max_yaw_accel_dps2=float(
            spec.params.get("max_yaw_accel_dps2", 360.0)
        ),
        yaw_time_constant_s=float(
            spec.params.get("yaw_time_constant_s", 0.2)
        ),
    )

    registry.register(
        drone_id=spec.drone_id,
        asset_id=spec.asset_id,
        role=role,
        iff_status=IffStatus(spec.iff_status),
        shared_secret=spec.iff_secret,
    )

    return drone


def _build_onboard_cameras(
    config: SystemConfig,
) -> dict[str, OnboardCameraPipeline]:
    """Instantiate configured camera pipelines without opening devices."""

    if not config.onboard_cameras:
        return {}

    factory = _resolve_detector_factory()
    pipelines: dict[str, OnboardCameraPipeline] = {}

    for drone_id, camera in config.onboard_cameras.items():
        if camera.source.strip().lower() == "none":
            # The calibration entry is metadata for an external edge
            # process (the launcher passes it to the companion daemon);
            # this C2 process should not open or publish a camera.
            continue

        model_path = Path(camera.model_path)
        missing_local_model = (
            camera.detector == "ultralytics"
            and model_path.suffix.lower() in {".onnx", ".engine"}
            and not model_path.is_file()
        )

        if missing_local_model:
            # A checked-in site configuration may name an exported model
            # that is deliberately not committed. Keep the data plane
            # runnable and make the fallback visible in the logs.
            logger.warning(
                "onboard camera for %s: model %r not found; "
                "falling back to the stub detector",
                drone_id,
                camera.model_path,
            )
            detector = factory("stub")
        else:
            try:
                detector = factory(
                    camera.detector,
                    model=camera.model_path,
                    confidence=camera.min_confidence,
                )
            except Exception as error:
                if camera.detector != "ultralytics":
                    # A bad detector name should still be a loud
                    # configuration error rather than a silent stub.
                    raise

                # Keep the composition runnable in installations
                # without the optional model framework or when the
                # model cannot be loaded. The pipeline detects nothing
                # until a real detector is available.
                logger.warning(
                    "onboard camera for %s: detector %r unavailable "
                    "(%s); falling back to the stub detector",
                    drone_id,
                    camera.detector,
                    error,
                )
                detector = factory("stub")

        pipelines[drone_id] = OnboardCameraPipeline(
            detector,
            source=camera.source,
            intrinsics=camera.intrinsics,
            sensor_id=f"{drone_id}_gimbal",
            min_confidence=camera.min_confidence,
            max_age_s=camera.max_age_s,
            camera_rate_hz=camera.rate_hz,
            mount_pitch_deg=camera.mount_pitch_deg,
        )

    return pipelines


def build_system(config: SystemConfig) -> SystemComponents:
    """Wire the complete data plane from configuration."""

    config.validate()

    registry = FriendlyRegistry()
    iff = IffClassifier(registry)

    period = 1.0 / config.fusion_rate_hz

    track_manager = TrackManager(
        confirmation_count=config.fusion.confirmation_count,
        coast_cycles=config.fusion.coast_cycles,
        deletion_cycles=config.fusion.deletion_cycles,
        dt=period,
        process_noise=config.fusion.process_noise,
        measurement_noise_m=config.fusion.measurement_noise_m,
    )

    fusion = FusionEngine(
        track_manager=track_manager,
        iff_classifier=iff,
        dt=period,
        gate_threshold=config.fusion.gate_threshold,
    )

    airspace = AirspaceMonitor()

    for zone in config.geofences:
        airspace.add_zone(zone)

    scorer = ThreatScorer(airspace_monitor=airspace)

    sensors: list[SensorAdapter] = []
    sensor_configs: dict[str, SensorConfig] = {}

    for sensor_spec in config.sensors:
        extrinsics = build_extrinsics(sensor_spec)
        sensors.append(
            build_sensor(
                sensor_spec, extrinsics, origin=config.enu_origin
            )
        )
        sensor_configs[sensor_spec.sensor_id] = sensor_spec

    fleet = FleetManager()
    authority = AuthorityRegistry()
    drones: dict[str, DroneInterface] = {}
    drone_configs: dict[str, DroneConfig] = {}

    for drone_spec in config.drones:
        drone = build_drone(drone_spec, registry)

        # every vehicle starts SAFE and is wrapped so that no adapter can
        # be commanded without an explicit grant
        authority.register(
            drone_spec.drone_id, reason="configuration"
        )
        guarded = AuthorityGuard(drone, authority)

        fleet.register(guarded)
        drones[drone_spec.drone_id] = guarded
        drone_configs[drone_spec.drone_id] = drone_spec

    sentinel_controller = SentinelController(fleet)

    for drone_spec in config.drones:
        if drone_spec.role != "sentinel":
            continue

        sector = drone_spec.params.get("patrol_sector")

        if sector is None:
            continue

        sentinel_controller.define_patrol_sector(
            drone_spec.drone_id,
            float(sector[0]),
            float(sector[1]),
            float(sector[2]),
        )

    engagements = EngagementManager(fleet)

    interceptor_controller = InterceptorController(
        fleet,
        engagement_speed_mps=(
            config.controllers.interceptor_speed_mps
        ),
        engagement_range_m=(
            config.controllers.engagement_range_m
        ),
        handoff_range_m=config.controllers.handoff_range_m,
        handoff_ranges={
            drone.drone_id: drone.handoff_range_m
            for drone in config.drones
            if drone.role == "interceptor"
            and drone.handoff_range_m is not None
        },
        engagement_speeds={
            drone.drone_id: drone.speed_mps
            for drone in config.drones
            if drone.role == "interceptor"
            and drone.speed_mps is not None
        },
        authority=authority,
        engagement_manager=engagements,
    )

    onboard_cameras = _build_onboard_cameras(config)

    if onboard_cameras:
        sentinel_camera_ids = {
            drone_spec.drone_id
            for drone_spec in config.drones
            if drone_spec.role == "sentinel"
            and drone_spec.drone_id in onboard_cameras
        }

        if sentinel_camera_ids:
            sentinel_observers = {
                drone_id: onboard_cameras[
                    drone_id
                ].as_sentinel_observer(f"{drone_id}_gimbal")
                for drone_id in sentinel_camera_ids
            }

            async def sentinel_observer(
                drone_id, telemetry, track
            ):
                observer = sentinel_observers.get(drone_id)

                if observer is None:
                    return None

                return await observer(drone_id, telemetry, track)

            sentinel_controller.set_onboard_observer(
                sentinel_observer
            )

        # Native vehicles run the edge loop in-process; the exposed map
        # also lets an external MAVLink companion consume its pipeline.
        for drone_id, pipeline in onboard_cameras.items():
            drone = fleet.get(drone_id)
            bind = getattr(drone, "bind_onboard_camera", None)

            if callable(bind):
                bind(pipeline)

    return SystemComponents(
        config=config,
        registry=registry,
        iff=iff,
        track_manager=track_manager,
        fusion=fusion,
        airspace=airspace,
        scorer=scorer,
        fleet=fleet,
        authority=authority,
        drones=drones,
        drone_configs=drone_configs,
        sensors=sensors,
        sensor_configs=sensor_configs,
        sentinel_controller=sentinel_controller,
        interceptor_controller=interceptor_controller,
        onboard_cameras=onboard_cameras,
        engagements=engagements,
        assigner=TaskAssigner(fleet, authority),
        selector=CountermeasureSelector(),
    )

def _camera_calibration(raw) -> CameraCalibration:
    """Build one camera calibration from a JSON object."""

    rotation = raw.get("rotation")

    return CameraCalibration(
        sensor_id=str(raw.get("sensor_id", "camera")),
        fx_px=float(raw["fx_px"]),
        fy_px=float(raw["fy_px"]),
        cx_px=float(raw["cx_px"]),
        cy_px=float(raw["cy_px"]),
        rotation_optical_to_enu=(
            (
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
                (0.0, 0.0, 1.0),
            )
            if rotation is None
            else tuple(
                tuple(float(value) for value in row)
                for row in rotation
            )
        ),
        translation_m=tuple(
            float(value)
            for value in raw.get("translation_m", (0.0, 0.0, 0.0))
        ),
        sigma_rad=float(raw.get("sigma_rad", 0.003)),
    )
