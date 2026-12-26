"""Multi-site console API.

The single-site console lives at `/console/api`; this router adds a site
dimension at `/console/api/sites`. Every route requires the same bearer
token, and an unknown site is a 404 rather than a fallback to another
site's air picture.
"""

import hmac
import inspect
import os
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse, Response

from aegis.runtime.multi_site import MultiSiteService
from aegis.runtime.service import CameraStreamUnavailable, ServiceError
from aegis.runtime.sites import UnknownSite

DEFAULT_TOKEN_ENV = "AEGIS_CONSOLE_TOKEN"


def create_sites_router(
    service_factory: Callable[[], MultiSiteService],
    *,
    token_env: str = DEFAULT_TOKEN_ENV,
) -> APIRouter:
    """Build the multi-site router over a service factory."""

    router = APIRouter(
        prefix="/console/api/sites", tags=["sites"]
    )

    async def require_token(
        authorization: str | None = Header(default=None),
    ) -> None:
        expected = os.environ.get(token_env)

        if not expected:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Operator console is disabled: "
                    f"{token_env} is not set."
                ),
            )

        if not authorization or not authorization.startswith(
            "Bearer "
        ):
            raise HTTPException(
                status_code=401,
                detail="Missing bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        presented = authorization[len("Bearer ") :].strip()

        if not hmac.compare_digest(presented, expected):
            raise HTTPException(
                status_code=401,
                detail="Invalid bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    authorized = [Depends(require_token)]

    def _require_site(service, site_id: str) -> None:
        try:
            service.service(site_id)
        except UnknownSite as error:
            raise HTTPException(
                status_code=404,
                detail=f"unknown site {error.args[0]!r}",
            ) from error

    async def _run(action, service, site_id: str):
        _require_site(service, site_id)

        try:
            result = action()
            if inspect.isawaitable(result):
                result = await result
            return result

        except UnknownSite as error:
            raise HTTPException(
                status_code=404,
                detail=f"unknown site {error.args[0]!r}",
            ) from error

        except ServiceError as error:
            raise HTTPException(
                status_code=409, detail=str(error)
            ) from error

    # ------------------------------------------------------------------
    # state
    # ------------------------------------------------------------------

    @router.get("", dependencies=authorized)
    def list_sites() -> dict[str, Any]:
        return {"sites": service_factory().site_ids}

    @router.get("/{site_id}/snapshot", dependencies=authorized)
    async def site_snapshot(site_id: str) -> dict[str, Any]:
        result = await _await_site(
            service_factory(), site_id, "snapshot"
        )

        if isinstance(result, dict):
            return {**result, "site_id": site_id}

        return result

    @router.get(
        "/{site_id}/vehicles/{drone_id}/camera/frame",
        dependencies=authorized,
    )
    async def site_camera_frame(
        site_id: str,
        drone_id: str,
        format: str = "jpeg",
        accept: str | None = Header(default=None),
    ):
        service = service_factory()
        _require_site(service, site_id)
        metadata = format.strip().lower() in ("json", "metadata") or (
            accept is not None
            and "application/json" in accept.lower()
            and "image/jpeg" not in accept.lower()
        )

        try:
            result = await service.camera_frame(
                site_id, drone_id, metadata=metadata
            )
        except CameraStreamUnavailable as error:
            raise HTTPException(
                status_code=404, detail=str(error)
            ) from error
        except UnknownSite as error:
            raise HTTPException(
                status_code=404, detail=f"unknown site {error.args[0]!r}"
            ) from error

        if metadata:
            return JSONResponse(result)

        return Response(
            content=result["content"],
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------

    @router.post("/{site_id}/session/start", dependencies=authorized)
    async def start_session(
        site_id: str,
        scenario: str = "live",
        mode: str = "supervised",
        duration_s: float = 60.0,
        operator: str = "none",
        designate: str = "none",
    ) -> dict[str, Any]:
        service = service_factory()
        _require_site(service, site_id)

        try:
            return await service.start_session(
                site_id,
                scenario=scenario,
                mode=mode,
                duration_s=duration_s,
                operator=operator,
                designate=designate,
            )

        except UnknownSite as error:
            raise HTTPException(
                status_code=404, detail="unknown site"
            ) from error

        except ServiceError as error:
            raise HTTPException(
                status_code=409, detail=str(error)
            ) from error

    @router.post("/{site_id}/emergency-stop", dependencies=authorized)
    async def emergency_stop(site_id: str) -> dict[str, Any]:
        service = service_factory()
        _require_site(service, site_id)

        try:
            return await service.stop(site_id)

        except UnknownSite as error:
            raise HTTPException(
                status_code=404, detail="unknown site"
            ) from error

    # ------------------------------------------------------------------
    # operator commands
    # ------------------------------------------------------------------

    @router.post(
        "/{site_id}/tracks/{track_id}/investigate",
        dependencies=authorized,
    )
    async def investigate(
        site_id: str, track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.investigate(
                site_id, track_id, operator=operator
            ),
            service,
            site_id,
        )

    @router.post(
        "/{site_id}/tracks/{track_id}/lock", dependencies=authorized
    )
    async def lock(
        site_id: str, track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.lock(
                site_id, track_id, operator=operator
            ),
            service,
            site_id,
        )

    @router.post(
        "/{site_id}/tracks/{track_id}/unlock", dependencies=authorized
    )
    async def unlock(
        site_id: str, track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.unlock(
                site_id, track_id, operator=operator
            ),
            service,
            site_id,
        )

    @router.post(
        "/{site_id}/tracks/{track_id}/engage", dependencies=authorized
    )
    async def engage(
        site_id: str, track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.engage(
                site_id, track_id, operator=operator
            ),
            service,
            site_id,
        )

    @router.post(
        "/{site_id}/tracks/{track_id}/clear", dependencies=authorized
    )
    async def clear(
        site_id: str, track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.clear(
                site_id, track_id, operator=operator
            ),
            service,
            site_id,
        )

    # ------------------------------------------------------------------
    # approvals
    # ------------------------------------------------------------------

    @router.post(
        "/{site_id}/engagements/{engagement_id}/approve",
        dependencies=authorized,
    )
    async def approve(
        site_id: str, engagement_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.approve(
                site_id, engagement_id, operator=operator
            ),
            service,
            site_id,
        )

    @router.post(
        "/{site_id}/engagements/{engagement_id}/deny",
        dependencies=authorized,
    )
    async def deny(
        site_id: str, engagement_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()

        return await _run(
            lambda: service.deny(
                site_id, engagement_id, operator=operator
            ),
            service,
            site_id,
        )

    return router


async def _await_site(service, site_id: str, method: str):
    try:
        return await getattr(service.service(site_id), method)()

    except UnknownSite as error:
        raise HTTPException(
            status_code=404, detail="unknown site"
        ) from error
