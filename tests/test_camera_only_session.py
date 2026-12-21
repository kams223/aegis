"""Camera-only, end to end.

A session with no radar at all: two synthetic camera feeds from a known
point, through the stereo adapter, into fusion, then a human lock and
engage. Nothing else supplies a detection.

The feeds are sent at a fixed point rather than tracking the scenario,
because the scenario is only there to drive the loop; this test is about
the pixel path producing a trackable position.
"""

import asyncio
import json
import math
import socket
from dataclasses import replace
from pathlib import Path

import pytest

from aegis.runtime.config import SensorConfig, SystemConfig
from aegis.runtime.degradation import DegradationThresholds
from aegis.runtime.operator import CommandKind, OperatorCommand
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.simulator import SimulationRunner

TARGET = (150.0, 100.0, 70.0)
DURATION_S = 12.0


def _stereo_sensor() -> SensorConfig:
    document = json.loads(
        Path("configs/camera-only.json").read_text(encoding="utf-8")
    )
    return SensorConfig(
        sensor_id="stereo_01",
        sensor_type="camera",
        mount="ground",
        position=(0.0, 0.0, 6.0),
        adapter="stereo_camera",
        params=document["sensors"][0]["params"],
    )


def _calibration(params, side) -> dict:
    return params[side]


def _pixel(calibration, target) -> tuple[float, float]:
    offset = (
        target[0] - calibration["translation_m"][0],
        target[1] - calibration["translation_m"][1],
        target[2] - calibration["translation_m"][2],
    )

    rotation = calibration.get("rotation")

    if rotation is None:
        optical = offset
    else:
        optical = tuple(
            sum(
                rotation[row][column] * offset[row]
                for row in range(3)
            )
            for column in range(3)
        )

    return (
        calibration["fx_px"] * optical[0] / optical[2]
        + calibration["cx_px"],
        calibration["fy_px"] * optical[1] / optical[2]
        + calibration["cy_px"],
    )


def _config() -> SystemConfig:
    base = SystemConfig.from_file(Path("configs/runtime.json"))
    sensor = _stereo_sensor()

    return replace(
        base,
        sensors=(sensor,),
        degradation=DegradationThresholds(
            minimum_sensors_for_engagement=1,
            minimum_sensors_for_designation=1,
            minimum_sensors_for_tasking=1,
            sensor_grace_s=5.0,
        ),
    )


def _scenario() -> Scenario:
    return Scenario(
        name="camera-only",
        description="contact inside the zone, seen by two cameras only",
        duration_s=DURATION_S,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=TARGET,
                velocity=(0.0, 0.0, 0.0),
            )
        ],
    )


async def _feed(params: dict, stop: asyncio.Event) -> None:
    """Send pixel detections to both cameras until told to stop."""

    left = _calibration(params, "left")
    right = _calibration(params, "right")

    sockets = {
        left["port"]: socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
        right["port"]: socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
    }

    try:
        while not stop.is_set():
            for port, calibration in (
                (left["port"], left),
                (right["port"], right),
            ):
                u_px, v_px = _pixel(calibration, TARGET)

                record = {
                    "timestamp_utc": 0.0,  # overwritten by the adapter
                    "u_px": u_px,
                    "v_px": v_px,
                    "label": "drone",
                    "confidence": 0.9,
                }

                sockets[port].sendto(
                    (json.dumps(record) + "\n").encode("utf-8"),
                    ("127.0.0.1", port),
                )

            await asyncio.sleep(0.1)

    finally:
        for sock in sockets.values():
            sock.close()


async def _command_when_tracked(
    runner: SimulationRunner, stop: asyncio.Event
) -> None:
    """Wait for a confirmed track, then lock and engage it."""

    deadline = asyncio.get_running_loop().time() + DURATION_S

    while asyncio.get_running_loop().time() < deadline:
        tracks = runner.components.track_manager.tracks

        confirmed = [
            track
            for track in tracks.values()
            if track.status.value == "confirmed"
        ]

        if confirmed:
            track_id = confirmed[0].track_id

            await runner.operator_intents.command(
                OperatorCommand(
                    kind=CommandKind.LOCK,
                    track_id=track_id,
                    operator="alice",
                ),
                tracks,
            )
            await runner.operator_intents.command(
                OperatorCommand(
                    kind=CommandKind.ENGAGE,
                    track_id=track_id,
                    operator="alice",
                ),
                tracks,
            )

            stop.set()
            return

        await asyncio.sleep(0.1)


async def test_a_camera_only_session_tracks_and_engages():
    config = _config()
    params = config.sensors[0].params

    runner = SimulationRunner(
        _scenario(),
        mode="supervised",
        operator="none",
        designate="none",
        config=config,
    )

    stop = asyncio.Event()

    feed = asyncio.create_task(_feed(params, stop))
    commands = asyncio.create_task(
        _command_when_tracked(runner, stop)
    )

    try:
        report = await runner.run(DURATION_S)

    finally:
        stop.set()
        feed.cancel()
        commands.cancel()

    assert report.tracks_confirmed >= 1, "no track came from the cameras"

    # the track sits where the cameras put it
    tracks = runner.components.track_manager.tracks
    assert tracks

    track = next(iter(tracks.values()))

    assert track.x == pytest.approx(TARGET[0], abs=5.0)
    assert track.y == pytest.approx(TARGET[1], abs=5.0)

    # and a human drove the engagement
    assert report.engagement_states, report.engagement_states
    assert report.engagement_states.get("success") == 1
