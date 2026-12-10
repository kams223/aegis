"use strict";

const TOKEN_KEY = "aegis-console-token";
const API = "/console/api";
const POLL_MS = 1000;

let pollTimer = null;
let pollCount = 0;
let lastSessionId = null;

function token() {
  return sessionStorage.getItem(TOKEN_KEY) || "";
}

function setToken(value) {
  sessionStorage.setItem(TOKEN_KEY, value);
}

function clearToken() {
  sessionStorage.removeItem(TOKEN_KEY);
}

function message(text) {
  document.getElementById("message").textContent = text || "";
}

function escapeHtml(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

async function api(path, options) {
  const headers = Object.assign(
    { "Content-Type": "application/json" },
    (options && options.headers) || {}
  );

  if (token()) {
    headers.Authorization = "Bearer " + token();
  }

  const response = await fetch(API + path, Object.assign({}, options, {
    headers: headers,
  }));

  if (response.status === 401) {
    throw new Error("Unauthorized: check the bearer token.");
  }

  if (response.status === 503) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || "Console is disabled: AEGIS_CONSOLE_TOKEN is not set.");
  }

  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || "Request failed: " + response.status);
  }

  return response.json();
}

/* ------------------------------------------------------------------ */
/* rendering                                                          */
/* ------------------------------------------------------------------ */

function renderState(snapshot) {
  const state = snapshot.state || "idle";
  const badge = document.getElementById("state");

  badge.textContent = state;
  badge.className = "pill " + state;

  document.getElementById("session").textContent = snapshot.session_id || "—";
  document.getElementById("elapsed").textContent =
    (snapshot.elapsed_s || 0).toFixed(1) + " s";
  document.getElementById("cycles").textContent = snapshot.cycles || 0;
  document.getElementById("track-count").textContent =
    (snapshot.tracks || []).length;
  document.getElementById("pending").textContent =
    snapshot.pending_approvals || 0;

  const health = snapshot.health || {};
  document.getElementById("health").textContent = health.healthy
    ? "healthy"
    : "degraded: " + (health.unhealthy || []).join(", ");
}

function renderTracks(tracks) {
  const body = document.getElementById("tracks");

  if (!tracks || !tracks.length) {
    body.innerHTML = '<tr><td colspan="8" class="empty">no active tracks</td></tr>';
    return;
  }

  body.innerHTML = tracks.map(function (track) {
    const pos = track.position;
    const id = escapeHtml(track.track_id);
    const locked = track.locked_by
      ? ' <span class="pill">locked: ' + escapeHtml(track.locked_by) + "</span>"
      : "";
    const actions = [
      '<button class="small" data-op="investigate" data-track="' + id + '">investigate</button>',
      track.locked_by
        ? '<button class="small" data-op="unlock" data-track="' + id + '">unlock</button>'
        : '<button class="small primary" data-op="lock" data-track="' + id + '">lock</button>',
      '<button class="small" data-op="engage" data-track="' + id + '">engage</button>',
      '<button class="small" data-op="clear" data-track="' + id + '">clear</button>',
    ].join(" ");
    return [
      '<tr>',
      "<td>" + escapeHtml(track.track_id) + "</td>",
      '<td class="iff-' + escapeHtml(track.iff) + '">' + escapeHtml(track.iff) + locked + "</td>",
      "<td>" + escapeHtml(track.threat_level) + " " +
        Number(track.threat_score).toFixed(2) + "</td>",
      "<td>" + pos.x + ", " + pos.y + ", " + pos.z + "</td>",
      "<td>" + track.observations + "</td>",
      "<td>" + escapeHtml((track.sensors || []).join(" ")) + "</td>",
      "<td>" + escapeHtml(track.engagement_state || "—") + "</td>",
      "<td>" + actions + "</td>",
      "</tr>",
    ].join("");
  }).join("");
}

function renderEngagements(engagements) {
  const body = document.getElementById("engagements");

  if (!engagements || !engagements.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty">none</td></tr>';
    return;
  }

  body.innerHTML = engagements.map(function (item) {
    const pending = item.state === "awaiting_human";
    const actions = pending
      ? '<button class="small primary" data-approve="' + escapeHtml(item.engagement_id) + '">approve</button> ' +
        '<button class="small" data-deny="' + escapeHtml(item.engagement_id) + '">deny</button>'
      : "";

    return [
      "<tr>",
      "<td>" + escapeHtml(item.engagement_id) + "</td>",
      "<td>" + escapeHtml(item.track_id) + "</td>",
      "<td>" + escapeHtml(item.countermeasure) + "</td>",
      "<td>" + escapeHtml(item.state) + "</td>",
      "<td>" + escapeHtml(item.result_summary || "—") + "</td>",
      "<td>" + actions + "</td>",
      "</tr>",
    ].join("");
  }).join("");
}

function renderFleet(fleet) {
  const body = document.getElementById("fleet");

  if (!fleet || !fleet.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty">none</td></tr>';
    return;
  }

  body.innerHTML = fleet.map(function (drone) {
    const pos = drone.position;
    return [
      "<tr>",
      "<td>" + escapeHtml(drone.drone_id) + "</td>",
      "<td>" + escapeHtml(drone.role) + "</td>",
      "<td>" + escapeHtml(drone.state) + "</td>",
      "<td>" + pos.x + ", " + pos.y + ", " + pos.z + "</td>",
      "<td>" + drone.battery_pct + "%</td>",
      "</tr>",
    ].join("");
  }).join("");
}

function renderEvents(events) {
  const log = document.getElementById("log");

  if (!events || !events.length) {
    log.className = "empty";
    log.textContent = "no events";
    return;
  }

  log.className = "";
  log.innerHTML = events.slice(-40).map(function (event) {
    return (
      '<div>' +
      escapeHtml(event.occurred_at_utc) + " " +
      escapeHtml(event.event) + " " +
      escapeHtml(event.track_id) +
      (event.iff_status ? " iff=" + escapeHtml(event.iff_status) : "") +
      (event.detail ? " " + escapeHtml(event.detail) : "") +
      "</div>"
    );
  }).join("");
}

/* ------------------------------------------------------------------ */
/* polling                                                            */
/* ------------------------------------------------------------------ */

async function refresh() {
  if (!token()) {
    message("Enter the bearer token to connect.");
    return;
  }

  try {
    const snapshot = await api("/snapshot");

    message("");
    renderState(snapshot);
    renderTracks(snapshot.tracks);
    renderEngagements(snapshot.engagements);
    renderFleet(snapshot.fleet);

    pollCount += 1;

    if (snapshot.session_id && snapshot.session_id !== lastSessionId) {
      lastSessionId = snapshot.session_id;
      pollCount = 0;
    }

    if (lastSessionId && pollCount % 2 === 0) {
      const events = await api(
        "/sessions/" + encodeURIComponent(lastSessionId) + "/events"
      );
      renderEvents(events.events);
    }

  } catch (error) {
    message(error.message);
  }
}

function startPolling() {
  if (pollTimer !== null) {
    return;
  }

  pollTimer = setInterval(refresh, POLL_MS);
  refresh();
}

/* ------------------------------------------------------------------ */
/* commands                                                           */
/* ------------------------------------------------------------------ */

async function startSession() {
  try {
    const body = {
      scenario: document.getElementById("scenario").value,
      mode: document.getElementById("mode").value,
      designate: document.getElementById("designate").value,
      operator: document.getElementById("operator").value,
      duration_s: Number(document.getElementById("duration").value),
    };

    const session = await api("/session/start", {
      method: "POST",
      body: JSON.stringify(body),
    });

    message("Session " + session.session_id + " started.");
    await refresh();

  } catch (error) {
    message(error.message);
  }
}

async function stopSession() {
  if (!window.confirm("Abort all engagements and stop the session?")) {
    return;
  }

  try {
    const result = await api("/emergency-stop", { method: "POST" });
    message(
      "Emergency stop: " + result.aborted_engagements +
      " engagement(s) aborted."
    );
    await refresh();

  } catch (error) {
    message(error.message);
  }
}

async function act(action, engagementId) {
  try {
    await api(
      "/engagements/" + encodeURIComponent(engagementId) + "/" + action,
      { method: "POST" }
    );
    await refresh();

  } catch (error) {
    message(error.message);
  }
}

/* ------------------------------------------------------------------ */
/* operator commands                                                  */
/* ------------------------------------------------------------------ */

function operatorName() {
  return (localStorage.getItem("aegis.operator") || "").trim();
}

function setOperatorName(value) {
  localStorage.setItem("aegis.operator", value);
}

async function operate(op, trackId) {
  const operator = operatorName();

  if (!operator) {
    message("Set an operator name before commanding.");
    return;
  }

  try {
    await api(
      "/tracks/" + encodeURIComponent(trackId) + "/" + op +
        "?operator=" + encodeURIComponent(operator),
      { method: "POST" }
    );
    message(op + " " + trackId + " accepted");
    await refresh();

  } catch (error) {
    message(op + " refused: " + error.message);
  }
}

/* ------------------------------------------------------------------ */
/* wiring                                                             */
/* ------------------------------------------------------------------ */

document.addEventListener("DOMContentLoaded", function () {
  document.getElementById("token").value = token();
  document.getElementById("operator-name").value = operatorName();

  document.getElementById("operator-name").addEventListener("change", function () {
    setOperatorName(document.getElementById("operator-name").value.trim());
    message("");
  });

  document.getElementById("tracks").addEventListener("click", function (event) {
    const button = event.target.closest("[data-op]");

    if (button) {
      operate(button.dataset.op, button.dataset.track);
    }
  });

  document.getElementById("save-token").addEventListener("click", function () {
    setToken(document.getElementById("token").value.trim());
    message("");
    refresh();
  });

  document.getElementById("clear-token").addEventListener("click", function () {
    clearToken();
    document.getElementById("token").value = "";
    message("Token cleared.");
  });

  document.getElementById("start").addEventListener("click", startSession);
  document.getElementById("stop").addEventListener("click", stopSession);

  document.getElementById("engagements").addEventListener(
    "click",
    function (event) {
      const approve = event.target.getAttribute("data-approve");
      const deny = event.target.getAttribute("data-deny");

      if (approve) {
        act("approve", approve);
      } else if (deny) {
        act("deny", deny);
      }
    }
  );

  startPolling();
});
