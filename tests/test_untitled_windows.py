"""Tests for including untitled windows on macOS and Linux X11."""

import importlib
import sys
import types
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def _load_macos_with_fake_quartz(monkeypatch, windows):
    fake_cg = types.SimpleNamespace(
        kCGWindowListOptionAll=1,
        kCGWindowListExcludeDesktopElements=2,
        kCGNullWindowID=0,
        kCGWindowNumber="id",
        kCGWindowName="name",
        kCGWindowOwnerName="owner",
        kCGWindowOwnerPID="pid",
        kCGWindowBounds="bounds",
        kCGWindowLayer="layer",
        kCGWindowAlpha="alpha",
        kCGWindowIsOnscreen="onscreen",
        CGWindowListCopyWindowInfo=lambda _opts, _id: windows,
        CGGetActiveDisplayList=lambda _max, _ids, _cnt: (0, [1], 1),
        CGDisplayBounds=lambda _id: SimpleNamespace(
            origin=SimpleNamespace(x=0, y=0),
            size=SimpleNamespace(width=1920, height=1080),
        ),
    )
    fake_quartz = types.ModuleType("Quartz")
    fake_quartz.CoreGraphics = fake_cg
    fake_appkit = types.ModuleType("AppKit")
    fake_appkit.NSClosableWindowMask = 1
    fake_appkit.NSMiniaturizableWindowMask = 2
    fake_appkit.NSScreen = object
    fake_appkit.NSTitledWindowMask = 4
    fake_appkit.NSWindow = object

    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz)
    monkeypatch.setitem(sys.modules, "AppKit", fake_appkit)
    monkeypatch.delitem(sys.modules, "interpreter.capture.macos", raising=False)
    return importlib.import_module("interpreter.capture.macos")


def _load_linux_x11_with_fake_xlib(monkeypatch):
    class FakeBadWindow(Exception):
        pass

    class FakeBadDrawable(Exception):
        pass

    xlib = types.ModuleType("Xlib")
    xlib.__path__ = []
    xlib.X = SimpleNamespace(IsViewable=2, ZPixmap=2)
    xlib.Xatom = SimpleNamespace(WINDOW=33, ATOM=4, WM_NAME=39, STRING=31)
    xlib.display = types.SimpleNamespace(Display=object)
    xlib_error = types.ModuleType("Xlib.error")
    xlib_error.BadDrawable = FakeBadDrawable
    xlib_error.BadWindow = FakeBadWindow
    xlib_error.DisplayConnectionError = RuntimeError
    xlib_ext = types.ModuleType("Xlib.ext")
    xlib_ext.__path__ = []
    xlib_ext.randr = types.ModuleType("Xlib.ext.randr")
    xlib.error = xlib_error
    xlib.ext = xlib_ext

    monkeypatch.setitem(sys.modules, "Xlib", xlib)
    monkeypatch.setitem(sys.modules, "Xlib.error", xlib_error)
    monkeypatch.setitem(sys.modules, "Xlib.ext", xlib_ext)
    monkeypatch.setitem(sys.modules, "Xlib.ext.randr", xlib_ext.randr)
    monkeypatch.delitem(sys.modules, "interpreter.capture.linux_x11", raising=False)
    return importlib.import_module("interpreter.capture.linux_x11")


def test_macos_includes_untitled_windows_with_fallback_label(monkeypatch):
    windows = [
        {
            "id": 0x101,
            "name": "",
            "owner": "GameApp",
            "pid": 999,
            "layer": 0,
            "alpha": 1.0,
            "onscreen": True,
            "bounds": {"X": 0, "Y": 0, "Width": 800, "Height": 600},
        },
        {
            "id": 0x102,
            "name": None,
            "owner": "",
            "pid": 999,
            "layer": 0,
            "alpha": 1.0,
            "onscreen": True,
            "bounds": {"X": 0, "Y": 0, "Width": 640, "Height": 480},
        },
        {
            "id": 0x103,
            "name": "",
            "owner": "HiddenHelper",
            "pid": 999,
            "layer": 0,
            "alpha": 1.0,
            "onscreen": True,
            "bounds": {"X": 0, "Y": 0, "Width": 0, "Height": 0},
        },
        {
            "id": 0x104,
            "name": "Normal Title",
            "owner": "Editor",
            "pid": 999,
            "layer": 0,
            "alpha": 0.0,
            "onscreen": False,
            "bounds": {"X": 0, "Y": 0, "Width": 800, "Height": 600},
        },
        {
            "id": 0x105,
            "name": "",
            "owner": "TransparentHelper",
            "pid": 999,
            "layer": 0,
            "alpha": 0.0,
            "onscreen": True,
            "bounds": {"X": 0, "Y": 0, "Width": 400, "Height": 400},
        },
        {
            "id": 0x106,
            "name": "",
            "owner": "TinyHelper",
            "pid": 999,
            "layer": 0,
            "alpha": 1.0,
            "onscreen": True,
            "bounds": {"X": 0, "Y": 0, "Width": 50, "Height": 50},
        },
        {
            "id": 0x107,
            "name": "",
            "owner": "OffscreenHelper",
            "pid": 999,
            "layer": 0,
            "alpha": 1.0,
            "onscreen": False,
            "bounds": {"X": 100, "Y": 100, "Width": 400, "Height": 300},
        },
        {
            "id": 0x108,
            "name": "",
            "owner": "FullscreenGame",
            "pid": 999,
            "layer": 0,
            "alpha": 1.0,
            "onscreen": False,
            "bounds": {"X": 0, "Y": 0, "Width": 1920, "Height": 1080},
        },
    ]
    macos = _load_macos_with_fake_quartz(monkeypatch, windows)

    result = macos.get_window_list()
    titles = [w["title"] for w in result]

    assert "GameApp (0x101)" in titles
    assert "[Untitled window 0x102]" in titles
    assert "FullscreenGame (0x108)" in titles
    assert "Normal Title" in titles
    for excluded in ("HiddenHelper", "TransparentHelper", "TinyHelper", "OffscreenHelper"):
        assert all(excluded not in t for t in titles)


def test_linux_x11_includes_untitled_windows_with_fallback_label(monkeypatch):
    linux_x11 = _load_linux_x11_with_fake_xlib(monkeypatch)

    def make_window(wid, title_bytes, wm_class, width=800, height=600):
        win = Mock()
        win.id = wid
        win.get_attributes.return_value = SimpleNamespace(map_state=linux_x11.X.IsViewable)
        win.get_geometry.return_value = SimpleNamespace(width=width, height=height)
        win.get_wm_class.return_value = wm_class

        def get_prop(atom, _ptype):
            if atom == "net_client_list":
                return SimpleNamespace(value=[0x201, 0x202, 0x203])
            if atom == "net_wm_name" and title_bytes is not None:
                return SimpleNamespace(value=title_bytes)
            return None

        win.get_full_property.side_effect = get_prop
        return win

    root = Mock()
    root.translate_coords.return_value = SimpleNamespace(x=10, y=20)
    root.get_full_property.return_value = SimpleNamespace(value=[0x201, 0x202, 0x203])

    win_map = {
        0x201: make_window(0x201, b"", ("game", "GameClass")),
        0x202: make_window(0x202, None, None),
        0x203: make_window(0x203, b"Named", ("ed", "Editor")),
    }
    disp = Mock()
    disp.screen.return_value = SimpleNamespace(root=root)
    disp.intern_atom.side_effect = lambda name: name.lower().lstrip("_")
    disp.create_resource_object.side_effect = lambda _kind, wid: win_map[wid]
    monkeypatch.setattr(linux_x11, "_display", disp)

    result = linux_x11._enumerate_windows(disp)

    assert [w["title"] for w in result] == [
        "GameClass (0x201)",
        "[Untitled window 0x202]",
        "Named",
    ]


@pytest.mark.parametrize("platform", ["macos", "linux_x11"])
def test_find_window_by_title_prefers_exact_title(monkeypatch, platform):
    if platform == "macos":
        module = _load_macos_with_fake_quartz(monkeypatch, [])
    else:
        module = _load_linux_x11_with_fake_xlib(monkeypatch)
    windows = [
        {"id": 1, "title": "Log", "owner": "RetroArch"},
        {"id": 2, "title": "RetroArch (0x2)", "owner": "RetroArch"},
        {"id": 3, "title": "RetroArch", "owner": "RetroArch"},
    ]
    monkeypatch.setattr(module, "get_window_list", lambda: windows)

    assert module.find_window_by_title("retroarch")["id"] == 3
    assert module.find_window_by_title("(0x2)")["id"] == 2
    assert module.find_window_by_title("missing") is None
