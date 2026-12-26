"""Run several sites at once, each with its own authority."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from aegis.runtime.service import AegisService, ServiceError
from aegis.runtime.sites import SiteRegistry, UnknownSite


class MultiSiteService:
    """One `AegisService` per site, addressed by site id."""

    def __init__(
        self,
        registry: SiteRegistry,
        *,
        database_dir: str | Path,
        scenario_factory: Callable[[str], Any],
    ) -> None:
        self.registry = registry
        self._services: dict[str, AegisService] = {}

        directory = Path(database_dir)
        directory.mkdir(parents=True, exist_ok=True)

        for site_id in registry.ids:
            config = registry.load(site_id)

            self._services[site_id] = AegisService(
                config=config,
                database_path=directory / f"{site_id}.db",
                config_path=str(registry.config_path(site_id)),
                scenario_factory=scenario_factory,
            )

    # ------------------------------------------------------------------
    # addressing
    # ------------------------------------------------------------------

    @property
    def site_ids(self) -> list[str]:
        return sorted(self._services)

    def service(self, site_id: str) -> AegisService:
        try:
            return self._services[site_id]

        except KeyError as error:
            raise UnknownSite(site_id) from error

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------

    async def start_session(
        self, site_id: str, **kwargs: Any
    ) -> dict[str, Any]:
        return await self.service(site_id).start_session(**kwargs)

    async def stop(self, site_id: str) -> dict[str, Any]:
        return await self.service(site_id).emergency_stop()

    async def camera_frame(
        self, site_id: str, drone_id: str, **kwargs: Any
    ):
        return await self.service(site_id).camera_frame(
            drone_id, **kwargs
        )

    async def shutdown(self) -> None:
        for service in self._services.values():
            await service.shutdown()

    # ------------------------------------------------------------------
    # observation
    # ------------------------------------------------------------------

    async def snapshot(self) -> dict[str, Any]:
        """Every site's snapshot, keyed by site id."""

        sites = []

        for site_id in self.site_ids:
            snapshot = await self.service(site_id).snapshot()
            sites.append({**snapshot, "site_id": site_id})

        return {
            "sites": sites,
            "active": sum(
                1 for site in sites if site.get("state") == "running"
            ),
        }

    # ------------------------------------------------------------------
    # operator commands
    # ------------------------------------------------------------------

    def _delegate(self, site_id: str, method: str, *args, **kwargs):
        service = self.service(site_id)

        return getattr(service, method)(*args, **kwargs)

    async def investigate(
        self, site_id: str, track_id: str, **kwargs
    ):
        return await self.service(site_id).investigate(
            track_id, **kwargs
        )

    async def lock(self, site_id: str, track_id: str, **kwargs):
        return await self.service(site_id).lock(
            track_id, **kwargs
        )

    async def unlock(self, site_id: str, track_id: str, **kwargs):
        return await self.service(site_id).unlock(
            track_id, **kwargs
        )

    async def engage(self, site_id: str, track_id: str, **kwargs):
        return await self.service(site_id).engage(
            track_id, **kwargs
        )

    async def clear(self, site_id: str, track_id: str, **kwargs):
        return await self.service(site_id).clear(
            track_id, **kwargs
        )

    def approve(self, site_id: str, engagement_id: str, **kwargs):
        return self._delegate(
            site_id, "approve", engagement_id, **kwargs
        )

    def deny(self, site_id: str, engagement_id: str, **kwargs):
        return self._delegate(
            site_id, "deny", engagement_id, **kwargs
        )
