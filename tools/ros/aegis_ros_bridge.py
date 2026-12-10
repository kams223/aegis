"""Forward ROS 2 detections into Aegis's stereo camera adapter.

Aegis has no ROS dependency. This bridge runs inside your ROS 2
environment, subscribes to two detection topics, and forwards each
detection's centre as JSON over UDP to the ports `stereo_camera` listens
on.

    python tools/ros/aegis_ros_bridge.py \
        --left-topic /camera_a/detections \
        --right-topic /camera_b/detections \
        --left-target 127.0.0.1:14700 \
        --right-target 127.0.0.1:14701

It expects `vision_msgs/msg/Detection2DArray`. Whatever produced those
messages - a YOLO node, a segmentation pipeline, a vendor driver - does
not matter to Aegis.

Untested: written against the documented ROS 2 API, but never run
against a ROS graph.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time


def _parse_target(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")

    if not host or not port:
        raise ValueError(f"expected HOST:PORT, got {text!r}")

    return host, int(port)


def _record(message) -> list[dict]:
    """Convert one Detection2DArray into wire records."""

    stamp = time.time()
    header = getattr(message, "header", None)

    if header is not None and getattr(header, "stamp", None) is not None:
        stamp = (
            float(header.stamp.sec)
            + float(header.stamp.nanosec) * 1e-9
        )

    records = []

    for detection in getattr(message, "detections", ()):
        bbox = getattr(detection, "bbox", None)

        if bbox is None:
            continue

        center = getattr(bbox, "center", None)

        # vision_msgs has moved this field around; accept both shapes
        position = getattr(center, "position", center)

        if position is None:
            continue

        records.append(
            {
                "timestamp_utc": stamp,
                "u_px": float(getattr(position, "x", 0.0)),
                "v_px": float(getattr(position, "y", 0.0)),
                "label": "object",
                "confidence": 0.0,
            }
        )

    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/ros/aegis_ros_bridge.py",
        description=(
            "Forward ROS 2 Detection2DArray topics to Aegis's "
            "stereo camera adapter."
        ),
    )

    parser.add_argument("--left-topic", required=True)
    parser.add_argument("--right-topic", required=True)
    parser.add_argument(
        "--left-target", default="127.0.0.1:14700"
    )
    parser.add_argument(
        "--right-target", default="127.0.0.1:14701"
    )

    arguments = parser.parse_args(argv)

    try:
        left_target = _parse_target(arguments.left_target)
        right_target = _parse_target(arguments.right_target)

    except ValueError as error:
        print(f"ARGUMENT ERROR: {error}", file=sys.stderr)
        return 2

    try:
        import rclpy
        from rclpy.node import Node
        from vision_msgs.msg import Detection2DArray

    except ImportError as error:
        print(
            f"ROS 2 is required for this bridge: {error}\n"
            "source /opt/ros/<distro>/setup.bash",
            file=sys.stderr,
        )
        return 2

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    class Bridge(Node):
        def __init__(self) -> None:
            super().__init__("aegis_ros_bridge")

            self.create_subscription(
                Detection2DArray,
                arguments.left_topic,
                self._forward(left_target),
                10,
            )
            self.create_subscription(
                Detection2DArray,
                arguments.right_topic,
                self._forward(right_target),
                10,
            )

            self.get_logger().info(
                f"forwarding {arguments.left_topic} -> {left_target}, "
                f"{arguments.right_topic} -> {right_target}"
            )

        def _forward(self, target):
            def callback(message) -> None:
                for record in _record(message):
                    sender.sendto(
                        (json.dumps(record) + "\n").encode("utf-8"),
                        target,
                    )

            return callback

    rclpy.init()
    node = Bridge()

    try:
        rclpy.spin(node)

    except KeyboardInterrupt:
        node.get_logger().info("stopping Aegis bridge")

    finally:
        node.destroy_node()
        rclpy.shutdown()
        sender.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
