"""Core types for the Aegis counter-drone system.

Defines the unified data structures shared across sensor fusion, fleet
management, threat assessment, and engagement layers.
"""

from dataclasses import dataclass, field
from enum import Enum, Flag, auto
from typing import Any


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class DroneRole(Enum):
    SENTINEL = "sentinel"
    INTERCEPTOR = "interceptor"
    THIRD_PARTY = "third_party"


class DroneState(Enum):
    IDLE = "idle"
    ARMING = "arming"
    TAKEOFF = "takeoff"
    PATROL = "patrol"
    INVESTIGATING = "investigating"
    TRACKING = "tracking"
    ENGAGING = "engaging"
    RETURNING = "returning"
    LANDING = "landing"
    DISARMED = "disarmed"
    ERROR = "error"


class TrackStatus(Enum):
    TENTATIVE = "tentative"
    CONFIRMED = "confirmed"
    COASTING = "coasting"
    DELETED = "deleted"


class IffStatus(Enum):
    FRIENDLY_AEGIS = "friendly_aegis"
    FRIENDLY_REGISTERED = "friendly_registered"
    NEUTRAL = "neutral"
    UNKNOWN = "unknown"
    HOSTILE = "hostile"


class ThreatLevel(Enum):
    NONE = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4


class Capability(Flag):
    NONE = 0
    EO_CAMERA = auto()
    IR_CAMERA = auto()
    RADAR = auto()
    RF_DETECTOR = auto()
    RF_JAMMER = auto()
    NET_LAUNCHER = auto()
    KINETIC = auto()
    GPS_DENIED_NAV = auto()
    ENCRYPTED_LINK = auto()
    IFF_BEACON = auto()
    LIDAR = auto()


class CountermeasureType(Enum):
    RF_JAM = "rf_jam"
    NET_CAPTURE = "net_capture"
    KINETIC = "kinetic"


class EngagementState(Enum):
    QUEUED = "queued"
    AWAITING_HUMAN = "awaiting_human"
    APPROVED = "approved"
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    FAILED = "failed"
    ABORTED = "aborted"
# ---------------------------------------------------------------------------
# Core data structures
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Detection3D:
    """A single detection in 3D world coordinates (from any sensor)."""

    sensor_id: str
    timestamp_utc: float
    label: str
    confidence: float  # 0.0 – 1.0

    # position in local ENU (metres)
    x: float
    y: float
    z: float

    # optional bounding-box dimensions (metres)
    width: float | None = None
    height: float | None = None
    depth: float | None = None

    # optional velocity from sensor (m/s)
    vx: float | None = None
    vy: float | None = None
    vz: float | None = None

    # sensor-specific metadata
    metadata: dict[str, Any] = field(default_factory=dict)

    # per-axis position variance in m², when the sensor can report it.
    # A radar localises to metres; an acoustic array to tens. Without
    # this, fusion has to assume one noise figure for the whole mesh.
    covariance_m2: tuple[float, float, float] | None = None

    # full 3x3 position covariance, when a validated transformation has
    # produced correlated errors. Takes precedence over covariance_m2.
    covariance_3x3: tuple[
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
    ] | None = None


@dataclass(slots=True, frozen=True)
class Velocity3D:
    """Velocity vector in local ENU, m/s."""

    vx: float
    vy: float
    vz: float

    @property
    def speed(self) -> float:
        return (self.vx**2 + self.vy**2 + self.vz**2) ** 0.5


@dataclass
class UnifiedTrack:
    """A fused, time-evolving track of one airborne object."""

    track_id: str
    status: TrackStatus = TrackStatus.TENTATIVE

    # estimated state (ENU)
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0

    # positional covariance diagonal (m² or (m/s)²)
    var_x: float = 1.0
    var_y: float = 1.0
    var_z: float = 1.0
    var_vx: float = 1.0
    var_vy: float = 1.0
    var_vz: float = 1.0

    # classification
    label: str = "unknown"
    label_confidence: float = 0.0

    # IFF
    iff_status: IffStatus = IffStatus.UNKNOWN

    # threat
    threat_level: ThreatLevel = ThreatLevel.NONE
    threat_score: float = 0.0

    # tracking metadata
    first_seen_utc: float = 0.0
    last_seen_utc: float = 0.0
    observation_count: int = 0
    contributing_sensors: set[str] = field(default_factory=set)

    # engagement
    assigned_interceptor_id: str | None = None
    engagement_state: EngagementState | None = None


@dataclass(slots=True)
class DroneTelemetry:
    """Standard telemetry snapshot from any drone."""

    drone_id: str
    timestamp_utc: float

    # position (ENU)
    x: float
    y: float
    z: float

    # velocity (ENU, m/s)
    vx: float
    vy: float
    vz: float

    # orientation (degrees)
    heading: float
    roll: float = 0.0
    pitch: float = 0.0

    # state
    state: DroneState = DroneState.IDLE
    battery_pct: float = 100.0
    gps_fix: int = 0
    signal_strength_pct: float = 100.0

    # flags
    is_armed: bool = False
    is_airborne: bool = False
    has_error: bool = False
    error_message: str | None = None


@dataclass(slots=True)
class ThreatAssessment:
    """Composite threat evaluation for one track."""

    track_id: str
    iff_status: IffStatus
    threat_level: ThreatLevel
    threat_score: float  # 0.0 - 1.0

    classification_score: float = 0.0
    airspace_violation_score: float = 0.0
    trajectory_score: float = 0.0
    size_score: float = 0.0
    behavior_score: float = 0.0

    classification_rationale: str = ""
    airspace_rationale: str = ""
    trajectory_rationale: str = ""
    summary: str = ""


@dataclass(slots=True)
class SensorInfo:
    """Metadata about an active sensor in the mesh."""

    sensor_id: str
    sensor_type: str  # "radar", "camera", "rf", "acoustic", "adsb"
    mount: str  # "ground" | drone_id
    position: tuple[float, float, float]  # (x, y, z) ENU
    orientation: tuple[float, float, float] | None = None
    update_rate_hz: float = 1.0
    is_healthy: bool = True
    last_update_utc: float = 0.0


# ---------------------------------------------------------------------------
# Terminal-guidance handoff contracts
# ---------------------------------------------------------------------------


class GuidancePhase(str, Enum):
    MID_COURSE = "mid_course"
    TERMINAL_HANDOFF = "terminal_handoff"
    ABORTED = "aborted"


@dataclass(frozen=True)
class TerminalPursuitCue:
    """One terminal-handoff grant from the C2 to an onboard edge."""

    track_id: str
    target_enu_pos: tuple[float, float, float]
    target_enu_vel: tuple[float, float, float]
    closing_speed_mps: float
    min_altitude_enu: float
    grant_ttl_ms: int = 500
    timestamp_monotonic: float = 0.0