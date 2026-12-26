"""Tests for the operator console API.

The console is the only part of Aegis whose control routes can change
what the system does, so authentication is tested before behaviour.
"""

import base64
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aegis.api.console_routes import create_console_router
from aegis.api.server import create_app
from aegis.perception.detector import Detection2D, StubDetector
from aegis.perception.onboard_camera import OnboardCameraPipeline
from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.service import AegisService

TOKEN_ENV = "AEGIS_CONSOLE_TOKEN"
TOKEN = "console-test-token"


def _close_scenario(name: str) -> Scenario:
    return Scenario(
        name=name,
        description="contact inside the zone",
        duration_s=8.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(150.0, 100.0, 70.0),
                velocity=(-6.0, -4.0, 0.0),
            )
        ],
    )


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def service(tmp_path) -> AegisService:
    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    return AegisService(
        config=config,
        database_path=tmp_path / "sessions.sqlite3",
        config_path=str(DEFAULT_RUNTIME_CONFIG_PATH),
        scenario_factory=_close_scenario,
    )


@pytest.fixture
def client(service):
    @asynccontextmanager
    async def lifespan(_app):
        yield
        await service.shutdown()

    app = FastAPI(lifespan=lifespan)
    app.include_router(create_console_router(lambda: service))

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def token_environment():
    previous = os.environ.get(TOKEN_ENV)
    os.environ[TOKEN_ENV] = TOKEN

    try:
        yield

    finally:
        if previous is None:
            os.environ.pop(TOKEN_ENV, None)
        else:
            os.environ[TOKEN_ENV] = previous


# ---------------------------------------------------------------------------
# authentication
# ---------------------------------------------------------------------------


def test_console_is_disabled_without_a_token(
    client, monkeypatch
):
    monkeypatch.delenv(TOKEN_ENV, raising=False)

    response = client.get("/console/api/snapshot")

    assert response.status_code == 503


def test_snapshot_requires_a_token(client):
    response = client.get("/console/api/snapshot")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_wrong_token_is_rejected(client):
    response = client.get(
        "/console/api/snapshot",
        headers={"Authorization": "Bearer wrong"},
    )

    assert response.status_code == 401


def test_control_routes_require_a_token(client):
    response = client.post("/console/api/emergency-stop")

    assert response.status_code == 401


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------


def test_idle_snapshot(client):
    response = client.get(
        "/console/api/snapshot", headers=_auth()
    )

    assert response.status_code == 200

    body = response.json()

    assert body["state"] == "idle"
    assert body["tracks"] == []
    assert body["engagements"] == []
    assert body["fleet"] == []
    assert "operating_volume" in body
    assert "geofences" in body
    assert "site_id" in body
    assert "config_path" in body


def _server_client(tmp_path, **kwargs) -> TestClient:
    return TestClient(
        create_app(
            database_path=tmp_path / "server-sessions.sqlite3",
            **kwargs,
        )
    )


def test_server_defaults_to_the_bamako_site(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("AEGIS_CONFIG_PATH", raising=False)

    with _server_client(tmp_path) as server_client:
        response = server_client.get(
            "/console/api/snapshot", headers=_auth()
        )

    assert response.status_code == 200

    body = response.json()

    assert body["site_id"] == "bamako-range-01"
    assert Path(body["config_path"]) == Path("configs/site.json")


def test_server_falls_back_to_runtime_when_site_is_absent(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("AEGIS_CONFIG_PATH", raising=False)
    monkeypatch.setattr(
        "aegis.runtime.service.DEFAULT_SITE_CONFIG_PATH",
        tmp_path / "site.json",
    )

    with _server_client(tmp_path) as server_client:
        response = server_client.get(
            "/console/api/snapshot", headers=_auth()
        )

    assert response.status_code == 200

    body = response.json()

    assert Path(body["config_path"]) == Path("configs/runtime.json")
    assert body["site_id"] is None


def test_config_path_environment_overrides_the_site(
    monkeypatch, tmp_path
):
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["site_id"] = "override-range"
    override = tmp_path / "override.json"
    override.write_text(
        json.dumps(document), encoding="utf-8"
    )
    monkeypatch.setenv("AEGIS_CONFIG_PATH", str(override))

    with _server_client(tmp_path) as server_client:
        response = server_client.get(
            "/console/api/snapshot", headers=_auth()
        )

    assert response.status_code == 200

    body = response.json()

    assert body["site_id"] == "override-range"
    assert Path(body["config_path"]) == override


def test_explicit_config_path_beats_the_environment(
    monkeypatch, tmp_path
):
    monkeypatch.setenv(
        "AEGIS_CONFIG_PATH", str(tmp_path / "missing.json")
    )

    with _server_client(
        tmp_path, config_path=Path("configs/site.json")
    ) as server_client:
        response = server_client.get(
            "/console/api/snapshot", headers=_auth()
        )

    assert response.status_code == 200
    assert response.json()["site_id"] == "bamako-range-01"


def test_missing_environment_config_fails_loudly(
    monkeypatch, tmp_path
):
    missing = tmp_path / "missing.json"
    monkeypatch.setenv("AEGIS_CONFIG_PATH", str(missing))

    with pytest.raises(
        FileNotFoundError, match="AEGIS_CONFIG_PATH"
    ) as error:
        create_app(database_path=tmp_path / "sessions.sqlite3")

    assert str(missing) in str(error.value)


def test_invalid_environment_config_fails_loudly(
    monkeypatch, tmp_path
):
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("AEGIS_CONFIG_PATH", str(invalid))

    with pytest.raises(ValueError, match="AEGIS_CONFIG_PATH"):
        create_app(database_path=tmp_path / "sessions.sqlite3")


def test_snapshot_keeps_running_when_mavlink_is_disconnected(
    tmp_path,
):
    service = AegisService(
        config_path=Path("configs/site.json"),
        database_path=tmp_path / "site-sessions.sqlite3",
        scenario_factory=_close_scenario,
    )

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await service.shutdown()

    app = FastAPI(lifespan=lifespan)
    app.include_router(create_console_router(lambda: service))

    with TestClient(app) as client:
        started = client.post(
            "/console/api/session/start",
            headers=_auth(),
            json={
                "scenario": "intruder",
                "mode": "advisory",
                "duration_s": 5.0,
            },
        )

        assert started.status_code == 200

        response = client.get(
            "/console/api/snapshot", headers=_auth()
        )

    assert response.status_code == 200

    fleet = response.json()["fleet"]

    assert fleet

    for vehicle in fleet:
        assert vehicle["connected"] is False
        assert vehicle["state"] == "disconnected"
        assert vehicle["position"] == {
            "x": 0.0,
            "y": 0.0,
            "z": 0.0,
        }
        assert vehicle["x"] == 0.0
        assert vehicle["y"] == 0.0
        assert vehicle["z"] == 0.0
        assert vehicle["authority"] in {
            "safe",
            "aegis",
            "manual",
        }
        assert "error" in vehicle


def test_snapshot_vehicles_expose_tactical_fields(
    client, service
):
    response = client.post(
        "/console/api/session/start",
        headers=_auth(),
        json={
            "scenario": "intruder",
            "mode": "advisory",
            "duration_s": 5.0,
        },
    )
    assert response.status_code == 200

    snapshot = client.get(
        "/console/api/snapshot", headers=_auth()
    ).json()

    assert "operating_volume" in snapshot
    assert snapshot["geofences"]
    if snapshot["operating_volume"] is not None:
        assert snapshot["operating_volume"]["vertices"]
    fleet = {
        vehicle["drone_id"]: vehicle
        for vehicle in snapshot["fleet"]
    }

    phases = {
        "idle",
        "mid_course",
        "terminal_handoff",
        "deadman_hold",
        "pilot_override",
    }
    lock_states = {"idle", "investigating", "locked"}

    for vehicle in fleet.values():
        assert vehicle["guidance_phase"] in phases
        assert "target_track_id" in vehicle
        assert "target_range_m" in vehicle
        assert "handoff_range_m" in vehicle
        assert "engagement_range_m" in vehicle
        assert vehicle["authority"] in {
            "safe",
            "aegis",
            "manual",
        }
        assert vehicle["flight_mode"]
        camera = vehicle["camera_status"]
        assert set(camera) == {
            "active",
            "fps",
            "last_error",
            "detections",
        }
        assert isinstance(camera["active"], bool)
        assert isinstance(camera["fps"], (int, float))
        assert camera["last_error"] is None or isinstance(
            camera["last_error"], str
        )
        assert isinstance(camera["detections"], list)

    assert fleet["sentinel_01"]["sentinel_lock_state"] in lock_states
    assert fleet["interceptor_01"]["sentinel_lock_state"] is None


def test_camera_frame_requires_a_token(client):
    response = client.get(
        "/console/api/vehicles/interceptor_01/camera/frame"
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_camera_frame_is_404_without_a_stream(client):
    response = client.get(
        "/console/api/vehicles/interceptor_01/camera/frame",
        headers=_auth(),
    )

    assert response.status_code == 404
    assert "camera stream" in response.json()["detail"]


def test_live_console_assets_expose_tactical_surfaces():
    root = Path(__file__).resolve().parents[1]
    html = (
        root / "src" / "aegis" / "api" / "static" / "console.html"
    ).read_text(encoding="utf-8")
    script = (
        root / "src" / "aegis" / "api" / "static" / "console.js"
    ).read_text(encoding="utf-8")

    for element_id in (
        "tactical-map",
        "camera-vehicle",
        "camera-canvas",
        "fleet-cards",
        "roe-bar",
        "site-badge",
    ):
        assert f'id="{element_id}"' in html

    for marker in (
        "renderTacticalMap",
        "renderFleetCards",
        "renderRoeBar",
        "refreshCamera",
        "snapshot.site_id",
        "/camera/frame?format=json",
        "/emergency-stop",
    ):
        assert marker in script


def test_camera_frame_returns_jpeg_and_metadata(
    client, service
):
    response = client.post(
        "/console/api/session/start",
        headers=_auth(),
        json={
            "scenario": "intruder",
            "mode": "advisory",
            "duration_s": 5.0,
        },
    )
    assert response.status_code == 200

    runner = service.runner
    assert runner is not None

    pipeline = OnboardCameraPipeline(
        StubDetector(
            [
                Detection2D(
                    u_px=32.0,
                    v_px=24.0,
                    label="drone",
                    confidence=0.95,
                    width_px=18.0,
                    height_px=10.0,
                )
            ]
        )
    )
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    frame[:, :, 1] = 80
    pipeline.process_frame(frame)
    runner.components.drones[
        "interceptor_01"
    ].bind_onboard_camera(pipeline)

    jpeg = client.get(
        "/console/api/vehicles/interceptor_01/camera/frame",
        headers=_auth(),
    )

    assert jpeg.status_code == 200
    assert jpeg.headers["content-type"] == "image/jpeg"
    assert jpeg.content.startswith(b"\xff\xd8")
    assert len(jpeg.content) > 100

    metadata = client.get(
        "/console/api/vehicles/interceptor_01/camera/frame",
        headers=_auth(),
        params={"format": "json"},
    )

    assert metadata.status_code == 200
    payload = metadata.json()
    assert payload["drone_id"] == "interceptor_01"
    assert payload["width"] == 64
    assert payload["height"] == 48
    assert payload["detections"][0]["label"] == "drone"
    assert base64.b64decode(
        payload["image_base64"]
    ).startswith(b"\xff\xd8")

    negotiated = client.get(
        "/console/api/vehicles/interceptor_01/camera/frame",
        headers={
            **_auth(),
            "Accept": "application/json",
        },
    )
    assert negotiated.status_code == 200
    assert negotiated.headers["content-type"].startswith(
        "application/json"
    )

    snapshot = client.get(
        "/console/api/snapshot", headers=_auth()
    ).json()
    interceptor = next(
        vehicle
        for vehicle in snapshot["fleet"]
        if vehicle["drone_id"] == "interceptor_01"
    )
    assert interceptor["camera_status"]["active"] is True
    assert (
        interceptor["camera_status"]["detections"][0]["label"]
        == "drone"
    )


def test_commands_need_a_session(client):
    response = client.post(
        "/console/api/emergency-stop", headers=_auth()
    )

    assert response.status_code == 409


# ---------------------------------------------------------------------------
# a session
# ---------------------------------------------------------------------------


def test_session_lifecycle_through_the_api(client, service):
    response = client.post(
        "/console/api/session/start",
        headers=_auth(),
        json={
            "scenario": "intruder",
            "mode": "advisory",
            "duration_s": 1.5,
        },
    )

    assert response.status_code == 200

    session = response.json()
    session_id = session["session_id"]

    assert session["status"] == "running"
    assert service.state == "running"

    # a second session is refused while one is running
    second = client.post(
        "/console/api/session/start",
        headers=_auth(),
        json={"scenario": "intruder", "duration_s": 1.5},
    )

    assert second.status_code == 409

    deadline = time.monotonic() + 20.0

    while time.monotonic() < deadline and service.state == "running":
        time.sleep(0.05)

    assert service.state == "completed"

    listed = client.get(
        "/console/api/sessions", headers=_auth()
    ).json()

    assert any(
        item["session_id"] == session_id
        for item in listed["sessions"]
    )

    detail = client.get(
        f"/console/api/sessions/{session_id}", headers=_auth()
    ).json()

    assert detail["status"] == "completed"

    engagements = client.get(
        f"/console/api/sessions/{session_id}/engagements",
        headers=_auth(),
    )

    assert engagements.status_code == 200
    assert engagements.json()["engagements"] == []

    events = client.get(
        f"/console/api/sessions/{session_id}/events",
        headers=_auth(),
    )

    assert events.status_code == 200
    assert isinstance(events.json()["events"], list)


def test_unknown_session_returns_404(client):
    response = client.get(
        "/console/api/sessions/S-nope", headers=_auth()
    )

    assert response.status_code == 404


def test_unknown_engagement_returns_404(client, service):
    client.post(
        "/console/api/session/start",
        headers=_auth(),
        json={
            "scenario": "intruder",
            "mode": "supervised",
            "duration_s": 3.0,
        },
    )

    response = client.post(
        "/console/api/engagements/ENG-9999/approve",
        headers=_auth(),
    )

    assert response.status_code == 404


def test_console_page_is_served_as_utf8_html():
    from aegis.api.server import app as server_app

    with TestClient(server_app) as server_client:
        response = server_client.get(
            "/console", follow_redirects=False
        )

    assert response.status_code == 200
    assert (
        response.headers["content-type"]
        == "text/html; charset=utf-8"
    )
    assert response.text.lstrip().startswith("<!DOCTYPE html>")
    head = response.text.split("<head>", 1)[1].lstrip()
    assert head.startswith('<meta charset="utf-8" />')
    assert "Aegis Operator Console" in response.text


def test_console_script_is_served_from_its_relative_url():
    from aegis.api.server import app as server_app

    with TestClient(server_app) as server_client:
        response = server_client.get("/console.js")

    assert response.status_code == 200
    assert (
        response.headers["content-type"]
        == "application/javascript; charset=utf-8"
    )
    assert "renderState" in response.text
    assert "renderTacticalMap" in response.text
