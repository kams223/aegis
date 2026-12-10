"""ADS-B as a sensor: cooperative traffic, not automatically friendly."""

import json

import pytest

from aegis.core.coordinates import EnuOrigin, GeoPosition
from aegis.runtime.composition import build_extrinsics, build_sensor
from aegis.runtime.config import SensorConfig, SystemConfig
from aegis.sensors.adsb_feed import (
    AdsbFeedAdapter,
    parse_contacts,
    sigma_for_nic,
)

ORIGIN = EnuOrigin(GeoPosition(lat=47.397742, lon=8.545594, alt=488.0))


def _payload(*aircraft) -> bytes:
    return json.dumps(
        {"now": 1.0, "aircraft": list(aircraft)}
    ).encode("utf-8")


def _aircraft(**overrides) -> dict:
    entry = {
        "hex": "4b1814",
        "flight": "SWR123 ",
        "lat": 47.500000,
        "lon": 8.600000,
        "alt_baro": 10_000,
        "gs": 200.0,
        "track": 90.0,
        "nic": 8,
    }
    entry.update(overrides)

    return entry


def _adapter(**kwargs) -> AdsbFeedAdapter:
    return AdsbFeedAdapter("adsb_01", ORIGIN, **kwargs)


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------


def test_a_contact_is_parsed():
    contacts = parse_contacts(_payload(_aircraft()))

    assert len(contacts) == 1

    contact = contacts[0]

    assert contact.icao == "4b1814"
    assert contact.callsign == "SWR123"
    assert contact.altitude_m == pytest.approx(10_000 * 0.3048)
    assert contact.nic == 8


def test_an_aircraft_without_a_position_is_skipped():
    assert parse_contacts(_payload(_aircraft(lat=None))) == []


def test_an_aircraft_without_an_altitude_is_skipped():
    payload = _payload({"hex": "abc", "lat": 47.5, "lon": 8.6})

    assert parse_contacts(payload) == []


def test_malformed_json_is_ignored():
    assert parse_contacts(b"{not json}") == []


# ---------------------------------------------------------------------------
# accuracy and provenance
# ---------------------------------------------------------------------------


def test_integrity_maps_to_a_position_sigma():
    assert sigma_for_nic(11) == pytest.approx(7.5)
    assert sigma_for_nic(8) == pytest.approx(185.0)
    assert sigma_for_nic(None) > 1000.0


def test_a_contact_becomes_a_cooperative_detection():
    adapter = _adapter()
    contact = parse_contacts(_payload(_aircraft()))[0]

    detection = adapter._to_detection(contact)

    assert detection is not None
    assert detection.metadata["cooperative"] is True
    assert detection.metadata["icao"] == "4b1814"

    # ENU relative to the site origin
    assert detection.x > 0.0
    assert detection.y > 0.0
    assert detection.z > 0.0

    # 185 m sigma horizontal, wider vertically
    assert detection.covariance_3x3[0][0] == pytest.approx(
        185.0 ** 2
    )
    assert detection.covariance_3x3[2][2] > detection.covariance_3x3[0][0]


def test_a_contact_beyond_range_is_dropped():
    adapter = _adapter(max_range_m=100.0)

    assert adapter._to_detection(
        parse_contacts(_payload(_aircraft()))[0]
    ) is None
    assert adapter.outcomes["out_of_range"] == 1


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_composition_builds_the_adapter():
    spec = SensorConfig(
        sensor_id="adsb_01",
        sensor_type="adsb",
        mount="ground",
        position=(0.0, 0.0, 0.0),
        adapter="adsb_feed",
        params={"host": "127.0.0.1", "port": 30003},
    )

    adapter = build_sensor(
        spec, build_extrinsics(spec), origin=ORIGIN
    )

    assert isinstance(adapter, AdsbFeedAdapter)


def test_composition_refuses_without_an_origin():
    spec = SensorConfig(
        sensor_id="adsb_01",
        sensor_type="adsb",
        mount="ground",
        position=(0.0, 0.0, 0.0),
        adapter="adsb_feed",
        params={},
    )

    with pytest.raises(ValueError, match="site origin"):
        build_sensor(spec, build_extrinsics(spec))


def test_adsb_is_a_known_adapter():
    document = json.loads(
        open("configs/runtime.json", encoding="utf-8").read()
    )
    document["sensors"][0]["adapter"] = "adsb_feed"
    document["sensors"][0]["params"] = {"port": 30003}

    config = SystemConfig.from_dict(document)

    assert config.sensors[0].adapter == "adsb_feed"
