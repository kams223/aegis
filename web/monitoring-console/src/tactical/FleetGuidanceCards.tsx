import type { TacticalVehicle } from './models';

function authorityLabel(value: string | undefined): string {
  return (value ?? 'safe').toUpperCase();
}

function guidanceLabel(value: string | undefined): string {
  switch (value) {
    case 'terminal_handoff': return '50 Hz TERMINAL PN';
    case 'mid_course': return 'MID-COURSE INTERCEPT';
    case 'deadman_hold': return 'DEADMAN HOLD';
    case 'pilot_override': return 'PILOT OVERRIDE';
    default: return 'IDLE';
  }
}

function rangeText(vehicle: TacticalVehicle): string {
  const range = vehicle.target_range_m ?? null;
  const handoff = vehicle.handoff_range_m ?? null;
  const engage = vehicle.engagement_range_m ?? null;
  if (range === null || handoff === null || engage === null) {
    return vehicle.target_track_id ? 'Range unavailable' : 'No active target';
  }
  return `${range.toFixed(1)} m · ${handoff.toFixed(0)} m handoff → ${engage.toFixed(0)} m engage`;
}

function rangePercent(vehicle: TacticalVehicle): number {
  const range = vehicle.target_range_m ?? null;
  const handoff = vehicle.handoff_range_m ?? null;
  const engage = vehicle.engagement_range_m ?? null;
  if (range === null || handoff === null || engage === null) return 0;
  const span = Math.max(0.1, handoff - engage);
  return Math.max(0, Math.min(100, ((handoff - range) / span) * 100));
}

export function FleetGuidanceCards({
  fleet,
  selectedVehicleId = null,
  onSelectVehicle,
}: {
  fleet: TacticalVehicle[];
  selectedVehicleId?: string | null;
  onSelectVehicle?: (droneId: string) => void;
}) {
  if (!fleet.length) return <p className="empty">No vehicles are reporting.</p>;

  return (
    <section className="fleet-cards" aria-label="Fleet guidance status">
      {fleet.map(vehicle => {
        const phase = vehicle.guidance_phase ?? 'idle';
        const camera = vehicle.camera_status;
        const cameraText = camera?.active
          ? `LIVE · ${camera.fps.toFixed(1)} fps · ${camera.detections.length} detection(s)`
          : camera?.last_error
            ? `No live camera feed · ${camera.last_error}`
            : 'No live camera feed';
        return (
          <article key={vehicle.drone_id} className={`fleet-card${vehicle.drone_id === selectedVehicleId ? ' selected' : ''}`}>
            <header><h3>{vehicle.drone_id}</h3><span className="role">{vehicle.role}</span></header>
            <div className="fleet-chips">
              <span className={`chip ${vehicle.authority ?? 'safe'}`}>{authorityLabel(vehicle.authority)}</span>
              <span className="chip">{vehicle.flight_mode ?? 'UNKNOWN'}</span>
              <span className={`chip guidance ${phase}`}>{guidanceLabel(phase)}</span>
            </div>
            <dl>
              <dt>State</dt><dd>{vehicle.state}</dd>
              <dt>Battery</dt><dd>{vehicle.battery_pct}%</dd>
              <dt>Target</dt><dd>{vehicle.target_track_id ?? 'none'}</dd>
              <dt>Range</dt><dd>{rangeText(vehicle)}</dd>
              {vehicle.role === 'sentinel' && <><dt>Seeker lock</dt><dd>{vehicle.sentinel_lock_state ?? 'idle'}</dd></>}
              <dt>Camera</dt><dd>{cameraText}</dd>
            </dl>
            {vehicle.handoff_range_m !== null && vehicle.handoff_range_m !== undefined &&
              vehicle.engagement_range_m !== null && vehicle.engagement_range_m !== undefined && (
                <div className="range-track" aria-label={`Range progress ${rangeText(vehicle)}`}>
                  <div className="range-fill" style={{ width: `${rangePercent(vehicle)}%` }} />
                </div>
              )}
            {onSelectVehicle && (
              <button type="button" onClick={() => onSelectVehicle(vehicle.drone_id)}>Focus seeker</button>
            )}
          </article>
        );
      })}
    </section>
  );
}
