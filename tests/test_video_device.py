"""Tests for the video device capture source (format choice, frame conversion, config)."""

import numpy as np
import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QImage
from PySide6.QtMultimedia import QVideoFrameFormat
from PySide6.QtWidgets import QApplication

from interpreter.capture.video_device import (
    MAX_FRAME_AREA,
    VideoDeviceCapture,
    choose_format,
    find_video_device,
    qimage_to_bgra,
)
from interpreter.config import Config


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FakeFormat:
    """Stand-in for QCameraFormat (its constructor is not public)."""

    def __init__(self, width: int, height: int, fps: float, pixel_format=QVideoFrameFormat.PixelFormat.Format_NV12):
        self._size = QSize(width, height)
        self._fps = fps
        self._pixel_format = pixel_format

    def resolution(self) -> QSize:
        return self._size

    def maxFrameRate(self) -> float:
        return self._fps

    def pixelFormat(self):
        return self._pixel_format


MJPEG = QVideoFrameFormat.PixelFormat.Format_Jpeg


def test_choose_format_prefers_largest_resolution_up_to_1080p():
    formats = [
        FakeFormat(640, 480, 30),
        FakeFormat(3840, 2160, 60),
        FakeFormat(1920, 1080, 60),
        FakeFormat(1280, 720, 60),
    ]
    chosen = choose_format(formats)
    assert chosen.resolution() == QSize(1920, 1080)
    assert chosen.resolution().width() * chosen.resolution().height() <= MAX_FRAME_AREA


def test_choose_format_prefers_uncompressed_over_mjpeg_at_usable_fps():
    formats = [FakeFormat(1920, 1080, 60, MJPEG), FakeFormat(1920, 1080, 30)]
    assert choose_format(formats).pixelFormat() != MJPEG


def test_choose_format_skips_crawling_uncompressed_modes():
    """USB 2 cards expose 1080p YUY2 at 5 fps; MJPEG at 60 fps is the better mode."""
    formats = [FakeFormat(1920, 1080, 5, QVideoFrameFormat.PixelFormat.Format_YUYV), FakeFormat(1920, 1080, 60, MJPEG)]
    assert choose_format(formats).pixelFormat() == MJPEG


def test_choose_format_takes_the_higher_frame_rate_otherwise():
    formats = [FakeFormat(1920, 1080, 30), FakeFormat(1920, 1080, 60)]
    assert choose_format(formats).maxFrameRate() == 60


def test_choose_format_falls_back_to_smallest_oversized_mode():
    formats = [FakeFormat(3840, 2160, 30), FakeFormat(2560, 1440, 60)]
    assert choose_format(formats).resolution() == QSize(2560, 1440)


def test_choose_format_handles_no_formats():
    assert choose_format([]) is None


def test_qimage_to_bgra_returns_bgra_and_copies(qapp):
    image = QImage(5, 3, QImage.Format.Format_RGB32)
    image.fill(QColor(10, 20, 30))
    frame = qimage_to_bgra(image)
    assert frame.shape == (3, 5, 4)
    assert frame.dtype == np.uint8
    assert tuple(frame[0, 0]) == (30, 20, 10, 255)
    # The array must outlive the QImage
    del image
    assert tuple(frame[2, 4]) == (30, 20, 10, 255)


def test_qimage_to_bgra_handles_padded_rows(qapp):
    """Qt pads scanlines to 4 bytes; RGB888 with an odd width has a stride wider than width*3."""
    image = QImage(3, 2, QImage.Format.Format_RGB888)
    image.fill(QColor(1, 2, 3))
    frame = qimage_to_bgra(image)
    assert frame.shape == (2, 3, 4)
    assert tuple(frame[1, 2]) == (3, 2, 1, 255)


def test_find_video_device_unknown_name(qapp):
    assert find_video_device("no such capture card") is None


def test_video_device_capture_conforms_to_capture_protocol():
    """Static check: everything the GUI's frame loop calls on a capture source."""
    for attr in ("get_frame", "bounds", "window_invalid", "get_content_offset", "stop", "start"):
        assert hasattr(VideoDeviceCapture, attr)


def test_config_round_trips_video_device(tmp_path):
    path = tmp_path / "config.yml"
    config = Config(config_path=str(path))
    config.video_device = "Game Capture HD60 X"
    config.save()
    assert Config.load(str(path)).video_device == "Game Capture HD60 X"


def test_config_omits_empty_video_device(tmp_path):
    path = tmp_path / "config.yml"
    Config(config_path=str(path)).save()
    assert "video_device" not in path.read_text(encoding="utf-8")
    assert Config.load(str(path)).video_device == ""


def test_live_capture_from_attached_device(qapp):
    """Live check that requires an attached device and camera access.

    Run it with a device plugged in: uv run pytest tests/test_video_device.py -k live -s
    """
    from PySide6.QtCore import QCameraPermission, QDeadlineTimer, Qt

    from interpreter.capture.video_device import list_video_devices
    from interpreter.permissions import is_macos

    if is_macos() and qapp.checkPermission(QCameraPermission()) != Qt.PermissionStatus.Granted:
        pytest.skip("grant macOS Camera access to the launcher before running the live test")

    devices = list_video_devices()
    if not devices:
        pytest.skip("no video device attached")

    capture = VideoDeviceCapture(devices[0])
    capture.start()
    try:
        frame = None
        deadline = QDeadlineTimer(8000)
        while frame is None and not deadline.hasExpired() and not capture.window_invalid:
            qapp.processEvents()
            frame = capture.get_frame()
        assert capture.error is None, capture.error
        assert frame is not None, "no frame within 8 s"
        assert frame.ndim == 3 and frame.shape[2] == 4 and frame.dtype == np.uint8
        print(f"\n{capture.name}: {frame.shape[1]}x{frame.shape[0]}, mean brightness {frame[..., :3].mean():.1f}")
    finally:
        capture.stop()
        qapp.processEvents()


class FakeDevice:
    def __init__(self, name: str, id_text: str):
        self._name = name
        self._id = id_text.encode()

    def description(self) -> str:
        return self._name

    def id(self) -> bytes:
        return self._id


def test_find_video_device_matches_id_before_name(monkeypatch):
    """Greptile: two cards of the same model share a description; the id tells them apart."""
    import interpreter.capture.video_device as module

    first, second = FakeDevice("USB Video", "usb#1"), FakeDevice("USB Video", "usb#2")
    monkeypatch.setattr(module, "list_video_devices", lambda: [first, second])
    assert find_video_device("USB Video", "usb#2") is second
    assert find_video_device("USB Video", "usb#1") is first
    # Unknown id (Linux renumbered /dev/video) falls back to the name
    assert find_video_device("USB Video", "usb#9") is first
    assert find_video_device("USB Video") is first
    assert find_video_device("Other", "usb#9") is None


def test_config_round_trips_video_device_id(tmp_path):
    path = tmp_path / "config.yml"
    config = Config(config_path=str(path))
    config.video_device = "USB Video"
    config.video_device_id = r"\?\usb#vid_1234&pid_5678"
    config.save()
    loaded = Config.load(str(path))
    assert (loaded.video_device, loaded.video_device_id) == ("USB Video", r"\?\usb#vid_1234&pid_5678")
