"""Unit tests for the OpenCV camera service.

The original script opened a camera and displayed it in a GUI loop; this
version uses a fake capture device so it is safe to run under pytest.
OpenCV is an optional dependency, so the module skips when it is missing.
"""

import pytest

cv2 = pytest.importorskip("cv2")

from aegis.perception import camera_service as camera_service_module
from aegis.perception.camera_service import CameraService


class FakeCapture:
    def __init__(self, frames):
        self.frames = list(frames)
        self.released = False

    def read(self):
        if not self.frames:
            return False, None

        return True, self.frames.pop(0)

    def release(self):
        self.released = True


def test_camera_service_reads_frames_until_capture_ends():
    capture = FakeCapture(["frame-1", "frame-2"])
    original = camera_service_module.cv2.VideoCapture
    camera_service_module.cv2.VideoCapture = lambda index: capture

    try:
        service = CameraService(camera_index=0)

        assert service.get_frame() == "frame-1"
        assert service.get_frame() == "frame-2"
        assert service.get_frame() is None

        service.release()
    finally:
        camera_service_module.cv2.VideoCapture = original

    assert capture.released is True
