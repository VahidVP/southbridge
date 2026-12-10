from __future__ import annotations

import asyncio
import json

from southbridged.config import Config
from southbridged.discovery.mdns import (
    _is_usable_lan_ipv4,
    _is_usb_tether_adapter,
    _is_vpn_or_virtual_adapter,
    build_txt,
    encode_nics_txt,
    get_local_adapters,
    parse_nics_txt,
)
from southbridged.protocol import Channel, Frame, MsgType, StreamDecoder
from southbridged.transport import BiometricService, ControlServer


def test_filters_vpn_cgnat_apipa_and_usb_tether(monkeypatch) -> None:
    fake_rows = [
        {
            "name": "ExpressVPN",
            "description": "ExpressVPN Tunnel #3",
            "ip": "100.64.0.6",
            "prefix": 32,
            "gateway": "0.0.0.0",
            "if_type": 53,
        },
        {
            "name": "ZeroTier One [38a36f81638ad63c]",
            "description": "ZeroTier Virtual Port",
            "ip": "10.121.20.202",
            "prefix": 24,
            "gateway": "25.255.255.254",
            "if_type": 6,
        },
        {
            "name": "Ethernet",
            "description": "TAP-Windows Adapter V9",
            "ip": "169.254.29.159",
            "prefix": 16,
            "gateway": "",
            "if_type": 6,
        },
        {
            "name": "Ethernet 3",
            "description": "SAMSUNG Mobile USB Remote NDIS Network Device #2",
            "ip": "192.168.33.220",
            "prefix": 24,
            "gateway": "192.168.33.79",
            "if_type": 6,
        },
        {
            "name": "Fiber",
            "description": "Realtek PCIe GbE Family Controller",
            "ip": "192.168.100.21",
            "prefix": 24,
            "gateway": "192.168.100.1",
            "if_type": 6,
        },
        {
            "name": "Wi-Fi",
            "description": "Intel(R) Wi-Fi 6 AX201",
            "ip": "192.168.1.50",
            "prefix": 24,
            "gateway": "",
            "if_type": 71,
        },
    ]
    monkeypatch.setattr("southbridged.discovery.mdns.os.name", "nt")
    monkeypatch.setattr("southbridged.discovery.mdns._windows_adapters", lambda: fake_rows)

    lan_only = get_local_adapters()
    assert [(a["name"], a["ip"]) for a in lan_only] == [
        ("Fiber", "192.168.100.21"),
        ("Wi-Fi", "192.168.1.50"),
    ]

    with_usb = get_local_adapters(include_usb_tether=True)
    assert [a["ip"] for a in with_usb] == ["192.168.100.21", "192.168.1.50", "192.168.33.220"]
    assert with_usb[-1]["is_usb_tether"] is True


def test_virtual_and_ip_predicates() -> None:
    assert _is_vpn_or_virtual_adapter("Ethernet", "TAP-Windows Adapter V9", 6)
    assert _is_vpn_or_virtual_adapter("wg0", "WireGuard Tunnel", 53)
    assert not _is_vpn_or_virtual_adapter("Fiber", "Realtek PCIe GbE Family Controller", 6)
    assert _is_usb_tether_adapter("Ethernet 3", "SAMSUNG Mobile USB Remote NDIS Network Device #2")
    assert not _is_usb_tether_adapter("Adsl", "USB to Ethernet Adapter")
    assert not _is_usable_lan_ipv4("100.64.0.6", 24)
    assert not _is_usable_lan_ipv4("192.168.100.21", 32)
    assert not _is_usable_lan_ipv4("169.254.1.5", 16)
    assert _is_usable_lan_ipv4("192.168.100.21", 24)


def test_encode_and_parse_nics_txt_respects_255_byte_limit() -> None:
    adapters = [
        {"name": "Fiber|Primary=Adapter", "ip": "192.168.100.21"},
        {"name": "Ünicode Adapter Name " + ("x" * 240), "ip": "192.168.1.55"},
        {"name": "Third", "ip": "10.0.0.5"},
    ]
    encoded = encode_nics_txt(adapters)
    assert len(b"nics=" + encoded.encode("utf-8")) <= 255
    parsed = parse_nics_txt(encoded)
    assert parsed[0] == {"ip": "192.168.100.21", "name": "Fiber Primary Adapter"}
    assert parsed[1]["ip"] == "192.168.1.55"

    cfg = Config()
    txt = build_txt(cfg, ["air_mouse"], adapters=adapters[:1])
    assert txt["nics"] == "192.168.100.21=Fiber Primary Adapter"


async def test_welcome_includes_filtered_adapters(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    monkeypatch.setattr(
        "southbridged.transport.control_server.get_local_adapters",
        lambda *_args, **_kwargs: [
            {"name": "Fiber", "ip": "192.168.100.21", "prefix": 24},
            {"name": "Wi-Fi", "ip": "192.168.1.50", "prefix": 24},
        ],
    )
    cfg = Config()
    cfg.host = "127.0.0.1"
    cfg.tcp_port = 0
    control = ControlServer(cfg, BiometricService(cfg))
    received: dict = {}

    async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        hello = {
            "device_id": "phone-1",
            "name": "Galaxy",
            "caps": [],
            "proto": 1,
            "client_random": (bytes([3]) * 32).hex(),
            "pair_code": "",
        }
        writer.write(
            Frame(
                msg_type=int(MsgType.HELLO),
                channel=int(Channel.CONTROL),
                seq=1,
                payload=json.dumps(hello).encode(),
            ).encode()
        )
        await writer.drain()
        dec = StreamDecoder()
        while True:
            chunk = await asyncio.wait_for(reader.read(65536), timeout=5.0)
            frames = dec.feed(chunk)
            if frames:
                received.update(json.loads(frames[0].payload.decode("utf-8")))
                break
        writer.close()

    await control.start()
    port = control._server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await client(reader, writer)
    await control.stop()

    assert received["tcp_port"] == cfg.tcp_port
    assert received["adapters"] == [
        {"name": "Fiber", "ip": "192.168.100.21"},
        {"name": "Wi-Fi", "ip": "192.168.1.50"},
    ]


def test_matching_lan_local_ip_skips_loopback_and_matches_subnet(monkeypatch) -> None:
    monkeypatch.setattr(
        "southbridged.transport.control_server.get_local_adapters",
        lambda *_args, **_kwargs: [
            {"name": "Fiber", "ip": "192.168.100.21", "prefix": 24},
        ],
    )
    assert ControlServer._matching_lan_local_ip("127.0.0.1") is None
    assert ControlServer._matching_lan_local_ip("192.168.100.5") == "192.168.100.21"
    assert ControlServer._matching_lan_local_ip("192.168.1.10") is None
