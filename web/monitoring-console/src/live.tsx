import { StrictMode, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { LiveTacticalConsole } from './tactical/LiveTacticalConsole';

const TOKEN_KEY = 'aegis-console-token';

function LivePage() {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY) ?? '');
  const [draft, setDraft] = useState(token);

  const connect = () => {
    const next = draft.trim();
    sessionStorage.setItem(TOKEN_KEY, next);
    setToken(next);
  };

  return (
    <div className="live-shell">
      <header className="live-access">
        <label>
          Bearer token
          <input type="password" value={draft} onChange={event => setDraft(event.target.value)} autoComplete="off" placeholder="value of AEGIS_CONSOLE_TOKEN" />
        </label>
        <button type="button" onClick={connect}>Connect</button>
      </header>
      <LiveTacticalConsole token={token} />
    </div>
  );
}

const root = document.getElementById('root');
if (root) createRoot(root).render(<StrictMode><LivePage /></StrictMode>);
