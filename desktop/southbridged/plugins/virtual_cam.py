from __future__ import annotations

import logging

from ..platform_io.camera_sink import CameraSink
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.virtual_cam")


class VirtualCamPlugin(Plugin):
    name = "virtual_cam"
    channels = (int(Channel.VIDEO),)
    msg_types = (int(MsgType.VIDEO_FRAME),)

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._sink = CameraSink()
        self.bytes_in = 0
        self.frames_completed = 0
        self.invalid_fragments = 0
        self.fragments: dict[int, dict] = {}

    def start(self) -> None:
        self._sink.open()

    def stop(self) -> None:
        self._sink.close()
        self.fragments.clear()

    def handle_frame(self, frame: Frame, addr=None) -> None:
        payload = frame.payload
        if frame.msg_type == int(MsgType.VIDEO_FRAME) and frame.channel == int(Channel.VIDEO):
            if len(payload) >= 8 and payload[0] == 1:
                frag_id = int.from_bytes(payload[1:5], "little")
                frag_idx = int.from_bytes(payload[5:7], "little")
                total = payload[7]
                chunk = payload[8:]
                if total == 0 or frag_idx >= total:
                    self.invalid_fragments += 1
                    if self.invalid_fragments <= 3:
                        log.warning("invalid video fragment index=%d total=%d", frag_idx, total)
                    return
                entry = self.fragments.setdefault(frag_id, {"total": total, "chunks": {}})
                if entry["total"] != total:
                    entry = {"total": total, "chunks": {}}
                    self.fragments[frag_id] = entry
                entry["chunks"][frag_idx] = chunk
                while len(self.fragments) > 32:
                    self.fragments.pop(next(iter(self.fragments)))
                if len(entry["chunks"]) == total:
                    frame = b"".join(entry["chunks"][i] for i in range(total))
                    self.frames_completed += 1
                    if self.frames_completed <= 4:
                        log.info(
                            "assembled H.264 unit %d: %d bytes, %d fragments, NAL types=%s",
                            self.frames_completed,
                            len(frame),
                            total,
                            _nal_types(frame),
                        )
                    self._sink.write(frame)
                    self.bytes_in += len(frame)
                    self.fragments.pop(frag_id, None)
            else:
                self.frames_completed += 1
                if self.frames_completed <= 4 or self.frames_completed % 150 == 0:
                    log.info(
                        "virtual cam video unit %d: %d bytes, NAL types=%s",
                        self.frames_completed,
                        len(payload),
                        _nal_types(payload),
                    )
                self._sink.write(payload)
                self.bytes_in += len(payload)


def _nal_types(data: bytes) -> list[int]:
    types: list[int] = []
    offset = 0
    while offset < len(data):
        prefix = 0
        if data[offset:offset + 4] == b"\x00\x00\x00\x01":
            prefix = 4
        elif data[offset:offset + 3] == b"\x00\x00\x01":
            prefix = 3
        if prefix:
            nal = offset + prefix
            if nal < len(data):
                types.append(data[nal] & 0x1F)
            offset = nal + 1
        else:
            offset += 1
    return types
