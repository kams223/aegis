import type { PendingApproval } from './models';

const FACTOR_LABELS: Record<string, string> = {
  classification: 'Classification',
  airspace: 'Airspace violation',
  trajectory: 'Trajectory',
  size: 'Size',
  behavior: 'Behavior',
};

function rationaleRows(approval: PendingApproval) {
  const factors = approval.threat?.factors ?? approval.threat_factors ?? {};
  return Object.entries(factors).map(([key, factor]) => {
    if (!factor) return null;
    return (
      <li key={key}>
        <strong>{FACTOR_LABELS[key] ?? key}</strong> {factor.score.toFixed(2)}
        {factor.rationale ? ` — ${factor.rationale}` : ''}
      </li>
    );
  });
}

export function RoeActionBar({
  pending,
  onApprove,
  onDeny,
  onEmergencyStop,
}: {
  pending: PendingApproval[];
  onApprove: (engagementId: string) => void;
  onDeny: (engagementId: string) => void;
  onEmergencyStop: () => void;
}) {
  const stop = () => {
    if (window.confirm('Abort all engagements and stop the session?')) onEmergencyStop();
  };

  return (
    <section className="roe-action-bar" aria-label="Supervised ROE actions">
      <header>
        <h2>Supervised ROE</h2>
        <button type="button" className="danger" onClick={stop}>Emergency Stop</button>
      </header>
      {pending.length === 0 ? (
        <p className="empty">No human approval is pending.</p>
      ) : pending.map(approval => {
        const rows = rationaleRows(approval);
        const summary = approval.threat_rationale ?? approval.threat?.summary ?? 'No threat rationale supplied.';
        return (
          <article className="roe-card" key={approval.engagement_id}>
            <h3>{approval.engagement_id} — {approval.countermeasure ?? 'countermeasure pending'}</h3>
            <p>
              Track <code>{approval.track_id}</code> · {approval.interceptor_id} · {approval.seconds_remaining.toFixed(1)} s remaining
            </p>
            <p>{summary}</p>
            {rows.some(Boolean) && <ul>{rows}</ul>}
            <div className="roe-actions">
              <button type="button" className="primary" onClick={() => onApprove(approval.engagement_id)}>Approve</button>
              <button type="button" className="danger" onClick={() => onDeny(approval.engagement_id)}>Deny</button>
            </div>
          </article>
        );
      })}
    </section>
  );
}
