import type { LiveSnapshot } from './models';

type Obj = Record<string, unknown>;

const GUIDANCE_PHASES = ['idle', 'mid_course', 'terminal_handoff', 'deadman_hold', 'pilot_override'] as const;
const SENTINEL_LOCK_STATES = ['idle', 'investigating', 'locked'] as const;
const AUTHORITIES = ['safe', 'aegis', 'manual'] as const;

export class LiveSnapshotError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'LiveSnapshotError';
  }
}

function fail(path: string, message: string): never {
  throw new LiveSnapshotError(`${path}: ${message}`);
}

function obj(value: unknown, path: string): Obj {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) fail(path, 'required object');
  return value as Obj;
}

function keys(row: Obj, required: readonly string[], optional: readonly string[] = [], path: string): void {
  const allowed = new Set([...required, ...optional]);
  for (const key of Object.keys(row)) if (!allowed.has(key)) fail(`${path}.${key}`, 'unexpected field');
  for (const key of required) if (!Object.hasOwn(row, key)) fail(`${path}.${key}`, 'missing required field');
}

function text(value: unknown, path: string): asserts value is string {
  if (typeof value !== 'string') fail(path, 'required string');
}

function nullableText(value: unknown, path: string): void {
  if (value !== null) text(value, path);
}

function number(value: unknown, path: string): asserts value is number {
  if (typeof value !== 'number' || !Number.isFinite(value)) fail(path, 'finite number required');
}

function nullableNumber(value: unknown, path: string): void {
  if (value !== null) number(value, path);
}

function bool(value: unknown, path: string): asserts value is boolean {
  if (typeof value !== 'boolean') fail(path, 'boolean required');
}

function list(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) fail(path, 'array required');
  return value;
}

function oneOf<T extends string>(value: unknown, options: readonly T[], path: string): asserts value is T {
  if (typeof value !== 'string' || !options.includes(value as T)) fail(path, `unsupported value; expected ${options.join('|')}`);
}

function point(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['x', 'y', 'z'], [], path);
  number(row.x, `${path}.x`);
  number(row.y, `${path}.y`);
  number(row.z, `${path}.z`);
}

function velocity(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['vx', 'vy', 'vz'], [], path);
  number(row.vx, `${path}.vx`);
  number(row.vy, `${path}.vy`);
  number(row.vz, `${path}.vz`);
}

function covariance(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, [], ['position', 'velocity'], path);
  for (const key of ['position', 'velocity'] as const) {
    if (!Object.hasOwn(row, key)) continue;
    const axis = obj(row[key], `${path}.${key}`);
    keys(axis, ['x', 'y', 'z'], [], `${path}.${key}`);
    number(axis.x, `${path}.${key}.x`);
    number(axis.y, `${path}.${key}.y`);
    number(axis.z, `${path}.${key}.z`);
  }
}

function zone(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['name', 'zone_type', 'vertices', 'min_altitude_m', 'max_altitude_m'], [], path);
  text(row.name, `${path}.name`);
  text(row.zone_type, `${path}.zone_type`);
  list(row.vertices, `${path}.vertices`).forEach((vertex, index) => {
    const pair = list(vertex, `${path}.vertices[${index}]`);
    if (pair.length !== 2) fail(`${path}.vertices[${index}]`, 'two coordinates required');
    number(pair[0], `${path}.vertices[${index}][0]`);
    number(pair[1], `${path}.vertices[${index}][1]`);
  });
  number(row.min_altitude_m, `${path}.min_altitude_m`);
  nullableNumber(row.max_altitude_m, `${path}.max_altitude_m`);
}

function detection(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['label', 'confidence', 'u_px', 'v_px', 'width_px', 'height_px'], [], path);
  text(row.label, `${path}.label`);
  number(row.confidence, `${path}.confidence`);
  number(row.u_px, `${path}.u_px`);
  number(row.v_px, `${path}.v_px`);
  number(row.width_px, `${path}.width_px`);
  number(row.height_px, `${path}.height_px`);
}

function cameraStatus(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['active', 'fps', 'last_error', 'detections'], [], path);
  bool(row.active, `${path}.active`);
  number(row.fps, `${path}.fps`);
  nullableText(row.last_error, `${path}.last_error`);
  list(row.detections, `${path}.detections`).forEach((item, index) => detection(item, `${path}.detections[${index}]`));
}

function track(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['track_id', 'iff', 'position', 'velocity'], [
    'status', 'label', 'threat_level', 'threat_score', 'covariance', 'observations',
    'locked_by', 'sensors', 'engagement_state', 'interceptor',
  ], path);
  text(row.track_id, `${path}.track_id`);
  text(row.iff, `${path}.iff`);
  point(row.position, `${path}.position`);
  velocity(row.velocity, `${path}.velocity`);
  if (Object.hasOwn(row, 'threat_score')) number(row.threat_score, `${path}.threat_score`);
  if (Object.hasOwn(row, 'threat_level')) text(row.threat_level, `${path}.threat_level`);
  if (Object.hasOwn(row, 'status')) text(row.status, `${path}.status`);
  if (Object.hasOwn(row, 'label')) text(row.label, `${path}.label`);
  if (Object.hasOwn(row, 'covariance')) covariance(row.covariance, `${path}.covariance`);
  if (Object.hasOwn(row, 'observations')) number(row.observations, `${path}.observations`);
  if (Object.hasOwn(row, 'locked_by')) nullableText(row.locked_by, `${path}.locked_by`);
  if (Object.hasOwn(row, 'sensors')) list(row.sensors, `${path}.sensors`).forEach((item, i) => text(item, `${path}.sensors[${i}]`));
  if (Object.hasOwn(row, 'engagement_state')) nullableText(row.engagement_state, `${path}.engagement_state`);
  if (Object.hasOwn(row, 'interceptor')) nullableText(row.interceptor, `${path}.interceptor`);
}

function vehicle(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['drone_id', 'role', 'state', 'position', 'battery_pct'], [
    'authority', 'flight_mode', 'guidance_phase', 'target_track_id', 'target_range_m',
    'handoff_range_m', 'engagement_range_m', 'sentinel_lock_state', 'camera_status',
  ], path);
  text(row.drone_id, `${path}.drone_id`);
  text(row.role, `${path}.role`);
  text(row.state, `${path}.state`);
  point(row.position, `${path}.position`);
  number(row.battery_pct, `${path}.battery_pct`);
  if (Object.hasOwn(row, 'authority')) oneOf(row.authority, AUTHORITIES, `${path}.authority`);
  if (Object.hasOwn(row, 'flight_mode')) text(row.flight_mode, `${path}.flight_mode`);
  if (Object.hasOwn(row, 'guidance_phase')) oneOf(row.guidance_phase, GUIDANCE_PHASES, `${path}.guidance_phase`);
  if (Object.hasOwn(row, 'target_track_id')) nullableText(row.target_track_id, `${path}.target_track_id`);
  for (const key of ['target_range_m', 'handoff_range_m', 'engagement_range_m'] as const) {
    if (Object.hasOwn(row, key)) nullableNumber(row[key], `${path}.${key}`);
  }
  if (Object.hasOwn(row, 'sentinel_lock_state')) {
    if (row.sentinel_lock_state !== null) oneOf(row.sentinel_lock_state, SENTINEL_LOCK_STATES, `${path}.sentinel_lock_state`);
  }
  if (Object.hasOwn(row, 'camera_status')) cameraStatus(row.camera_status, `${path}.camera_status`);
}

function threatFactor(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['score', 'rationale'], [], path);
  number(row.score, `${path}.score`);
  text(row.rationale, `${path}.rationale`);
}

function threat(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['track_id', 'score', 'level', 'summary', 'factors'], [], path);
  text(row.track_id, `${path}.track_id`);
  number(row.score, `${path}.score`);
  text(row.level, `${path}.level`);
  text(row.summary, `${path}.summary`);
  const factors = obj(row.factors, `${path}.factors`);
  keys(factors, [], ['classification', 'airspace', 'trajectory', 'size', 'behavior'], `${path}.factors`);
  for (const key of Object.keys(factors)) threatFactor(factors[key], `${path}.factors.${key}`);
}

function pending(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['engagement_id', 'track_id', 'interceptor_id', 'seconds_remaining'], [
    'countermeasure', 'threat', 'threat_score', 'threat_level', 'threat_rationale', 'threat_factors',
  ], path);
  text(row.engagement_id, `${path}.engagement_id`);
  text(row.track_id, `${path}.track_id`);
  text(row.interceptor_id, `${path}.interceptor_id`);
  number(row.seconds_remaining, `${path}.seconds_remaining`);
  if (Object.hasOwn(row, 'countermeasure')) nullableText(row.countermeasure, `${path}.countermeasure`);
  if (Object.hasOwn(row, 'threat') && row.threat !== null) threat(row.threat, `${path}.threat`);
  if (Object.hasOwn(row, 'threat_score')) nullableNumber(row.threat_score, `${path}.threat_score`);
  if (Object.hasOwn(row, 'threat_level')) nullableText(row.threat_level, `${path}.threat_level`);
  if (Object.hasOwn(row, 'threat_rationale')) nullableText(row.threat_rationale, `${path}.threat_rationale`);
  if (Object.hasOwn(row, 'threat_factors') && row.threat_factors !== null) {
    const factors = obj(row.threat_factors, `${path}.threat_factors`);
    keys(factors, [], ['classification', 'airspace', 'trajectory', 'size', 'behavior'], `${path}.threat_factors`);
    for (const key of Object.keys(factors)) threatFactor(factors[key], `${path}.threat_factors.${key}`);
  }
}

function engagement(value: unknown, path: string): void {
  const row = obj(value, path);
  keys(row, ['engagement_id', 'track_id', 'interceptor_id', 'countermeasure', 'state'], [
    'result_summary', 'threat', 'threat_score', 'threat_level', 'threat_rationale', 'threat_factors',
  ], path);
  for (const key of ['engagement_id', 'track_id', 'interceptor_id', 'countermeasure', 'state'] as const) {
    text(row[key], `${path}.${key}`);
  }
  if (Object.hasOwn(row, 'result_summary')) text(row.result_summary, `${path}.result_summary`);
  if (Object.hasOwn(row, 'threat') && row.threat !== null) threat(row.threat, `${path}.threat`);
  if (Object.hasOwn(row, 'threat_score')) nullableNumber(row.threat_score, `${path}.threat_score`);
  if (Object.hasOwn(row, 'threat_level')) nullableText(row.threat_level, `${path}.threat_level`);
  if (Object.hasOwn(row, 'threat_rationale')) nullableText(row.threat_rationale, `${path}.threat_rationale`);
  if (Object.hasOwn(row, 'threat_factors') && row.threat_factors !== null) {
    const factors = obj(row.threat_factors, `${path}.threat_factors`);
    keys(factors, [], ['classification', 'airspace', 'trajectory', 'size', 'behavior'], `${path}.threat_factors`);
    for (const key of Object.keys(factors)) threatFactor(factors[key], `${path}.threat_factors.${key}`);
  }
}

export function validateLiveSnapshot(value: unknown): LiveSnapshot {
  const row = obj(value, 'snapshot');
  keys(row, [
    'state', 'session_id', 'elapsed_s', 'cycles', 'health', 'tracks', 'fleet',
    'engagements', 'pending', 'operating_volume', 'geofences',
  ], ['operator_name', 'intents', 'scenario', 'mode', 'operator', 'metrics', 'pending_approvals'], 'snapshot');
  text(row.state, 'snapshot.state');
  nullableText(row.session_id, 'snapshot.session_id');
  number(row.elapsed_s, 'snapshot.elapsed_s');
  number(row.cycles, 'snapshot.cycles');
  if (Object.hasOwn(row, 'operator_name')) nullableText(row.operator_name, 'snapshot.operator_name');
  if (Object.hasOwn(row, 'scenario')) nullableText(row.scenario, 'snapshot.scenario');
  if (Object.hasOwn(row, 'mode')) nullableText(row.mode, 'snapshot.mode');
  if (Object.hasOwn(row, 'operator')) nullableText(row.operator, 'snapshot.operator');
  if (Object.hasOwn(row, 'intents')) list(row.intents, 'snapshot.intents');
  if (Object.hasOwn(row, 'metrics') && row.metrics !== null) obj(row.metrics, 'snapshot.metrics');
  if (Object.hasOwn(row, 'pending_approvals')) number(row.pending_approvals, 'snapshot.pending_approvals');
  const health = obj(row.health, 'snapshot.health');
  keys(health, ['healthy', 'unhealthy'], [], 'snapshot.health');
  bool(health.healthy, 'snapshot.health.healthy');
  list(health.unhealthy, 'snapshot.health.unhealthy').forEach((item, i) => text(item, `snapshot.health.unhealthy[${i}]`));
  list(row.tracks, 'snapshot.tracks').forEach((item, i) => track(item, `snapshot.tracks[${i}]`));
  list(row.fleet, 'snapshot.fleet').forEach((item, i) => vehicle(item, `snapshot.fleet[${i}]`));
  list(row.engagements, 'snapshot.engagements').forEach((item, i) => engagement(item, `snapshot.engagements[${i}]`));
  list(row.pending, 'snapshot.pending').forEach((item, i) => pending(item, `snapshot.pending[${i}]`));
  if (row.operating_volume !== null) zone(row.operating_volume, 'snapshot.operating_volume');
  list(row.geofences, 'snapshot.geofences').forEach((item, i) => zone(item, `snapshot.geofences[${i}]`));
  return JSON.parse(JSON.stringify(value)) as LiveSnapshot;
}
