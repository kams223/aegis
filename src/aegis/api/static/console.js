"use strict";

const TOKEN_KEY = "aegis-console-token";
const API = "/console/api";
const POLL_MS = 500;
const CAMERA_POLL_MS = 250;

let pollTimer = null;
let cameraTimer = null;
let pollCount = 0;
let lastSessionId = null;
let latestSnapshot = null;
let cameraVehicle = "";
let cameraBusy = false;
let cameraFrame = null;
let mapZoom = 1;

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
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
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

  const siteBadge = document.getElementById("site-badge");
  if (siteBadge) {
    siteBadge.textContent = "site: " + (snapshot.site_id || "unassigned");
    siteBadge.title = snapshot.config_path || "Active runtime configuration";
  }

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

function authorityLabel(value) {
  const labels = { aegis: "AEGIS", manual: "MANUAL", safe: "SAFE" };
  return labels[String(value || "").toLowerCase()] || String(value || "SAFE").toUpperCase();
}

function guidanceLabel(phase) {
  const labels = {
    terminal_handoff: "50 Hz TERMINAL PN",
    mid_course: "MID-COURSE INTERCEPT",
    deadman_hold: "DEADMAN HOLD",
    pilot_override: "PILOT OVERRIDE",
    idle: "IDLE",
  };
  return labels[phase] || String(phase || "IDLE").toUpperCase();
}

function threatFactorRows(threat) {
  if (!threat || !threat.factors) {
    return "";
  }

  const labels = {
    classification: "Classification",
    airspace: "Airspace violation",
    trajectory: "Trajectory",
    size: "Size",
    behavior: "Behavior",
  };

  return Object.keys(labels).map(function (key) {
    const factor = threat.factors[key];
    if (!factor) {
      return "";
    }
    const rationale = factor.rationale
      ? " - " + escapeHtml(factor.rationale)
      : "";
    return (
      "<li><strong>" + labels[key] + "</strong> " +
      Number(factor.score || 0).toFixed(2) + rationale +
      "</li>"
    );
  }).join("");
}

function renderRoeBar(snapshot) {
  const bar = document.getElementById("roe-bar");
  if (!bar) {
    return;
  }

  const pending = snapshot.pending || [];
  if (!pending.length) {
    bar.innerHTML = '<div class="empty">No human approval is pending.</div>';
    return;
  }

  bar.innerHTML = pending.map(function (item) {
    const threat = item.threat || null;
    const factors = threatFactorRows(threat);
    const summary = item.threat_rationale ||
      (threat && threat.summary) || "No threat rationale supplied.";
    return [
      '<article class="roe-card">',
      "<h3>" + escapeHtml(item.engagement_id) +
        " - " + escapeHtml(item.countermeasure || "countermeasure pending") +
        "</h3>",
      "<div>Track <code>" + escapeHtml(item.track_id) +
        "</code> / " + escapeHtml(item.interceptor_id) +
        " / " + Number(item.seconds_remaining || 0).toFixed(1) +
        " s remaining</div>",
      "<p>" + escapeHtml(summary) + "</p>",
      factors ? "<ul>" + factors + "</ul>" : "",
      '<div class="roe-actions">',
      '<button class="primary" data-approve="' +
        escapeHtml(item.engagement_id) + '">Approve</button>',
      '<button class="danger" data-deny="' +
        escapeHtml(item.engagement_id) + '">Deny</button>',
      "</div>",
      "</article>",
    ].join("");
  }).join("");
}

function renderCameraSelect(fleet) {
  const select = document.getElementById("camera-vehicle");
  if (!select) {
    return;
  }

  const vehicles = fleet || [];
  const signature = vehicles.map(function (drone) {
    return drone.drone_id + ":" + drone.role;
  }).join("|");

  if (select.dataset.signature === signature && select.options.length) {
    return;
  }
  select.dataset.signature = signature;

  if (!vehicles.length) {
    select.innerHTML = '<option value="">no vehicles</option>';
    select.disabled = true;
    cameraVehicle = "";
    hideCamera("No live camera feed");
    return;
  }

  select.disabled = false;
  const previous = select.value || cameraVehicle;
  select.innerHTML = vehicles.map(function (drone) {
    return '<option value="' + escapeHtml(drone.drone_id) + '">' +
      escapeHtml(drone.drone_id) + " - " + escapeHtml(drone.role) +
      "</option>";
  }).join("");

  if (previous && vehicles.some(function (drone) {
    return drone.drone_id === previous;
  })) {
    select.value = previous;
  } else {
    const preferred = vehicles.find(function (drone) {
      return drone.role === "interceptor";
    }) || vehicles[0];
    select.value = preferred.drone_id;
  }
  cameraVehicle = select.value;
}

function renderFleetCards(fleet) {
  const container = document.getElementById("fleet-cards");
  if (!container) {
    return;
  }

  if (!fleet || !fleet.length) {
    container.innerHTML = '<div class="empty">none</div>';
    return;
  }

  container.innerHTML = fleet.map(function (drone) {
    const phase = drone.guidance_phase || "idle";
    const camera = drone.camera_status || {};
    const cameraSummary = camera.active
      ? "LIVE - " + Number(camera.fps || 0).toFixed(1) + " fps - " +
        (camera.detections || []).length + " detection(s)"
      : "No live camera feed" +
        (camera.last_error ? " - " + camera.last_error : "");

    let rangeHtml = "";
    const range = drone.target_range_m;
    const handoff = drone.handoff_range_m;
    const engagement = drone.engagement_range_m;

    if (
      range !== null && range !== undefined &&
      handoff !== null && handoff !== undefined &&
      engagement !== null && engagement !== undefined
    ) {
      const span = Math.max(0.1, Number(handoff) - Number(engagement));
      const progress = Math.max(0, Math.min(100,
        ((Number(handoff) - Number(range)) / span) * 100));
      rangeHtml =
        '<dt>Target range</dt><dd>' + Number(range).toFixed(1) +
        " m</dd><div class=\"range-track\"><div class=\"range-fill\" style=\"width:" +
        progress.toFixed(1) + "%\"></div></div>" +
        "<small>" + Number(handoff).toFixed(0) +
        " m handoff -> " + Number(engagement).toFixed(0) +
        " m engage</small>";
    } else {
      rangeHtml = '<dt>Target range</dt><dd>' +
        (drone.target_track_id
          ? "Unavailable"
          : "No active target") + "</dd>";
    }

    const lockHtml = drone.role === "sentinel"
      ? "<dt>Seeker lock</dt><dd>" +
        escapeHtml(drone.sentinel_lock_state || "idle") + "</dd>"
      : "";

    return [
      '<article class="fleet-card' +
        (drone.drone_id === cameraVehicle ? " selected" : "") +
        '" data-fleet="' + escapeHtml(drone.drone_id) + '">',
      "<header><h3>" + escapeHtml(drone.drone_id) +
        "</h3><span class=\"role\">" + escapeHtml(drone.role) +
        "</span></header>",
      "<div>",
      '<span class="chip ' + escapeHtml(String(drone.authority || "safe").toLowerCase()) +
        '">' + escapeHtml(authorityLabel(drone.authority)) + "</span> ",
      '<span class="chip">' + escapeHtml(drone.flight_mode || "UNKNOWN") +
        "</span> ",
      '<span class="chip guidance ' + escapeHtml(phase) + '">' +
        escapeHtml(guidanceLabel(phase)) + "</span>",
      "</div>",
      "<dl>",
      "<dt>State</dt><dd>" + escapeHtml(drone.state) + "</dd>",
      "<dt>Battery</dt><dd>" + escapeHtml(drone.battery_pct) + "%</dd>",
      "<dt>Target</dt><dd>" +
        escapeHtml(drone.target_track_id || "none") + "</dd>",
      rangeHtml,
      lockHtml,
      "<dt>Camera</dt><dd>" + escapeHtml(cameraSummary) + "</dd>",
      "</dl>",
      '<button type="button" data-camera-drone="' +
        escapeHtml(drone.drone_id) + '">Focus seeker</button>',
      "</article>",
    ].join("");
  }).join("");
}

function hideCamera(messageText) {
  const canvas = document.getElementById("camera-canvas");
  const empty = document.getElementById("camera-empty");
  const status = document.getElementById("camera-status");
  if (canvas) {
    canvas.style.display = "none";
    cameraFrame = null;
  }
  if (empty) {
    empty.style.display = "flex";
  }
  if (status) {
    status.textContent = messageText || "No live camera feed";
  }
}

function renderCamera(data) {
  const canvas = document.getElementById("camera-canvas");
  const empty = document.getElementById("camera-empty");
  const status = document.getElementById("camera-status");
  if (!canvas || !data || !data.image_base64) {
    hideCamera("No live camera feed");
    return;
  }

  const image = new Image();
  image.onload = function () {
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    const context = canvas.getContext("2d");
    context.drawImage(image, 0, 0);

    const width = canvas.width;
    const height = canvas.height;
    const line = Math.max(1, Math.round(Math.max(width, height) / 420));
    const cx = width / 2;
    const cy = height / 2;

    context.strokeStyle = "#3fb950";
    context.lineWidth = line;
    context.beginPath();
    context.moveTo(cx - 18, cy);
    context.lineTo(cx + 18, cy);
    context.moveTo(cx, cy - 18);
    context.lineTo(cx, cy + 18);
    context.stroke();
    context.beginPath();
    context.arc(cx, cy, 13, 0, Math.PI * 2);
    context.stroke();

    context.font = Math.max(10, Math.round(height / 36)) + "px monospace";
    (data.detections || []).forEach(function (detection) {
      const u = Number(detection.u_px || 0);
      const v = Number(detection.v_px || 0);
      const boxWidth = Number(detection.width_px || 0);
      const boxHeight = Number(detection.height_px || 0);
      context.strokeStyle = "#f0a657";
      context.lineWidth = Math.max(1, line + 1);
      context.strokeRect(
        u - boxWidth / 2,
        v - boxHeight / 2,
        Math.max(4, boxWidth),
        Math.max(4, boxHeight)
      );
      context.fillStyle = "#f0a657";
      context.fillText(
        String(detection.label || "object") + " " +
          Number(detection.confidence || 0).toFixed(2),
        Math.max(2, u - boxWidth / 2),
        Math.max(12, v - boxHeight / 2 - 4)
      );
    });

    canvas.style.display = "block";
    if (empty) {
      empty.style.display = "none";
    }
    cameraFrame = data;
    if (status) {
      const camera = data.camera || {};
      status.textContent =
        "LIVE seeker - " + Number(camera.fps || 0).toFixed(1) +
        " fps - " + (data.detections || []).length + " detection(s)" +
        (camera.last_error ? " - " + camera.last_error : "");
    }
  };
  image.onerror = function () {
    hideCamera("No live camera feed");
  };
  image.src = "data:image/jpeg;base64," + data.image_base64;
}

async function refreshCamera() {
  if (cameraBusy) {
    return;
  }

  const select = document.getElementById("camera-vehicle");
  const vehicle = select ? select.value : "";
  if (!token() || !vehicle || !latestSnapshot) {
    hideCamera("No live camera feed");
    return;
  }

  cameraBusy = true;
  try {
    const data = await api(
      "/vehicles/" + encodeURIComponent(vehicle) +
        "/camera/frame?format=json"
    );
    const current = select ? select.value : "";
    if (current === vehicle) {
      renderCamera(data);
    }
  } catch (error) {
    hideCamera("No live camera feed");
  } finally {
    cameraBusy = false;
  }
}

const IFF_COLOURS = {
  friendly_aegis: "#3fb950",
  friendly_registered: "#3fb950",
  hostile: "#f85149",
  unknown: "#d29922",
};

function tacticalExtent(snapshot) {
  let extent = 200;

  function bump(x, y) {
    extent = Math.max(extent, Math.abs(Number(x) || 0) + 20,
      Math.abs(Number(y) || 0) + 20);
  }

  if (snapshot.operating_volume) {
    (snapshot.operating_volume.vertices || []).forEach(function (point) {
      bump(point[0], point[1]);
    });
  }
  (snapshot.geofences || []).forEach(function (zone) {
    (zone.vertices || []).forEach(function (point) {
      bump(point[0], point[1]);
    });
  });
  (snapshot.tracks || []).forEach(function (track) {
    bump(track.position.x, track.position.y);
  });
  (snapshot.fleet || []).forEach(function (drone) {
    bump(drone.position.x, drone.position.y);
  });
  return extent;
}

function renderTacticalMap(snapshot) {
  const svg = document.getElementById("tactical-map");
  if (!svg) {
    return;
  }

  const ns = "http://www.w3.org/2000/svg";
  const extent = tacticalExtent(snapshot);
  const half = extent / mapZoom;
  svg.setAttribute("viewBox",
    (-half).toFixed(2) + " " + (-half).toFixed(2) + " " +
    (2 * half).toFixed(2) + " " + (2 * half).toFixed(2));
  svg.replaceChildren();

  function node(name, attrs, text) {
    const element = document.createElementNS(ns, name);
    Object.keys(attrs || {}).forEach(function (key) {
      element.setAttribute(key, attrs[key]);
    });
    if (text !== undefined && text !== null) {
      element.textContent = text;
    }
    return element;
  }

  const defs = node("defs");
  const marker = node("marker", {
    id: "arrow-head", markerWidth: "6", markerHeight: "6",
    refX: "5", refY: "3", orient: "auto",
  });
  marker.appendChild(node("polygon", {
    points: "0,0 6,3 0,6", fill: "#f85149",
  }));
  defs.appendChild(marker);
  svg.appendChild(defs);

  const gridStep = Math.max(25, extent / 4);
  for (let value = -extent; value <= extent; value += gridStep) {
    svg.appendChild(node("line", {
      x1: value, y1: -extent, x2: value, y2: extent,
      class: "grid-line",
    }));
    svg.appendChild(node("line", {
      x1: -extent, y1: value, x2: extent, y2: value,
      class: "grid-line",
    }));
  }

  function addZone(zone, className) {
    if (!zone || !zone.vertices || zone.vertices.length < 3) {
      return;
    }
    const points = zone.vertices.map(function (point) {
      return Number(point[0]) + "," + (-Number(point[1]));
    }).join(" ");
    const polygon = node("polygon", {
      points: points, class: className,
    });
    polygon.appendChild(node("title", {}, zone.name || className));
    svg.appendChild(polygon);
  }

  addZone(snapshot.operating_volume, "zone-operating");
  (snapshot.geofences || []).forEach(function (zone) {
    addZone(zone, "zone-protected");
  });

  const tracks = {};
  (snapshot.tracks || []).forEach(function (track) {
    tracks[track.track_id] = track;
  });
  const fleet = {};
  (snapshot.fleet || []).forEach(function (drone) {
    fleet[drone.drone_id] = drone;
  });

  (snapshot.fleet || []).forEach(function (drone) {
    const target = drone.target_track_id ? tracks[drone.target_track_id] : null;
    if (!target) {
      return;
    }
    const x1 = Number(drone.position.x);
    const y1 = -Number(drone.position.y);
    const x2 = Number(target.position.x);
    const y2 = -Number(target.position.y);

    if (drone.role === "sentinel" && target.iff === "unknown") {
      svg.appendChild(node("line", {
        x1: x1, y1: y1, x2: x2, y2: y2,
        class: "investigation",
      }));
    }
    if (drone.role === "interceptor" && target.iff === "hostile") {
      svg.appendChild(node("line", {
        x1: x1, y1: y1, x2: x2, y2: y2,
        class: "intercept", "marker-end": "url(#arrow-head)",
      }));
    }
  });

  (snapshot.tracks || []).forEach(function (track) {
    const x = Number(track.position.x);
    const y = Number(track.position.y);
    const colour = IFF_COLOURS[track.iff] || IFF_COLOURS.unknown;
    const group = node("g", {"data-track-id": track.track_id});
    group.appendChild(node("title", {},
      track.track_id + " " + track.iff + " threat " +
      Number(track.threat_score).toFixed(2)));

    const covariance = track.covariance || {};
    const position = covariance.position || {};
    const rx = Math.max(5, Math.sqrt(Math.max(0.1, Number(position.x || 1))) * 2);
    const ry = Math.max(5, Math.sqrt(Math.max(0.1, Number(position.y || 1))) * 2);
    group.appendChild(node("ellipse", {
      cx: x, cy: -y, rx: rx, ry: ry,
      class: "covariance", stroke: colour,
    }));
    group.appendChild(node("line", {
      x1: x, y1: -y,
      x2: x + Number(track.velocity.vx) * 2,
      y2: -(y + Number(track.velocity.vy) * 2),
      class: "track-vector", stroke: colour,
    }));
    group.appendChild(node("circle", {
      cx: x, cy: -y, r: 5, fill: colour,
      stroke: "#090d13", "stroke-width": 1,
    }));
    group.appendChild(node("text", {
      x: x + 9, y: -y - 8, class: "map-label", fill: colour,
    }, track.track_id + " " + String(track.iff || "unknown").toUpperCase()));
    svg.appendChild(group);
  });

  (snapshot.fleet || []).forEach(function (drone) {
    const x = Number(drone.position.x);
    const y = -Number(drone.position.y);
    const isSentinel = drone.role === "sentinel";
    const colour = isSentinel ? "#58a6ff" : "#f0a657";
    const handoff = drone.handoff_range_m;
    const range = drone.target_range_m;

    if (handoff !== null && handoff !== undefined) {
      const ring = node("circle", {
        cx: x, cy: y, r: Number(handoff),
        class: "handoff-ring" +
          ((range !== null && range !== undefined &&
            Number(range) <= Number(handoff)) ? " inside" : ""),
      });
      ring.appendChild(node("title", {}, "50 m terminal handoff ring"));
      svg.appendChild(ring);
    }

    const group = node("g", {"data-drone": drone.drone_id});
    group.appendChild(node("title", {},
      drone.drone_id + " " + drone.role + " " +
      (drone.guidance_phase || "idle")));
    let shape;
    if (isSentinel) {
      shape = node("circle", {
        cx: x, cy: y, r: 7, fill: colour,
        class: "vehicle" + (drone.drone_id === cameraVehicle ? " selected" : ""),
      });
    } else {
      shape = node("polygon", {
        points: (x) + "," + (y - 8) + " " + (x + 7) + "," + (y + 6) +
          " " + (x - 7) + "," + (y + 6),
        fill: colour,
        class: "vehicle" + (drone.drone_id === cameraVehicle ? " selected" : ""),
      });
    }
    group.appendChild(shape);
    group.appendChild(node("text", {
      x: x + 10, y: y + 4, class: "map-label", fill: "#e6edf3",
    }, drone.drone_id));
    svg.appendChild(group);
  });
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
    latestSnapshot = snapshot;

    message("");
    renderState(snapshot);
    renderTracks(snapshot.tracks);
    renderEngagements(snapshot.engagements);
    renderFleet(snapshot.fleet);
    renderCameraSelect(snapshot.fleet || []);
    renderFleetCards(snapshot.fleet || []);
    renderRoeBar(snapshot);
    renderTacticalMap(snapshot);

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

  document.getElementById("roe-bar").addEventListener(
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

  document.getElementById("camera-vehicle").addEventListener(
    "change", function (event) {
      cameraVehicle = event.target.value;
      refreshCamera();
    }
  );

  document.getElementById("fleet-cards").addEventListener(
    "click", function (event) {
      const focus = event.target.closest("[data-camera-drone]");
      if (!focus) {
        return;
      }
      const vehicle = focus.getAttribute("data-camera-drone");
      const select = document.getElementById("camera-vehicle");
      if (select && vehicle) {
        select.value = vehicle;
        cameraVehicle = vehicle;
        if (latestSnapshot) {
          renderFleetCards(latestSnapshot.fleet || []);
          renderTacticalMap(latestSnapshot);
        }
        refreshCamera();
      }
    }
  );

  function setMapZoom(next) {
    mapZoom = Math.max(0.5, Math.min(4, next));
    if (latestSnapshot) {
      renderTacticalMap(latestSnapshot);
    }
  }

  document.getElementById("map-zoom-in").addEventListener(
    "click", function () { setMapZoom(mapZoom * 1.25); }
  );
  document.getElementById("map-zoom-out").addEventListener(
    "click", function () { setMapZoom(mapZoom / 1.25); }
  );
  document.getElementById("map-zoom-reset").addEventListener(
    "click", function () { setMapZoom(1); }
  );

  document.getElementById("tactical-map").addEventListener(
    "click", function (event) {
      const vehicle = event.target.closest("[data-drone]");
      if (!vehicle) {
        return;
      }
      const droneId = vehicle.getAttribute("data-drone");
      const select = document.getElementById("camera-vehicle");
      if (select && droneId) {
        select.value = droneId;
        cameraVehicle = droneId;
        if (latestSnapshot) {
          renderFleetCards(latestSnapshot.fleet || []);
          renderTacticalMap(latestSnapshot);
        }
        refreshCamera();
      }
    }
  );

  cameraTimer = setInterval(refreshCamera, CAMERA_POLL_MS);
  refreshCamera();
  startPolling();
});
