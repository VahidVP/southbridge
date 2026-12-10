from __future__ import annotations

import json
from pathlib import Path

from southbridged.protocol import Flags, Frame, MsgType, decode_frame

VECTORS_PATH = Path(__file__).resolve().parents[2] / "protocol" / "test_vectors.json"


def _vectors() -> dict:
    return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


def test_known_frame_hex_matches_spec() -> None:
    vec = _vectors()["frame_hello"]
    frame = Frame(
        msg_type=int(MsgType.HELLO),
        channel=vec["channel"],
        flags=Flags(vec["flags"]),
        seq=vec["seq"],
        ts_ns=vec["ts_ns"],
        payload=bytes.fromhex(vec["payload_hex"]),
    )
    assert frame.encode().hex() == vec["frame_hex"]


def test_decode_roundtrip() -> None:
    for key in ("frame_hello", "frame_imu"):
        vec = _vectors()[key]
        frame = decode_frame(bytes.fromhex(vec["frame_hex"]))
        assert frame.msg_type == vec["msg_type"]
        assert frame.channel == vec["channel"]
        assert frame.flags == Flags(vec["flags"])
        assert frame.seq == vec["seq"]
        assert frame.ts_ns == vec["ts_ns"]
        assert frame.payload.hex() == vec["payload_hex"]


def test_header_size_is_24() -> None:
    from southbridged.protocol import HEADER_SIZE

    assert HEADER_SIZE == 24


def test_stream_decoder_handles_partial_reads() -> None:
    from southbridged.protocol import StreamDecoder

    a = Frame(msg_type=int(MsgType.HEARTBEAT), channel=0, seq=1, ts_ns=1, payload=b"abc").encode()
    b = Frame(msg_type=int(MsgType.TEXT), channel=0, seq=2, ts_ns=2, payload=b"hello world").encode()
    dec = StreamDecoder()
    assert dec.feed(a[:10]) == []
    assert dec.feed(a[10:]) == [decode_frame(a)]
    assert dec.feed(b + a[:5]) == [decode_frame(b)]
    assert dec.feed(a[5:]) == [decode_frame(a)]


def test_rejects_bad_magic() -> None:
    from southbridged.protocol import ProtocolError

    raw = bytearray(bytes.fromhex(_vectors()["frame_hello"]["frame_hex"]))
    raw[0] = 0x00
    try:
        decode_frame(bytes(raw))
    except ProtocolError:
        pass
    else:
        raise AssertionError("bad magic accepted")
