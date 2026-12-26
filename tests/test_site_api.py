"""Multi-site console routes.

These run only where fastapi is installed, which is CI; locally the
suite skips them rather than failing for want of a dependency.
"""

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from aegis.api.site_routes import create_sites_router  # noqa: E402
from aegis.runtime.service import CameraStreamUnavailable  # noqa: E402
from aegis.runtime.sites import UnknownSite  # noqa: E402

TOKEN_ENV = "AEGIS_CONSOLE_TOKEN"
TOKEN = "s3cret"


class FakeService:
    """The slice of MultiSiteService the routes touch."""

    site_ids = ["alpha"]

    def service(self, site_id):
        if site_id != "alpha":
            raise UnknownSite(site_id)

        return self

    async def snapshot(self):
        return {"state": "idle", "tracks": []}

    async def start_session(self, site_id, **kwargs):
        return {"site_id": site_id, **kwargs}

    async def stop(self, site_id):
        return {"stopped": site_id}

    async def camera_frame(self, site_id, drone_id, **kwargs):
        if drone_id != "interceptor_01":
            raise CameraStreamUnavailable(
                f"no camera stream available for vehicle {drone_id!r}"
            )

        if kwargs.get("metadata"):
            return {
                "content_type": "application/json",
                "drone_id": drone_id,
                "image_base64": "AA==",
            }

        return {
            "content_type": "image/jpeg",
            "content": b"\xff\xd8\xff",
            "drone_id": drone_id,
        }

    def lock(self, site_id, track_id, operator=""):
        return {"track_id": track_id, "operator": operator}

    def engage(self, site_id, track_id, operator=""):
        return {"track_id": track_id, "engaged": True}


def _client(monkeypatch) -> TestClient:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)

    app = FastAPI()
    app.include_router(create_sites_router(lambda: FakeService()))

    return TestClient(app)


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_a_missing_token_is_refused(monkeypatch):
    client = _client(monkeypatch)

    assert client.get("/console/api/sites").status_code == 401


def test_a_wrong_token_is_refused(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites",
        headers={"Authorization": "Bearer wrong"},
    )

    assert response.status_code == 401


def test_an_unset_secret_disables_the_console(monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)

    app = FastAPI()
    app.include_router(create_sites_router(lambda: FakeService()))

    assert TestClient(app).get("/console/api/sites").status_code == 503


def test_sites_are_listed(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites", headers=_auth()
    )

    assert response.status_code == 200
    assert response.json() == {"sites": ["alpha"]}


def test_a_site_snapshot_is_returned(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites/alpha/snapshot", headers=_auth()
    )

    assert response.status_code == 200
    assert response.json()["state"] == "idle"
    assert response.json()["site_id"] == "alpha"


def test_an_unknown_site_is_a_404(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites/charlie/snapshot", headers=_auth()
    )

    assert response.status_code == 404


def test_a_site_camera_frame_is_returned(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites/alpha/vehicles/interceptor_01/camera/frame",
        headers=_auth(),
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content.startswith(b"\xff\xd8")


def test_a_site_camera_json_preview_is_returned(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites/alpha/vehicles/interceptor_01/camera/frame",
        headers=_auth(),
        params={"format": "json"},
    )

    assert response.status_code == 200
    assert response.json()["drone_id"] == "interceptor_01"


def test_an_unavailable_site_camera_is_a_404(monkeypatch):
    client = _client(monkeypatch)

    response = client.get(
        "/console/api/sites/alpha/vehicles/sentinel_01/camera/frame",
        headers=_auth(),
    )

    assert response.status_code == 404
    assert "camera stream" in response.json()["detail"]


def test_a_lock_is_delegated_with_the_operator(monkeypatch):
    client = _client(monkeypatch)

    response = client.post(
        "/console/api/sites/alpha/tracks/T-1/lock?operator=alice",
        headers=_auth(),
    )

    assert response.status_code == 200
    assert response.json() == {
        "track_id": "T-1",
        "operator": "alice",
    }


def test_an_unknown_site_cannot_be_commanded(monkeypatch):
    client = _client(monkeypatch)

    response = client.post(
        "/console/api/sites/charlie/tracks/T-1/engage",
        headers=_auth(),
    )

    assert response.status_code == 404
