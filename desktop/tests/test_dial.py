from __future__ import annotations

import asyncio
import json

from southbridged.config import Config
from southbridged.daemon import SouthbridgeDaemon
from southbridged.protocol import Channel, Frame, MsgType, StreamDecoder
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


def _config(tmp_path, monkeypatch) -> Config:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    config = Config()
    # Fixed port: these tests never bind it, and apply_link must not see a
    # port change (that would rebind and collide with a running daemon).
    config.tcp_port = 8710
    return config


async def test_dial_reaches_phone_and_short_circuits_when_connected(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path, monkeypatch)
    control = ControlServer(config, BiometricService(config))
    welcomed = asyncio.Event()

    async def phone(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        hello = {
            "device_id": "phone-dial",
            "name": "DialPhone",
            "caps": [],
            "proto": 1,
            "client_random": (bytes([7]) * 32).hex(),
            "pair_code": "",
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
        welcomed.set()
        try:
            while await reader.read(65536):
                pass
        finally:
            writer.close()

    server = await asyncio.start_server(phone, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    message = await control.dial("127.0.0.1", port, timeout=5.0)
    assert message.startswith("Connected to DialPhone")
    assert "phone-dial" in control.sessions
    assert await asyncio.wait_for(welcomed.wait(), timeout=5.0)

    again = await control.dial("127.0.0.1", port, timeout=5.0)
    assert again.startswith("Already connected")

    # Close the session first: wait_closed() (3.12) also waits for the phone
    # handler task, and that handler only exits when the session socket drops.
    await control.stop()
    server.close()
    await server.wait_closed()


async def test_dial_unreachable_address(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path, monkeypatch)
    control = ControlServer(config, BiometricService(config))
    probe = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = probe.sockets[0].getsockname()[1]
    probe.close()
    await probe.wait_closed()

    message = await control.dial("127.0.0.1", port, timeout=3.0)
    assert message.startswith("error:")
    assert "could not reach" in message


async def test_dial_rejects_empty_address(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path, monkeypatch)
    control = ControlServer(config, BiometricService(config))
    assert (await control.dial("  ", 8710)).startswith("error:")


async def test_apply_link_routes_foreign_address_to_dial(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path, monkeypatch)
    daemon = SouthbridgeDaemon(config)
    calls: list[tuple[str, int]] = []

    async def fake_dial(host: str, port: int, timeout: float = 8.0) -> str:
        calls.append((host, port))
        return f"Connected to FakePhone · {host}:{port}"

    monkeypatch.setattr(daemon.control, "dial", fake_dial)
    monkeypatch.setattr(daemon.discovery, "stop", lambda: None)
    monkeypatch.setattr(daemon.discovery, "start", lambda: None)

    message = await daemon.apply_link("198.51.100.9", 8710)
    assert calls == [("198.51.100.9", 8710)]
    assert message.startswith("Connected to FakePhone")

    # A local address keeps the old link-address behaviour (no dial).
    local = daemon.link_ip()
    result = await daemon.apply_link(local, 8710)
    assert calls == [("198.51.100.9", 8710)]
    assert "Link address" in result


async def test_apply_link_dials_even_when_override_equals_phone_ip(tmp_path, monkeypatch) -> None:
    # A stale override (saved when the PC had a different IP) that happens to
    # equal the phone's address must not swallow the dial as "unchanged".
    config = _config(tmp_path, monkeypatch)
    config.link_ip = "198.51.100.9"
    daemon = SouthbridgeDaemon(config)
    calls: list[tuple[str, int]] = []

    async def fake_dial(host: str, port: int, timeout: float = 8.0) -> str:
        calls.append((host, port))
        return f"Connected to FakePhone · {host}:{port}"

    monkeypatch.setattr(daemon.control, "dial", fake_dial)
    monkeypatch.setattr(daemon.discovery, "stop", lambda: None)
    monkeypatch.setattr(daemon.discovery, "start", lambda: None)

    message = await daemon.apply_link("198.51.100.9", 8710)
    assert calls == [("198.51.100.9", 8710)]
    assert message.startswith("Connected to FakePhone")


def test_link_ip_ignores_stale_foreign_override(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path, monkeypatch)
    config.link_ip = "198.51.100.9"
    daemon = SouthbridgeDaemon(config)
    assert daemon.link_ip() != "198.51.100.9"
