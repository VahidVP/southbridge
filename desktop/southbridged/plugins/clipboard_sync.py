from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging

from ..platform_io import clipboard
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.clipboard_sync")

MAX_TEXT_BYTES = 1_000_000
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _digest(kind: bytes, payload: bytes) -> bytes:
    return hashlib.sha256(kind + payload).digest()


class ClipboardSyncPlugin(Plugin):
    """Shared clipboard: carry text and images between the PC and the phone.

    The PC side polls ``GetClipboardSequenceNumber`` (cheap) and only reads the
    content after a real change, then ships it as ``CLIPBOARD_TEXT`` or
    ``CLIPBOARD_IMAGE``.  Frames coming back from the phone are written to the
    Windows clipboard; the sequence number is re-read afterwards so the next
    poll sees content it already knows and cannot bounce it straight back.
    """

    name = "clipboard_sync"
    channels = (int(Channel.CLIPBOARD),)
    msg_types = (int(MsgType.CLIPBOARD_TEXT), int(MsgType.CLIPBOARD_IMAGE))
    poll_interval_s = 0.3

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._send = None
        self._alive = None
        self._task: asyncio.Task | None = None
        self._seq = 0
        self._known: bytes = b""
        self.sent = 0
        self.received = 0
        self.last_error = ""

    def bind_sender(self, send_fn, alive_fn=None) -> None:
        self._send = send_fn
        self._alive = alive_fn

    def start(self) -> None:
        try:
            self._seq = clipboard.sequence_number()
        except Exception:  # pragma: no cover - clipboard needs Windows
            self._seq = 0
        if self._task is not None and not self._task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            log.debug("clipboard watcher deferred until the event loop runs")
            return
        self._task = asyncio.create_task(self._watch_loop())

    def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.CLIPBOARD_TEXT):
            if len(frame.payload) > MAX_TEXT_BYTES:
                log.warning("clipboard text dropped: %d bytes", len(frame.payload))
                return
            text = frame.payload.decode("utf-8", "replace")
            if not clipboard.write_text(text):
                log.warning("could not write clipboard text")
                return
            self._after_write(_digest(b"t", text.encode("utf-8")))
            log.info("phone clipboard -> PC: text %d bytes", len(frame.payload))
        elif frame.msg_type == int(MsgType.CLIPBOARD_IMAGE):
            if len(frame.payload) > MAX_IMAGE_BYTES:
                log.warning("clipboard image dropped: %d bytes", len(frame.payload))
                return
            if not clipboard.write_image(frame.payload):
                log.warning("could not write clipboard image to the Windows clipboard")
                return
            # Re-reading would hand back a different encoding, so rely on the
            # sequence number instead of a content digest here.
            self._after_write(b"")
            log.info("phone clipboard -> PC: image %d bytes", len(frame.payload))

    def _after_write(self, known: bytes) -> None:
        self._known = known
        with contextlib.suppress(Exception):
            self._seq = clipboard.sequence_number()
        self.received += 1
        self.last_error = ""

    async def _watch_loop(self) -> None:
        task = asyncio.current_task()
        try:
            while True:
                try:
                    await self._poll_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = str(exc)
                    log.debug("clipboard poll failed: %s", exc)
                await asyncio.sleep(self.poll_interval_s)
        except asyncio.CancelledError:
            log.debug("clipboard watcher cancelled")
        finally:
            if self._task is task:
                self._task = None

    async def _poll_once(self) -> None:
        seq = await asyncio.to_thread(clipboard.sequence_number)
        if seq == self._seq:
            return
        content = await asyncio.to_thread(clipboard.read_clipboard)
        if content is None:
            # Another application holds the clipboard: try again next tick.
            return
        self._seq = seq
        text, image = content
        if text:
            encoded = text.encode("utf-8")
            if not encoded or len(encoded) > MAX_TEXT_BYTES:
                return
            digest = _digest(b"t", encoded)
            if digest == self._known:
                return
            if self._post(MsgType.CLIPBOARD_TEXT, encoded):
                self._known = digest
                self.sent += 1
                log.info("PC clipboard -> phone: text %d bytes", len(encoded))
        elif image:
            if len(image) > MAX_IMAGE_BYTES:
                log.warning("clipboard image too large to sync: %d bytes", len(image))
                return
            digest = _digest(b"i", image)
            if digest == self._known:
                return
            if self._post(MsgType.CLIPBOARD_IMAGE, image):
                self._known = digest
                self.sent += 1
                log.info("PC clipboard -> phone: image %d bytes", len(image))

    def _post(self, msg_type, payload: bytes) -> bool:
        if self._send is None:
            return False
        if self._alive is not None and not self._alive():
            return False
        try:
            self._send(
                Frame(
                    msg_type=int(msg_type),
                    channel=int(Channel.CLIPBOARD),
                    payload=payload,
                )
            )
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("clipboard send failed: %s", exc)
            return False
        self.last_error = ""
        return True
