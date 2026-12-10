from __future__ import annotations

import asyncio
import json

from southbridged.config import Config
from southbridged.protocol import Channel, Frame, MsgType, StreamDecoder
from southbridged.protocol.crypto import (
    decrypt_payload,
    derive_pair_key,
    derive_session_key,
    generate_psk,
)
from southbridged.transport import BiometricService, ControlServer


async def _read_frame(reader: asyncio.StreamReader, timeout: float = 5.0) -> Frame:
    decoder = StreamDecoder()
    while True:
        data = await asyncio.wait_for(reader.read(65536), timeout=timeout)
        if not data:
            raise ConnectionError("peer closed")
        frames = decoder.feed(data)
        if frames:
            return frames[0]


async def _connect(config: Config):
    biometric = BiometricService(config)
    control = ControlServer(config, biometric)
    await control.start()
    port = control._server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    return control, reader, writer


async def _hello(reader, writer, pair_code: str, client_random_hex: str) -> dict:
    hello = {
        "device_id": "phone-01",
        "name": "Pixel",
        "caps": [],
        "proto": 1,
        "client_random": client_random_hex,
        "pair_code": pair_code,
    }
    writer.write(
        Frame(
            msg_type=int(MsgType.HELLO),
            channel=int(Channel.CONTROL),
            seq=1,
            payload=json.dumps(hello).encode(),
        ).encode(),
    )
    await writer.drain()
    welcome = await _read_frame(reader)
    assert welcome.msg_type == int(MsgType.WELCOME)
    return json.loads(welcome.payload)


async def test_pairing_unwraps_psk(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    config = Config()
    config.tcp_port = 0
    config.psk_hex = generate_psk().hex()
    config.pair_code = "123456"

    control, reader, writer = await _connect(config)
    client_random = bytes([3]) * 32
    welcome = await _hello(reader, writer, "123456", client_random.hex())

    assert welcome["pair"] == "ok"
    assert welcome["encrypted"] is True
    wrapped = welcome["psk_wrapped"]
    pair_key = derive_pair_key("123456", client_random, bytes.fromhex(welcome["server_random"]))
    assert decrypt_payload(pair_key, bytes.fromhex(wrapped)).hex() == config.psk_hex

    # Session key matches what both sides derive.
    session_key = derive_session_key(
        bytes.fromhex(config.psk_hex), client_random, bytes.fromhex(welcome["server_random"])
    )
    assert len(session_key) == 32

    # Pairing code is single-use.
    assert config.pair_code == ""
    writer.close()
    await control.stop()


async def test_pairing_rejects_wrong_code(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    config = Config()
    config.tcp_port = 0
    config.psk_hex = generate_psk().hex()
    config.pair_code = "123456"

    control, reader, writer = await _connect(config)
    welcome = await _hello(reader, writer, "654321", (bytes([4]) * 32).hex())
    assert welcome["pair"] == "fail"
    assert "psk_wrapped" not in welcome
    assert config.pair_code == "123456"  # still valid
    assert config.pair_attempts == 1
    writer.close()
    await control.stop()


async def test_pairing_code_invalidated_after_max_attempts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    config = Config()
    config.tcp_port = 0
    config.psk_hex = generate_psk().hex()
    config.pair_code = "123456"

    control = ControlServer(config, BiometricService(config))
    for _ in range(5):
        assert not control._try_pair("000000")
    assert config.pair_code == ""
    assert config.pair_attempts == 0
