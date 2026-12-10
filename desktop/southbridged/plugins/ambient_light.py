from __future__ import annotations

import logging
import struct

from ..platform_io.backlight import BacklightController
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.ambient_light")


class AmbientLightPlugin(Plugin):
    name = "ambient_light"
    channels = (int(Channel.AMBIENT),)
    msg_types = (int(MsgType.LIGHT_LUX),)
    min_lux = 0.0
    max_lux = 500.0

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._ctl = BacklightController()
        self.last_lux: float | None = None

    def start(self) -> None:
        self._ctl.open()

    def stop(self) -> None:
        self._ctl.close()

    def _apply(self, lux: float) -> None:
        self.last_lux = lux
        span = max(self.max_lux - self.min_lux, 1.0)
        norm = (lux - self.min_lux) / span
        percent = int(max(0.0, min(1.0, norm)) * 100)
        log.info("ambient light: %.1f lux -> %d%% brightness", lux, percent)
        self._ctl.set_brightness(percent)

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.LIGHT_LUX) and len(frame.payload) >= 4:
            (lux,) = struct.unpack_from("<f", frame.payload, 0)
            self._apply(lux)

    def handle_tunnel(self, kind: str, payload: bytes) -> None:
        if kind == "ambient" and len(payload) >= 4:
            (lux,) = struct.unpack_from("<f", payload, 0)
            self._apply(lux)
