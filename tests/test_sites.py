"""Several sites under one console, each with its own authority."""

import json
from pathlib import Path

import pytest

from aegis.runtime.multi_site import MultiSiteService
from aegis.runtime.scenario import get_scenario
from aegis.runtime.sites import SiteRegistry, UnknownSite

REGISTRY = Path("configs/sites.example.json")


def _registry() -> SiteRegistry:
    return SiteRegistry.from_file(REGISTRY)


def _registry_file(tmp_path, document) -> Path:
    path = tmp_path / "sites.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    return path


# ---------------------------------------------------------------------------
# the registry
# ---------------------------------------------------------------------------


def test_the_example_registry_names_four_sites():
    registry = _registry()

    assert registry.ids == [
        "alpha",
        "bamako-range-01",
        "bamako-swarm",
        "bravo",
    ]


def test_the_bamako_site_resolves_to_its_configuration():
    registry = _registry()
    config = registry.load("bamako-range-01")

    assert registry.config_path("bamako-range-01") == Path(
        "configs/site.json"
    ).resolve()
    assert config.terrain is not None
    assert config.terrain.path == "configs/terrain/site_bamako.csv"
    assert config.enu_origin.geo.lat == pytest.approx(12.6392)


def test_the_bamako_swarm_site_resolves_to_its_configuration():
    registry = _registry()
    config = registry.load("bamako-swarm")

    assert registry.config_path("bamako-swarm") == Path(
        "configs/bamako-swarm.json"
    ).resolve()
    assert {drone.drone_id for drone in config.drones} == {
        "sentinel_1",
        "sentinel_2",
        "interceptor_1",
        "interceptor_2",
        "interceptor_3",
    }


def test_a_site_resolves_to_its_configuration():
    config = _registry().load("alpha")

    # alpha is the camera-only site
    assert len(config.sensors) == 1
    assert config.sensors[0].adapter == "stereo_camera"


def test_paths_resolve_relative_to_the_registry(tmp_path):
    (tmp_path / "site.json").write_text(
        Path("configs/runtime.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    registry = SiteRegistry.from_file(
        _registry_file(
            tmp_path,
            {"sites": [{"site_id": "x", "config_path": "site.json"}]},
        )
    )

    assert registry.config_path("x") == (tmp_path / "site.json").resolve()


def test_a_duplicate_site_id_is_rejected(tmp_path):
    path = _registry_file(
        tmp_path,
        {
            "sites": [
                {"site_id": "x", "config_path": "a.json"},
                {"site_id": "x", "config_path": "b.json"},
            ]
        },
    )

    with pytest.raises(ValueError, match="duplicate"):
        SiteRegistry.from_file(path)


def test_a_missing_site_id_is_rejected(tmp_path):
    path = _registry_file(
        tmp_path, {"sites": [{"config_path": "a.json"}]}
    )

    with pytest.raises(ValueError, match="site_id"):
        SiteRegistry.from_file(path)


def test_an_empty_registry_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="non-empty"):
        SiteRegistry.from_file(
            _registry_file(tmp_path, {"sites": []})
        )


def test_an_unknown_site_raises():
    with pytest.raises(UnknownSite):
        _registry().spec("charlie")


# ---------------------------------------------------------------------------
# the multi-site service
# ---------------------------------------------------------------------------


def _multi_site(tmp_path) -> MultiSiteService:
    return MultiSiteService(
        _registry(),
        database_dir=tmp_path / "databases",
        scenario_factory=get_scenario,
    )


def test_one_service_per_site(tmp_path):
    service = _multi_site(tmp_path)

    assert service.site_ids == [
        "alpha",
        "bamako-range-01",
        "bamako-swarm",
        "bravo",
    ]
    assert service.service("alpha") is not service.service("bravo")


def test_sites_keep_their_own_database(tmp_path):
    service = _multi_site(tmp_path)

    alpha = service.service("alpha").repository
    bravo = service.service("bravo").repository

    assert alpha is not bravo


def test_sites_keep_their_own_authority(tmp_path):
    service = _multi_site(tmp_path)

    alpha = service.service("alpha").runner
    bravo = service.service("bravo").runner

    # no session yet, so no runner; authority lives per service
    assert alpha is None and bravo is None
    assert service.service("alpha").config is not (
        service.service("bravo").config
    )


def test_an_unknown_site_cannot_be_addressed(tmp_path):
    service = _multi_site(tmp_path)

    with pytest.raises(UnknownSite):
        service.service("charlie")


async def test_the_snapshot_lists_every_site(tmp_path):
    service = _multi_site(tmp_path)

    try:
        snapshot = await service.snapshot()

    finally:
        await service.shutdown()

    ids = [site["site_id"] for site in snapshot["sites"]]

    assert ids == [
        "alpha",
        "bamako-range-01",
        "bamako-swarm",
        "bravo",
    ]

    for site in snapshot["sites"]:
        assert "state" in site
        assert "tracks" in site
