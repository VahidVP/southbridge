from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque

from .config import Config
from .discovery import MdnsDiscovery
from .discovery.mdns import _is_local_ipv4, effective_link_ip
from .platform_io.audio_sink import probe_windows_mic_backend
from .platform_io.display import (
    constrain_cursor_to_physical,
    ensure_cursor_constraint,
    release_cursor_constraint,
)
from .plugins import PluginRegistry
from .protocol import BioStatus, Channel, Flags, Frame, MsgType
from .transport import BiometricService, ControlServer, create_udp_channel
from .usb_tunnel import UsbWatcher

log = logging.getLogger("southbridge.daemon")

# Android module name → desktop plugin name
MODULE_MAP = {
    "imu": "air_mouse",
    "camera": "virtual_cam",
    "mic": "studio_mic",
    "macro": "macro_deck",
    "biometric": "biometric",
    "telemetry": "telemetry_hud",
    "monitor": "monitor_stream",
    "monitor_control": "monitor_stream",
    "clipboard": "clipboard_sync",
    "keyboard": "keyboard",
    "volume": "volume",
}
APP_MODULES = (
    "imu",
    "camera",
    "mic",
    "macro",
    "biometric",
    "monitor",
    "monitor_control",
    "clipboard",
    "keyboard",
    "volume",
)

# Two app modules share the monitor_stream plugin: the second screen mirror
# ("monitor") and touch control ("monitor_control").  Each has its own raw
# config key; the plugin runs while either is on, so turning the mirror off
# never kills PC control.
SHARED_MONITOR_KEYS = {"monitor": "monitor_stream", "monitor_control": "monitor_control"}


class SouthbridgeDaemon:
    def __init__(self, config: Config | None = None) -> None:
        self.config = config or Config.load()
        self.biometric = BiometricService(self.config)
        self.control = ControlServer(self.config, self.biometric)
        self.registry = PluginRegistry(self.config)
        self.discovery = MdnsDiscovery(self.config)
        self.udp = None
        self.started_at = time.time()
        self._tick_task: asyncio.Task | None = None
        self.status_snapshot: dict = {}
        # Mirror frames are ~200 KB each: refuse to queue more than a few of
        # them so a slow link drops frames instead of adding latency.
        self._mirror_backlog = 512_000
        self.dropped_mirror_frames = 0
        self._senders: dict[int, _SessionOutbound] = {}
        self.control.on_session = self._on_session
        self._mic_backend_info: dict[str, str] = {
            "backend": "none",
            "render_device": "",
            "capture_device": "",
        }
        self.control.mic_info_provider = lambda: dict(self._mic_backend_info)
        self.usb_watcher = UsbWatcher(self.config.tcp_port, daemon=self)
        self.apply_monitor_gate()

    async def start(self) -> None:
        self.control.on_udp_frame = lambda kind, payload: self._on_tunnel(kind, payload)
        self.control.on_pointer_frame = self._on_pointer_frame
        self.control.on_config = self._on_config
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self.refresh_mic_backend)
        self.registry.start()
        await self.control.start()
        self.udp = await create_udp_channel(
            lambda frame, addr: self._on_udp_frame(frame, addr),
            self.config.host,
            self.config.udp_port,
        )
        try:
            await asyncio.to_thread(self.discovery.start)
        except Exception as exc:
            log.warning("mDNS discovery unavailable: %s", exc)
        telemetry = self.registry.plugins.get("telemetry_hud")
        if telemetry:
            telemetry.bind_sender(lambda frame: self._broadcast_telemetry(frame))
        monitor = self.registry.plugins.get("monitor_stream")
        if monitor:
            monitor.bind_sender(
                self._send_mirror,
                alive_fn=lambda: self.control.primary() is not None,
            )
        shared_clipboard = self.registry.plugins.get("clipboard_sync")
        if shared_clipboard:
            shared_clipboard.bind_sender(
                lambda frame: self._broadcast_telemetry(frame),
                alive_fn=lambda: self.control.primary() is not None,
            )
        file_transfer = self.registry.plugins.get("file_transfer")
        if file_transfer:
            file_transfer.bind_sender(
                lambda frame: self._broadcast_telemetry(frame),
                alive_fn=lambda: self.control.primary() is not None,
            )
        if file_transfer:
            file_transfer.bind_session(lambda: self.control.primary())
        power = self.registry.plugins.get("power")
        if power:
            power.bind_sender(
                lambda frame: self._broadcast_telemetry(frame),
                alive_fn=lambda: self.control.primary() is not None,
            )
            power.bind_session(lambda: self.control.primary())
        volume = self.registry.plugins.get("volume")
        if volume:
            volume.bind_sender(
                lambda frame: self._broadcast_telemetry(frame),
                alive_fn=lambda: self.control.primary() is not None,
            )
        # Boot: no mirror in use yet, keep the pointer off the idle virtual head.
        constrain_cursor_to_physical()
        self.usb_watcher.start()
        self._tick_task = asyncio.create_task(self._tick_loop())
        log.info(
            "southbridged up: tcp=%d udp=%d admin=%d plugins=%s",
            self.config.tcp_port,
            self.config.udp_port,
            self.config.admin_port,
            ",".join(n for n, p in self.registry.plugins.items() if p.enabled),
        )

    async def stop(self) -> None:
        log.info("daemon stop entered")
        self.usb_watcher.stop()
        if self._tick_task:
            self._tick_task.cancel()
        for sender in list(self._senders.values()):
            sender.close()
        self._senders.clear()
        log.info("stopping plugin backends")
        self.registry.stop()
        release_cursor_constraint()
        log.info("stopping TCP control server")
        await self.control.stop()
        if self.udp:
            udp, self.udp = self.udp, None
            log.info("closing UDP channel")
            udp.close()
            await udp.wait_closed()
            log.info("UDP channel closed")
        try:
            log.info("stopping mDNS discovery")
            await asyncio.to_thread(self.discovery.stop)
        except Exception as exc:
            log.debug("discovery stop skipped: %s", exc)
        log.info("daemon shutdown complete")

    def _on_udp_frame(self, frame: Frame, addr) -> None:
        if (
            frame.msg_type == int(MsgType.HEARTBEAT)
            and not (frame.flags & int(Flags.REPLY))
            and 12 <= len(frame.payload) <= 32
        ):
            peer_ip = str(addr[0]) if addr else ""
            if self.udp is not None and any(
                s.host == peer_ip for s in self.control.sessions.values()
            ):
                self.udp.send(
                    Frame(
                        msg_type=int(MsgType.HEARTBEAT),
                        channel=int(Channel.CONTROL),
                        flags=int(Flags.REPLY),
                        seq=frame.seq,
                        payload=frame.payload,
                    ),
                    addr,
                )
            return
        if frame.msg_type == int(MsgType.POINTER_DELTA):
            frame = Frame(
                msg_type=frame.msg_type,
                channel=frame.channel,
                flags=frame.flags,
                seq=frame.seq,
                ts_ns=frame.ts_ns,
                payload=frame.payload,
            )
        self.registry.dispatch(frame, addr)

    def _on_pointer_frame(self, frame: Frame, session) -> None:
        self.registry.dispatch(frame, session.host)

    def _on_tunnel(self, kind: str, payload: bytes) -> None:
        self.registry.dispatch_tunnel(kind, payload)

    def apply_monitor_gate(self) -> None:
        """monitor_stream serves both the mirror and PC control: on if either is on."""
        plugin = self.registry.plugins.get("monitor_stream")
        if plugin is None:
            return
        mirror_on = bool(self.config.plugins.get("monitor_stream"))
        control_on = bool(self.config.plugins.get("monitor_control"))
        on = mirror_on or control_on
        if plugin.enabled != on:
            plugin.set_enabled(on)
            if on:
                plugin.start()
            else:
                plugin.stop()

    async def _on_config(self, cfg: dict, session) -> None:
        """Apply phone settings and return the shared settings to all clients."""
        raw_changed = False
        for module, enabled in cfg.items():
            if module not in APP_MODULES or not isinstance(enabled, bool):
                log.warning("unknown CONFIG entry: %s=%r", module, enabled)
                continue
            if module in SHARED_MONITOR_KEYS:
                key = SHARED_MONITOR_KEYS[module]
                if self.config.plugins.get(key) != enabled:
                    self.config.plugins[key] = enabled
                    raw_changed = True
                continue
            plugin = MODULE_MAP[module]
            if self.registry.plugins[plugin].enabled != enabled:
                self.registry.set_enabled(plugin, enabled)
        if raw_changed:
            self.config.save()
            self.apply_monitor_gate()
        await self._send_full_config(session)

    async def _on_session(self, session) -> None:
        await self._send_full_config(session)
        volume = self.registry.plugins.get("volume")
        if volume is not None and volume.enabled and hasattr(volume, "request_snapshot"):
            volume.request_snapshot()

    def module_settings(self) -> dict[str, bool]:
        settings: dict[str, bool] = {}
        for module, plugin in MODULE_MAP.items():
            if module not in APP_MODULES or plugin not in self.registry.plugins:
                continue
            if module in SHARED_MONITOR_KEYS:
                settings[module] = bool(self.config.plugins.get(SHARED_MONITOR_KEYS[module]))
            else:
                settings[module] = bool(self.registry.plugins[plugin].enabled)
        return settings

    async def _send_full_config(self, session=None) -> None:
        from .transport.control_server import send_control

        targets = [session] if session is not None else list(self.control.sessions.values())
        if not targets:
            return
        payload = json.dumps(self.module_settings(), separators=(",", ":")).encode("utf-8")
        for target in targets:
            if self.control.sessions.get(target.device_id) is not target:
                continue
            await send_control(
                target,
                Frame(
                    msg_type=int(MsgType.CONFIG),
                    channel=0,
                    seq=target.next_seq(),
                    payload=payload,
                ),
            )

    async def set_module(self, module: str, enabled: bool) -> None:
        """Set an app module only while a phone has a live control session."""
        if module not in APP_MODULES:
            raise KeyError(module)
        if self.control.primary() is None:
            raise RuntimeError("connect the phone before changing module settings")
        if module in SHARED_MONITOR_KEYS:
            key = SHARED_MONITOR_KEYS[module]
            if self.config.plugins.get(key) != enabled:
                self.config.plugins[key] = enabled
                self.config.save()
            self.apply_monitor_gate()
        else:
            plugin = MODULE_MAP[module]
            if self.registry.plugins[plugin].enabled != enabled:
                self.registry.set_enabled(plugin, enabled)
            if module == "mic":
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(self.refresh_mic_backend)
        await self._send_full_config()

    def _outbound_for(self, session) -> _SessionOutbound:
        key = id(session)
        sender = self._senders.get(key)
        if sender is None or sender.session is not session or sender.closed:
            if sender is not None:
                sender.close()
            sender = _SessionOutbound(session, self)
            self._senders[key] = sender
        return sender

    def _reap_senders(self) -> None:
        live = {id(s): s for s in self.control.sessions.values()}
        for key, sender in list(self._senders.items()):
            if live.get(key) is not sender.session or sender.session.writer.is_closing():
                sender.close()
                self._senders.pop(key, None)

    def _broadcast_telemetry(self, frame: Frame) -> None:
        session = self.control.primary()
        if session is None:
            return
        sender = self._outbound_for(session)
        if frame.msg_type == int(MsgType.TELEMETRY):
            sender.enqueue_telemetry(frame)
        else:
            sender.enqueue_reliable(frame)

    def _send_mirror(self, frame: Frame) -> bool:
        """Send one mirror/cursor frame through the per-session prioritized queue."""
        session = self.control.primary()
        if session is None:
            return False
        sender = self._outbound_for(session)
        if frame.msg_type == int(MsgType.MONITOR_CURSOR):
            sender.enqueue_cursor(frame)
            return True
        transport = getattr(session.writer, "transport", None)
        if transport is not None and transport.get_write_buffer_size() > self._mirror_backlog:
            self.dropped_mirror_frames += 1
            return True
        sender.enqueue_mirror(frame)
        return True

    async def _tick_loop(self) -> None:
        ticks = 0
        while True:
            await asyncio.sleep(0.5)
            ticks += 1
            now = time.monotonic()
            self.registry.tick(now)
            self._reap_senders()
            self.status_snapshot = self.status()
            if ticks % 20 == 0:
                await asyncio.to_thread(self.discovery.refresh_if_changed)
            # Windows clip state is global: keep the pointer off the idle
            # virtual head unless the mirror is actually streaming.
            if ticks % 3 == 0:
                monitor = self.registry.plugins.get("monitor_stream")
                if monitor is None or not monitor.active:
                    await asyncio.to_thread(ensure_cursor_constraint)

    async def request_auth(self, device_id: str | None = None) -> str:
        session = self.control.get(device_id) if device_id else self.control.primary()
        if session is None:
            return "no-session"
        status = await self.biometric.request_auth(session)
        return BioStatus(status).name.lower()

    def link_ip(self) -> str:
        """Address the phone should dial (live override, else the detected LAN IPv4)."""
        return effective_link_ip(self.config.link_ip)

    async def apply_link(self, ip: str, port: int) -> str:
        """Persist the address/port shown to the phone and rebind the listeners."""
        ip = (ip or "").strip()
        try:
            port = int(port)
        except (TypeError, ValueError):
            return "Port must be a number between 1 and 65535."
        if not 1 <= port <= 65535:
            return "Port must be a number between 1 and 65535."
        cfg = self.config
        if ip and not _is_local_ipv4(ip):
            # Not an address of this PC → the user is pointing us at the
            # phone: dial out and run the usual session over that socket.
            # Checked before any link_ip comparison so a stale override that
            # happens to equal the phone's IP can never swallow the dial.
            return await self.control.dial(ip, port)
        old_port = cfg.tcp_port
        changed = ip != cfg.link_ip or port != old_port
        cfg.link_ip = ip
        cfg.tcp_port = port
        if not changed:
            cfg.save()
            return f"Link address unchanged · {self.link_ip()}:{cfg.tcp_port}"
        if port != old_port:
            try:
                await self.control.stop()
                await self.control.start()
            except Exception as exc:
                cfg.tcp_port = old_port
                try:
                    await self.control.start()
                except Exception:
                    log.exception("failed to restore the control listener")
                cfg.save()
                return f"Could not listen on port {port}: {exc}"
        cfg.save()
        try:
            await asyncio.to_thread(self.discovery.stop)
            await asyncio.to_thread(self.discovery.start)
        except Exception as exc:
            log.warning("mDNS restart after address change failed: %s", exc)
        return f"Link address updated · {self.link_ip()}:{cfg.tcp_port}"

    def refresh_mic_backend(self) -> dict[str, str]:
        info = probe_windows_mic_backend()
        self._mic_backend_info = info
        return info

    def reopen_mic_sink(self) -> dict[str, str]:
        mic = self.registry.plugins.get("studio_mic")
        if mic is not None and mic.enabled:
            with contextlib.suppress(Exception):
                mic.stop()
                mic.start()
        return self.refresh_mic_backend()

    def status(self) -> dict:
        monitor = self.registry.plugins.get("monitor_stream")
        primary = self.control.primary()
        return {
            "uptime_s": round(time.time() - self.started_at, 1),
            "tcp_port": self.config.tcp_port,
            "udp_port": self.config.udp_port,
            "peers_connected": list(self.control.sessions.keys()),
            "peers_discovered": list(self.discovery.peers.keys()),
            "plugins": self.registry.status(),
            "udp_rx_frames": self.udp.rx_frames if self.udp else 0,
            "paired_devices": list(self.config.peers.keys()),
            "link_ip": self.link_ip(),
            "link_stats": dict(primary.link_stats) if primary and primary.link_stats else None,
            "mic_driver": dict(self._mic_backend_info),
            "second_monitor": {
                "active": bool(monitor and monitor.active),
                "display": monitor.source if monitor else "",
                "resolution": list(monitor.resolution) if monitor and monitor.resolution else None,
                "frames_sent": monitor.frames_sent if monitor else 0,
                # Frames the capture pipeline had to throw away because the
                # phone could not take them fast enough (link backpressure).
                "dropped": self.dropped_mirror_frames,
                "error": monitor.last_error if monitor else "",
            },
        }


class _SessionOutbound:
    """Single per-session writer coroutine with priority + conflation lanes."""

    def __init__(self, session, daemon: SouthbridgeDaemon) -> None:
        self.session = session
        self._daemon = daemon
        self._reliable: deque[Frame] = deque(maxlen=256)
        self._cursor: Frame | None = None
        self._telemetry: Frame | None = None
        self._mirror: Frame | None = None
        self._wake = asyncio.Event()
        self.closed = False
        self._task = asyncio.get_running_loop().create_task(self._pump())

    def enqueue_reliable(self, frame: Frame) -> None:
        if self.closed:
            return
        self._reliable.append(frame)
        self._wake.set()

    def enqueue_cursor(self, frame: Frame) -> None:
        if self.closed:
            return
        self._cursor = frame
        self._wake.set()

    def enqueue_telemetry(self, frame: Frame) -> None:
        if self.closed:
            return
        self._telemetry = frame
        self._wake.set()

    def enqueue_mirror(self, frame: Frame) -> None:
        if self.closed:
            return
        if self._mirror is not None:
            self._daemon.dropped_mirror_frames += 1
        self._mirror = frame
        self._wake.set()

    @property
    def has_pending(self) -> bool:
        return bool(
            self._cursor is not None
            or self._reliable
            or self._telemetry is not None
            or self._mirror is not None
        )

    def _pop_next(self) -> Frame | None:
        if self._cursor is not None:
            frame, self._cursor = self._cursor, None
            return frame
        if self._reliable:
            return self._reliable.popleft()
        if self._telemetry is not None:
            frame, self._telemetry = self._telemetry, None
            return frame
        if self._mirror is not None:
            frame, self._mirror = self._mirror, None
            return frame
        return None

    async def _pump(self) -> None:
        from .transport.control_server import send_control

        try:
            while not self.closed:
                frame = self._pop_next()
                if frame is None:
                    self._wake.clear()
                    frame = self._pop_next()
                    if frame is None:
                        await self._wake.wait()
                        continue
                await send_control(self.session, frame)
        except asyncio.CancelledError:
            pass
        except (OSError, ConnectionError) as exc:
            log.debug("outbound pump closed (%s): %s", self.session.device_id, exc)
        except Exception:
            log.debug("outbound pump failed (%s)", self.session.device_id, exc_info=True)
        finally:
            self.closed = True

    def close(self) -> None:
        self.closed = True
        self._wake.set()
        if not self._task.done():
            with contextlib.suppress(RuntimeError):
                self._task.cancel()
