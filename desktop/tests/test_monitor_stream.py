from __future__ import annotations

import struct
from types import SimpleNamespace

from PIL import Image, ImageDraw

from southbridged.plugins import monitor_stream as monitor_module
from southbridged.plugins.monitor_stream import MonitorStreamPlugin
from southbridged.protocol import MsgType

BOUNDS = (1920, 0, 3840, 1080)


def _plugin(monkeypatch) -> MonitorStreamPlugin:
    # The pointer is real hardware the suite must not read: report it as
    # hidden and already known, so no cursor frames appear unless a test opts
    # in by patching `current_pointer` again.
    monkeypatch.setattr(monitor_module, "current_pointer", lambda bounds: None)
    plugin = MonitorStreamPlugin()
    plugin._device = "\\\\.\\DISPLAY41"
    plugin._bounds = BOUNDS
    plugin._active = True
    plugin.enabled = True
    plugin._cursor_reported = True
    return plugin


def _busy_image(size=(1920, 1080)) -> Image.Image:
    """Text on a flat background, at a real screen's density.

    Solid colour stopped telling the profiles apart once fast frames also land
    at 1280 px: the ladder fits q90 in the budget, so fast *is* sharp and the
    settle dedupes - correct, but the very behaviour the settle tests are
    here to pin down.  On this content the ladder walks down to q75 to fit
    the 60 KB budget while the sharp frame stays q90, so the two frames
    differ in bytes the way a moving screen differs from one you stop to
    read.
    """
    img = Image.new("RGB", size, (24, 26, 30))
    draw = ImageDraw.Draw(img)
    words = ["southbridge", "protocol", "mirror", "cursor", "resolution", "budget", "frame", "sharp"]
    palette = [(220, 220, 225), (110, 160, 240), (120, 200, 140), (240, 200, 110)]
    for row, y in enumerate(range(30, size[1] - 26, 26)):
        x = 24
        for col in range(5):
            word = words[(row * 7 + col) % len(words)]
            draw.text((x, y), word, fill=palette[(row * 3 + col) % len(palette)])
            x += 7 * len(word) + 34
    return img


def test_grab_idle_skips_encode_and_clears_error(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    plugin.last_error = "stale failure"
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("idle", None))
    assert plugin._grab() == (None, False, None)
    assert plugin.last_error == ""
    assert plugin._last_payload == b""


def test_grab_encodes_fresh_frames_once(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    image = Image.new("RGB", (64, 48), "red")
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("duplication", image))
    first, changed, _ = plugin._grab()
    assert changed and first is not None
    assert struct.unpack_from("<HH", first, 0) == (64, 48)
    assert plugin.resolution == (64, 48)
    second, changed, _ = plugin._grab()
    assert not changed and second == first


def test_grab_uses_gdi_fallback(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    image = Image.new("RGB", (32, 32), "blue")
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("gdi", image))
    payload, changed, _ = plugin._grab()
    assert changed and payload is not None
    assert plugin.last_error == ""


def test_settle_sends_one_sharp_frame_then_goes_quiet(monkeypatch) -> None:
    """The frame you stop to read must be the sharp one, sent exactly once."""
    plugin = _plugin(monkeypatch)
    plugin.settle_delay_s = 0.0
    image = _busy_image()
    grabs = iter([("duplication", image), ("idle", None), ("idle", None)])
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: next(grabs))

    fast_payload, changed, _ = plugin._grab()
    assert changed and plugin.resolution == (1280, 720)

    sharp_payload, changed, _ = plugin._grab()
    assert changed and plugin.resolution == (1280, 720)
    assert sharp_payload != fast_payload
    assert len(sharp_payload) > len(fast_payload)

    assert plugin._grab() == (None, False, None)
    assert plugin.resolution == (1280, 720)


def test_brief_idle_gaps_keep_the_fast_frame(monkeypatch) -> None:
    """Between moving frames DXGI reports idle constantly; a sharp frame on
    every one of those gaps costs ~30 ms each and drops the mirror off 60 fps."""
    plugin = _plugin(monkeypatch)
    image = _busy_image()
    grabs = iter([("duplication", image), ("idle", None), ("idle", None)])
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: next(grabs))

    plugin._grab()
    assert plugin._grab() == (None, False, None)
    assert plugin._grab() == (None, False, None)
    assert plugin.resolution == (1280, 720)


def test_identical_frames_settle_to_a_sharp_frame(monkeypatch) -> None:
    """DXGI keeps reporting "fresh" frames on a motionless desktop, so the
    settle is decided by the bytes: identical content is when the sharp frame
    the reader needs goes out."""
    plugin = _plugin(monkeypatch)
    plugin.settle_delay_s = 0.0
    image = _busy_image()
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("duplication", image))

    payload, changed, _ = plugin._grab()
    assert changed and plugin.resolution == (1280, 720)

    sharp, changed, _ = plugin._grab()
    assert changed and sharp != payload
    assert plugin.resolution == (1280, 720)

    # Still nothing changing: the phone keeps that sharp frame.
    _, changed, _ = plugin._grab()
    assert not changed
    assert plugin.resolution == (1280, 720)


def test_sharp_frame_is_dropped_instead_of_shed(monkeypatch) -> None:
    """A sharp frame too big for full quality would look worse than the fast
    frame the phone already shows, so it is not sent at all."""
    plugin = _plugin(monkeypatch)
    plugin.settle_delay_s = 0.0
    noise = Image.effect_noise((1920, 1080), 255).convert("RGB")
    grabs = iter([("duplication", noise), ("idle", None), ("idle", None)])
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: next(grabs))

    payload, changed, _ = plugin._grab()
    assert changed and payload is not None
    fast_resolution = plugin.resolution

    assert plugin._grab() == (None, False, None)
    assert plugin.resolution == fast_resolution
    assert plugin._needs_sharp is False
    # ...and it does not retry on the next gap either.
    assert plugin._grab() == (None, False, None)


async def test_idle_frame_does_not_deactivate_stream(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    sent: list[bytes] = []
    plugin._send = lambda frame: sent.append(frame.payload)
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("idle", None))
    await plugin._capture_and_send()
    assert sent == []
    assert plugin._active
    assert plugin.last_error == ""


def test_first_grab_reports_pointer_state(monkeypatch) -> None:
    """A fresh stream tells the viewer where the pointer is, even hidden."""
    plugin = _plugin(monkeypatch)
    plugin._cursor_reported = False
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("idle", None))
    assert plugin._grab() == (None, False, struct.pack("<ff", -1.0, -1.0))


def test_pointer_moves_report_without_encoding(monkeypatch) -> None:
    """A cursor move on a still desktop is 8 bytes: no encode, no shrink."""
    plugin = _plugin(monkeypatch)
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("idle", None))
    monkeypatch.setattr(monitor_module, "current_pointer", lambda bounds: (0.5, 0.5))

    payload, changed, cursor = plugin._grab()
    assert payload is None and not changed
    assert cursor == struct.pack("<ff", 0.5, 0.5)

    # Same position again: nothing to report.
    assert plugin._grab() == (None, False, None)

    # Hidden pointer: the phone's sprite has to disappear too.
    monkeypatch.setattr(monitor_module, "current_pointer", lambda bounds: None)
    assert plugin._grab() == (None, False, struct.pack("<ff", -1.0, -1.0))
    assert plugin.resolution is None  # nothing was ever encoded


def test_frame_carries_pointer_message_alongside(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    image = Image.new("RGB", (64, 48), "red")
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("duplication", image))
    monkeypatch.setattr(monitor_module, "current_pointer", lambda bounds: (0.25, 0.75))

    payload, changed, cursor = plugin._grab()
    assert changed and payload is not None
    assert cursor == struct.pack("<ff", 0.25, 0.75)

    # Pointer still: the next frame carries no cursor message.
    _, changed, cursor = plugin._grab()
    assert not changed and cursor is None


async def test_cursor_message_ships_even_when_the_screen_is_still(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    sent: list[tuple[int, bytes]] = []
    plugin._send = lambda frame: sent.append((frame.msg_type, frame.payload))
    monkeypatch.setattr(monitor_module, "grab_display", lambda *a, **k: ("idle", None))
    monkeypatch.setattr(monitor_module, "current_pointer", lambda bounds: (0.1, 0.2))

    await plugin._capture_and_send()
    assert sent == [(int(MsgType.MONITOR_CURSOR), struct.pack("<ff", 0.1, 0.2))]
    assert plugin._active


def test_motion_frames_never_shrink_below_native(monkeypatch) -> None:
    """Over-budget content is paced, never resized: the phone draws the
    mirror 1280 px wide, so a shrunken frame blown back up *is* the blur."""
    plugin = _plugin(monkeypatch)
    noise = Image.effect_noise((1280, 720), 255).convert("RGB")
    for _ in range(3):
        payload, _changed = plugin._encode_and_remember(noise, sharp=False)
        assert payload is not None
        assert struct.unpack_from("<HH", payload, 0) == (1280, 720)
    # Whatever it costs over the motion budget, the interval pays it - not
    # the image.
    assert plugin._frame_interval() >= len(payload) / plugin.byte_rate_budget


def test_frame_interval_stretches_with_frame_size(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    assert plugin._frame_interval() == plugin.interval_s
    plugin._last_payload = b"x" * 99_000
    assert plugin._frame_interval() == 99_000 / plugin.byte_rate_budget


def test_tick_stops_a_stream_whose_loop_died(monkeypatch) -> None:
    """A stream marked active with no loop would leave the pointer unconstrained."""
    plugin = _plugin(monkeypatch)
    restored: list[bool] = []
    monkeypatch.setattr(
        monitor_module, "return_cursor_to_physical", lambda: restored.append(True)
    )
    monkeypatch.setattr(
        monitor_module,
        "constrain_cursor_to_physical",
        lambda: restored.append(True) or True,
    )
    plugin.tick(0.0)
    assert not plugin.active
    assert len(restored) == 2


def test_tick_leaves_a_running_stream_alone(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)

    class _RunningTask:
        def done(self) -> bool:
            return False

    plugin._stream_task = _RunningTask()
    touched: list[bool] = []
    monkeypatch.setattr(
        monitor_module, "constrain_cursor_to_physical", lambda: touched.append(True)
    )
    plugin.tick(0.0)
    assert plugin.active
    assert not touched


def _lifecycle(monkeypatch, removed: list[str], attached: bool = True) -> None:
    """Stand in for the real desktop: a known head, present or not."""
    monkeypatch.setattr(monitor_module, "mirror_head_device", lambda: "\\\\.\\DISPLAY24")
    monkeypatch.setattr(monitor_module, "is_display_attached", lambda device: attached)
    monkeypatch.setattr(
        monitor_module, "detach_virtual_display", lambda device: removed.append(device) or True
    )
    monkeypatch.setattr(monitor_module, "constrain_cursor_to_physical", lambda: True)
    monkeypatch.setattr(monitor_module, "return_cursor_to_physical", lambda: None)
    monkeypatch.setattr(monitor_module, "release_duplication", lambda: None)


def test_start_removes_a_leftover_virtual_display(monkeypatch) -> None:
    """A head left attached by a crashed session must not sit on the desktop."""
    removed: list[str] = []
    _lifecycle(monkeypatch, removed, attached=True)
    plugin = MonitorStreamPlugin()
    plugin.start()
    assert removed == ["\\\\.\\DISPLAY24"]


def test_start_leaves_the_display_alone_while_streaming(monkeypatch) -> None:
    removed: list[str] = []
    _lifecycle(monkeypatch, removed, attached=True)
    plugin = _plugin(monkeypatch)  # active: a restart must not kill the stream
    plugin.start()
    assert removed == []


def test_stop_removes_the_virtual_display(monkeypatch) -> None:
    """Stop = windows move off the head, then the head leaves the desktop."""
    removed: list[str] = []
    _lifecycle(monkeypatch, removed, attached=True)
    plugin = _plugin(monkeypatch)
    plugin._deactivate()
    assert removed == ["\\\\.\\DISPLAY24"]


def test_stop_without_a_stream_does_not_remove_a_display(monkeypatch) -> None:
    removed: list[str] = []
    _lifecycle(monkeypatch, removed, attached=True)
    plugin = _plugin(monkeypatch)
    plugin._active = False
    plugin._deactivate()
    assert removed == []


def test_stream_start_attaches_the_virtual_display(monkeypatch) -> None:
    attached: list[str] = []
    monkeypatch.setattr(monitor_module, "mirror_head_device", lambda: "\\\\.\\DISPLAY24")
    monkeypatch.setattr(monitor_module, "is_display_attached", lambda device: False)
    monkeypatch.setattr(
        monitor_module, "attach_virtual_display", lambda device: attached.append(device) or True
    )
    plugin = MonitorStreamPlugin()
    plugin._ensure_virtual_display()
    assert attached == ["\\\\.\\DISPLAY24"]


def test_configured_monitor_device_skips_the_attach(monkeypatch) -> None:
    attached: list[str] = []
    monkeypatch.setattr(monitor_module, "mirror_head_device", lambda: "\\\\.\\DISPLAY24")
    monkeypatch.setattr(monitor_module, "is_display_attached", lambda device: False)
    monkeypatch.setattr(
        monitor_module, "attach_virtual_display", lambda device: attached.append(device) or True
    )
    plugin = MonitorStreamPlugin()
    plugin._config = SimpleNamespace(monitor_device="\\\\.\\DISPLAY2")
    plugin._ensure_virtual_display()
    assert attached == []


def _touch(nx: float, ny: float, buttons: int, scroll: float = 0.0) -> bytes:
    return struct.pack("<ffBf", nx, ny, buttons, scroll)


def _button_recorder(monkeypatch) -> list[tuple]:
    events: list[tuple] = []
    monkeypatch.setattr(monitor_module, "move_to", lambda x, y: None)
    monkeypatch.setattr(monitor_module, "press", lambda b, d=True: events.append((b, d)))
    return events


def test_touch_right_click_presses_only_the_right_button(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    events = _button_recorder(monkeypatch)

    plugin._on_touch(_touch(0.5, 0.5, 0x02))  # navbar right-click: bit down
    plugin._on_touch(_touch(0.5, 0.5, 0x00))  # ...then up

    assert events == [(1, True), (1, False)]
    assert plugin._buttons_down == [False, False, False]


def test_touch_tracks_left_and_middle_independently(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    events = _button_recorder(monkeypatch)

    plugin._on_touch(_touch(0.1, 0.2, 0x01 | 0x04))  # touch drag: left + middle down
    assert events == [(0, True), (2, True)]
    events.clear()

    plugin._on_touch(_touch(0.1, 0.2, 0x04))  # left released, middle still held
    assert events == [(0, False)]
    assert plugin._buttons_down == [False, False, True]

    plugin._on_touch(_touch(0.1, 0.2, 0x00))  # middle released
    assert events == [(0, False), (2, False)]
    assert plugin._buttons_down == [False, False, False]


def test_deactivate_releases_a_held_button(monkeypatch) -> None:
    plugin = _plugin(monkeypatch)
    events = _button_recorder(monkeypatch)
    monkeypatch.setattr(monitor_module, "constrain_cursor_to_physical", lambda: None)
    plugin._active = False
    plugin._buttons_down = [False, True, False]

    plugin._deactivate()

    assert (1, False) in events
    assert plugin._buttons_down == [False, False, False]
