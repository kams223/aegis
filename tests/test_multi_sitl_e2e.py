"""Multi-process zero-Gazebo SITL end-to-end verification.

The test launches real process-level simulated PX4 UDP endpoints, the real
``aegis.edge`` companion daemon, and an Aegis C2 session.  It is gated on
pymavlink because the live UDP/MAVLink stack needs the protocol codec.
"""

from __future__ import annotations

import json
import socket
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
    assert config.operating_volume is not None
    for point in (
        (0.0, 0.0, 0.0),
        (0.0, 0.0, -0.0),
        (15.0, 0.0, 0.0),
        (0.0, 0.0, -4.9),
        (900.0, 0.0, 149.0),
    ):
        assert config.operating_volume.contains(*point)
    assert not config.operating_volume.contains(0.0, 0.0, -5.1)
    assert not config.operating_volume.contains(0.0, 0.0, 150.1)
    assert not config.operating_volume.contains(1001.0, 0.0, 50.0)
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


def test_live_sitl_sentinel_has_truth_observer():
    from aegis.runtime.config import SystemConfig
    from aegis.runtime.scenario import get_scenario
    from aegis.runtime.simulator import SimulationRunner

    config = SystemConfig.from_file(
        ROOT / "configs" / "sitl-full.json"
    )
    runner = SimulationRunner(
        get_scenario("live"),
        config=config,
    )
    sentinel = runner.components.sentinel_controller

    assert sentinel is not None
    assert sentinel.onboard_observer is not None
    assert runner.components.onboard_cameras == {}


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
            "--duration",
            "42",
            "--px4-dir",
            str(tmp_path / "missing-px4"),
        ]
    )

    assert status == 0
    output = capsys.readouterr().out
    assert "Gazebo stagger delay: 1.5s" in output
    assert "MAVLink heartbeat timeout: 12s" in output
    assert "Aegis runtime duration: 42s" in output
    assert "--duration 42.0" in output
    assert "PX4_SYS_AUTOSTART=4001" in output
    assert "PX4_GZ_STANDALONE=0" in output
    assert output.count("PX4_GZ_STANDALONE=1") == 2
    for pose in ("PX4_GZ_MODEL_POSE=0,0,0", "PX4_GZ_MODEL_POSE=15,0,0",
                 "PX4_GZ_MODEL_POSE=30,0,0"):
        assert pose in output
    for role in ("camera-bridge", "radar-bridge", "fly-hostiles",
                 "aegis-edge", "aegis-runtime"):
        assert f"[{role}]" in output
    for port in ("14540", "14541", "14542", "14640", "14641",
                 "14642", "14643", "14644", "14645"):
        assert port in output
    assert "MAVLink fanout 14541 -> 14641/14642" in output
    assert "runtime fleet sentinel_1: udp:127.0.0.1:14640" in output
    assert "runtime fleet interceptor_1: udp:127.0.0.1:14641" in output


def test_launcher_barrier_defaults():
    arguments = launch_multi_sitl.build_parser().parse_args([])

    assert arguments.gz_boot_delay == pytest.approx(5.0)
    assert arguments.heartbeat_timeout == pytest.approx(45.0)
    assert arguments.duration == pytest.approx(120.0)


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


def test_fanout_routes_cover_each_consumer_port():
    assert launch_multi_sitl.FANOUT_ROUTES == {
        14540: (14640,),
        14541: (14641, 14642),
        14542: (14643, 14644, 14645),
    }


def test_fanout_runtime_config_rewrites_fleet_connections(tmp_path):
    config = launch_multi_sitl._load_config(
        launch_multi_sitl.DEFAULT_CONFIG
    )
    destination = tmp_path / "runtime-fanout.json"
    written = launch_multi_sitl._write_fanout_runtime_config(
        config, destination
    )

    assert written == destination
    document = json.loads(destination.read_text(encoding="utf-8"))
    fleet = {
        drone["drone_id"]: drone
        for drone in document["fleet"]
    }
    assert fleet["sentinel_1"]["params"]["connection"] == (
        "udp:127.0.0.1:14640"
    )
    assert fleet["interceptor_1"]["params"]["connection"] == (
        "udp:127.0.0.1:14641"
    )
    assert set(document["onboard_cameras"]) == {
        "sentinel_1",
        "interceptor_1",
    }
    original = {drone["drone_id"]: drone for drone in config["fleet"]}
    assert original["sentinel_1"]["params"]["connection"] == (
        "udp:127.0.0.1:14540"
    )


def test_consumer_commands_use_dedicated_fanout_ports(tmp_path):
    arguments = launch_multi_sitl.build_parser().parse_args(
        [
            "--px4-dir",
            str(tmp_path / "missing-px4"),
        ]
    )
    config = launch_multi_sitl._load_config(
        launch_multi_sitl.DEFAULT_CONFIG
    )
    runtime_config = tmp_path / "runtime-fanout.json"
    commands, environments = launch_multi_sitl._build_commands(
        arguments,
        config,
        tmp_path / "missing-px4" / "px4",
        runtime_config_path=runtime_config,
    )

    assert "udp:127.0.0.1:14642" in commands["aegis-edge"]
    assert "udp:127.0.0.1:14643" in commands["fly-hostiles"]
    assert "udp:127.0.0.1:14644" in commands["radar-bridge"]
    assert "udp:127.0.0.1:14645" in commands["camera-bridge"]
    assert str(runtime_config) in commands["aegis-runtime"]
    assert "--duration" in commands["aegis-runtime"]
    assert "120.0" in commands["aegis-runtime"]
    for role in (
        "camera-bridge",
        "radar-bridge",
        "fly-hostiles",
        "aegis-edge",
        "aegis-runtime",
    ):
        assert environments[role]["AEGIS_MAVLINK_UDP_LISTEN"] == "1"
    assert "AEGIS_MAVLINK_UDP_LISTEN" not in environments["sentinel_1"]


def test_udp_listen_environment_switches_proxy_clients(monkeypatch):
    from aegis.fleet.adapters import mavlink

    calls = []

    class FakeMavutil:
        @staticmethod
        def mavlink_connection(connection, **kwargs):
            calls.append((connection, kwargs))
            return object()

    monkeypatch.setenv("AEGIS_MAVLINK_UDP_LISTEN", "1")
    mavlink.open_mavlink_connection(
        "udp:127.0.0.1:14643",
        source_system=254,
        mavutil_module=FakeMavutil,
    )
    assert calls[-1][1]["input"] is True

    monkeypatch.delenv("AEGIS_MAVLINK_UDP_LISTEN")
    mavlink.open_mavlink_connection(
        "udp:127.0.0.1:14643",
        source_system=255,
        mavutil_module=FakeMavutil,
    )
    assert calls[-1][1]["input"] is False


def test_udp_fanout_proxy_broadcasts_and_forwards_commands():
    upstream_port = 16541
    client_ports = (16641, 16642)

    upstream = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    upstream.bind(("127.0.0.1", 0))
    upstream.settimeout(2.0)
    clients = []
    for port in client_ports:
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.bind(("127.0.0.1", port))
        client.settimeout(2.0)
        clients.append(client)

    proxy = launch_multi_sitl.MavlinkFanoutProxy(
        {upstream_port: client_ports},
        socket_timeout_s=0.01,
    )
    proxy.start()

    try:
        upstream.sendto(
            b"telemetry-heartbeat",
            ("127.0.0.1", upstream_port),
        )
        for client in clients:
            data, _ = client.recvfrom(65535)
            assert data == b"telemetry-heartbeat"

        for index, client in enumerate(clients):
            command = f"command-{index}".encode()
            client.sendto(command, ("127.0.0.1", upstream_port))
            data, _ = upstream.recvfrom(65535)
            assert data == command
    finally:
        proxy.stop()
        upstream.close()
        for client in clients:
            client.close()

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", upstream_port))
    probe.close()


class _FakeMav:
    def __init__(self) -> None:
        self.param_sets: list[tuple] = []

    def param_set_send(self, *args) -> None:
        self.param_sets.append(args)


class _FakeHeartbeatConnection:
    def __init__(self, *, ready: bool, mav=None) -> None:
        self._ready = ready
        self.closed = False
        self.mav = mav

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


def test_heartbeat_barrier_configures_px4_sitl_loss_timeouts():
    connections = {}

    def factory(port: int):
        connection = _FakeHeartbeatConnection(
            ready=True, mav=_FakeMav()
        )
        connections[port] = connection
        return connection

    launch_multi_sitl._wait_for_heartbeats(
        [14540, 14541, 14542],
        timeout_s=1.0,
        poll_interval_s=0.001,
        listener_factory=factory,
    )

    for port, system_id in ((14540, 1), (14541, 2), (14542, 3)):
        assert connections[port].mav.param_sets == [
            (system_id, 1, b"COM_OF_LOSS_T", 5.0, 9),
            (system_id, 1, b"COM_LOW_BAT_ACT", 0.0, 6),
        ]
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
    proxy_starts: list[list[str]] = []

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

    class FakeProxy:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def start(self):
            proxy_starts.append(list(launched))
            return self

        def stop(self):
            return None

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
        launch_multi_sitl,
        "MavlinkFanoutProxy",
        FakeProxy,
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
    assert [command[0] for command in proxy_starts[0]] == [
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
