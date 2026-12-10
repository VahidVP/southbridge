from __future__ import annotations

import logging

from ..platform_io.audio_sink import AudioSink
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.studio_mic")


class StudioMicPlugin(Plugin):
    name = "studio_mic"
    channels = (int(Channel.AUDIO),)
    msg_types = (int(MsgType.AUDIO_PCM),)
    sample_rate = 48000
    channels_n = 1

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._sink = AudioSink(sample_rate=self.sample_rate, channels=self.channels_n)
        self.bytes_in = 0

    def start(self) -> None:
        self._sink.open()

    def stop(self) -> None:
        self._sink.close()

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.AUDIO_PCM):
            self._sink.write(frame.payload)
            self.bytes_in += len(frame.payload)

    def handle_tunnel(self, kind: str, payload: bytes) -> None:
        if kind == "audio":
            self._sink.write(payload)
            self.bytes_in += len(payload)
            self.frames_handled += 1
