from __future__ import annotations

import logging

from ..config import Config
from ..protocol import Frame
from .air_mouse import AirMousePlugin
from .base import Plugin
from .biometric import BiometricPlugin
from .clipboard_sync import ClipboardSyncPlugin
from .file_transfer import FileTransferPlugin
from .keyboard import KeyboardPlugin
from .macro_deck import MacroDeckPlugin
from .monitor_stream import MonitorStreamPlugin
from .power import PowerPlugin
from .studio_mic import StudioMicPlugin
from .telemetry_hud import TelemetryHudPlugin
from .virtual_cam import VirtualCamPlugin
from .volume import VolumePlugin

log = logging.getLogger("southbridge.plugins")

PLUGIN_CLASSES: dict[str, type[Plugin]] = {
    "biometric": BiometricPlugin,
    "air_mouse": AirMousePlugin,
    "virtual_cam": VirtualCamPlugin,
    "studio_mic": StudioMicPlugin,
    "macro_deck": MacroDeckPlugin,
    "telemetry_hud": TelemetryHudPlugin,
    "monitor_stream": MonitorStreamPlugin,
    "clipboard_sync": ClipboardSyncPlugin,
    "file_transfer": FileTransferPlugin,
    "power": PowerPlugin,
    "keyboard": KeyboardPlugin,
    "volume": VolumePlugin,
}


class PluginRegistry:
    def __init__(self, config: Config) -> None:
        self._config = config
        self.plugins: dict[str, Plugin] = {}
        for name, cls in PLUGIN_CLASSES.items():
            self.plugins[name] = cls(enabled=config.plugins.get(name, False))
        monitor = self.plugins.get("monitor_stream")
        if monitor is not None:
            monitor.bind_config(config)
        power = self.plugins.get("power")
        if power is not None:
            power.bind_config(config)

    def start(self) -> None:
        for plugin in self.plugins.values():
            if plugin.enabled:
                plugin.start()

    def stop(self) -> None:
        for plugin in self.plugins.values():
            plugin.stop()

    def set_enabled(self, name: str, enabled: bool) -> None:
        plugin = self.plugins.get(name)
        if plugin is None:
            raise KeyError(name)
        plugin.set_enabled(enabled)
        self._config.plugins[name] = enabled
        self._config.save()
        if enabled:
            plugin.start()
        else:
            plugin.stop()
        log.info("plugin %s -> %s", name, "on" if enabled else "off")

    def dispatch(self, frame: Frame, addr=None) -> None:
        for plugin in self.plugins.values():
            if not plugin.enabled:
                continue
            if frame.channel in plugin.channels or frame.msg_type in getattr(plugin, "msg_types", ()):
                try:
                    plugin.handle_frame(frame, addr)
                    plugin.frames_handled += 1
                except Exception:
                    log.exception(
                        "plugin %s failed handling frame 0x%02x", plugin.name, frame.msg_type
                    )

    def dispatch_tunnel(self, kind: str, payload: bytes) -> None:
        for plugin in self.plugins.values():
            if plugin.enabled:
                plugin.handle_tunnel(kind, payload)

    def tick(self, now: float) -> None:
        for plugin in self.plugins.values():
            if plugin.enabled:
                plugin.tick(now)

    def status(self) -> dict[str, dict]:
        return {
            name: {"enabled": p.enabled, "frames": p.frames_handled}
            for name, p in self.plugins.items()
        }
