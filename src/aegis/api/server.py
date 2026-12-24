from functools import lru_cache
from pathlib import Path

from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from aegis.api.app import app
from aegis.api.comparison_routes import (
    router as comparison_router,
)
from aegis.api.console_routes import create_console_router
from aegis.api.historical_track_routes import (
    router as historical_track_router,
)
from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
from aegis.runtime.service import AegisService


STATIC_DIRECTORY = Path(__file__).parent / "static"

RUNTIME_SESSION_DATABASE = Path(
    "outputs/data/aegis_runtime_sessions.sqlite3"
)


if not STATIC_DIRECTORY.is_dir():
    raise RuntimeError(
        f"Dashboard directory not found: {STATIC_DIRECTORY}"
    )


@lru_cache(maxsize=1)
def get_service() -> AegisService:
    """Create the console service on first use.

    Kept lazy so that importing the application does not read the runtime
    configuration or create a database.
    """

    config = SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)

    return AegisService(
        config=config,
        database_path=RUNTIME_SESSION_DATABASE,
        config_path=str(DEFAULT_RUNTIME_CONFIG_PATH),
    )


app.include_router(comparison_router)
app.include_router(historical_track_router)
app.include_router(create_console_router(get_service))


@app.get("/console", include_in_schema=False)
def console_page() -> FileResponse:
    """Serve the operator console as explicitly UTF-8 HTML."""

    return FileResponse(
        STATIC_DIRECTORY / "console.html",
        media_type="text/html; charset=utf-8",
    )


app.mount(
    "/dashboard",
    StaticFiles(
        directory=str(STATIC_DIRECTORY),
        html=True,
    ),
    name="dashboard",
)
