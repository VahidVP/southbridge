from __future__ import annotations

import contextlib
import logging
import os
import threading

log = logging.getLogger("southbridge.tray")


class TrayApp:
    """System tray icon (pystray when installed) with console fallback."""

    def __init__(self, daemon, admin_coro=None) -> None:
        self._daemon = daemon
        self._admin_coro = admin_coro
        self._icon = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            log.info("pystray/Pillow not installed; tray menu unavailable (console mode)")
            return
        import sys
        from pathlib import Path

        asset_base = (
            Path(getattr(sys, "_MEIPASS", "")) / "southbridged" / "assets"
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent / "assets"
        )
        png_path = asset_base / "southbridge_tray.png"
        if png_path.is_file():
            image = Image.open(png_path).convert("RGBA")
        else:
            image = Image.new("RGB", (64, 64), (11, 14, 20))
            draw = ImageDraw.Draw(image)
            draw.rectangle([12, 12, 52, 52], outline=(56, 189, 248), width=4)
            draw.rectangle([24, 24, 40, 40], fill=(52, 211, 153))

        menu = pystray.Menu(
            pystray.MenuItem("Open Southbridge Dashboard", self._on_open_gui, default=True),
            pystray.MenuItem("Show pairing code", self._on_pair),
            pystray.MenuItem("File transfer", None, enabled=False),
            pystray.MenuItem("Open send folder (to phone)", self._on_open_send_folder),
            pystray.MenuItem("Open received folder", self._on_open_received_folder),
            pystray.MenuItem("Modules", None, enabled=False),
            *[
                pystray.MenuItem(
                    {
                        "air_mouse": "Air Mouse",
                        "virtual_cam": "Virtual Camera",
                        "studio_mic": "Studio Microphone",
                        "monitor_stream": "Second Monitor",
                        "clipboard_sync": "Shared Clipboard",
                        "keyboard": "Remote Keyboard",
                        "volume": "Volume Remote",
                    }[name],
                    self._make_toggle(name),
                    # Raw config state: monitor_stream's plugin flag is the
                    # OR of the mirror and PC control, which would lie here.
                    checked=lambda item, n=name: bool(self._daemon.config.plugins.get(n)),
                    enabled=lambda item: self._daemon.control.primary() is not None,
                )
                for name in (
                    "air_mouse",
                    "virtual_cam",
                    "studio_mic",
                    "monitor_stream",
                    "clipboard_sync",
                    "keyboard",
                    "volume",
                )
            ],
            pystray.MenuItem("Quit", self._on_quit),
        )
        self._icon = pystray.Icon("southbridge", image, "Southbridge", menu)
        self._thread = threading.Thread(target=self._icon.run, daemon=True, name="tray")
        self._thread.start()
        log.info("system tray started")

    def stop(self) -> None:
        if self._icon:
            self._icon.stop()

    def _run_admin(self, command: str, wait: bool = False) -> str:
        if self._admin_coro is None:
            return "error: daemon admin channel is unavailable"
        import asyncio

        loop = getattr(self, "_loop", None)
        if loop and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._admin_coro(command), loop)
            if not wait:
                return "ok"
            try:
                return future.result(timeout=5)
            except Exception as exc:
                return f"error: {exc}"
        return "error: daemon event loop is unavailable"

    def bind_loop(self, loop) -> None:
        self._loop = loop

    def _on_open_gui(self, icon, item) -> None:
        from .gui import open_gui

        open_gui(self._daemon)

    def _on_pair(self, icon, item) -> None:
        import asyncio

        loop = getattr(self, "_loop", None)
        if loop is None or self._admin_coro is None:
            return
        future = asyncio.run_coroutine_threadsafe(self._admin_coro("pair"), loop)
        try:
            code = future.result(timeout=5)
        except Exception as exc:
            log.warning("pairing code failed: %s", exc)
            return
        log.info("pairing code: %s", code)
        with contextlib.suppress(Exception):
            icon.notify(f"Pairing code: {code}", "Southbridge")

    def _on_open_send_folder(self, icon, item) -> None:
        from .plugins.file_transfer import send_folder

        with contextlib.suppress(Exception):
            os.startfile(send_folder())

    def _on_open_received_folder(self, icon, item) -> None:
        from .plugins.file_transfer import receive_folder

        with contextlib.suppress(Exception):
            os.startfile(receive_folder())

    def _make_toggle(self, name: str):
        def _toggle(icon, item) -> None:
            state = "off" if self._daemon.config.plugins.get(name) else "on"
            result = self._run_admin(f"toggle {name} {state}", wait=True)
            if result.startswith("error"):
                with contextlib.suppress(Exception):
                    icon.notify(result.removeprefix("error: "), "Southbridge")
            with contextlib.suppress(Exception):
                icon.update_menu()

        return _toggle

    def _on_quit(self, icon, item) -> None:
        self._run_admin("quit-daemon")
        icon.stop()
