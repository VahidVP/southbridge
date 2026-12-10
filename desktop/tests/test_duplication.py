from __future__ import annotations

import sys
import types

from southbridged.platform_io import duplication as dup


class _Camera:
    def __init__(self, capturing: bool, ticks=None) -> None:
        self.is_capturing = capturing
        self.latest_frame_time = ticks
        self.released = False

    def start(self, target_fps: int = 60) -> None:
        self.target_fps = target_fps

    def release(self) -> None:
        self.released = True


def test_open_falls_back_when_capture_thread_dies(monkeypatch) -> None:
    """A camera whose worker dies on frame one must not become our camera."""
    dead = _Camera(capturing=False, ticks=None)
    monkeypatch.setattr(dup, "_lookup_output", lambda device: (0, 2))
    monkeypatch.setitem(
        sys.modules,
        "dxcam",
        types.SimpleNamespace(create=lambda **kwargs: dead),
    )
    monkeypatch.setattr(dup, "_retry_after", 0.0)
    assert dup._open_locked("\\\\.\\DISPLAY9") is None
    assert dup._camera is None
    assert dead.released
    assert dup._retry_after > 0.0


def test_open_keeps_a_camera_that_produced_a_frame(monkeypatch) -> None:
    alive = _Camera(capturing=True, ticks=1.5)
    monkeypatch.setattr(dup, "_lookup_output", lambda device: (0, 2))
    monkeypatch.setitem(
        sys.modules,
        "dxcam",
        types.SimpleNamespace(create=lambda **kwargs: alive),
    )
    monkeypatch.setattr(dup, "_retry_after", 0.0)
    try:
        assert dup._open_locked("\\\\.\\DISPLAY9") is alive
        assert dup._camera is alive
    finally:
        with dup._lock:
            dup._close_locked()


def test_take_frame_reports_gdi_when_camera_stopped(monkeypatch) -> None:
    """take_frame must not hand back a camera that stopped capturing."""
    stopped = _Camera(capturing=False, ticks=1.0)
    monkeypatch.setattr(dup, "_open_locked", lambda device: stopped)
    monkeypatch.setattr(dup, "_retry_after", 0.0)
    assert dup.take_frame("\\\\.\\DISPLAY9") is None
    assert dup._camera is None
