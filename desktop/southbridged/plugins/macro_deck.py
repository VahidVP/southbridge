from __future__ import annotations

import logging
import struct

from ..platform_io.keys import KeyInjector
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.macro_deck")

DEFAULT_BINDINGS: dict[int, list[str]] = {
    1: ["ctrl", "shift", "esc"],
    2: ["alt", "tab"],
    3: ["ctrl", "c"],
    4: ["ctrl", "v"],
}


class MacroDeckPlugin(Plugin):
    name = "macro_deck"
    channels = (int(Channel.MACRO),)
    msg_types = (int(MsgType.MACRO_EVENT),)

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._injector = KeyInjector()
        self.bindings = dict(DEFAULT_BINDINGS)

    def start(self) -> None:
        self._injector.open()

    def stop(self) -> None:
        self._injector.close()

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.MACRO_EVENT) and len(frame.payload) >= 5:
            macro_id, pressed = struct.unpack_from("<IB", frame.payload, 0)
            if pressed:
                keys = self.bindings.get(macro_id)
                if keys:
                    self._injector.hotkey(keys)
                    log.info("macro %d -> %s", macro_id, "+".join(keys))

    def handle_tunnel(self, kind: str, payload: bytes) -> None:
        if kind == "macro" and len(payload) >= 5:
            macro_id, pressed = struct.unpack_from("<IB", payload, 0)
            if pressed:
                keys = self.bindings.get(macro_id)
                if keys:
                    self._injector.hotkey(keys)
