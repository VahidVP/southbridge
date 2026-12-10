from __future__ import annotations

import asyncio
import json
import logging

from .config import Config

log = logging.getLogger("southbridge.admin")

HELP = """commands:
  status                 daemon status json
  peers                  discovered + connected peers
  auth [device_id]       trigger biometric challenge on phone
  pair                   generate a new 6-digit pairing code
  latency [device_id]    E2E round-trip probe (ms)
  link <ip> [port]      apply this PC's link address — or dial the phone's IP
  toggle <plugin> on|off enable/disable a module
  quit                   close this admin connection (daemon keeps running)
"""


class AdminServer:
    """Localhost-only line protocol for tray + CLI (127.0.0.1:8712)."""

    def __init__(self, daemon) -> None:
        self._daemon = daemon
        self._server: asyncio.AbstractServer | None = None
        self.on_quit: callable | None = None
        self.on_show_gui: callable | None = None

    async def start(self) -> None:
        cfg: Config = self._daemon.config
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", cfg.admin_port
        )
        log.info("admin channel on 127.0.0.1:%d", cfg.admin_port)

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    resp = await self._exec(text)
                except Exception as exc:
                    resp = f"error: {exc}"
                writer.write((resp + "\n").encode("utf-8"))
                await writer.drain()
                if text.lower().split()[0] == "quit":
                    break
        finally:
            writer.close()

    async def _exec(self, text: str) -> str:
        parts = text.split()
        cmd = parts[0].lower()
        d = self._daemon
        if cmd == "status":
            return json.dumps(d.status())
        if cmd == "peers":
            found = {k: v.host for k, v in d.discovery.peers.items()}
            return json.dumps({"connected": list(d.control.sessions), "discovered": found})
        if cmd == "auth":
            device = parts[1] if len(parts) > 1 else None
            try:
                return await d.request_auth(device)
            except Exception as exc:
                return f"error: {exc}"
        if cmd == "pair":
            import secrets

            cfg = d.config
            code = f"{secrets.randbelow(1000000):06d}"
            cfg.pair_code = code
            cfg.pair_attempts = 0
            cfg.save()
            return code
        if cmd == "latency":
            device = parts[1] if len(parts) > 1 else None
            session = d.control.get(device) if device else d.control.primary()
            if session is None:
                return "no-session"
            try:
                ms = await d.control.ping(session)
                return f"{ms:.2f} ms rtt ({session.device_id})"
            except Exception as exc:
                return f"error: {exc}"
        if cmd == "link" and len(parts) >= 2:
            # Local address → update the link settings; foreign address →
            # dial the phone (same routing as the dashboard's Apply button).
            port = parts[2] if len(parts) > 2 else str(d.config.tcp_port)
            try:
                return await d.apply_link(parts[1], port)
            except Exception as exc:
                return f"error: {exc}"
        if cmd == "toggle" and len(parts) >= 3:
            from .daemon import APP_MODULES, MODULE_MAP

            requested = parts[1]
            app_module = requested if requested in APP_MODULES else next(
                (module for module, plugin in MODULE_MAP.items() if plugin == requested), None
            )
            enabled = parts[2].lower() in ("on", "1", "true")
            try:
                if app_module in APP_MODULES:
                    await d.set_module(app_module, enabled)
                elif requested in ("telemetry_hud", "monitor_stream"):
                    if d.control.primary() is None:
                        return "error: connect the phone before changing module settings"
                    d.registry.set_enabled(requested, enabled)
                else:
                    return f"unknown plugin: {requested}"
                return "ok"
            except Exception as exc:
                return f"error: {exc}"
        if cmd == "help":
            return HELP.strip()
        if cmd == "quit-daemon":
            if self.on_quit:
                self.on_quit()
            return "stopping"
        if cmd == "show-gui":
            if self.on_show_gui:
                self.on_show_gui()
                return "opening dashboard"
            return "error: dashboard is not available"
        if cmd == "quit":
            return "bye"
        return f"unknown command: {cmd} (try: help)"


async def admin_request(port: int, command: str, timeout: float = 35.0) -> str:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port), timeout=2.0
        )
    except (TimeoutError, OSError):
        return "error: daemon not running"
    try:
        writer.write((command + "\n").encode("utf-8"))
        await writer.drain()
        buffer = bytearray()
        while b"\n" not in buffer:
            data = await asyncio.wait_for(reader.read(65536), timeout=timeout)
            if not data:
                break
            buffer.extend(data)
        return buffer.decode("utf-8", "replace").splitlines()[0] if buffer else ""
    except TimeoutError:
        return "error: admin request timed out"
    finally:
        writer.close()
