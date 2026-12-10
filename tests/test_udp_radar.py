"""Tests for the live UDP radar adapter."""

import asyncio
import json
import socket
import time

import pytest

from aegis.runtime.composition import build_extrinsics, build_sensor
from aegis.runtime.config import SensorConfig
from aegis.sensors.udp_radar import UdpRadarAdapter


async def _opened(**kwargs) -> UdpRadarAdapter:
    adapter = UdpRadarAdapter(
        "radar_01", host="127.0.0.1", port=0, **kwargs
    )
    await adapter.open()

    return adapter


def _send(adapter: UdpRadarAdapter, records) -> None:
    payload = "\n".join(
        json.dumps(record) for record in records
    ).encode("utf-8")

    with socket.socket(
        socket.AF_INET, socket.SOCK_DGRAM
    ) as sender:
        sender.sendto(
            payload, ("127.0.0.1", adapter.bound_port)
        )


def _record(**overrides) -> dict:
    payload = {
        "timestamp_utc": time.time(),
        "range_m": 1000.0,
        "azimuth_rad": 0.0,
        "elevation_rad": 0.0,
        "label": "drone",
        "confidence": 0.8,
    }
    payload.update(overrides)

    return payload


async def _deliver() -> None:
    """Give the kernel a moment to hand the datagram over."""

    await asyncio.sleep(0.05)


# ---------------------------------------------------------------------------
# the wire
# ---------------------------------------------------------------------------


async def test_a_datagram_becomes_a_detection():
    adapter = await _opened(translation_m=(0.0, 0.0, 10.0))

    try:
        _send(adapter, [_record()])
        await _deliver()

        detections = await adapter.poll()

        assert len(detections) == 1

        detection = detections[0]

        assert detection.x == pytest.approx(1000.0)
        assert detection.z == pytest.approx(10.0)
        assert detection.covariance_3x3 is not None
        assert adapter.outcomes["transformed"] == 1

    finally:
        await adapter.close()


async def test_a_datagram_may_carry_several_records():
    adapter = await _opened()

    try:
        _send(
            adapter,
            [
                _record(range_m=500.0),
                _record(range_m=900.0),
            ],
        )
        await _deliver()

        detections = await adapter.poll()

        assert len(detections) == 2
        assert sorted(
            round(detection.x) for detection in detections
        ) == [500, 900]

    finally:
        await adapter.close()


async def test_malformed_json_is_not_a_crash():
    adapter = await _opened()

    try:
        with socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM
        ) as sender:
            sender.sendto(
                b"{not json}",
                ("127.0.0.1", adapter.bound_port),
            )

        await _deliver()

        assert await adapter.poll() == []
        assert adapter.dropped == 0  # nothing parsed, nothing counted

    finally:
        await adapter.close()


async def test_an_impossible_measurement_is_counted_as_dropped():
    adapter = await _opened()

    try:
        _send(adapter, [_record(range_m=-5.0)])
        await _deliver()

        assert await adapter.poll() == []
        assert adapter.dropped == 1

    finally:
        await adapter.close()


async def test_no_traffic_is_an_empty_poll():
    adapter = await _opened()

    try:
        assert await adapter.poll() == []

    finally:
        await adapter.close()


async def test_records_beyond_the_radar_range_are_rejected():
    """A teleporting measurement must not be able to invent tracks."""

    adapter = await _opened(max_range_m=5000.0)

    try:
        _send(adapter, [_record(range_m=20_000.0)])
        await _deliver()

        assert await adapter.poll() == []
        assert adapter.out_of_range == 1

    finally:
        await adapter.close()


async def test_a_measurement_inside_the_range_is_admitted():
    adapter = await _opened(max_range_m=5000.0)

    try:
        _send(adapter, [_record(range_m=4_000.0)])
        await _deliver()

        assert len(await adapter.poll()) == 1
        assert adapter.out_of_range == 0

    finally:
        await adapter.close()


async def test_an_ephemeral_bind_reports_its_port():
    adapter = await _opened()

    try:
        assert adapter.bound_port > 0
        assert adapter.bound_port != 0

    finally:
        await adapter.close()


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_composition_builds_udp_radar():
    spec = SensorConfig(
        sensor_id="radar_01",
        sensor_type="radar",
        mount="ground",
        position=(0.0, 0.0, 10.0),
        adapter="udp_radar",
        params={
            "host": "127.0.0.1",
            "port": 14601,
            "translation_m": [0.0, 0.0, 10.0],
            "max_range_m": 2500.0,
        },
    )

    adapter = build_sensor(spec, build_extrinsics(spec))

    assert isinstance(adapter, UdpRadarAdapter)
    assert adapter.port == 14601
    assert adapter.max_range_m == pytest.approx(2500.0)


def test_udp_radar_is_a_known_adapter():
    from pathlib import Path

    from aegis.runtime.config import SystemConfig

    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["sensors"][0]["adapter"] = "udp_radar"
    document["sensors"][0]["params"] = {"port": 14602}

    config = SystemConfig.from_dict(document)

    assert config.sensors[0].adapter == "udp_radar"
