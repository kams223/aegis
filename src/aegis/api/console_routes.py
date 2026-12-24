"""Operator console API.

Every route requires a bearer token, including the read-only ones: the
snapshot contains the full air picture, which is exactly the kind of
data that should not be readable by anyone who can reach the port.

The token is read from the environment variable named by the runtime
configuration (``console.token_env``). If it is unset the console is
disabled rather than open — a missing secret fails closed.
"""

import hmac
import inspect
import os
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse, Response

from aegis.runtime.service import (
    AegisService,
    CameraStreamUnavailable,
    NoActiveSession,
    ServiceError,
    SessionAlreadyRunning,
    UnknownEngagement,
)


def create_console_router(
    service_factory: Callable[[], AegisService],
) -> APIRouter:
    """Build the console router over a service factory.

    The factory is called per request so that importing the application
    does not read configuration or create a database.
    """

    router = APIRouter(prefix="/console/api", tags=["console"])

    # ------------------------------------------------------------------
    # authentication
    # ------------------------------------------------------------------

    async def require_token(
        authorization: str | None = Header(default=None),
    ) -> None:
        service = service_factory()
        variable = service.config.console.token_env
        expected = os.environ.get(variable)

        if not expected:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Operator console is disabled: "
                    f"{variable} is not set."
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

    # ------------------------------------------------------------------
    # state
    # ------------------------------------------------------------------

    @router.get("/snapshot", dependencies=authorized)
    async def snapshot() -> dict[str, Any]:
        service = service_factory()
        return await service.snapshot()

    @router.get(
        "/vehicles/{drone_id}/camera/frame",
        dependencies=authorized,
    )
    async def vehicle_camera_frame(
        drone_id: str,
        format: str = "jpeg",
        accept: str | None = Header(default=None),
    ):
        service = service_factory()
        metadata = format.strip().lower() in ("json", "metadata") or (
            accept is not None
            and "application/json" in accept.lower()
            and "image/jpeg" not in accept.lower()
        )

        try:
            result = await service.camera_frame(
                drone_id, metadata=metadata
            )
        except CameraStreamUnavailable as error:
            raise HTTPException(
                status_code=404, detail=str(error)
            ) from error

        if metadata:
            return JSONResponse(result)

        return Response(
            content=result["content"],
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/sessions", dependencies=authorized)
    def sessions(limit: int = 50) -> dict[str, Any]:
        service = service_factory()
        records = service.list_sessions(limit=limit)

        return {
            "sessions": records,
            "returned": len(records),
        }

    @router.get(
        "/sessions/{session_id}", dependencies=authorized
    )
    def session(session_id: str) -> dict[str, Any]:
        service = service_factory()
        record = service.get_session(session_id)

        if record is None:
            raise HTTPException(
                status_code=404,
                detail=f"Session {session_id} was not found.",
            )

        return record

    @router.get(
        "/sessions/{session_id}/engagements",
        dependencies=authorized,
    )
    def session_engagements(session_id: str) -> dict[str, Any]:
        service = service_factory()

        if service.get_session(session_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"Session {session_id} was not found.",
            )

        return {
            "engagements": service.list_engagements(session_id)
        }

    @router.get(
        "/sessions/{session_id}/events", dependencies=authorized
    )
    def session_events(
        session_id: str, limit: int = 200
    ) -> dict[str, Any]:
        service = service_factory()

        if service.get_session(session_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"Session {session_id} was not found.",
            )

        return {"events": service.list_events(session_id, limit)}

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------

    @router.post("/session/start", dependencies=authorized)
    async def start_session(
        body: dict[str, Any],
    ) -> dict[str, Any]:
        service = service_factory()

        try:
            return await service.start_session(
                scenario=str(body.get("scenario", "intruder")),
                mode=str(body.get("mode", "supervised")),
                duration_s=float(body.get("duration_s", 60.0)),
                operator=str(body.get("operator", "none")),
                designate=str(body.get("designate", "none")),
            )

        except SessionAlreadyRunning as error:
            raise HTTPException(
                status_code=409, detail=str(error)
            ) from error

        except ServiceError as error:
            raise HTTPException(
                status_code=400, detail=str(error)
            ) from error

    @router.post(
        "/engagements/{engagement_id}/approve",
        dependencies=authorized,
    )
    async def approve_engagement(engagement_id: str) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.approve(engagement_id)
        )

    @router.post(
        "/engagements/{engagement_id}/deny",
        dependencies=authorized,
    )
    async def deny_engagement(engagement_id: str) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.deny(engagement_id)
        )

    @router.post(
        "/tracks/{track_id}/investigate", dependencies=authorized
    )
    async def investigate_track(
        track_id: str,
        drone_id: str | None = None,
        operator: str = "",
    ) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.investigate(track_id, drone_id, operator)
        )

    @router.post("/tracks/{track_id}/lock", dependencies=authorized)
    async def lock_track(
        track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.lock(track_id, operator)
        )

    @router.post("/tracks/{track_id}/unlock", dependencies=authorized)
    async def unlock_track(
        track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.unlock(track_id, operator)
        )

    @router.post("/tracks/{track_id}/engage", dependencies=authorized)
    async def engage_track(
        track_id: str,
        drone_id: str | None = None,
        operator: str = "",
    ) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.engage(track_id, drone_id, operator)
        )

    @router.post("/tracks/{track_id}/clear", dependencies=authorized)
    async def clear_track(
        track_id: str, operator: str = ""
    ) -> dict[str, Any]:
        service = service_factory()
        return await _command(
            lambda: service.clear(track_id, operator)
        )

    @router.post("/emergency-stop", dependencies=authorized)
    async def emergency_stop() -> dict[str, Any]:
        service = service_factory()

        try:
            return await service.emergency_stop()

        except NoActiveSession as error:
            raise HTTPException(
                status_code=409, detail=str(error)
            ) from error

        except ServiceError as error:
            raise HTTPException(
                status_code=400, detail=str(error)
            ) from error

    return router


async def _command(action) -> dict[str, Any]:
    """Run an operator command (sync or async) and map its errors to HTTP."""

    try:
        result = action()
        if inspect.isawaitable(result):
            result = await result
        return result

    except UnknownEngagement as error:
        raise HTTPException(
            status_code=404, detail=str(error)
        ) from error

    except NoActiveSession as error:
        raise HTTPException(
            status_code=409, detail=str(error)
        ) from error

    except ServiceError as error:
        raise HTTPException(
            status_code=400, detail=str(error)
        ) from error
