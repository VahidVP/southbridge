from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field

from .messages import PROTO_VERSION, Flags, MsgType

MAGIC = b"SB"
HEADER_STRUCT = struct.Struct("<2sBBHHIQI")
HEADER_SIZE = HEADER_STRUCT.size
MAX_PAYLOAD = 16 * 1024 * 1024
UDP_SAFE_PAYLOAD = 1400


class ProtocolError(ValueError):
    pass


def now_ns() -> int:
    return time.time_ns()


@dataclass(slots=True)
class Frame:
    msg_type: int
    channel: int = 0
    flags: Flags = Flags.NONE
    seq: int = 0
    ts_ns: int = field(default_factory=now_ns)
    payload: bytes = b""

    def encode(self) -> bytes:
        if len(self.payload) > MAX_PAYLOAD:
            raise ProtocolError(f"payload too large: {len(self.payload)}")
        header = HEADER_STRUCT.pack(
            MAGIC,
            PROTO_VERSION,
            int(self.msg_type) & 0xFF,
            int(self.channel) & 0xFFFF,
            int(self.flags) & 0xFFFF,
            self.seq & 0xFFFFFFFF,
            self.ts_ns & 0xFFFFFFFFFFFFFFFF,
            len(self.payload),
        )
        return header + self.payload


def decode_header(data: bytes | memoryview) -> tuple[int, int, Flags, int, int, int]:
    if len(data) < HEADER_SIZE:
        raise ProtocolError(f"short header: {len(data)} < {HEADER_SIZE}")
    magic, version, msg_type, channel, flags, seq, ts_ns, payload_len = HEADER_STRUCT.unpack(
        bytes(data[:HEADER_SIZE])
    )
    if magic != MAGIC:
        raise ProtocolError(f"bad magic: {magic!r}")
    if version != PROTO_VERSION:
        raise ProtocolError(f"unsupported version: {version}")
    if payload_len > MAX_PAYLOAD:
        raise ProtocolError(f"payload_len out of range: {payload_len}")
    return msg_type, channel, Flags(flags), seq, ts_ns, payload_len


def decode_frame(data: bytes) -> Frame:
    msg_type, channel, flags, seq, ts_ns, payload_len = decode_header(data)
    body = data[HEADER_SIZE:]
    if len(body) != payload_len:
        raise ProtocolError(f"payload length mismatch: {len(body)} != {payload_len}")
    if msg_type not in set(MsgType):
        raise ProtocolError(f"unknown msg_type: 0x{msg_type:02x}")
    return Frame(
        msg_type=msg_type,
        channel=channel,
        flags=flags,
        seq=seq,
        ts_ns=ts_ns,
        payload=body,
    )


class StreamDecoder:
    """Accumulates TCP bytes and yields complete frames."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buf.extend(data)
        frames: list[Frame] = []
        while True:
            if len(self._buf) < HEADER_SIZE:
                break
            *_, payload_len = decode_header(self._buf)
            total = HEADER_SIZE + payload_len
            if len(self._buf) < total:
                break
            chunk = bytes(self._buf[:total])
            del self._buf[:total]
            frames.append(decode_frame(chunk))
        if len(self._buf) > HEADER_SIZE + MAX_PAYLOAD:
            raise ProtocolError("receive buffer overflow")
        return frames

    @property
    def pending(self) -> int:
        return len(self._buf)
