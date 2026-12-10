from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..protocol import Channel, Frame, MsgType
from ..transport.control_server import send_control
from .base import Plugin

log = logging.getLogger("southbridge.plugin.file_transfer")

CHUNK_SIZE = 512 * 1024
ID_LEN = 16
CHUNK_HEADER_LEN = ID_LEN + 8
MAX_RECEIVE_BYTES = 16 * 1024 * 1024 * 1024
RECV_STALL_S = 60.0
RESULT_TIMEOUT_S = 60.0
OUTBOX_POLL_S = 1.0

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ID_RE = re.compile(r"[0-9a-f]{16}")
_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def send_folder() -> Path:
    """Drop files here to push them to the phone."""
    folder = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads" / "Southbridge" / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def receive_folder() -> Path:
    folder = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads" / "Southbridge" / "received"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def safe_name(name: str) -> str:
    """Strip directory components and characters Windows rejects in names."""
    name = os.path.basename(name.replace("\\", "/"))
    name = _INVALID_CHARS.sub("_", name).strip().rstrip(". ")
    if not name or name in {".", ".."}:
        return "file.bin"
    if name.split(".")[0].lower() in _WINDOWS_RESERVED:
        name = "_" + name
    return name


def _unique_path(folder: Path, name: str) -> Path:
    candidate = folder / name
    if not candidate.exists():
        return candidate
    stem, suffix = os.path.splitext(name)
    for count in range(1, 1000):
        alt = folder / f"{stem} ({count}){suffix}"
        if not alt.exists():
            return alt
    return folder / f"{stem} ({secrets.token_hex(2)}){suffix}"


def _split_chunk(payload: bytes) -> tuple[str, int, bytes] | None:
    if len(payload) < CHUNK_HEADER_LEN:
        return None
    try:
        file_id = payload[:ID_LEN].decode("ascii")
    except UnicodeDecodeError:
        return None
    if not _ID_RE.match(file_id):
        return None
    offset = int.from_bytes(payload[ID_LEN:CHUNK_HEADER_LEN], "little")
    return file_id, offset, payload[CHUNK_HEADER_LEN:]


def _json(payload: bytes) -> dict | None:
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


@dataclass(slots=True)
class _Incoming:
    file_id: str
    name: str
    size: int
    mime: str
    final: Path
    part: Path
    handle: object
    sha: object
    received: int = 0
    last_activity: float = field(default_factory=time.monotonic)


class FileTransferPlugin(Plugin):
    """Move whole files between the PC and the phone over the LAN.

    Phone -> PC: ``FILE_OFFER`` declares the transfer, ``FILE_CHUNK`` frames
    carry a 16-byte id, an 8-byte little-endian offset and up to 512 KB of
    data, ``FILE_END`` closes with a SHA-256 of the stream.  Bytes land in a
    ``.part`` file and only get renamed into place after size and digest
    match, then a ``FILE_RESULT`` tells the phone how it went.

    PC -> phone: a watcher polls the outbox folder; a file that keeps a stable
    size across two scans is streamed the same way and archived into
    ``outbox/sent`` once the phone answers with a successful ``FILE_RESULT``.
    """

    name = "file_transfer"
    channels = (int(Channel.FILES),)
    msg_types = (
        int(MsgType.FILE_OFFER),
        int(MsgType.FILE_CHUNK),
        int(MsgType.FILE_END),
        int(MsgType.FILE_RESULT),
    )

    def __init__(
        self,
        enabled: bool = True,
        receive_dir: Path | None = None,
        outbox_dir: Path | None = None,
    ) -> None:
        super().__init__(enabled)
        self._receive_dir = receive_dir
        self._outbox_dir = outbox_dir
        self._send = None
        self._alive = None
        self._session_fn = None
        self._watch_task: asyncio.Task | None = None
        self._incoming: dict[str, _Incoming] = {}
        self._results: dict[str, asyncio.Future] = {}
        self._tried: dict[Path, tuple[int, float]] = {}
        self._seen: dict[Path, tuple[int, float]] = {}
        self._sending = False
        self.sent = 0
        self.received = 0
        self.last_error = ""

    @property
    def receive_dir(self) -> Path:
        if self._receive_dir is None:
            self._receive_dir = receive_folder()
        return self._receive_dir

    @property
    def outbox_dir(self) -> Path:
        if self._outbox_dir is None:
            self._outbox_dir = send_folder()
        return self._outbox_dir

    def bind_sender(self, send_fn, alive_fn=None) -> None:
        """Sync path for small replies (FILE_RESULT)."""
        self._send = send_fn
        self._alive = alive_fn

    def bind_session(self, session_fn) -> None:
        """Ordered path for chunk streams: await drain on every frame."""
        self._session_fn = session_fn

    def start(self) -> None:
        if self._watch_task is not None and not self._watch_task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            log.debug("outbox watcher deferred until the event loop runs")
            return
        self._watch_task = asyncio.create_task(self._watch_loop())

    def stop(self) -> None:
        task = self._watch_task
        self._watch_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        for state in list(self._incoming.values()):
            self._fail(state, "daemon stopping", reply=False)

    # ------------------------------------------------------------------ receive

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.FILE_OFFER):
            self._on_offer(frame.payload)
        elif frame.msg_type == int(MsgType.FILE_CHUNK):
            self._on_chunk(frame.payload)
        elif frame.msg_type == int(MsgType.FILE_END):
            self._on_end(frame.payload)
        elif frame.msg_type == int(MsgType.FILE_RESULT):
            self._on_result(frame.payload)

    def _on_offer(self, payload: bytes) -> None:
        meta = _json(payload)
        if meta is None or not isinstance(meta.get("id"), str) or not _ID_RE.match(meta["id"]):
            log.warning("bad FILE_OFFER")
            return
        file_id = str(meta["id"])
        name = safe_name(str(meta.get("name", "file.bin")))
        try:
            size = int(meta.get("size", -1))
        except (TypeError, ValueError):
            size = -1
        mime = str(meta.get("mime") or "application/octet-stream")
        if not 0 <= size <= MAX_RECEIVE_BYTES:
            self._reply(file_id, False, "unsupported file size")
            return
        stale = self._incoming.pop(file_id, None)
        if stale is not None:
            self._fail(stale, "replaced by a new offer", reply=False)
        final = _unique_path(self.receive_dir, name)
        part = final.with_name(final.name + ".part")
        try:
            handle = open(part, "wb")
        except OSError as exc:
            self._reply(file_id, False, f"cannot write {part.name}: {exc}")
            return
        self._incoming[file_id] = _Incoming(
            file_id=file_id,
            name=name,
            size=size,
            mime=mime,
            final=final,
            part=part,
            handle=handle,
            sha=hashlib.sha256(),
        )
        log.info("receiving %s (%d bytes)", name, size)

    def _on_chunk(self, payload: bytes) -> None:
        parsed = _split_chunk(payload)
        if parsed is None:
            log.warning("malformed FILE_CHUNK")
            return
        file_id, offset, data = parsed
        state = self._incoming.get(file_id)
        if state is None:
            log.warning("FILE_CHUNK for unknown transfer %s", file_id)
            return
        if offset != state.received:
            self._fail(state, f"gap at offset {offset}, expected {state.received}")
            return
        if state.received + len(data) > state.size:
            self._fail(state, "more bytes than FILE_OFFER declared")
            return
        try:
            state.handle.write(data)
        except OSError as exc:
            self._fail(state, f"write failed: {exc}")
            return
        state.sha.update(data)
        state.received += len(data)
        state.last_activity = time.monotonic()

    def _on_end(self, payload: bytes) -> None:
        meta = _json(payload)
        if meta is None or not isinstance(meta.get("id"), str):
            log.warning("bad FILE_END")
            return
        file_id = str(meta["id"])
        state = self._incoming.get(file_id)
        if state is None:
            self._reply(file_id, False, "unknown transfer")
            return
        if state.received != state.size:
            self._fail(state, f"short by {state.size - state.received} bytes")
            return
        digest = str(meta.get("sha256", ""))
        actual = state.sha.hexdigest()
        if digest and actual.lower() != digest.lower():
            self._fail(state, "sha256 mismatch")
            return
        try:
            state.handle.close()
            if state.final.exists():
                state.final = _unique_path(self.receive_dir, state.name)
            os.replace(state.part, state.final)
        except OSError as exc:
            self._fail(state, f"rename failed: {exc}")
            return
        del self._incoming[file_id]
        self._reply(file_id, True)
        self.received += 1
        self.last_error = ""
        log.info("received %s (%d bytes) -> %s", state.name, state.received, state.final)

    def _on_result(self, payload: bytes) -> None:
        meta = _json(payload)
        if meta is None or not isinstance(meta.get("id"), str):
            return
        future = self._results.pop(str(meta["id"]), None)
        if future is not None and not future.done():
            future.set_result((bool(meta.get("ok", False)), str(meta.get("error", ""))))

    def _fail(self, state: _Incoming, reason: str, reply: bool = True) -> None:
        with contextlib.suppress(Exception):
            state.handle.close()
        with contextlib.suppress(OSError):
            state.part.unlink()
        self._incoming.pop(state.file_id, None)
        if reply:
            self._reply(state.file_id, False, reason)
        self.last_error = reason
        log.warning("incoming %s failed: %s", state.name, reason)

    def _reply(self, file_id: str, ok: bool, error: str = "") -> None:
        if self._send is None:
            return
        if self._alive is not None and not self._alive():
            return
        payload = json.dumps({"id": file_id, "ok": ok, "error": error}).encode("utf-8")
        try:
            self._send(
                Frame(
                    msg_type=int(MsgType.FILE_RESULT),
                    channel=int(Channel.FILES),
                    payload=payload,
                )
            )
        except Exception as exc:
            log.warning("FILE_RESULT send failed: %s", exc)

    def _reap_stalled(self) -> None:
        now = time.monotonic()
        for state in list(self._incoming.values()):
            if now - state.last_activity > RECV_STALL_S:
                self._fail(state, "transfer stalled")

    # -------------------------------------------------------------------- send

    def _session(self):
        if self._session_fn is None:
            return None
        try:
            return self._session_fn()
        except Exception:
            return None

    async def _watch_loop(self) -> None:
        task = asyncio.current_task()
        try:
            while True:
                try:
                    self._reap_stalled()
                    await self._scan_outbox()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = str(exc)
                    log.debug("outbox scan failed: %s", exc)
                await asyncio.sleep(OUTBOX_POLL_S)
        except asyncio.CancelledError:
            log.debug("outbox watcher cancelled")
        finally:
            if self._watch_task is task:
                self._watch_task = None

    async def _scan_outbox(self) -> None:
        if self._sending or self._session() is None:
            return
        try:
            entries = sorted(p for p in self.outbox_dir.iterdir() if p.is_file())
        except OSError:
            return
        for path in entries:
            try:
                st = path.stat()
            except OSError:
                continue
            marker = (st.st_size, st.st_mtime)
            if self._tried.get(path) == marker:
                continue
            if self._seen.get(path) != marker:
                # First sighting: give a still-copying file one more scan to settle.
                self._seen[path] = marker
                continue
            if st.st_size == 0:
                self._tried[path] = marker
                continue
            await self._send_file(path, marker)
            return

    async def _send_file(self, path: Path, marker: tuple[int, float]) -> None:
        file_id = secrets.token_hex(8)
        self._sending = True
        try:
            size = path.stat().st_size
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            offer = json.dumps(
                {"id": file_id, "name": safe_name(path.name), "size": size, "mime": mime}
            ).encode("utf-8")
            session = self._session()
            if session is None:
                return
            future: asyncio.Future = asyncio.get_running_loop().create_future()
            self._results[file_id] = future
            await send_control(
                session,
                Frame(msg_type=int(MsgType.FILE_OFFER), channel=int(Channel.FILES), payload=offer),
            )
            sha = hashlib.sha256()
            offset = 0
            with open(path, "rb") as handle:
                while True:
                    data = handle.read(CHUNK_SIZE)
                    if not data:
                        break
                    sha.update(data)
                    payload = file_id.encode("ascii") + offset.to_bytes(8, "little") + data
                    await send_control(
                        session,
                        Frame(
                            msg_type=int(MsgType.FILE_CHUNK),
                            channel=int(Channel.FILES),
                            payload=payload,
                        ),
                    )
                    offset += len(data)
            end = json.dumps({"id": file_id, "sha256": sha.hexdigest()}).encode("utf-8")
            await send_control(
                session,
                Frame(msg_type=int(MsgType.FILE_END), channel=int(Channel.FILES), payload=end),
            )
            ok, error = await asyncio.wait_for(future, RESULT_TIMEOUT_S)
            if ok:
                self._archive(path)
                self.sent += 1
                self.last_error = ""
                log.info("sent %s (%d bytes) to the phone", path.name, size)
            else:
                self.last_error = error
                self._tried[path] = marker
                log.warning("phone rejected %s: %s", path.name, error)
        except TimeoutError:
            self.last_error = "phone did not answer"
            self._tried[path] = marker
            log.warning("no FILE_RESULT for %s — left in the outbox", path.name)
        except Exception as exc:
            self.last_error = str(exc)
            self._tried[path] = marker
            log.warning("sending %s failed: %s", path.name, exc)
        finally:
            self._results.pop(file_id, None)
            self._seen.pop(path, None)
            self._sending = False

    def _archive(self, path: Path) -> None:
        dest_dir = self.outbox_dir / "sent"
        try:
            dest_dir.mkdir(exist_ok=True)
            os.replace(path, _unique_path(dest_dir, path.name))
        except OSError as exc:
            log.warning("could not archive %s: %s", path.name, exc)
        finally:
            self._tried.pop(path, None)
