from __future__ import annotations

import asyncio
import json
import time

from cryptography.hazmat.primitives.asymmetric import ec

from phone_sim.client import PhoneSimulator
from phone_sim.identity import PhoneIdentity
from southbridged.config import Config
from southbridged.daemon import SouthbridgeDaemon


async def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


def _free_ports() -> tuple[int, int, int]:
    import socket

    ports = []
    for _ in range(3):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        ports.append(s.getsockname()[1])
        s.close()
    return ports[0], ports[1], ports[2]


async def test_phone_sim_full_session(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    tcp_port, udp_port, admin_port = _free_ports()

    config = Config()
    config.tcp_port = tcp_port
    config.udp_port = udp_port
    config.admin_port = admin_port
    config.psk_hex = "aa" * 32
    config.plugins = {
        "biometric": True,
        "air_mouse": True,
        "virtual_cam": False,
        "studio_mic": False,
        "ambient_light": False,
        "virtual_gps": False,
        "macro_deck": True,
        "telemetry_hud": True,
    }

    daemon = SouthbridgeDaemon(config)
    await daemon.start()

    udp_seen: list = []
    daemon._on_udp_frame = lambda frame, addr: udp_seen.append(frame)

    identity = PhoneIdentity()
    sim = PhoneSimulator(
        host="127.0.0.1",
        port=tcp_port,
        identity=identity,
        psk_hex=config.psk_hex,
        rate_hz=100.0,
        biometric_delay_s=0.01,
        stream_light=True,
        stream_gps=True,
    )

    run_task = asyncio.create_task(sim.run(duration_s=4.0))
    await asyncio.sleep(0.3)

    assert sim.stats.connected
    assert sim.stats.encrypted
    assert identity.device_id in config.peers

    assert await _wait_until(lambda: len(udp_seen) > 20, timeout=3.0), "no IMU UDP frames arrived"
    imu_frames = [f for f in udp_seen if f.msg_type == 0x20]
    assert len(imu_frames) > 10
    assert len(imu_frames[0].payload) == 36

    session = daemon.control.get(identity.device_id)
    assert session is not None
    auth_task = asyncio.create_task(daemon.biometric.request_auth(session, timeout=5.0))
    status = await auth_task
    assert int(status) == 0
    assert await _wait_until(lambda: sim.stats.biometric_ok >= 1, timeout=3.0)

    telemetry_sessions = []
    daemon._broadcast_telemetry = lambda frame: telemetry_sessions.append(frame)
    from southbridged.transport.control_server import send_control

    await send_control(
        session,
        __import__("southbridged.protocol", fromlist=["Frame"]).Frame(
            msg_type=0x51,
            channel=0x0041,
            payload=json.dumps({"cpu_u": 42.0, "gpu_u": 7.0, "mem_u": 50.0}).encode(),
        ),
    )
    assert await _wait_until(lambda: sim.stats.last_telemetry.get("cpu_u") == 42.0, timeout=3.0)

    assert await _wait_until(lambda: sim.stats.gps_sent >= 2, timeout=3.0)
    assert await _wait_until(lambda: sim.stats.light_sent >= 1, timeout=3.0)

    await asyncio.wait_for(run_task, timeout=6.0)
    await daemon.stop()


async def test_phone_sim_macro_roundtrip(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    tcp_port, udp_port, admin_port = _free_ports()

    config = Config()
    config.tcp_port = tcp_port
    config.udp_port = udp_port
    config.admin_port = admin_port
    config.plugins["macro_deck"] = True

    daemon = SouthbridgeDaemon(config)
    await daemon.start()

    tunneled: list = []
    daemon._on_tunnel = lambda kind, payload: tunneled.append((kind, payload))

    identity = PhoneIdentity()
    sim = PhoneSimulator(
        host="127.0.0.1",
        port=tcp_port,
        identity=identity,
        psk_hex="",
        stream_imu=False,
        stream_light=False,
        stream_gps=False,
    )
    run_task = asyncio.create_task(sim.run(duration_s=2.5))
    await asyncio.sleep(0.3)
    assert sim.stats.connected
    assert not sim.stats.encrypted

    await sim.send_macro(3, True)
    assert await _wait_until(lambda: any(k == "macro" for k, _ in tunneled), timeout=3.0)

    await asyncio.wait_for(run_task, timeout=5.0)
    await daemon.stop()


def test_identity_roundtrip(tmp_path, monkeypatch) -> None:
    import phone_sim.identity as identity_mod

    monkeypatch.setattr(identity_mod, "identity_path", lambda: tmp_path / "id.json")
    a = identity_mod.PhoneIdentity()
    b = identity_mod.PhoneIdentity()
    assert a.device_id == b.device_id
    assert a.pubkey_uncompressed_hex == b.pubkey_uncompressed_hex
    assert a.pubkey_uncompressed_hex.startswith("04")
    priv = a.private_key
    assert isinstance(priv, ec.EllipticCurvePrivateKey)
