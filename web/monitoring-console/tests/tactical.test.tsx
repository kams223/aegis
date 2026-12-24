import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { FleetGuidanceCards } from '../src/tactical/FleetGuidanceCards';
import { LiveSeekerViewport } from '../src/tactical/LiveSeekerViewport';
import { RoeActionBar } from '../src/tactical/RoeActionBar';
import { TacticalMap } from '../src/tactical/TacticalMap';
import { validateLiveSnapshot } from '../src/validate';

function baseSnapshot() {
  return {
    state: 'running',
    session_id: 'S-1',
    scenario: 'intruder',
    mode: 'supervised',
    operator: 'approve',
    elapsed_s: 4.2,
    cycles: 42,
    health: { healthy: true, unhealthy: [] },
    tracks: [
      {
        track_id: 'T-1', iff: 'unknown', threat_score: 0.45,
        position: { x: 120, y: 80, z: 50 }, velocity: { vx: -2, vy: 1, vz: 0 },
        covariance: { position: { x: 4, y: 3, z: 2 }, velocity: { x: 1, y: 1, z: 1 } },
      },
      {
        track_id: 'T-2', iff: 'hostile', threat_score: 0.72,
        position: { x: 140, y: 70, z: 60 }, velocity: { vx: -6, vy: -4, vz: 0 },
        covariance: { position: { x: 4, y: 3, z: 2 }, velocity: { x: 1, y: 1, z: 1 } },
      },
    ],
    fleet: [
      {
        drone_id: 'sentinel_01', role: 'sentinel', state: 'patrol',
        position: { x: 150, y: -150, z: 30 }, battery_pct: 82.0,
        authority: 'aegis', flight_mode: 'AUTO.LOITER', guidance_phase: 'idle',
        target_track_id: 'T-1', target_range_m: 260.0,
        handoff_range_m: null, engagement_range_m: null,
        sentinel_lock_state: 'investigating',
        camera_status: {
          active: true, fps: 19.5, last_error: null,
          detections: [{ label: 'drone', confidence: 0.9, u_px: 320, v_px: 240, width_px: 20, height_px: 12 }],
        },
      },
      {
        drone_id: 'interceptor_01', role: 'interceptor', state: 'combat',
        position: { x: 150, y: 1, z: 60 }, battery_pct: 71.0,
        authority: 'aegis', flight_mode: 'OFFBOARD', guidance_phase: 'terminal_handoff',
        target_track_id: 'T-2', target_range_m: 45.0,
        handoff_range_m: 50.0, engagement_range_m: 12.0,
        sentinel_lock_state: null,
        camera_status: { active: true, fps: 20.0, last_error: null, detections: [] },
      },
    ],
    engagements: [],
    metrics: null,
    pending_approvals: 1,
    pending: [
      {
        engagement_id: 'ENG-0001', track_id: 'T-2', interceptor_id: 'interceptor_01',
        seconds_remaining: 28.5, countermeasure: 'rf_jam',
        threat: {
          track_id: 'T-2', score: 0.72, level: 'HIGH', summary: 'Hostile inside protected airspace.',
          factors: {
            classification: { score: 0.8, rationale: 'Hostile IFF classification.' },
            airspace: { score: 1.0, rationale: 'Inside protected no-fly volume.' },
            trajectory: { score: 0.4, rationale: 'Inbound trajectory.' },
          },
        },
      },
    ],
    operating_volume: {
      name: 'sitl_operating', zone_type: 'operating',
      vertices: [[-1000, -1000], [1000, -1000], [1000, 1000], [-1000, 1000]],
      min_altitude_m: -5, max_altitude_m: 150,
    },
    geofences: [
      {
        name: 'protected', zone_type: 'no_fly',
        vertices: [[-400, -400], [400, -400], [400, 400], [-400, 400]],
        min_altitude_m: 0, max_altitude_m: 200,
      },
    ],
  };
}

it('accepts additive tactical vehicle fields and rejects malformed or unknown fields', () => {
  const snapshot = validateLiveSnapshot(baseSnapshot());
  expect(snapshot.fleet[1]?.guidance_phase).toBe('terminal_handoff');
  expect(snapshot.fleet[1]?.camera_status?.active).toBe(true);

  const unknownField = JSON.parse(JSON.stringify(baseSnapshot())) as {
    fleet: Array<Record<string, unknown>>;
  };
  unknownField.fleet[0]!.unexpected = true;
  expect(() => validateLiveSnapshot(unknownField)).toThrow(/unexpected field/);

  const badPhase = JSON.parse(JSON.stringify(baseSnapshot())) as {
    fleet: Array<Record<string, unknown>>;
  };
  badPhase.fleet[0]!.guidance_phase = 'warp_speed';
  expect(() => validateLiveSnapshot(badPhase)).toThrow(/unsupported value/);

  const badRange = JSON.parse(JSON.stringify(baseSnapshot())) as {
    fleet: Array<Record<string, unknown>>;
  };
  badRange.fleet[1]!.target_range_m = '45 m';
  expect(() => validateLiveSnapshot(badRange)).toThrow(/finite number required/);
});

it('renders tactical zones, IFF tracks, investigations, intercepts and the terminal handoff ring', () => {
  const snapshot = validateLiveSnapshot(baseSnapshot());
  const { container } = render(
    <TacticalMap snapshot={snapshot} selectedVehicleId="interceptor_01" />
  );

  expect(container.querySelectorAll('.zone-operating')).toHaveLength(1);
  expect(container.querySelectorAll('.zone-protected')).toHaveLength(1);
  expect(container.querySelectorAll('.track-vector')).toHaveLength(2);
  expect(container.querySelectorAll('.covariance')).toHaveLength(2);
  expect(container.querySelectorAll('.investigation')).toHaveLength(1);
  expect(container.querySelectorAll('.intercept')).toHaveLength(1);
  expect(container.querySelector('.handoff-ring.inside')).not.toBeNull();
  expect(container.querySelector('.vehicle.selected')).not.toBeNull();
  expect(screen.getByText('T-1 UNKNOWN')).toBeVisible();
  expect(screen.getByText('T-2 HOSTILE')).toBeVisible();
});

it('renders fleet guidance cards with authority, mode, terminal PN and range progress', () => {
  const snapshot = validateLiveSnapshot(baseSnapshot());
  render(<FleetGuidanceCards fleet={snapshot.fleet} selectedVehicleId="interceptor_01" />);

  expect(screen.getAllByText('AEGIS')).toHaveLength(2);
  expect(screen.getByText('AUTO.LOITER')).toBeVisible();
  expect(screen.getByText('50 Hz TERMINAL PN')).toBeVisible();
  expect(screen.getByText(/45\.0 m · 50 m handoff → 12 m engage/)).toBeVisible();
  expect(screen.getByText('Seeker lock')).toBeVisible();
  expect(screen.getByText('investigating')).toBeVisible();
  expect(screen.getByText(/LIVE · 19\.5 fps/)).toBeVisible();
});

it('keeps approve and deny prominent with threat rationale and confirms emergency stop', () => {
  const snapshot = validateLiveSnapshot(baseSnapshot());
  const approve = vi.fn();
  const deny = vi.fn();
  const stop = vi.fn();
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  render(
    <RoeActionBar
      pending={snapshot.pending}
      onApprove={approve}
      onDeny={deny}
      onEmergencyStop={stop}
    />
  );

  expect(screen.getByText('Hostile inside protected airspace.')).toBeVisible();
  expect(screen.getByText(/Hostile IFF classification/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
  expect(approve).toHaveBeenCalledWith('ENG-0001');
  fireEvent.click(screen.getByRole('button', { name: 'Deny' }));
  expect(deny).toHaveBeenCalledWith('ENG-0001');
  fireEvent.click(screen.getByRole('button', { name: 'Emergency Stop' }));
  expect(confirm).toHaveBeenCalled();
  expect(stop).toHaveBeenCalledOnce();
  confirm.mockRestore();
});

it('shows the clean offline seeker state without a token', () => {
  render(<LiveSeekerViewport token="" droneId={null} />);
  expect(screen.getByText('No live camera feed')).toBeVisible();
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});
