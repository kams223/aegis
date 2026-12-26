from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from aegis.api.app import (
    APP_DESCRIPTION,
    APP_TITLE,
    APP_VERSION,
    world_model_router,
)
from aegis.api.comparison_routes import (
    router as comparison_router,
)
from aegis.api.console_routes import create_console_router
from aegis.api.historical_track_routes import (
    router as historical_track_router,
)
from aegis.runtime.config import SystemConfig
from aegis.runtime.service import (
    AegisService,
    CONFIG_PATH_ENV,
    DEFAULT_SESSION_DATABASE_PATH,
    load_runtime_config,
    resolve_config_path,
)


STATIC_DIRECTORY = Path(__file__).parent / "static"

RUNTIME_SESSION_DATABASE = DEFAULT_SESSION_DATABASE_PATH


if not STATIC_DIRECTORY.is_dir():
    raise RuntimeError(
        f"Dashboard directory not found: {STATIC_DIRECTORY}"
    )


def _service(
    config: SystemConfig,
    config_path: Path,
    database_path: Path,
) -> AegisService:
    return AegisService(
        config=config,
        database_path=database_path,
        config_path=str(config_path),
    )


@lru_cache(maxsize=1)
def get_service() -> AegisService:
    """Create the default console service on first use.

    Kept lazy so importing the module does not create a database. Config
    selection still follows ``AEGIS_CONFIG_PATH`` and the shipped-site
    fallback rules.
    """

    resolved, config = load_runtime_config()

    return _service(
        config=config,
        config_path=resolved,
        database_path=RUNTIME_SESSION_DATABASE,
    )


def _build_app(service_factory) -> FastAPI:
    application = FastAPI(
        title=APP_TITLE,
        description=APP_DESCRIPTION,
        version=APP_VERSION,
    )

    application.include_router(world_model_router)
    application.include_router(comparison_router)
    application.include_router(historical_track_router)
    application.include_router(
        create_console_router(service_factory)
    )

    @application.get("/console", include_in_schema=False)
    def console_page() -> FileResponse:
        """Serve the operator console as explicitly UTF-8 HTML."""

        return FileResponse(
            STATIC_DIRECTORY / "console.html",
            media_type="text/html; charset=utf-8",
        )

    @application.get("/console.js", include_in_schema=False)
    def console_script() -> FileResponse:
        """Serve the script referenced by console.html from its root URL."""

        return FileResponse(
            STATIC_DIRECTORY / "console.js",
            media_type="application/javascript; charset=utf-8",
        )

    application.mount(
        "/dashboard",
        StaticFiles(
            directory=str(STATIC_DIRECTORY),
            html=True,
        ),
        name="dashboard",
    )

    return application


def create_app(
    config_path: str | Path | None = None,
    *,
    database_path: str | Path | None = None,
) -> FastAPI:
    """Create a server app bound to one selected runtime config.

    Explicit ``config_path`` wins, then ``AEGIS_CONFIG_PATH``, then the
    Bamako site config when present, and finally the generic runtime
    config. The config is loaded eagerly so a bad deployment path fails
    at startup instead of on the first operator request.
    """

    resolved, config = load_runtime_config(config_path)
    configured_database = (
        Path(database_path)
        if database_path is not None
        else None
    )

    @lru_cache(maxsize=1)
    def application_service() -> AegisService:
        return _service(
            config=config,
            config_path=resolved,
            database_path=(
                configured_database
                if configured_database is not None
                else RUNTIME_SESSION_DATABASE
            ),
        )

    application = _build_app(application_service)
    application.state.config_path = str(resolved)
    application.state.site_id = config.site_id

    return application


app = create_app()
