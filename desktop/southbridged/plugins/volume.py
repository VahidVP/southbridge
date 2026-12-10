from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import queue
import threading

from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.volume")


class VolumePlugin(Plugin):
    """Master volume + per-app mixer, pushed to the phone on every change.

    Windows COM / pycaw enumeration runs on a single dedicated STA worker
    thread (initialized once with CoInitialize) rather than blocking the
    asyncio event loop on every tick. If `start()` has not been invoked (as in
    unit tests), `handle_frame` falls back to inline execution cleanly.
    """

    name = "volume"
    msg_types = (int(MsgType.VOLUME_SET),)
    poll_interval_s = 1.5

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._send = None
        self._alive = None
        self._endpoint = None
        self._last_push = ""
        self.pushed_states = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cmd_queue: queue.Queue[dict | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None

    def bind_sender(self, send_fn, alive_fn=None) -> None:
        self._send = send_fn
        self._alive = alive_fn

    def start(self) -> None:
        self._endpoint = None
        self._last_push = ""
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_event.clear()
        self._cmd_queue = queue.Queue()
        self._worker = threading.Thread(
            target=self._com_worker_loop,
            daemon=True,
            name="southbridge-volume-com",
        )
        self._worker.start()

    def stop(self) -> None:
        self._stop_event.set()
        with contextlib.suppress(Exception):
            self._cmd_queue.put_nowait(None)
        worker, self._worker = self._worker, None
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=1.5)
        self._endpoint = None
        self._last_push = ""
        self._loop = None

    def _com_worker_loop(self) -> None:
        com_ready = False
        if os.name == "nt":
            with contextlib.suppress(Exception):
                import comtypes

                comtypes.CoInitialize()
                com_ready = True
        try:
            while not self._stop_event.is_set():
                try:
                    cmd = self._cmd_queue.get(timeout=self.poll_interval_s)
                except queue.Empty:
                    if self.enabled and (self._alive is None or self._alive()):
                        try:
                            self._emit_snapshot_threadsafe(self._snapshot())
                        except Exception:
                            self._endpoint = None
                            log.exception("volume snapshot failed")
                    elif self._alive is not None and not self._alive():
                        self._last_push = ""
                    continue

                if cmd is None or self._stop_event.is_set():
                    break
                try:
                    self._apply_volume_set(cmd)
                    # Process any coalesced bursts, then push latest state once.
                    while True:
                        try:
                            nxt = self._cmd_queue.get_nowait()
                        except queue.Empty:
                            break
                        if nxt is None:
                            return
                        self._apply_volume_set(nxt)
                    self._emit_snapshot_threadsafe(self._snapshot())
                except Exception:
                    self._endpoint = None
                    log.exception("volume command/snapshot failed")
        finally:
            self._endpoint = None
            if com_ready:
                with contextlib.suppress(Exception):
                    import comtypes

                    comtypes.CoUninitialize()

    def _emit_snapshot_threadsafe(self, state: dict) -> None:
        if self._send is None:
            return
        if self._alive is not None and not self._alive():
            self._last_push = ""
            return
        payload = json.dumps(state, separators=(",", ":"))
        if payload == self._last_push:
            return
        self._last_push = payload
        self.pushed_states += 1
        frame = Frame(
            msg_type=int(MsgType.VOLUME_STATE),
            channel=int(Channel.CONTROL),
            payload=payload.encode("utf-8"),
        )
        loop = self._loop
        if loop is not None and loop.is_running():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._dispatch_frame_on_loop, frame)
        else:
            self._dispatch_frame_on_loop(frame)
        log.info(
            "volume state pushed: master=%.0f%% mute=%s apps=%d",
            state["master"] * 100,
            state["mute"],
            len(state["apps"]),
        )

    def _dispatch_frame_on_loop(self, frame: Frame) -> None:
        if self._send is None:
            return
        if self._alive is not None and not self._alive():
            return
        self._send(frame)

    def _endpoint_volume(self):
        if self._endpoint is None:
            from pycaw.pycaw import AudioUtilities

            self._endpoint = AudioUtilities.GetSpeakers().EndpointVolume
        return self._endpoint

    @staticmethod
    def _sessions() -> list[tuple[int, str, object]]:
        from pycaw.pycaw import AudioUtilities

        found = []
        for session in AudioUtilities.GetAllSessions():
            process = session.Process
            if process is None or session.SimpleAudioVolume is None:
                continue
            try:
                found.append((process.pid, process.name(), session.SimpleAudioVolume))
            except Exception:  # pragma: no cover - process vanished mid-walk
                continue
        return sorted(found, key=lambda item: item[0])

    def _snapshot(self) -> dict:
        endpoint = self._endpoint_volume()
        state = {
            "master": round(endpoint.GetMasterVolumeLevelScalar(), 3),
            "mute": bool(endpoint.GetMute()),
            "apps": [],
        }
        for pid, name, volume in self._sessions():
            state["apps"].append(
                {
                    "pid": pid,
                    "name": name,
                    "vol": round(volume.GetMasterVolume(), 3),
                    "mute": bool(volume.GetMute()),
                }
            )
        return state

    def _push(self, state: dict) -> None:
        if self._send is None:
            return
        if self._alive is not None and not self._alive():
            self._last_push = ""
            return
        payload = json.dumps(state, separators=(",", ":"))
        if payload == self._last_push:
            return
        self._last_push = payload
        self.pushed_states += 1
        self._send(
            Frame(
                msg_type=int(MsgType.VOLUME_STATE),
                channel=int(Channel.CONTROL),
                payload=payload.encode("utf-8"),
            )
        )
        log.info(
            "volume state pushed: master=%.0f%% mute=%s apps=%d",
            state["master"] * 100,
            state["mute"],
            len(state["apps"]),
        )

    def tick(self, now: float) -> None:
        # Polling moved onto the dedicated COM worker thread; keep loop O(1).
        return

    def request_snapshot(self) -> None:
        """Ask the COM worker thread for an immediate snapshot (e.g., on connect)."""
        if self._worker is not None and self._worker.is_alive():
            self._last_push = ""
            self._cmd_queue.put({})

    def _apply_volume_set(self, data: dict) -> None:
        try:
            pid = data.get("pid")
            if pid is None:
                endpoint = self._endpoint_volume()
                if "master" in data:
                    endpoint.SetMasterVolumeLevelScalar(max(0.0, min(1.0, float(data["master"]))), None)
                if "mute" in data:
                    endpoint.SetMute(1 if data["mute"] else 0, None)
                log.info("volume set %s", data)
            else:
                for app_pid, name, volume in self._sessions():
                    if app_pid != pid:
                        continue
                    if "vol" in data:
                        volume.SetMasterVolume(max(0.0, min(1.0, float(data["vol"]))), None)
                    if "mute" in data:
                        volume.SetMute(1 if data["mute"] else 0, None)
                    log.info(
                        "volume set %s pid=%s vol=%s mute=%s",
                        name,
                        pid,
                        data.get("vol"),
                        data.get("mute"),
                    )
                    break
        except Exception:
            self._endpoint = None
            log.exception("volume set failed")

    def handle_frame(self, frame: Frame, addr=None) -> None:
        try:
            data = json.loads(frame.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            log.warning("bad VOLUME_SET payload")
            return
        if not isinstance(data, dict):
            return
        if self._worker is not None and self._worker.is_alive():
            self._cmd_queue.put(data)
            return
        self._apply_volume_set(data)
        try:
            self._push(self._snapshot())
        except Exception:
            log.exception("volume push after set failed")
