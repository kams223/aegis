export type GuidancePhase =
  | 'idle'
  | 'mid_course'
  | 'terminal_handoff'
  | 'deadman_hold'
  | 'pilot_override';

export type SentinelLockState = 'idle' | 'investigating' | 'locked';

export interface EnuPoint {
  x: number;
  y: number;
  z: number;
}

export interface EnuVelocity {
  vx: number;
  vy: number;
  vz: number;
}

export interface AxisVariance {
  x: number;
  y: number;
  z: number;
}

export interface CameraDetection {
  label: string;
  confidence: number;
  u_px: number;
  v_px: number;
  width_px: number;
  height_px: number;
}

export interface CameraStatus {
  active: boolean;
  fps: number;
  last_error: string | null;
  detections: CameraDetection[];
}

export interface TacticalTrack {
  track_id: string;
  status?: string;
  label?: string;
  iff: string;
  threat_level?: string;
  threat_score?: number;
  position: EnuPoint;
  velocity: EnuVelocity;
  covariance?: {
    position?: AxisVariance;
    velocity?: AxisVariance;
  };
  observations?: number;
  locked_by?: string | null;
  sensors?: string[];
  engagement_state?: string | null;
  interceptor?: string | null;
}

export interface TacticalVehicle {
  drone_id: string;
  role: string;
  state: string;
  position: EnuPoint;
  battery_pct: number;
  authority?: string;
  flight_mode?: string;
  guidance_phase?: GuidancePhase;
  target_track_id?: string | null;
  target_range_m?: number | null;
  handoff_range_m?: number | null;
  engagement_range_m?: number | null;
  sentinel_lock_state?: SentinelLockState | null;
  camera_status?: CameraStatus;
}

export interface AirspaceZone {
  name: string;
  zone_type: string;
  vertices: [number, number][];
  min_altitude_m: number;
  max_altitude_m: number | null;
}

export interface ThreatFactor {
  score: number;
  rationale: string;
}

export interface ThreatRationale {
  track_id: string;
  score: number;
  level: string;
  summary: string;
  factors: Partial<
    Record<
      'classification' | 'airspace' | 'trajectory' | 'size' | 'behavior',
      ThreatFactor
    >
  >;
}

export interface PendingApproval {
  engagement_id: string;
  track_id: string;
  interceptor_id: string;
  seconds_remaining: number;
  countermeasure?: string | null;
  threat?: ThreatRationale | null;
  threat_score?: number | null;
  threat_level?: string | null;
  threat_rationale?: string | null;
  threat_factors?: ThreatRationale['factors'] | null;
}

export interface EngagementSummary {
  engagement_id: string;
  track_id: string;
  interceptor_id: string;
  countermeasure: string;
  state: string;
  result_summary?: string;
}

export interface LiveSnapshot {
  state: string;
  session_id: string | null;
  operator_name?: string | null;
  intents?: unknown[];
  scenario: string | null;
  mode: string | null;
  operator: string | null;
  elapsed_s: number;
  cycles: number;
  health: { healthy: boolean; unhealthy: string[] };
  tracks: TacticalTrack[];
  fleet: TacticalVehicle[];
  engagements: EngagementSummary[];
  metrics?: unknown;
  pending_approvals?: number;
  pending: PendingApproval[];
  operating_volume: AirspaceZone | null;
  geofences: AirspaceZone[];
}

export interface CameraFrameMetadata {
  content_type: string;
  drone_id: string;
  image_base64: string;
  media_type: string;
  width: number | null;
  height: number | null;
  camera: CameraStatus;
  detections: CameraDetection[];
}
