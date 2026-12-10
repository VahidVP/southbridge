from __future__ import annotations

import asyncio
import io
import json
import logging
import struct
import sys
import time

from ..platform_io.display import (
    attach_virtual_display,
    constrain_cursor_to_physical,
    current_pointer,
    detach_virtual_display,
    grab_display,
    is_display_attached,
    list_displays,
    mirror_head_device,
    pick_display,
    release_cursor_constraint,
    return_cursor_to_physical,
    shrink_image,
)
from ..platform_io.duplication import release as release_duplication
from ..platform_io.mouse import move_to, press
from ..platform_io.mouse import scroll as scroll_wheel
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.monitor_stream")

CTRL_START = "start"
CTRL_STOP = "stop"
CTRL_LIST = "list"


def _set_timer_resolution(fine: bool) -> None:
    """Ask Windows for 1 ms sleep granularity while a stream runs.

    The pacing sleep between frames is stretched by Windows' default 15.6 ms
    timer tick: the loop settles at ~45 iterations/s no matter how little work
    it does, which reads as "not 60 fps" even when capture and encode take 7
    ms.  timeBeginPeriod is system-wide and reference counted, so every call
    has to be balanced by the opposite one when the stream stops.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        if fine:
            ctypes.windll.winmm.timeBeginPeriod(1)
        else:
            ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:  # pragma: no cover - best effort, pacing still works
        log.debug("could not change timer resolution", exc_info=True)


class MonitorStreamPlugin(Plugin):
    """Second monitor: mirror one PC display to the phone, inject touch back.

    The phone asks for the stream with a ``MONITOR_CTRL`` ``start``/``stop``
    payload; frames leave as ``MONITOR_FRAME`` (``<HH`` width/height followed by
    a JPEG), the pointer as its own ``MONITOR_CURSOR`` (``<ff`` normalized x, y,
    negative when hidden - the phone draws the sprite, so a pointer move never
    re-encodes the screen) and touch returns as ``MONITOR_TOUCH`` (``<ffBf``:
    normalized x, y, buttons, scroll) which is mapped onto that display's
    desktop coordinates.
    """

    name = "monitor_stream"
    channels = (int(Channel.MONITOR),)
    msg_types = (int(MsgType.MONITOR_TOUCH), int(MsgType.MONITOR_CTRL))
    # Paced just under a 60 Hz frame budget: the ~1 ms of per-iteration
    # overhead on top of a 16.7 ms sleep lands the loop at ~57/s, and 64 Hz
    # of capture is what actually delivers 60 frames/s once dedupe, send and
    # the event loop have taken their cut.  The sleep also needs 1 ms Windows
    # timer granularity (`_set_timer_resolution`) - on the default 15.6 ms
    # tick every pacing sleep stretches out and the loop settles at ~45/s no
    # matter how little work it has.
    interval_s = 1.0 / 64.0
    # Motion-frame cap: the phone draws the mirror 1280 px wide, so a wider
    # source downscales to exactly that - a 960 frame blown back up by the GPU
    # is the soft picture the user reported.  A 1280-wide capture never
    # shrinks; what sizes a motion frame is the byte budget below, and the
    # ladder itself never sheds width either.  A 1920 display hits the cap
    # with a BOX average of the 1.5x remainder (~17 ms): point-sampling it is
    # ~14 ms cheaper and was tried first - it drops pixel columns and small
    # text stayed unreadable, which the user reported next.
    max_width = 1280
    # Motion keeps the fast frames; only a desktop you stop and look at pays
    # for a sharp one. The phone draws the mirror 1280 px wide, so a 960 frame
    # is blown back up by the GPU and goes soft - a sharp frame lands 1:1.
    # It costs ~30 ms (a 20 ms box resize is the price of 1.5x), and firing it
    # inside the gaps of an otherwise moving screen is exactly what drops the
    # mirror from 60 fps to a stutter. So it is earned by sustained stillness:
    # the frames themselves must repeat for `settle_delay_s` (DXGI reports
    # "fresh" frames on a motionless desktop, so the bytes decide, not the
    # capture), which is the moment you stop scrolling and start reading -
    # the only moment text is on screen anyway.
    sharp_width = 1280
    settle_delay_s = 0.4
    # What a *moving* frame aims for: the ladder walks quality down towards
    # this, reaching it at q75/4:4:4 on ordinary 1280x720 content (~52 KB, so
    # 60 fps fits the link) before chroma or width are ever touched, keeping
    # coloured text at full colour resolution while it moves.  Frames that
    # hit the quality floor above the budget are still sent as they are:
    # `_frame_interval` spends the excess as fewer frames per second, never
    # as a smaller image.  A settled desktop pays nothing per frame, so the
    # sharp frame below spends whatever full quality needs.
    fast_frame_bytes = 60_000
    # What the loop is paced against: 2.4 GHz Wi-Fi at 72 Mbps sustains
    # ~3.3 MB/s clean (drops start at ~3.7), so a frame bigger than what 60
    # fps allows stretches the sleep instead of forcing the image to shrink.
    byte_rate_budget = 3_300_000
    # Sharp (settled) frames: one per still desktop, sent once, so they are
    # not held to the motion budget - 1080p at q90/4:4:4 stays under this.
    max_frame_bytes = 200_000

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._send = None
        self._alive = None
        self._config = None
        self._bounds: tuple[int, int, int, int] | None = None
        self._device = ""
        # Display picked by the phone's current "start <device>" request
        # ("" = auto: configured device, else virtual head, else secondary).
        self._session_device = ""
        self._active = False
        # One slot per mouse button (left, right, middle): the phone's
        # touch/navbar frames press and release each bit independently.
        self._buttons_down = [False, False, False]
        self._stream_task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._last_payload: bytes = b""
        # Fast frame of the current desktop content: dedupe runs against this
        # so a sharp frame (which differs by design) never re-sends its own
        # blurry twin over the top of itself.
        self._last_fast_payload: bytes = b""
        # Last capture at full size: the sharp frame is encoded from it when
        # the desktop settles, so no second capture is ever needed.
        self._last_native = None
        self._needs_sharp = True
        # JPEG profile that fit the link budget on the previous frame, so a
        # steady screen costs exactly one encode per frame.
        self._fast_profile: tuple[int, int] = (90, 0)
        self._fast_cooldown = 0
        # When the desktop last moved: a sharp frame is only worth its ~30 ms
        # once the screen has actually stopped for `settle_delay_s`.
        self._idle_since = 0.0
        self.frames_sent = 0
        self.resolution: tuple[int, int] | None = None
        self.last_error = ""
        # Rolling cost of the loop, logged as a health line so "why is it not
        # 60 fps" is answered by the log instead of by guesswork.
        self._stat_started = 0.0
        self._stat_iters = 0
        self._stat_sent = 0
        self._stat_still = 0
        self._stat_grab_ms = 0.0
        self._stat_send_ms = 0.0
        self._stat_gaps = 0
        self._last_send_at = 0.0
        self._stat_capture_ms = 0.0
        self._stat_cursor = 0
        # Pointer state last reported to the phone: None once hidden (or off
        # the mirrored display), a normalized (x, y) otherwise.  Before the
        # first report `_cursor_reported` is False, so a stream start always
        # tells the viewer where the pointer is even if it never moves.
        self._cursor_reported = False
        self._last_cursor: tuple[float, float] | None = None

    def bind_sender(self, send_fn, alive_fn=None) -> None:
        self._send = send_fn
        self._alive = alive_fn

    def bind_config(self, config) -> None:
        self._config = config

    def start(self) -> None:
        self._buttons_down = [False, False, False]
        # Not streaming: the mirror is off, so the pointer stays on the real
        # displays (ClipCursor is released again by _on_control("start")).
        if not self._active:
            # A head left behind by a crash is desktop area nobody asked for:
            # remove it (windows included) before anything else runs.
            self._remove_virtual_display()
            constrain_cursor_to_physical()

    def stop(self) -> None:
        self._deactivate()

    def set_enabled(self, enabled: bool) -> None:
        super().set_enabled(enabled)
        # An idle virtual head is desktop area nobody can see: keep the pointer
        # on the real displays unless the mirror is actually in use.
        if not enabled:
            self._deactivate()
        if not self._active:
            constrain_cursor_to_physical()

    @property
    def active(self) -> bool:
        return self._active

    @property
    def source(self) -> str:
        return self._device

    def tick(self, now: float) -> None:
        # A stream that is marked active with no loop behind it would leave the
        # pointer free to roam onto the idle virtual head; recover here so the
        # clip is restored even if the loop died on an unexpected exception.
        if not self._active:
            return
        task = self._stream_task
        if task is None or task.done():
            log.warning("second monitor stream ended while active; stopping")
            self._deactivate()

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.MONITOR_CTRL):
            self._on_control(frame.payload)
        elif frame.msg_type == int(MsgType.MONITOR_TOUCH):
            self._on_touch(frame.payload)

    def _on_control(self, payload: bytes) -> None:
        command = payload.decode("ascii", "ignore").strip()
        if command.lower() == CTRL_LIST:
            self._send_displays()
            return
        parts = command.split(maxsplit=1)
        op = parts[0].lower()
        device_arg = parts[1].strip() if len(parts) > 1 else ""
        if op == CTRL_START:
            self._session_device = device_arg
            self._ensure_virtual_display()
            if self._resolve_display():
                self._active = True
                release_cursor_constraint()
                self._ensure_stream()
                log.info("second monitor stream started on %s", self._device)
            else:
                self._remove_virtual_display()
        elif op == CTRL_STOP:
            self._deactivate()
            log.info("second monitor stream stopped")

    def _send_displays(self) -> None:
        """Answer a "list" request with every attached display."""
        if self._send is None:
            return
        items = [
            {
                "device": d.device,
                "width": d.width,
                "height": d.height,
                "primary": d.primary,
                "virtual": d.is_virtual,
                "adapter": d.adapter,
            }
            for d in list_displays()
        ]
        payload = ("displays " + json.dumps(items)).encode("utf-8")
        try:
            self._send(
                Frame(
                    msg_type=int(MsgType.MONITOR_CTRL),
                    channel=int(Channel.MONITOR),
                    payload=payload,
                )
            )
        except Exception as exc:
            log.warning("monitor list reply failed: %s", exc)

    def _deactivate(self) -> None:
        for button, down in enumerate(self._buttons_down):
            if down:
                press(button, False)
        self._buttons_down = [False, False, False]
        was_active = self._active
        self._active = False
        self._session_device = ""
        task = self._stream_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            self._stream_task = None
            task.cancel()
        if was_active:
            # The mirror leaves the pointer parked on a display nobody is
            # looking at; bring it back before the viewer disappears.
            return_cursor_to_physical()
            # Stop duplicating the desktop: the DXGI capture thread would
            # otherwise keep running at 60 fps with nobody watching it.
            release_duplication()
            # Nobody is watching any more: windows come off the head first,
            # then the head itself leaves the desktop, so neither new nor
            # restored windows can end up somewhere unreachable - and
            # Display Settings stops offering a monitor that has no viewer.
            self._remove_virtual_display()
        constrain_cursor_to_physical()

    def _ensure_virtual_display(self) -> None:
        """Attach the virtual head before the stream starts, if that is the target.

        A display the phone picked explicitly decides: a physical one is left
        alone (nothing to attach), the virtual head gets attached on demand,
        and an empty pick keeps the old behaviour of attaching the head when
        there is one.  A failed attach is not fatal: ``pick_display`` then
        falls back to the secondary physical monitor.
        """
        configured = getattr(self._config, "monitor_device", "") if self._config else ""
        wanted = self._session_device or configured
        device = mirror_head_device()
        if not device:
            if not wanted:
                log.warning("second monitor: no virtual display driver found")
            return
        if wanted and wanted.lower() != device.lower():
            # The phone pinned a physical display - do not grow a head for it.
            return
        if is_display_attached(device):
            return
        if attach_virtual_display(device):
            log.info("second monitor: attached virtual display %s", device)
        else:
            log.warning("second monitor: could not attach virtual display %s", device)

    def _remove_virtual_display(self) -> None:
        device = mirror_head_device()
        if not device or not is_display_attached(device):
            return
        if not detach_virtual_display(device):
            log.warning("second monitor: could not remove virtual display %s", device)

    def _resolve_display(self) -> bool:
        configured = self._session_device or (
            getattr(self._config, "monitor_device", "") if self._config else ""
        )
        display = pick_display(configured)
        if display is None:
            self.last_error = "no display attached"
            log.warning("second monitor: no display to mirror")
            return False
        if display.width < 64 or display.height < 64:
            self.last_error = f"display {display.device} has no usable mode"
            log.warning("second monitor: %s", self.last_error)
            return False
        self._device = display.device
        self._bounds = display.bounds
        return True

    def _on_touch(self, payload: bytes) -> None:
        if len(payload) < 9:
            return
        # The user just acted on the mirror: redraw as soon as we are allowed
        # to instead of waiting out the rest of the frame budget.
        if self._wake is not None:
            self._wake.set()
        if self._bounds is None and not self._resolve_display():
            return
        nx, ny = struct.unpack_from("<ff", payload, 0)
        buttons = payload[8]
        scroll = struct.unpack_from("<f", payload, 9)[0] if len(payload) >= 13 else 0.0
        left, top, right, bottom = self._bounds  # type: ignore[misc]
        clamped_x = min(1.0, max(0.0, nx))
        clamped_y = min(1.0, max(0.0, ny))
        x = int(left + clamped_x * max(0, (right - left - 1)))
        y = int(top + clamped_y * max(0, (bottom - top - 1)))
        move_to(x, y)
        # One bit per mouse button (0x01 left, 0x02 right, 0x04 middle): each
        # presses and releases on its own edge, so the phone's navbar click is
        # just two touch frames (the bit, then 0).
        for bit, button in ((0x01, 0), (0x02, 1), (0x04, 2)):
            down = bool(buttons & bit)
            was = self._buttons_down[button]
            if down and not was:
                log.info("touch: press button=%d at %.3f,%.3f", button, nx, ny)
                press(button, True)
            elif not down and was:
                log.info("touch: release button=%d at %.3f,%.3f", button, nx, ny)
                press(button, False)
            self._buttons_down[button] = down
        if scroll:
            log.info("touch: scroll %.3f at %.3f,%.3f", scroll, nx, ny)
            scroll_wheel(scroll)

    def _ensure_stream(self) -> None:
        if self._stream_task is None or self._stream_task.done():
            # A fresh viewer starts with an empty screen: the first frame must
            # go out even when the desktop did not change since last time.
            self._last_payload = b""
            self._last_fast_payload = b""
            self._fast_profile = (90, 0)
            self._fast_cooldown = 0
            self._cursor_reported = False
            # ...and it should be the sharp one: an opening frame is the one
            # you actually look at before anything starts moving.
            self._needs_sharp = True
            self._idle_since = 0.0
            self._stream_task = asyncio.create_task(self._stream_loop())

    async def _stream_loop(self) -> None:
        """Capture and push frames until the phone stops asking for them."""
        task = asyncio.current_task()
        self._wake = asyncio.Event()
        _set_timer_resolution(True)
        try:
            while self._active:
                if not self.enabled or self._send is None:
                    self._deactivate()
                    break
                if self._alive is not None and not self._alive():
                    self._deactivate()
                    break
                started = time.monotonic()
                await self._capture_and_send()
                if not self._active:
                    break
                await self._wait_for_next_frame(started)
                self._log_health()
        except asyncio.CancelledError:
            log.debug("second monitor stream task cancelled")
        finally:
            _set_timer_resolution(False)
            self._wake = None
            if self._stream_task is task:
                self._stream_task = None

    def _frame_interval(self) -> float:
        """Pace the loop against what the link can carry, not just the clock.

        A frame too big to carry at 60 fps is paid for with *fewer* frames
        rather than a smaller image: at the 3.3 MB/s this link sustains, a
        95 KB motion frame goes out at ~34/s still sharp, where shrinking it
        to 960 px would have kept 60 fps of a picture the phone then blows
        back up to 1280 - and that GPU upscale is the blur that tracked the
        pointer.
        """
        interval = self.interval_s
        if self._last_payload:
            interval = max(interval, len(self._last_payload) / self.byte_rate_budget)
        return interval

    async def _wait_for_next_frame(self, started: float) -> None:
        """Sleep out the frame budget, waking early when a touch arrives."""
        interval = self._frame_interval()
        budget = interval - (time.monotonic() - started)
        wake = self._wake
        if budget <= 0 or wake is None:
            return
        try:
            await asyncio.wait_for(wake.wait(), timeout=budget)
        except TimeoutError:
            return
        wake.clear()
        remaining = interval - (time.monotonic() - started)
        if remaining > 0:
            await asyncio.sleep(remaining)

    def _log_health(self) -> None:
        """Every five seconds, say what the loop actually costs."""
        now = time.monotonic()
        if self._stat_started == 0.0:
            self._stat_started = now
            return
        elapsed = now - self._stat_started
        if elapsed < 5.0 or not self._stat_iters:
            return
        width, height = self.resolution or (0, 0)
        log.info(
            "second monitor health: %.1f fps, loop %.1f/s, cap %.1f ms, "
            "grab %.1f ms, send %.1f ms, cur=%d, still=%d, gaps=%d, %dx%d, %d KB",
            self._stat_sent / elapsed,
            self._stat_iters / elapsed,
            self._stat_capture_ms / self._stat_iters,
            self._stat_grab_ms / self._stat_iters,
            self._stat_send_ms / max(1, self._stat_sent),
            self._stat_cursor,
            self._stat_still,
            self._stat_gaps,
            width,
            height,
            len(self._last_payload) // 1024,
        )
        self._stat_started = now
        self._stat_iters = 0
        self._stat_sent = 0
        self._stat_still = 0
        self._stat_gaps = 0
        self._stat_cursor = 0
        self._stat_grab_ms = 0.0
        self._stat_send_ms = 0.0
        self._stat_capture_ms = 0.0

    async def _capture_and_send(self) -> None:
        payload: bytes | None = None
        changed = True
        cursor: bytes | None = None
        grabbed = time.perf_counter()
        try:
            payload, changed, cursor = await asyncio.to_thread(self._grab)
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("second monitor capture failed: %s", exc)
        self._stat_iters += 1
        self._stat_grab_ms += (time.perf_counter() - grabbed) * 1000
        if not (self.enabled and self._active and self._send is not None):
            return
        if cursor is not None:
            # The pointer rides its own 8-byte frame: it changes far more
            # often than the screen does, and it must never cost an encode.
            self._stat_cursor += 1
            try:
                cursor_delivered = self._send(
                    Frame(
                        msg_type=int(MsgType.MONITOR_CURSOR),
                        channel=int(Channel.MONITOR),
                        payload=cursor,
                    )
                )
            except Exception as exc:
                self.last_error = str(exc)
                log.warning("second monitor cursor send failed: %s", exc)
                return
            if cursor_delivered is False:
                self._deactivate()
                return
        if payload is None:
            self._stat_still += 1
            if self.last_error:
                self._deactivate()
            return
        if not changed:
            # Byte-identical to the frame the phone is already holding: a
            # static desktop costs no bandwidth at all.
            self._stat_still += 1
            return
        sent = time.perf_counter()
        try:
            delivered = self._send(
                Frame(
                    msg_type=int(MsgType.MONITOR_FRAME),
                    channel=int(Channel.MONITOR),
                    payload=payload,
                )
            )
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("second monitor send failed: %s", exc)
            return
        self._stat_send_ms += (time.perf_counter() - sent) * 1000
        if delivered is False:
            self._deactivate()
            return
        self.frames_sent += 1
        self._stat_sent += 1
        # A frame more than 30 ms after the previous one is a visible hole in
        # an otherwise 60 fps cadence: count them, they are the stutter.
        now = time.monotonic()
        if self._last_send_at and now - self._last_send_at > 0.030:
            self._stat_gaps += 1
        self._last_send_at = now

    def _grab(self) -> tuple[bytes | None, bool, bytes | None]:
        """Capture and encode one frame, plus any pointer change it saw.

        The pointer stays out of the JPEG entirely (the phone draws its own
        sprite from the cursor message): a cursor move on a still desktop then
        costs 8 bytes and no encode at all, where a stamped cursor forced a
        fresh encode of the whole screen on every move - and, once that crossed
        the byte budget, a shrink whose GPU upscale is the blur the user saw
        appear and vanish while moving the pointer.
        """
        if self._bounds is None:
            return None, False, None
        cursor = self._cursor_message()
        # Capture at full size: both the fast shrink and the sharp frame are
        # derived from the same native image, and that image is what stays
        # cached for the moment the desktop settles.
        native_width = self._bounds[2] - self._bounds[0]
        captured = time.perf_counter()
        kind, image = grab_display(self._device, self._bounds, native_width, with_cursor=False)
        self._stat_capture_ms += (time.perf_counter() - captured) * 1000
        if kind == "idle":
            self.last_error = ""
            payload, changed = self._settle_sharp()
            return payload, changed, cursor
        if image is None:
            self.last_error = "screen capture returned nothing"
            return None, False, cursor
        self._last_native = image
        payload, changed = self._encode_and_remember(image, sharp=False)
        self.last_error = ""
        if changed:
            # Real movement: whatever the timer thought, the screen is moving.
            self._idle_since = 0.0
            return payload, changed, cursor
        # DXGI keeps handing out "fresh" frames on a desktop that has not
        # visibly changed, so stillness is decided by the bytes, not by the
        # capture: identical content is the moment a sharp frame is worth it.
        sharp_payload, sharp_changed = self._settle_sharp()
        if sharp_payload is not None:
            return sharp_payload, sharp_changed, cursor
        return payload, changed, cursor

    def _cursor_message(self) -> bytes | None:
        """Pack the pointer position when it differs from the last report."""
        pos = current_pointer(self._bounds) if self._bounds is not None else None
        if self._cursor_reported and pos == self._last_cursor:
            return None
        self._cursor_reported = True
        self._last_cursor = pos
        x, y = pos if pos is not None else (-1.0, -1.0)
        return struct.pack("<ff", x, y)

    def _settle_sharp(self) -> tuple[bytes | None, bool]:
        """Desktop is still: swap the frame the phone holds for a sharp one.

        This is the frame you stop and read, and it is the only place a sharp
        frame is allowed to run - it costs ~30 ms, and firing it inside the
        gaps between moving frames is what dropped the mirror off 60 fps.
        """
        if not (self._needs_sharp and self._last_native is not None):
            return None, False
        if self._idle_since == 0.0:
            self._idle_since = time.monotonic()
        if not self._last_payload or time.monotonic() - self._idle_since >= self.settle_delay_s:
            return self._encode_and_remember(self._last_native, sharp=True)
        return None, False

    def _encode_and_remember(self, image, sharp: bool = False) -> tuple[bytes | None, bool]:
        """Encode one frame and say whether the *desktop* produced something new.

        ``changed`` compares the fast frames against each other, not against
        whatever the phone happens to hold: a sharp frame deliberately differs
        from them, and deduping against it would put a blurry frame straight
        back over the crisp one on a desktop that never moved.
        """
        payload = self._encode(image, sharp=sharp)
        if payload is None:
            # The sharp frame would have needed shedding, so it is not an
            # upgrade over the fast frame the phone already shows: keep that
            # one and do not retry until the desktop moves again.
            if sharp:
                self._needs_sharp = False
            return None, False
        if sharp:
            self._needs_sharp = False
            changed = payload != self._last_payload
            if changed:
                self._last_payload = payload
            return payload, changed
        self._needs_sharp = True
        changed = payload != self._last_fast_payload
        if changed:
            self._last_fast_payload = payload
            self._last_payload = payload
        return payload, changed

    def _encode(self, source, sharp: bool = False) -> bytes | None:
        """JPEG the captured screen, keeping text crisp before shedding bytes.

        Returns ``None`` for a sharp frame that does not fit at full quality:
        shedding it would make the "better" frame worse than the fast one the
        phone is already showing, so it is simply not sent.
        """
        width, height = source.size
        # The phone draws the mirror 1280 px wide, so anything below that is
        # blown back up by the GPU and goes soft: a source that already fits
        # is never shrunk, and only a wider display drops to 1280 (downscale,
        # no upscale) - the width the phone shows natively.
        limit = width if width <= self.sharp_width else self.max_width
        if sharp:
            limit = min(width, self.sharp_width)
        if width > limit:
            source = shrink_image(source, limit)
            width, height = source.size
        if sharp:
            buffer = io.BytesIO()
            source.save(buffer, format="JPEG", quality=90, optimize=False, subsampling=0)
            if buffer.tell() > self.max_frame_bytes:
                return None
            self.resolution = (width, height)
            return struct.pack("<HH", width, height) + buffer.getvalue()
        return self._encode_fast(source, width, height)

    def _encode_fast(self, source, width: int, height: int) -> bytes:
        """Encode one motion frame against the link budget, in one pass.

        A ladder that re-encodes from q90 down costs ~23 ms a frame on busy
        content and caps the loop at 40 fps, so the quality actually in use is
        remembered between frames: the first encode lands on the profile that
        fit last time, and it only walks down when this frame is too big or
        probes up when there is headroom to spare.

        Width is never shed here.  The phone draws the mirror 1280 px wide,
        so a 960 frame is blown back up by the GPU - that upscale *is* the
        blur that tracked the pointer.  When quality and chroma reach the
        floor and the frame still exceeds ``fast_frame_bytes`` it is sent as
        it is: `_frame_interval` spends the difference as fewer frames per
        second instead of as softness.
        """
        budget = self.fast_frame_bytes
        quality, subsampling = self._fast_profile
        buffer = io.BytesIO()
        attempts = 0
        while attempts < 5:
            attempts += 1
            buffer.seek(0)
            buffer.truncate()
            source.save(
                buffer,
                format="JPEG",
                quality=quality,
                optimize=False,
                subsampling=subsampling,
            )
            if buffer.tell() <= budget:
                break
            # Over budget: shed quality first (keeps 4:4:4 colour), then
            # chroma - in that order, because coloured tokens in a code editor
            # are what 4:2:0 smears.  The floor is the floor: what is left of
            # the budget is bought back by pacing, never by the image.
            if quality > 70:
                quality -= 5
                continue
            if subsampling == 0:
                subsampling = 2
                continue
            break
        # Remember what fit: steady content then costs exactly one encode.
        self._fast_profile = (quality, subsampling)
        if attempts == 1 and buffer.tell() < int(budget * 0.6):
            # Comfortably under budget: climb back towards full quality, but
            # rarely enough that a probe that overshoots costs one extra
            # encode, not one every frame.
            if self._fast_cooldown > 0:
                self._fast_cooldown -= 1
            elif quality < 90 or subsampling != 0:
                self._fast_profile = (
                    90 if subsampling != 0 else quality + 5,
                    0 if subsampling != 0 else subsampling,
                )
                self._fast_cooldown = 20
        else:
            self._fast_cooldown = 20
        self.resolution = (width, height)
        return struct.pack("<HH", width, height) + buffer.getvalue()
