"""Multi-process zero-Gazebo SITL end-to-end verification.

The test launches real process-level simulated PX4 UDP endpoints, the real
``aegis.edge`` companion daemon, and an Aegis C2 session.  It is gated on
pymavlink because the live UDP/MAVLink stack needs the protocol codec.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.sitl.e2e_verify import run_verification  # noqa: E402
from tools.sitl import launch_multi_sitl  # noqa: E402


def test_sitl_full_config_matches_bridges_and_safety_bounds():
    from aegis.runtime.config import SystemConfig

    config = SystemConfig.from_file(
        ROOT / "configs" / "sitl-full.json"
    )
    fleet = {drone.drone_id: drone for drone in config.drones}

    assert set(fleet) == {"sentinel_1", "interceptor_1"}
    assert fleet["sentinel_1"].adapter == "mavlink"
    assert fleet["interceptor_1"].adapter == "mavlink"
    assert fleet["sentinel_1"].params["connection"] == (
        "udp:127.0.0.1:14540"
    )
    assert fleet["interceptor_1"].params["connection"] == (
        "udp:127.0.0.1:14541"
    )

    assert {sensor.adapter for sensor in config.sensors} == {
        "udp_radar",
        "stereo_camera",
    }
    assert config.terrain is not None
    assert config.terrain.safety_margin_m == pytest.approx(30.0)
    assert config.engagement.require_human_confirmation is True
    assert config.engagement.allow_kinetic_autonomous is False
    assert config.controllers.engagement_range_m == pytest.approx(12.0)
    assert config.controllers.handoff_range_m == pytest.approx(50.0)

    for drone_id in ("sentinel_1", "interceptor_1"):
        intrinsics = config.onboard_cameras[drone_id].intrinsics
        assert intrinsics.fx == pytest.approx(600.0)
        assert intrinsics.fy == pytest.approx(600.0)
        assert intrinsics.cx == pytest.approx(320.0)
        assert intrinsics.cy == pytest.approx(240.0)


def test_launcher_dry_run_lists_three_vehicles_and_roles(
    tmp_path, capsys
):
    status = launch_multi_sitl.main(
        [
            "--dry-run",
            "--headless",
            "--gz-boot-delay",
            "1.5",
            "--heartbeat-timeout",
            "12",
            "--px4-dir",
            str(tmp_path / "missing-px4"),
        ]
    )

    assert status == 0
    output = capsys.readouterr().out
    assert "Gazebo stagger delay: 1.5s" in output
    assert "MAVLink heartbeat timeout: 12s" in output
    assert "PX4_SYS_AUTOSTART=4001" in output
    assert "PX4_GZ_STANDALONE=0" in output
    assert output.count("PX4_GZ_STANDALONE=1") == 2
    for pose in ("PX4_GZ_MODEL_POSE=0,0,0", "PX4_GZ_MODEL_POSE=15,0,0",
                 "PX4_GZ_MODEL_POSE=30,0,0"):
        assert pose in output
    for role in ("camera-bridge", "radar-bridge", "fly-hostiles",
                 "aegis-edge", "aegis-runtime"):
        assert f"[{role}]" in output
    for port in ("14540", "14541", "14542"):
        assert port in output


def test_launcher_barrier_defaults():
    arguments = launch_multi_sitl.build_parser().parse_args([])

    assert arguments.gz_boot_delay == pytest.approx(5.0)
    assert arguments.heartbeat_timeout == pytest.approx(45.0)


def test_joiners_are_explicit_gazebo_standalone_instances(tmp_path):
    arguments = launch_multi_sitl.build_parser().parse_args(
        [
            "--px4-dir",
            str(tmp_path / "missing-px4"),
        ]
    )
    config = launch_multi_sitl._load_config(
        launch_multi_sitl.DEFAULT_CONFIG
    )
    _, environments = launch_multi_sitl._build_commands(
        arguments, config, tmp_path / "missing-px4" / "px4"
    )

    assert "PX4_GZ_STANDALONE" not in environments["sentinel_1"]
    assert environments["interceptor_1"]["PX4_GZ_STANDALONE"] == "1"
    assert environments["hostile_1"]["PX4_GZ_STANDALONE"] == "1"


class _FakeHeartbeatConnection:
    def __init__(self, *, ready: bool) -> None:
        self._ready = ready
        self.closed = False

    def recv_match(self, *, type=None, blocking=False):
        if self._ready:
            self._ready = False
            return object()
        return None

    def close(self) -> None:
        self.closed = True


def test_heartbeat_barrier_waits_for_all_and_closes_listeners():
    connections = {}

    def factory(port: int):
        connection = _FakeHeartbeatConnection(ready=True)
        connections[port] = connection
        return connection

    ready = launch_multi_sitl._wait_for_heartbeats(
        [14540, 14541, 14542],
        timeout_s=1.0,
        poll_interval_s=0.001,
        listener_factory=factory,
    )

    assert ready == [14540, 14541, 14542]
    assert all(connection.closed for connection in connections.values())


def test_heartbeat_barrier_timeout_closes_listeners():
    connections = {}

    def factory(port: int):
        connection = _FakeHeartbeatConnection(ready=False)
        connections[port] = connection
        return connection

    with pytest.raises(TimeoutError, match="MAVLink HEARTBEAT"):
        launch_multi_sitl._wait_for_heartbeats(
            [14540],
            timeout_s=0.01,
            poll_interval_s=0.001,
            listener_factory=factory,
        )

    assert connections[14540].closed is True


def test_launcher_does_not_start_bridges_before_heartbeat_barrier(
    monkeypatch, tmp_path
):
    role_names = (
        "sentinel_1",
        "interceptor_1",
        "hostile_1",
        "camera-bridge",
        "radar-bridge",
        "fly-hostiles",
        "aegis-edge",
        "aegis-runtime",
    )
    commands = {name: [name] for name in role_names}
    environments = {name: {} for name in role_names}
    launched: list[list[str]] = []
    barrier_launches: list[list[str]] = []

    class FakeProcess:
        def __init__(self, command, **kwargs) -> None:
            self.command = command
            self.pid = 12345
            self.returncode = 0
            launched.append(command)

        def poll(self):
            return 0 if len(launched) >= len(role_names) else None

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            return None

        def kill(self):
            return None

    def fake_wait_for_heartbeats(
        ports, **kwargs
    ) -> list[int]:
        barrier_launches.append(list(launched))
        return list(ports)

    monkeypatch.setattr(
        launch_multi_sitl,
        "_load_config",
        lambda path: {},
    )
    monkeypatch.setattr(
        launch_multi_sitl,
        "_validate_environment",
        lambda **kwargs: (True, []),
    )
    monkeypatch.setattr(
        launch_multi_sitl,
        "_build_commands",
        lambda *args, **kwargs: (commands, environments),
    )
    monkeypatch.setattr(
        launch_multi_sitl,
        "_wait_for_heartbeats",
        fake_wait_for_heartbeats,
    )
    monkeypatch.setattr(
        launch_multi_sitl.subprocess,
        "Popen",
        FakeProcess,
    )
    monkeypatch.setattr(
        launch_multi_sitl.os,
        "killpg",
        lambda *args, **kwargs: None,
        raising=False,
    )

    status = launch_multi_sitl.main(
        [
            "--px4-dir",
            str(tmp_path / "missing-px4"),
            "--gz-boot-delay",
            "0",
            "--heartbeat-timeout",
            "1",
        ]
    )

    assert status == 0
    assert len(barrier_launches) == 1
    assert [command[0] for command in barrier_launches[0]] == [
        "sentinel_1",
        "interceptor_1",
        "hostile_1",
    ]
    assert len(launched) == len(role_names)


async def test_multi_sitl_success_chain(tmp_path):
    pytest.importorskip("pymavlink")
    result = await run_verification(
        mode="success",
        timeout_s=30.0,
        work_dir=tmp_path / "success",
    )

    assert result.success is True
    assert {"mid_course", "terminal_handoff"}.issubset(
        set(result.phases)
    )
    assert result.track_iff == "hostile"
    assert "sentinel_1_gimbal" in result.contributing_sensors
    assert result.approved_engagement is not None

    status = result.endpoint_status
    assert status["forwarded_cues"] >= 1
    assert status["offboard_commands"] >= 1
    assert status["offboard_commands_by_source"].get("1", 0) >= 1
    assert status["velocity_setpoints"] >= 1
    assert status["clients"] >= 2
    assert status["max_vertical_setpoint_mps"] <= 8.0 + 1e-6
    assert status["max_step_m"] <= 3.5


async def test_multi_sitl_deadman_revokes_to_hold(tmp_path):
    pytest.importorskip("pymavlink")
    result = await run_verification(
        mode="deadman",
        timeout_s=30.0,
        work_dir=tmp_path / "deadman",
    )

    assert result.success is True
    assert result.deadman_hold_seen is True
    assert result.approved_engagement is not None
    assert result.track_iff == "hostile"

    status = result.endpoint_status
    assert status["mode"] == "AUTO.LOITER"
    assert status["hold_commands"] >= 1
    assert status["hold_commands_by_source"].get("1", 0) >= 1
    assert status["velocity_enu"] == pytest.approx(
        [0.0, 0.0, 0.0], abs=0.05
    )
    assert status["forwarded_cues"] >= 1
    assert status["velocity_setpoints"] >= 1
    assert status["max_vertical_setpoint_mps"] <= 8.0 + 1e-6
