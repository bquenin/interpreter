"""Tests for the OCR and Translation panel logic of MainWindow, without building the full window."""

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton

from interpreter.config import Config, LLMSettings, OCRBackend, OwocrSettings, TranslationBackend
from interpreter.gui.main_window import MainWindow
from interpreter.gui.theme import ERROR
from interpreter.languages import SOURCE_LANGUAGES
from interpreter.llm_translate import DEFAULT_SYSTEM_PROMPT, PROVIDER_LABELS, PROVIDERS


@pytest.fixture
def capture_window(qapp, monkeypatch):
    """Capture controls and a real processing worker, without loading any models."""
    from unittest.mock import MagicMock

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QMainWindow

    from interpreter.config import OverlayMode

    win = MainWindow.__new__(MainWindow)
    QMainWindow.__init__(win)
    win._config = Config()
    win._capturing = False
    win._capture_generation = 0
    win._camera_request_pending = False
    win._camera_access_result.connect(win._on_camera_access_result, Qt.ConnectionType.QueuedConnection)
    win._paused = False
    win._mode = OverlayMode.BANNER
    win._capture = None
    win._wayland_portal = None
    win._wayland_selecting = False
    win._last_frame = None
    win._last_bounds = {}
    win._last_ocr_results = []
    win._ocr_config_dialog = None
    win._process_timer = QTimer(win)
    win._start_btn = QPushButton()
    win._pause_btn = QPushButton()
    win._ocr_config_btn = QPushButton()
    win._preview_label = QLabel()
    win._banner_overlay = MagicMock()
    win._inplace_overlay = MagicMock()
    win._process_worker = win._create_worker()
    monkeypatch.setattr(win, "_set_banner_only", lambda enabled: None)
    yield win
    win._process_worker.stop()
    win.close()


@pytest.mark.parametrize("source", ["window", "device"])
def test_failed_capture_start_releases_partial_source(capture_window, monkeypatch, source):
    from unittest.mock import MagicMock

    import interpreter.gui.main_window as module

    win = capture_window
    capture = MagicMock()
    capture.start_stream.side_effect = capture.start.side_effect = RuntimeError("source unavailable")
    if source == "window":
        win._window_combo = QComboBox()
        win._window_combo.addItem("Game", ("window", 0))
        win._windows_list = [{"title": "Game", "id": 1}]
        monkeypatch.setattr(module, "WindowCapture", lambda *args, **kwargs: capture)
        start = win._start_capture
    else:
        monkeypatch.setattr(module, "find_video_device", lambda *args: object())
        monkeypatch.setattr(module, "VideoDeviceCapture", lambda *args: capture)

        def start():
            win._start_video_capture("Card")

    for attempt in range(2):
        start()
        assert capture.stop.call_count == attempt + 1
        assert win._capture is None and not win._capturing
        assert not win._process_timer.isActive()
        assert win._start_btn.isEnabled()
        assert win.statusBar().currentMessage() == "Capture failed: source unavailable"


@pytest.fixture
def camera_window(capture_window, qapp, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QGridLayout, QWidget

    from interpreter.gui import main_window as module

    win = capture_window
    win._window_combo = QComboBox()
    win._window_combo.addItem("Card", ("device", ("usb#1", "Card")))
    state = SimpleNamespace(permission=Qt.PermissionStatus.Undetermined)
    monkeypatch.setattr(module, "is_macos", lambda: True)
    monkeypatch.setattr(module, "check_screen_recording", lambda: False)
    monkeypatch.setattr(module, "check_accessibility", lambda: False)
    monkeypatch.setattr(qapp, "checkPermission", lambda _: state.permission)
    win._setup_permissions_ui(QGridLayout(QWidget(win)))
    return win, state


@pytest.mark.parametrize("granted", [True, False])
def test_macos_capture_uses_existing_camera_permission(camera_window, monkeypatch, granted):
    from unittest.mock import Mock

    from PySide6.QtCore import Qt

    from interpreter.permissions import macos

    win, state = camera_window
    state.permission = Qt.PermissionStatus.Granted if granted else Qt.PermissionStatus.Denied
    request = Mock()
    monkeypatch.setattr(macos, "request_camera_access", request)
    settings = Mock()
    monkeypatch.setattr(macos, "open_camera_settings", settings)
    start = Mock()
    monkeypatch.setattr(win, "_start_video_capture", start)

    win._start_capture()

    request.assert_not_called()
    settings.assert_not_called()
    if granted:
        start.assert_called_once_with("Card", "usb#1")
        assert win._camera_status.text() == "✓ Granted"
        assert win._camera_grant_btn.isHidden()
    else:
        start.assert_not_called()
        assert "Privacy & Security → Camera" in win.statusBar().currentMessage()
        win._camera_grant_btn.click()
        settings.assert_called_once()
        request.assert_not_called()


@pytest.mark.parametrize("granted", [True, False])
@pytest.mark.parametrize("start_capture", [True, False])
def test_macos_camera_permission_prompt(camera_window, qapp, monkeypatch, granted, start_capture):
    import inspect
    from threading import Thread
    from unittest.mock import Mock

    from PySide6.QtCore import Qt

    from interpreter.permissions import macos

    win, state = camera_window
    request = Mock()
    monkeypatch.setattr(macos, "request_camera_access", request)
    start = Mock()
    monkeypatch.setattr(win, "_start_video_capture", start)

    if start_capture:
        win._start_capture()
    else:
        win._camera_grant_btn.click()
    win._start_capture()

    request.assert_called_once()
    start.assert_not_called()
    assert win._start_btn.isEnabled() != start_capture
    assert not win._camera_grant_btn.isEnabled()
    assert not win._process_timer.isActive()

    callback = request.call_args.args[0]
    assert inspect.isfunction(callback)
    state.permission = Qt.PermissionStatus.Granted if granted else Qt.PermissionStatus.Denied
    completion = Thread(target=callback, args=(granted,))
    completion.start()
    completion.join(5)
    assert not completion.is_alive()
    start.assert_not_called()
    qapp.processEvents()

    assert win._start_btn.isEnabled()
    if granted:
        assert win._camera_status.text() == "✓ Granted"
        assert win._camera_grant_btn.isHidden()
        if start_capture:
            start.assert_called_once_with("Card", "usb#1")
        else:
            start.assert_not_called()
    else:
        start.assert_not_called()
        assert win._camera_grant_btn.isEnabled()
        assert "Privacy & Security → Camera" in win.statusBar().currentMessage()


def test_capture_read_failure_stops_source(capture_window):
    from unittest.mock import MagicMock

    win = capture_window
    win._capture = source = MagicMock()
    win._capturing = True
    source.get_frame.side_effect = RuntimeError("connection lost")
    win._process_timer.start(500)

    win._capture_and_process()

    source.stop.assert_called_once()
    assert win._capture is None and not win._capturing
    assert not win._process_timer.isActive()
    assert win.statusBar().currentMessage() == "Capture stopped: connection lost"


def test_cleanup_failure_still_closes_portal_and_resets_controls(capture_window):
    from unittest.mock import MagicMock

    win = capture_window
    win._capture = MagicMock()
    win._capture.stop.side_effect = RuntimeError("stream already disconnected")
    win._wayland_portal = portal = MagicMock()
    win._capturing = True

    win._stop_capture()

    portal.close.assert_called_once()
    assert win._capture is None and win._wayland_portal is None
    assert not win._capturing and win._start_btn.isEnabled()


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("mode", ["banner", "inplace"])
def test_queued_results_from_stopped_capture_are_ignored(capture_window, restart, mode):
    import threading
    from unittest.mock import MagicMock

    from interpreter.config import OverlayMode
    from interpreter.ocr import OCRResult

    win = capture_window
    win._capturing = True
    worker = win._process_worker
    worker.set_mode(OverlayMode(mode))
    worker._ocr = MagicMock()
    worker._ocr.extract_text_regions.return_value = [OCRResult("こんにちは", None)]
    worker._translator = MagicMock()
    worker._translator.translate.return_value = ("Hello", False)

    # Queue real Qt signals on the GUI thread, but stop before Qt delivers them.
    thread = threading.Thread(target=worker._process_frame, args=("old frame",))
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    win._stop_capture()
    win._capturing = restart
    win._banner_overlay.reset_mock()
    win._inplace_overlay.reset_mock()
    QApplication.processEvents()

    win._banner_overlay.set_text.assert_not_called()
    win._inplace_overlay.set_regions.assert_not_called()
    assert win._last_ocr_results == []

    if restart:
        # The new session can still display results; only the old generation was dropped.
        worker._process_frame("new frame", win._capture_generation)
        assert win._last_ocr_results == worker._ocr.extract_text_regions.return_value
        if mode == "banner":
            win._banner_overlay.set_text.assert_called_once_with("Hello")
        else:
            win._inplace_overlay.set_regions.assert_called_once_with([["Hello", None]], (0, 0))


@pytest.mark.parametrize("failure_at", ["portal", "stream"])
def test_wayland_failure_displays_details_and_cleans_up_before_retry(capture_window, monkeypatch, failure_at):
    import sys
    from types import SimpleNamespace

    from PySide6.QtWidgets import QMessageBox

    calls = []
    reason = "KDE screen capture requires OpenGL compositing. Update KDE and log in again.\nPortal Start failed: Other"

    class Portal:
        def select_window(self):
            if failure_at == "portal":
                raise RuntimeError(reason)
            return (1, 2, 3, 4)

        def close(self):
            calls.append("portal closed")

    class Stream:
        def __init__(self, *args):
            pass

        def start(self):
            raise RuntimeError(reason)

        def stop(self):
            calls.append("stream stopped")

    monkeypatch.setitem(
        sys.modules,
        "interpreter.capture.linux_wayland",
        SimpleNamespace(
            WaylandPortalCapture=Portal,
            WaylandCaptureStream=Stream,
        ),
    )
    win = capture_window

    def show_error(message):
        # Resources and the re-entry guard are cleared before the dialog opens.
        assert win._capture is None and win._wayland_portal is None
        assert not win._wayland_selecting and not win._capturing
        assert win._start_btn.isEnabled()
        assert message.informativeText() == reason.split("\n")[0]
        assert message.detailedText() == reason
        calls.append("error shown")
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", show_error)
    win._start_wayland_capture()
    expected = (["stream stopped"] if failure_at == "stream" else []) + ["portal closed", "error shown"]
    assert calls == expected
    assert win.statusBar().currentMessage() == "Wayland capture failed"
    win._start_wayland_capture()
    assert calls == expected * 2


def test_background_capture_failure_is_shown_to_user(qapp, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QMainWindow

    win = MainWindow.__new__(MainWindow)
    QMainWindow.__init__(win)
    win._capture = SimpleNamespace(get_frame=lambda: None, window_invalid=True, error="PipeWire connection failed")
    stopped = []
    monkeypatch.setattr(win, "_stop_capture", lambda: stopped.append(True))
    win._capture_and_process()
    assert stopped == [True]
    assert win.statusBar().currentMessage() == "Capture stopped: PipeWire connection failed"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _panel(config: Config) -> MainWindow:
    """A MainWindow with only the LLM panel widgets, skipping __init__ (worker, overlays, hotkeys)."""
    win = MainWindow.__new__(MainWindow)
    win._config = config
    llm = config.llm
    win._llm_provider_combo = QComboBox()
    for provider in PROVIDERS:
        win._llm_provider_combo.addItem(PROVIDER_LABELS[provider], provider)
    win._llm_provider_combo.setCurrentIndex(win._llm_provider_combo.findData(llm.provider))
    win._llm_url_edit = QLineEdit(llm.base_url)
    win._llm_model_combo = QComboBox()
    win._llm_model_combo.setEditable(True)
    win._llm_model_combo.setCurrentText(llm.model)
    win._llm_api_key_edit = QLineEdit(llm.api_key)
    win._llm_language_edit = QLineEdit(llm.target_language)
    win._llm_prompt_edit = QPlainTextEdit(llm.system_prompt or DEFAULT_SYSTEM_PROMPT)
    win._llm_refresh_btn = QPushButton()
    win._llm_test_btn = QPushButton()
    win._llm_result_label = QLabel()
    win._llm_refresh_request = None
    win._llm_test_request = None
    win._llm_test_language = config.source_language
    # The Test button reads the pending source language from the OCR group
    win._ocr_engine_combo = QComboBox()
    win._ocr_engine_combo.addItem("MeikiOCR", OCRBackend.MEIKI.value)
    win._ocr_engine_combo.addItem("owocr", OCRBackend.OWOCR.value)
    win._ocr_engine_combo.setCurrentIndex(win._ocr_engine_combo.findData(config.ocr_backend.value))
    win._source_language_combo = QComboBox()
    for language in SOURCE_LANGUAGES:
        win._source_language_combo.addItem(language, language)
    win._source_language_combo.setCurrentIndex(win._source_language_combo.findData(config.source_language))
    return win


def test_llm_test_uses_the_pending_source_language(qapp, monkeypatch):
    """Greptile: Test must validate the language the user selected, not the last applied one."""
    import interpreter.gui.main_window as module

    seen = {}

    def fake_check(settings, source_language):
        seen["language"] = source_language
        return ("Bonjour", 3)

    class _Inline:
        def __init__(self, target, daemon):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(module, "check_endpoint", fake_check)
    monkeypatch.setattr(module.threading, "Thread", _Inline)
    win = _panel(Config(ocr_backend=OCRBackend.OWOCR, llm=LLMSettings(model="m"), source_language="Japanese"))
    done = []
    win._llm_test_result = type("S", (), {"emit": lambda self, payload: done.append(payload)})()
    win._source_language_combo.setCurrentIndex(win._source_language_combo.findData("Korean"))  # not applied yet

    win._test_llm_endpoint()

    assert seen["language"] == "Korean"
    assert "Korean sample" in win._llm_result_label.toolTip()
    win._on_llm_test_done(done[0])
    assert win._llm_result_label.toolTip() == "OK in 3 ms: Bonjour"

    # Language changed while a test was in flight: the result is discarded
    win._test_llm_endpoint()
    win._source_language_combo.setCurrentIndex(win._source_language_combo.findData("Chinese"))
    win._on_llm_test_done(done[1])
    assert "click Test again" in win._llm_result_label.toolTip()


def _ocr_panel(config: Config) -> MainWindow:
    """A MainWindow with only the OCR panel widgets, skipping __init__."""
    win = MainWindow.__new__(MainWindow)
    win._config = config
    win._ocr_engine_combo = QComboBox()
    win._ocr_engine_combo.addItem("MeikiOCR", OCRBackend.MEIKI.value)
    win._ocr_engine_combo.addItem("owocr", OCRBackend.OWOCR.value)
    win._ocr_engine_combo.setCurrentIndex(win._ocr_engine_combo.findData(config.ocr_backend.value))
    win._owocr_url_edit = QLineEdit(config.owocr.url)
    win._owocr_test_btn = QPushButton()
    win._owocr_result_label = QLabel()
    win._owocr_test_request = None
    return win


def test_owocr_settings_from_ui_normalize_url_and_keep_config_timeout(qapp):
    win = _ocr_panel(Config(ocr_backend=OCRBackend.OWOCR, owocr=OwocrSettings(timeout=4.0)))
    win._owocr_url_edit.setText("http://127.0.0.1:7331/")
    settings = win._owocr_settings_from_ui()
    assert settings == OwocrSettings(url="ws://127.0.0.1:7331", timeout=4.0)
    assert win._selected_ocr_backend() == OCRBackend.OWOCR


def test_stale_owocr_test_results_are_ignored(qapp):
    win = _ocr_panel(Config(ocr_backend=OCRBackend.OWOCR))
    win._owocr_test_btn.setEnabled(False)
    current = win._owocr_settings_from_ui()
    win._owocr_test_request = current

    # A result from an older, superseded request changes nothing
    win._on_owocr_test_done((OwocrSettings(url="ws://old:1"), 5))
    assert win._owocr_result_label.toolTip() == ""
    assert not win._owocr_test_btn.isEnabled()

    # The current request applies
    win._on_owocr_test_done((current, 5))
    assert win._owocr_result_label.toolTip() == "OK in 5 ms"
    assert win._owocr_test_btn.isEnabled()

    # An error string is shown as an error
    pending = win._owocr_settings_from_ui()
    win._owocr_test_request = pending
    win._on_owocr_test_done((pending, "Cannot reach owocr"))
    assert win._owocr_result_label.toolTip() == "Cannot reach owocr"
    assert ERROR in win._owocr_result_label.styleSheet()

    # Settings edited while the request was in flight: the result is discarded
    pending = win._owocr_settings_from_ui()
    win._owocr_test_request = pending
    win._owocr_url_edit.setText("ws://changed:1")
    win._on_owocr_test_done((pending, 5))
    assert "click Test again" in win._owocr_result_label.toolTip()


def test_successful_test_against_a_remote_host_warns_about_plaintext(qapp):
    win = _ocr_panel(Config(ocr_backend=OCRBackend.OWOCR, owocr=OwocrSettings(url="ws://192.168.1.20:7331")))
    current = win._owocr_settings_from_ui()
    win._owocr_test_request = current
    win._on_owocr_test_done((current, 7))
    tooltip = win._owocr_result_label.toolTip()
    assert tooltip.startswith("OK in 7 ms")
    assert "unencrypted to 192.168.1.20" in tooltip


def test_ready_status_clears_a_previous_owocr_error(qapp):
    win = _ocr_panel(Config(ocr_backend=OCRBackend.OWOCR))
    win._ocr_status_label = QLabel()
    win._fix_models_btn = QPushButton()
    win._translation_status_label = QLabel("Ready")
    win._fixing_ocr = False
    win._set_owocr_result("Cannot reach owocr", error=True)

    win._on_ocr_status("ready")

    assert win._owocr_result_label.toolTip() == ""
    assert win._ocr_status_label.text() == "Ready"


def test_settings_from_ui_keep_config_only_fields(qapp):
    """Apply must not drop fields that have no widget (context_lines, timeout, request_options)."""
    config = Config(
        translation_backend=TranslationBackend.LLM,
        llm=LLMSettings(model="m", context_lines=5, timeout=12.0, request_options={"reasoning_effort": "none"}),
    )
    win = _panel(config)
    win._llm_model_combo.setCurrentText("other")

    settings = win._llm_settings_from_ui()

    assert settings.model == "other"
    assert settings.context_lines == 5
    assert settings.timeout == 12.0
    assert settings.request_options == {"reasoning_effort": "none"}
    assert settings.request_options is not config.llm.request_options  # a copy, not shared state


def test_settings_from_ui_default_prompt_is_stored_as_none(qapp):
    win = _panel(Config(llm=LLMSettings(model="m")))
    assert win._llm_settings_from_ui().system_prompt is None
    win._llm_prompt_edit.setPlainText("Custom {target_language}")
    assert win._llm_settings_from_ui().system_prompt == "Custom {target_language}"


def test_stale_test_results_are_ignored(qapp):
    win = _panel(Config(llm=LLMSettings(model="m")))
    win._llm_test_btn.setEnabled(False)
    current = win._llm_settings_from_ui()
    win._llm_test_request = current

    # A result from an older, superseded request changes nothing
    win._on_llm_test_done((LLMSettings(model="old"), ("Hello", 5)))
    assert win._llm_result_label.toolTip() == ""
    assert not win._llm_test_btn.isEnabled()

    # The current request applies
    win._on_llm_test_done((current, ("Hello", 5)))
    assert win._llm_result_label.toolTip() == "OK in 5 ms: Hello"
    assert win._llm_test_btn.isEnabled()

    # Settings edited while the request was in flight: the result is discarded
    pending = win._llm_settings_from_ui()
    win._llm_test_request = pending
    win._llm_model_combo.setCurrentText("changed-meanwhile")
    win._on_llm_test_done((pending, ("Hello", 5)))
    assert "click Test again" in win._llm_result_label.toolTip()


def test_stale_model_lists_are_ignored(qapp):
    win = _panel(Config(llm=LLMSettings(model="m")))
    win._llm_refresh_btn.setEnabled(False)
    current = win._llm_settings_from_ui()
    win._llm_refresh_request = current

    win._on_llm_models_listed((LLMSettings(base_url="http://old:1"), ["from-old-server"]))
    assert win._llm_model_combo.count() == 0
    assert not win._llm_refresh_btn.isEnabled()

    # Endpoint changed after the request was sent: list is discarded, model text untouched
    win._llm_url_edit.setText("http://127.0.0.1:9999")
    win._on_llm_models_listed((current, ["a", "b"]))
    assert win._llm_model_combo.count() == 0
    assert win._llm_model_combo.currentText() == "m"
    assert "Endpoint changed" in win._llm_result_label.toolTip()
    assert win._llm_refresh_btn.isEnabled()

    # Matching request and endpoint: list applied, current model kept selected
    win._llm_url_edit.setText(current.base_url)
    current = win._llm_settings_from_ui()
    win._llm_refresh_request = current
    win._on_llm_models_listed((current, ["a", "m"]))
    assert [win._llm_model_combo.itemText(i) for i in range(win._llm_model_combo.count())] == ["a", "m"]
    assert win._llm_model_combo.currentText() == "m"
    assert win._llm_result_label.toolTip() == "2 model(s) found"


# ---- Source list (windows + video devices) ----


class _Device:
    def __init__(self, name: str, id_text: str):
        self._name, self._id = name, id_text.encode()

    def description(self) -> str:
        return self._name

    def id(self) -> bytes:
        return self._id


def _source_window(config: Config, monkeypatch, windows: list[dict], devices: list[_Device]) -> MainWindow:
    """A MainWindow with only the source combo, skipping __init__.

    QComboBox hands item data back as lists (QVariant), so expectations below use lists.
    """
    import interpreter.gui.main_window as module

    monkeypatch.setattr(module, "list_video_devices", lambda: list(devices))
    # Fresh copies: the window stores the list it gets, and the tests mutate the originals
    monkeypatch.setattr(module.WindowCapture, "list_windows", staticmethod(lambda: list(windows)))
    win = MainWindow.__new__(MainWindow)
    win._config = config
    win._is_wayland_session = False
    win._windows_list = []
    win._window_combo = QComboBox()
    return win


WINDOWS = [
    {"title": "Snes9x", "id": 11, "bounds": {"width": 800, "height": 600}},
    {"title": "Notepad", "id": 12, "bounds": {"width": 400, "height": 300}},
]


def test_refresh_sources_selects_saved_device_by_id_over_name(qapp, monkeypatch):
    """Greptile: two cards with the same description must be told apart by id."""
    config = Config(window_title="Snes9x", video_device="USB Video", video_device_id="usb#2")
    devices = [_Device("USB Video", "usb#1"), _Device("USB Video", "usb#2")]
    win = _source_window(config, monkeypatch, WINDOWS, devices)
    win._refresh_sources()
    assert win._window_combo.currentData() == ["device", ["usb#2", "USB Video"]]
    assert win._window_combo.currentText() == "Video device: USB Video (2)"


def test_refresh_sources_falls_back_to_device_name_when_id_is_gone(qapp, monkeypatch):
    config = Config(window_title="Snes9x", video_device="USB Video", video_device_id="usb#old")
    win = _source_window(config, monkeypatch, WINDOWS, [_Device("USB Video", "usb#new")])
    win._refresh_sources()
    assert win._window_combo.currentData() == ["device", ["usb#new", "USB Video"]]


def test_refresh_sources_keeps_the_users_unstarted_selection(qapp, monkeypatch):
    """Greptile: a hot-plug refresh must not replace a source the user picked but has not started."""
    config = Config(window_title="Snes9x", video_device="Capture A", video_device_id="a")
    devices = [_Device("Capture A", "a"), _Device("Capture B", "b")]
    win = _source_window(config, monkeypatch, devices=devices, windows=WINDOWS)
    win._refresh_sources()
    assert win._window_combo.currentData() == ["device", ["a", "Capture A"]]

    # The user picks Capture B, then a webcam is plugged in
    combo = win._window_combo
    combo.setCurrentIndex(combo.findData(["device", ["b", "Capture B"]]))
    devices.append(_Device("Webcam", "w"))
    win._refresh_sources()
    assert combo.currentData() == ["device", ["b", "Capture B"]]

    # Same for a window pick, whose list index may shift
    combo.setCurrentIndex(combo.findData(["window", 1]))
    WINDOWS.insert(0, {"title": "New window", "id": 10, "bounds": {"width": 1, "height": 1}})
    try:
        win._refresh_sources()
        assert combo.currentText().startswith("Notepad")
    finally:
        WINDOWS.pop(0)

    # A selection that disappeared falls back to the config
    combo.setCurrentIndex(combo.findData(["device", ["w", "Webcam"]]))
    devices.pop()
    win._refresh_sources()
    assert combo.currentData() == ["device", ["a", "Capture A"]]


@pytest.mark.parametrize(
    ("titles", "expected"),
    [
        (["RetroArch", "RetroArch (0x2)"], 0),
        (["RetroArch (0x2)", "RetroArch"], 1),
        (["Notepad", "RetroArch - Game"], 1),
    ],
)
def test_refresh_sources_prefers_exact_window_title(qapp, monkeypatch, titles, expected):
    """An untitled window's "<app> (0x...)" label must not win over the saved window; partial matches still work."""
    windows = [{"title": title, "id": i, "bounds": {"width": 800, "height": 600}} for i, title in enumerate(titles)]
    win = _source_window(Config(window_title="RetroArch"), monkeypatch, windows, [])
    win._refresh_sources()
    assert win._window_combo.currentData() == ["window", expected]


def test_banner_click_during_video_session_is_not_persisted(qapp):
    """Greptile: clicking the (already checked) Banner button while locked must not save Banner."""
    from PySide6.QtWidgets import QPushButton

    from interpreter.config import OverlayMode

    config = Config(overlay_mode=OverlayMode.INPLACE)
    win = MainWindow.__new__(MainWindow)
    win._config = config
    win._mode = OverlayMode.INPLACE
    win._capturing = False
    win._paused = False
    win._banner_only = False
    win._mode_before_video = None
    win._banner_btn, win._inplace_btn = QPushButton(), QPushButton()
    for btn in (win._banner_btn, win._inplace_btn):
        btn.setCheckable(True)
    win._inplace_btn.setChecked(True)
    calls = []
    win._process_worker = type("W", (), {"set_mode": lambda self, m: calls.append(m)})()

    win._set_banner_only(True)
    assert win._mode == OverlayMode.BANNER and config.overlay_mode == OverlayMode.INPLACE
    win._on_mode_changed(0)  # user clicks Banner during the session
    assert config.overlay_mode == OverlayMode.INPLACE
    win._set_banner_only(False)
    assert win._mode == OverlayMode.INPLACE and win._inplace_btn.isChecked()
    assert config.overlay_mode == OverlayMode.INPLACE
    win._on_mode_changed(0)  # a real choice after the session is saved
    assert config.overlay_mode == OverlayMode.BANNER


def test_no_signal_state_is_reset_when_capture_stops(qapp, monkeypatch):
    """Greptile: a window capture after a stopped, signal-less video session must not touch .name."""
    import numpy as np
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QLabel, QMainWindow, QPushButton

    import interpreter.gui.main_window as module
    from interpreter.config import OverlayMode

    class NoSignalVideo:
        """A video device that never delivers a frame."""

        name = "Silent card"
        bounds = None
        window_invalid = False

        def get_frame(self):
            return None

        def stop(self):
            pass

    class WindowLike:
        """The shape of WindowCapture the frame loop relies on, without a .name attribute."""

        bounds = {"x": 0, "y": 0, "width": 4, "height": 2}
        window_invalid = False

        def get_frame(self):
            f = np.zeros((2, 4, 4), np.uint8)
            f[..., 3] = 255
            return f

        def stop(self):
            pass

    class Overlay:
        def hide(self):
            pass

        def set_text(self, text):
            pass

        def clear_regions(self):
            pass

        def ensure_above(self, window_id):
            pass

    # The frame loop tells video sources apart with isinstance
    monkeypatch.setattr(module, "VideoDeviceCapture", NoSignalVideo)

    win = MainWindow.__new__(MainWindow)
    QMainWindow.__init__(win)
    win._config = Config(overlay_mode=OverlayMode.BANNER)
    win._mode = OverlayMode.BANNER
    win._paused = True  # keep the loop away from the preview, overlays and the worker
    win._capturing = True
    win._capture_generation = 0
    win._frames_missing = 0
    win._waiting_for_signal = False
    win._last_ocr_results = []
    win._last_frame = None
    win._process_timer = QTimer()
    win._wayland_portal = None
    win._pause_btn = QPushButton()
    win._ocr_config_btn = QPushButton()
    win._start_btn = QPushButton()
    win._preview_label = QLabel()
    win._preview_pixmap = None
    win._banner_only = False
    win._mode_before_video = None
    win._inplace_btn = QPushButton()
    win._banner_btn = QPushButton()
    win._banner_overlay = win._inplace_overlay = Overlay()
    win._current_window_title = ""
    win._ocr_config_dialog = None
    win._last_bounds = {}
    win._process_worker = type(
        "W", (), {"submit_frame": lambda self, f, g: None, "discard_pending_frames": lambda self: None}
    )()

    win._capture = NoSignalVideo()
    for _ in range(8):  # 4 s of ticks without a frame
        win._capture_and_process()
    assert win._waiting_for_signal
    assert "Waiting for a video signal" in win.statusBar().currentMessage()

    win._stop_capture()
    assert not win._waiting_for_signal and win._frames_missing == 0

    # A window capture must get past the no-signal block on its first frame
    win._capture = WindowLike()
    win._capturing = True
    win._paused = True
    monkeypatch.setattr(win, "_last_frame", None)
    try:
        win._capture_and_process()
    except AttributeError as e:  # the exact failure Greptile described
        pytest.fail(str(e))
    assert win._last_frame is not None
