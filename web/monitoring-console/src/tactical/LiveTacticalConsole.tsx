import { useEffect, useState } from 'react';
import { FleetGuidanceCards } from './FleetGuidanceCards';
import { LiveSeekerViewport } from './LiveSeekerViewport';
import { RoeActionBar } from './RoeActionBar';
import { TacticalMap } from './TacticalMap';
import { validateLiveSnapshot } from './schema';
import type { LiveSnapshot } from './models';

export function LiveTacticalConsole({
  token,
  apiBase = '/console/api',
  pollMs = 500,
}: {
  token: string;
  apiBase?: string;
  pollMs?: number;
}) {
  const [snapshot, setSnapshot] = useState<LiveSnapshot | null>(null);
  const [error, setError] = useState('');
  const [selectedVehicleId, setSelectedVehicleId] = useState<string | null>(null);

  useEffect(() => {
    if (!token) {
      setSnapshot(null);
      setError('Enter the bearer token to connect.');
      return;
    }

    let cancelled = false;
    const load = async () => {
      try {
        const response = await fetch(`${apiBase}/snapshot`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!response.ok) {
          const body = await response.json().catch(() => ({})) as { detail?: string };
          throw new Error(body.detail ?? `Request failed: ${response.status}`);
        }
        const next = validateLiveSnapshot(await response.json());
        if (!cancelled) {
          setSnapshot(next);
          setError('');
        }
      } catch (caught) {
        if (!cancelled) {
          setError(caught instanceof Error ? caught.message : 'Snapshot unavailable');
        }
      }
    };

    void load();
    const timer = window.setInterval(() => { void load(); }, pollMs);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [apiBase, pollMs, token]);

  const command = async (path: string) => {
    try {
      const response = await fetch(`${apiBase}${path}`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({})) as { detail?: string };
        throw new Error(body.detail ?? `Request failed: ${response.status}`);
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Command failed');
    }
  };

  if (!snapshot) {
    return <main className="live-console"><p role="status">{error || 'Waiting for snapshot…'}</p></main>;
  }

  const selected = selectedVehicleId && snapshot.fleet.some(vehicle => vehicle.drone_id === selectedVehicleId)
    ? selectedVehicleId
    : snapshot.fleet.find(vehicle => vehicle.role === 'interceptor')?.drone_id
      ?? snapshot.fleet[0]?.drone_id
      ?? null;

  return (
    <main className="live-console">
      <header className="live-console-header">
        <div>
          <span className="eyebrow">AEGIS · LIVE OPERATOR CONSOLE</span>
          <h1>Tactical air picture</h1>
        </div>
        <div className="live-console-state">
          <span>{snapshot.state}</span>
          <span>{snapshot.session_id ?? 'no session'}</span>
          <span>{snapshot.cycles} cycles</span>
        </div>
      </header>
      {error && <p role="alert">{error}</p>}
      <RoeActionBar
        pending={snapshot.pending}
        onApprove={id => { void command(`/engagements/${encodeURIComponent(id)}/approve`); }}
        onDeny={id => { void command(`/engagements/${encodeURIComponent(id)}/deny`); }}
        onEmergencyStop={() => { void command('/emergency-stop'); }}
      />
      <TacticalMap
        snapshot={snapshot}
        selectedVehicleId={selected}
        onSelectVehicle={setSelectedVehicleId}
      />
      <FleetGuidanceCards
        fleet={snapshot.fleet}
        selectedVehicleId={selected}
        onSelectVehicle={setSelectedVehicleId}
      />
      <LiveSeekerViewport token={token} droneId={selected} apiBase={apiBase} />
    </main>
  );
}
