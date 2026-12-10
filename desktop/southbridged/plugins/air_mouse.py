from __future__ import annotations

import logging
import struct

from ..platform_io.mouse import RelativeMouse, press
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.air_mouse")


class AirMousePlugin(Plugin):
    """Cursor control driven by the phone touchpad: move, click, scroll.

    Phone-motion (IMU) cursor control is intentionally not implemented. A phone
    lying flat on a table only reports rotation, not the translation of it being
    pushed around, and integrating the accelerometer for position drifts within a
    stroke, so there is no usable "slide the phone like a mouse" signal to read.
    """

    name = "air_mouse"
    channels = (int(Channel.MOTION),)
    msg_types = (int(MsgType.POINTER_DELTA),)

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._mouse = RelativeMouse()
        self._held = 0

    def start(self) -> None:
        self._mouse.open()

    def stop(self) -> None:
        self._release_held()
        self._mouse.close()

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type != int(MsgType.POINTER_DELTA) or len(frame.payload) < 9:
            return
        dx, dy = struct.unpack_from("<ff", frame.payload, 0)
        buttons = frame.payload[8]
        scroll = struct.unpack_from("<f", frame.payload, 9)[0] if len(frame.payload) >= 13 else 0.0
        self._mouse.move(dx, dy)
        # The byte is the state the phone wants held, not an event: press and
        # release on the edges so a held button drags while the pad keeps
        # moving, and a stream of deltas while held never re-clicks.
        wanted = buttons & 0x03
        for bit, index in ((0x01, 0), (0x02, 1)):
            if wanted & bit and not self._held & bit:
                log.info("air: press button=%d", index)
                press(index, True)
            elif self._held & bit and not wanted & bit:
                log.info("air: release button=%d", index)
                press(index, False)
        self._held = wanted
        if scroll:
            log.info("air: scroll %.3f", scroll)
            self._mouse.scroll(scroll)

    def _release_held(self) -> None:
        for bit, index in ((0x01, 0), (0x02, 1)):
            if self._held & bit:
                press(index, False)
        self._held = 0

    def tick(self, now: float) -> None:
        pass
