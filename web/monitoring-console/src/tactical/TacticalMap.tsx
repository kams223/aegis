import type { AirspaceZone, LiveSnapshot, TacticalTrack, TacticalVehicle } from './models';

const IFF_COLOURS: Record<string, string> = {
  friendly_aegis: '#3fb950',
  friendly_registered: '#3fb950',
  hostile: '#f85149',
  unknown: '#d29922',
};

function extentFor(snapshot: LiveSnapshot): number {
  let extent = 200;
  const bump = (x: number, y: number) => {
    extent = Math.max(extent, Math.abs(x) + 20, Math.abs(y) + 20);
  };
  for (const zone of [snapshot.operating_volume, ...snapshot.geofences]) {
    if (!zone) continue;
    for (const [x, y] of zone.vertices) bump(x, y);
  }
  for (const track of snapshot.tracks) bump(track.position.x, track.position.y);
  for (const drone of snapshot.fleet) bump(drone.position.x, drone.position.y);
  return extent;
}

function polygonPoints(zone: AirspaceZone): string {
  return zone.vertices.map(([x, y]) => `${x},${-y}`).join(' ');
}

function covarianceRadius(value: number | undefined): number {
  return Math.max(5, Math.sqrt(Math.max(0.1, value ?? 1)) * 2);
}

export function TacticalMap({
  snapshot,
  selectedVehicleId = null,
  onSelectVehicle,
}: {
  snapshot: LiveSnapshot;
  selectedVehicleId?: string | null;
  onSelectVehicle?: (droneId: string) => void;
}) {
  const extent = extentFor(snapshot);
  const grid = [-extent, -extent / 2, 0, extent / 2, extent];
  const tracks = new Map<string, TacticalTrack>(snapshot.tracks.map(track => [track.track_id, track]));

  return (
    <div className="tactical-map">
      <svg viewBox={`${-extent} ${-extent} ${2 * extent} ${2 * extent}`} role="img" aria-label="Tactical ENU airspace map">
        <defs>
          <marker id="tactical-arrow-head" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <polygon points="0,0 6,3 0,6" fill="#f85149" />
          </marker>
        </defs>
        {grid.map(value => (
          <g key={`grid-${value}`}>
            <line x1={value} y1={-extent} x2={value} y2={extent} className="grid-line" />
            <line x1={-extent} y1={value} x2={extent} y2={value} className="grid-line" />
          </g>
        ))}
        {snapshot.operating_volume && (
          <polygon points={polygonPoints(snapshot.operating_volume)} className="zone-operating">
            <title>{snapshot.operating_volume.name}</title>
          </polygon>
        )}
        {snapshot.geofences.map(zone => (
          <polygon key={zone.name} points={polygonPoints(zone)} className="zone-protected">
            <title>{zone.name}</title>
          </polygon>
        ))}

        {snapshot.fleet.map((drone: TacticalVehicle) => {
          const target = drone.target_track_id ? tracks.get(drone.target_track_id) : undefined;
          if (!target) return null;
          const x1 = drone.position.x;
          const y1 = -drone.position.y;
          const x2 = target.position.x;
          const y2 = -target.position.y;
          if (drone.role === 'sentinel' && target.iff === 'unknown') {
            return <line key={`investigate-${drone.drone_id}`} x1={x1} y1={y1} x2={x2} y2={y2} className="investigation" />;
          }
          if (drone.role === 'interceptor' && target.iff === 'hostile') {
            return <line key={`intercept-${drone.drone_id}`} x1={x1} y1={y1} x2={x2} y2={y2} className="intercept" markerEnd="url(#tactical-arrow-head)" />;
          }
          return null;
        })}

        {snapshot.tracks.map(track => {
          const colour = IFF_COLOURS[track.iff] ?? IFF_COLOURS.unknown!;
          const x = track.position.x;
          const y = -track.position.y;
          const rx = covarianceRadius(track.covariance?.position?.x);
          const ry = covarianceRadius(track.covariance?.position?.y);
          return (
            <g key={track.track_id} data-track-id={track.track_id}>
              <title>{`${track.track_id} ${track.iff} threat ${(track.threat_score ?? 0).toFixed(2)}`}</title>
              <ellipse cx={x} cy={y} rx={rx} ry={ry} className="covariance" stroke={colour} />
              <line x1={x} y1={y} x2={x + track.velocity.vx * 2} y2={y - track.velocity.vy * 2} className="track-vector" stroke={colour} />
              <circle cx={x} cy={y} r={5} fill={colour} stroke="#090d13" strokeWidth={1} />
              <text x={x + 9} y={y - 8} className="map-label" fill={colour}>{`${track.track_id} ${track.iff.toUpperCase()}`}</text>
            </g>
          );
        })}

        {snapshot.fleet.map(drone => {
          const x = drone.position.x;
          const y = -drone.position.y;
          const isSentinel = drone.role === 'sentinel';
          const colour = isSentinel ? '#58a6ff' : '#f0a657';
          const handoff = drone.handoff_range_m ?? null;
          const range = drone.target_range_m ?? null;
          const inside = handoff !== null && range !== null && range <= handoff;
          const selected = selectedVehicleId === drone.drone_id;
          return (
            <g key={drone.drone_id} data-drone={drone.drone_id} onClick={() => onSelectVehicle?.(drone.drone_id)} style={onSelectVehicle ? { cursor: 'pointer' } : {}}>
              <title>{`${drone.drone_id} ${drone.role} ${drone.guidance_phase ?? 'idle'}`}</title>
              {handoff !== null && <circle cx={x} cy={y} r={handoff} className={`handoff-ring${inside ? ' inside' : ''}`} />}
              {isSentinel
                ? <circle cx={x} cy={y} r={7} fill={colour} className={`vehicle${selected ? ' selected' : ''}`} />
                : <polygon points={`${x},${y - 8} ${x + 7},${y + 6} ${x - 7},${y + 6}`} fill={colour} className={`vehicle${selected ? ' selected' : ''}`} />}
              <text x={x + 10} y={y + 4} className="map-label" fill="#e6edf3">{drone.drone_id}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
