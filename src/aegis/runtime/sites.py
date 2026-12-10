"""Several sites, one console.

A site is a configuration: its own origin, volumes, sensors and fleet.
`SiteRegistry` reads the list; `MultiSiteService` runs one `AegisService`
per site, each with its own database and its own authority, so a session
at one site cannot command another site's vehicles.

Nothing in `SystemConfig` or `AegisService` changes: this composes them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from aegis.runtime.config import SystemConfig


class UnknownSite(KeyError):
    """A site id that the registry does not know."""


@dataclass(frozen=True)
class SiteSpec:
    site_id: str
    config_path: str


class SiteRegistry:
    """The list of sites a console serves."""

    def __init__(self, sites: list[SiteSpec], root: Path) -> None:
        self._sites = {site.site_id: site for site in sites}
        self._root = Path(root)

    @classmethod
    def from_file(cls, path: str | Path) -> "SiteRegistry":
        registry_path = Path(path)

        if not registry_path.is_file():
            raise FileNotFoundError(
                f"site registry not found: {registry_path}"
            )

        document = json.loads(
            registry_path.read_text(encoding="utf-8")
        )

        raw_sites = document.get("sites")

        if not isinstance(raw_sites, list) or not raw_sites:
            raise ValueError(
                f"{registry_path}: 'sites' must be a non-empty list"
            )

        specs: list[SiteSpec] = []
        seen: set[str] = set()

        for index, entry in enumerate(raw_sites):
            if not isinstance(entry, dict):
                raise ValueError(
                    f"{registry_path}: sites[{index}] must be an object"
                )

            site_id = entry.get("site_id")
            config_path = entry.get("config_path")

            if not isinstance(site_id, str) or not site_id.strip():
                raise ValueError(
                    f"{registry_path}: sites[{index}].site_id"
                )

            if not isinstance(config_path, str) or not config_path.strip():
                raise ValueError(
                    f"{registry_path}: sites[{index}].config_path"
                )

            if site_id in seen:
                raise ValueError(
                    f"{registry_path}: duplicate site_id {site_id!r}"
                )

            seen.add(site_id)
            specs.append(SiteSpec(site_id, config_path))

        return cls(specs, registry_path.parent)

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    @property
    def ids(self) -> list[str]:
        return sorted(self._sites)

    def spec(self, site_id: str) -> SiteSpec:
        try:
            return self._sites[site_id]

        except KeyError as error:
            raise UnknownSite(site_id) from error

    def config_path(self, site_id: str) -> Path:
        return (self._root / self.spec(site_id).config_path).resolve()

    def load(self, site_id: str) -> SystemConfig:
        return SystemConfig.from_file(self.config_path(site_id))
