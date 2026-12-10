from __future__ import annotations

import asyncio
import json

from cryptography.hazmat.primitives.asymmetric import ec

from southbridged.config import Config
from southbridged.protocol import Channel, Flags, Frame, MsgType, StreamDecoder
from southbridged.protocol.crypto import (
    decrypt_payload,
    derive_session_key,
    generate_psk,
    sign_nonce,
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


async def test_full_handshake_and_biometric_roundtrip(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    config = Config()
    config.tcp_port = 0
    config.udp_port = 0
    config.psk_hex = generate_psk().hex()

    priv = ec.derive_private_key(123456789, ec.SECP256R1())
    pub = priv.public_key().public_numbers()
    pub_hex = "04" + format(pub.x, "064x") + format(pub.y, "064x")

    biometric = BiometricService(config)
    control = ControlServer(config, biometric)
    control._config.tcp_port = 0
    await control.start()
    assert control._server is not None
    port = control._server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    client_random_hex = (bytes([7]) * 32).hex()
    hello = {
        "device_id": "phone-01",
        "name": "Pixel",
        "caps": ["imu", "biometric"],
        "proto": 1,
        "client_random": client_random_hex,
        "pubkey_hex": pub_hex,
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

    welcome_frame = await _read_frame(reader)
    assert welcome_frame.msg_type == int(MsgType.WELCOME)
    welcome = json.loads(welcome_frame.payload)
    assert welcome["udp_port"] == config.udp_port
    assert welcome["encrypted"] is True
    assert len(bytes.fromhex(welcome["server_random"])) == 32
    assert "phone-01" in config.peers

    session_key = derive_session_key(
        bytes.fromhex(config.psk_hex),
        bytes.fromhex(client_random_hex),
        bytes.fromhex(welcome["server_random"]),
    )

    auth_task = asyncio.create_task(biometric.request_auth(control.sessions["phone-01"], timeout=5.0))
    challenge = await _read_frame(reader)
    assert challenge.msg_type == int(MsgType.BIOMETRIC_CHALLENGE)
    assert challenge.channel == int(Channel.BIOMETRIC)
    assert challenge.flags & Flags.ENCRYPTED
    nonce = decrypt_payload(session_key, challenge.payload)
    assert len(nonce) == 32

    sig = sign_nonce(priv, nonce)
    writer.write(
        Frame(
            msg_type=int(MsgType.BIOMETRIC_RESPONSE),
            channel=int(Channel.BIOMETRIC),
            flags=Flags.NONE,
            seq=2,
            payload=sig,
        ).encode(),
    )
    await writer.drain()

    status = await auth_task
    assert int(status) == 0

    result = await _read_frame(reader)
    assert result.msg_type == int(MsgType.BIOMETRIC_RESULT)
    assert result.flags & Flags.ENCRYPTED
    assert decrypt_payload(session_key, result.payload)[0] == 0

    writer.close()
    await control.stop()


async def test_biometric_rejects_wrong_device_key(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    config = Config()
    config.tcp_port = 0

    priv = ec.derive_private_key(987654321, ec.SECP256R1())
    wrong = ec.derive_private_key(111111, ec.SECP256R1())
    pub = priv.public_key().public_numbers()
    config.peers["phone-01"] = {"pubkey_hex": "04" + format(pub.x, "064x") + format(pub.y, "064x")}

    biometric = BiometricService(config)
    control = ControlServer(config, biometric)
    await control.start()
    port = control._server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    hello = {"device_id": "phone-01", "name": "P", "caps": [], "client_random": (b"\x01" * 32).hex()}
    writer.write(
        Frame(msg_type=int(MsgType.HELLO), channel=0, seq=1, payload=json.dumps(hello).encode()).encode()
    )
    await writer.drain()
    welcome = await _read_frame(reader)
    assert welcome.msg_type == int(MsgType.WELCOME)

    auth_task = asyncio.create_task(biometric.request_auth(control.sessions["phone-01"], timeout=5.0))
    challenge = await _read_frame(reader)
    sig = sign_nonce(wrong, challenge.payload)
    writer.write(
        Frame(
            msg_type=int(MsgType.BIOMETRIC_RESPONSE),
            channel=int(Channel.BIOMETRIC),
            seq=2,
            payload=sig,
        ).encode(),
    )
    await writer.drain()
    status = await auth_task
    assert int(status) == 1
    result = await _read_frame(reader)
    assert result.payload[0] == 1

    writer.close()
    await control.stop()
