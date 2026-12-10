from __future__ import annotations

import asyncio
import json

from cryptography.hazmat.primitives.asymmetric import ec

from southbridged.config import Config
from southbridged.discovery import build_txt, parse_txt
from southbridged.plugins import PluginRegistry
from southbridged.protocol import Flags, Frame, MsgType
from southbridged.protocol.crypto import sign_nonce
from southbridged.transport import BiometricService, PeerSession, send_control


class FakeWriter:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        pass

    def get_extra_info(self, *_):
        return ("127.0.0.1", 1)

    def close(self) -> None:
        pass


def test_build_and_parse_txt() -> None:
    cfg = Config()
    cfg.psk_hex = "00" * 32
    cfg.udp_port = 9999
    props = build_txt(cfg, ["air_mouse", "biometric"])
    assert props["ver"] == "1"
    assert props["udp"] == "9999"
    assert props["psk"] == "1"
    assert props["caps"] == "air_mouse,biometric"
    roundtrip = parse_txt({k.encode(): v.encode() for k, v in props.items()})
    assert roundtrip == props


def test_registry_toggle_persists(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    cfg = Config()
    cfg.save()
    reg = PluginRegistry(cfg)
    reg.set_enabled("virtual_cam", True)
    assert reg.plugins["virtual_cam"].enabled
    assert json.loads(cfg.path.read_text())["plugins"]["virtual_cam"] is True
    reg.set_enabled("virtual_cam", False)
    assert not reg.plugins["virtual_cam"].enabled


def test_registry_dispatch_routes_by_channel() -> None:
    cfg = Config()
    cfg.plugins["air_mouse"] = True
    reg = PluginRegistry(cfg)
    plugin = reg.plugins["air_mouse"]
    before = plugin.frames_handled
    frame = Frame(
        msg_type=int(MsgType.POINTER_DELTA),
        channel=0x0010,
        payload=b"\x00\x00\x80\x3f\x00\x00\x00\x00\x00",
    )
    reg.dispatch(frame)
    assert plugin.frames_handled == before + 1


async def test_biometric_service_happy_path() -> None:
    cfg = Config()
    priv_int = int("4a3f19c8e2b7d6051f8a90c4e5d7b2a1908f7e6d5c4b3a291807060504030211", 16)
    priv = ec.derive_private_key(priv_int, ec.SECP256R1())
    pub = priv.public_key().public_numbers()
    pub_hex = "04" + format(pub.x, "064x") + format(pub.y, "064x")
    cfg.peers["phone-01"] = {"pubkey_hex": pub_hex}
    svc = BiometricService(cfg)
    writer = FakeWriter()
    session = PeerSession(device_id="phone-01", name="Pixel", writer=writer)

    import asyncio

    task = asyncio.create_task(svc.request_auth(session, timeout=5.0))
    await asyncio.sleep(0.05)
    from southbridged.protocol import StreamDecoder

    frames = StreamDecoder().feed(bytes(writer.data))
    assert frames and frames[0].msg_type == int(MsgType.BIOMETRIC_CHALLENGE)
    nonce = frames[0].payload
    sig = sign_nonce(priv, nonce)
    status = svc.resolve("phone-01", sig)
    result = await task
    assert int(status) == 0
    assert int(result) == 0


async def test_biometric_rejects_bad_signature() -> None:
    cfg = Config()
    priv = ec.derive_private_key(123456, ec.SECP256R1())
    other = ec.derive_private_key(654321, ec.SECP256R1())
    pub = priv.public_key().public_numbers()
    cfg.peers["phone-01"] = {"pubkey_hex": "04" + format(pub.x, "064x") + format(pub.y, "064x")}
    svc = BiometricService(cfg)
    writer = FakeWriter()
    session = PeerSession(device_id="phone-01", name="Pixel", writer=writer)
    import asyncio

    task = asyncio.create_task(svc.request_auth(session, timeout=5.0))
    await asyncio.sleep(0.05)
    from southbridged.protocol import StreamDecoder

    frames = StreamDecoder().feed(bytes(writer.data))
    sig = sign_nonce(other, frames[0].payload)
    status = svc.resolve("phone-01", sig)
    result = await task
    assert int(status) == 1
    assert int(result) == 1


async def test_biometric_accepts_der_stored_pubkey() -> None:
    from cryptography.hazmat.primitives import serialization

    from southbridged.protocol import StreamDecoder

    cfg = Config()
    priv = ec.derive_private_key(987654321, ec.SECP256R1())
    der = priv.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    cfg.peers["phone-01"] = {"pubkey_hex": der.hex()}
    svc = BiometricService(cfg)
    writer = FakeWriter()
    session = PeerSession(device_id="phone-01", name="Pixel", writer=writer)

    task = asyncio.create_task(svc.request_auth(session, timeout=5.0))
    await asyncio.sleep(0.05)
    frames = StreamDecoder().feed(bytes(writer.data))
    status = svc.resolve("phone-01", sign_nonce(priv, frames[0].payload))
    assert int(await task) == 0
    assert int(status) == 0


async def test_biometric_status_reply_without_signature() -> None:
    from southbridged.protocol import BioStatus, StreamDecoder

    cfg = Config()
    cfg.peers["phone-01"] = {"pubkey_hex": "04" + "11" * 64}
    svc = BiometricService(cfg)
    writer = FakeWriter()
    session = PeerSession(device_id="phone-01", name="Pixel", writer=writer)

    task = asyncio.create_task(svc.request_auth(session, timeout=5.0))
    await asyncio.sleep(0.05)
    assert StreamDecoder().feed(bytes(writer.data))
    status = svc.resolve("phone-01", bytes([int(BioStatus.UNAVAILABLE)]))
    assert status == BioStatus.UNAVAILABLE
    assert await task == BioStatus.UNAVAILABLE


async def test_biometric_empty_answer_fails_without_raising() -> None:
    cfg = Config()
    cfg.peers["phone-01"] = {"pubkey_hex": "04" + "11" * 64}
    svc = BiometricService(cfg)
    writer = FakeWriter()
    session = PeerSession(device_id="phone-01", name="Pixel", writer=writer)

    task = asyncio.create_task(svc.request_auth(session, timeout=5.0))
    await asyncio.sleep(0.05)
    status = svc.resolve("phone-01", b"")
    assert int(status) == 1
    assert int(await task) == 1


async def test_send_control_encrypts_when_session_key_present() -> None:
    from southbridged.protocol import HEADER_SIZE

    writer = FakeWriter()
    session = PeerSession(device_id="d", name="n", writer=writer, session_key=b"k" * 32, send_counter=0)
    await send_control(
        session,
        Frame(msg_type=int(MsgType.CONFIG), channel=0, flags=Flags.NONE, seq=1, payload=b"hello"),
    )
    from southbridged.protocol import decode_frame

    frame = decode_frame(bytes(writer.data))
    assert frame.flags & Flags.ENCRYPTED
    assert frame.payload != b"hello"
    assert len(writer.data) > HEADER_SIZE
