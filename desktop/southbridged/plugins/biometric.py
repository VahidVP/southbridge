from __future__ import annotations

import logging

from ..protocol import BioStatus, Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.biometric")


class BiometricPlugin(Plugin):
    name = "biometric"
    channels = (int(Channel.BIOMETRIC),)
    msg_types = (
        int(MsgType.BIOMETRIC_CHALLENGE),
        int(MsgType.BIOMETRIC_RESPONSE),
        int(MsgType.BIOMETRIC_RESULT),
    )
    last_status: str = "idle"
    last_device: str = ""

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.BIOMETRIC_RESULT):
            status = BioStatus(frame.payload[0]) if frame.payload else BioStatus.FAIL
            self.last_status = status.name.lower()
            log.info("biometric result: %s", self.last_status)

    def request(self, control, device_id: str | None = None) -> str:
        session = control.get(device_id) if device_id else control.primary()
        if session is None:
            return "no-session"
        self.last_device = session.device_id
        self.last_status = "pending"
        return "pending"
