from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from southbridged.platform_io import mouse
from southbridged.usb_tunnel import UsbWatcher


def test_win_send_input_struct_size_and_cached_call(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        assert ctypes.sizeof(mouse._INPUT) == 40
        assert mouse._INPUT_SIZE == 40
        calls: list[tuple[int, int]] = []

        def fake_send_input(count: int, ptr, size: int) -> int:
            calls.append((count, size))
            return 1

        monkeypatch.setattr(mouse, "_SEND_INPUT", fake_send_input)
        backend = mouse._WinSendInput()
        backend.move(14, -7)
        backend.scroll(1.0)
        assert calls == [(1, 40), (1, 40)]

        # Calling keys.type_unicode alongside mouse._WinSendInput must not raise
        # ctypes.ArgumentError from shared user32.SendInput argtypes.
        from southbridged.platform_io import keys

        assert ctypes.sizeof(keys._INPUT) == 40
        key_calls: list[tuple[int, int]] = []

        def fake_key_send(count: int, ptr, size: int) -> int:
            key_calls.append((count, size))
            return count

        monkeypatch.setattr(keys, "_SEND_INPUT", fake_key_send)
        keys.type_unicode(1, [ord("a")])
        assert key_calls == [(4, 40)]


def test_usb_watcher_cooldown_prevents_dial_spam(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        now = 100.0
        monkeypatch.setattr("southbridged.usb_tunnel.time.monotonic", lambda: now)

        dial = AsyncMock(return_value="error: rejected in Wi-Fi mode")
        daemon = types.SimpleNamespace(
            control=types.SimpleNamespace(primary=lambda: None, dial=dial),
        )
        watcher = UsbWatcher(tcp_port=8710, check_interval=0.01, daemon=daemon)

        monkeypatch.setattr(
            "southbridged.usb_tunnel.find_usb_tether_info",
            lambda: {
                "interface": "RNDIS",
                "phone_ip": "192.168.42.129",
                "local_ip": "192.168.42.10",
            },
        )
        monkeypatch.setattr("southbridged.usb_tunnel.list_adb_devices", lambda: [])

        async def fast_sleep(_delay: float) -> None:
            nonlocal now
            now += 1.0
            if now >= 105.0:
                raise asyncio.CancelledError

        monkeypatch.setattr("southbridged.usb_tunnel.asyncio.sleep", fast_sleep)

        with pytest.raises(asyncio.CancelledError):
            await watcher._loop()

        # Within the 20s cooldown window, only 1 dial attempt should have been made.
        assert dial.await_count == 1
        assert "192.168.42.129" in watcher._dial_cooldown_until

        # Advancing past the 20s cooldown allows a fresh probe.
        now = 125.0
        dial.return_value = "Connected to phone"

        async def one_tick_sleep(_delay: float) -> None:
            raise asyncio.CancelledError

        monkeypatch.setattr("southbridged.usb_tunnel.asyncio.sleep", one_tick_sleep)
        with pytest.raises(asyncio.CancelledError):
            await watcher._loop()

        assert dial.await_count == 2
        assert "192.168.42.129" not in watcher._dial_cooldown_until

    asyncio.run(scenario())


def test_main_auto_opens_gui_unless_tray_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from southbridged import __main__ as entry

    opened: list[bool] = []

    class FakeDaemon:
        def __init__(self, _cfg) -> None:
            pass

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

    class FakeAdmin:
        def __init__(self, _daemon, port: int = 0) -> None:
            self.on_show_gui = None

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

    class FakeTray:
        def __init__(self, _daemon, admin_coro=None) -> None:
            pass

        def bind_loop(self, _loop) -> None:
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    monkeypatch.setattr("southbridged.__main__.SouthbridgeDaemon", FakeDaemon)
    monkeypatch.setattr("southbridged.__main__.AdminServer", FakeAdmin)
    monkeypatch.setattr("southbridged.__main__.TrayApp", FakeTray)
    monkeypatch.setattr("southbridged.__main__.admin_request", AsyncMock(return_value="error: none"))
    fake_cfg = MagicMock(admin_port=8712, tcp_port=8710, udp_port=8711)
    monkeypatch.setattr("southbridged.__main__.Config.load", staticmethod(lambda: fake_cfg))
    monkeypatch.setattr("southbridged.gui.open_gui", lambda _daemon=None: opened.append(True))
    monkeypatch.setattr("southbridged.__main__.signal.signal", lambda *_a: None)

    async def exercise_daemon(args: types.SimpleNamespace) -> None:
        task = asyncio.create_task(entry._run_daemon(args))
        await asyncio.sleep(0.02)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(
        exercise_daemon(
            types.SimpleNamespace(
                cmd=None, tray_only=False, gui=False, no_tray=True, tcp_port=0, udp_port=0
            )
        )
    )
    assert len(opened) == 1

    asyncio.run(
        exercise_daemon(
            types.SimpleNamespace(
                cmd=None, tray_only=True, gui=False, no_tray=True, tcp_port=0, udp_port=0
            )
        )
    )
    assert len(opened) == 1

    seen_args: list[types.SimpleNamespace] = []

    async def fake_run_daemon(ns: types.SimpleNamespace) -> int:
        seen_args.append(ns)
        return 0

    monkeypatch.setattr(entry, "_run_daemon", fake_run_daemon)
    monkeypatch.setattr(entry, "_setup_logging", lambda _v: None)

    assert entry.main([]) == 0
    assert seen_args[-1].cmd is None
    assert seen_args[-1].tray_only is False

    assert entry.main(["--tray-only"]) == 0
    assert seen_args[-1].tray_only is True

    assert entry.main(["run", "--tray-only"]) == 0
    assert seen_args[-1].cmd == "run"
    assert seen_args[-1].tray_only is True


def test_gui_palette_and_command_queue() -> None:
    from southbridged import gui

    assert gui.BG_ROOT == "#0B0E14"
    assert gui.BG_SURFACE == "#121722"
    assert gui.ACCENT_CYAN == "#38BDF8"
    assert gui.ACCENT_EMERALD == "#34D399"

    app = gui.SouthbridgeGUI(daemon=None)
    app.show()
    app.hide()
    assert app._commands.get() == "show"
    assert app._commands.get() == "hide"


def test_main_direct_script_invocation_no_relative_import_error() -> None:
    import subprocess

    main_path = Path(__file__).resolve().parents[1] / "southbridged" / "__main__.py"
    proc = subprocess.run(
        [sys.executable, str(main_path), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0
    assert "Southbridge desktop daemon" in proc.stdout


def test_gui_create_shortcut_com_is_fast_and_valid(tmp_path: Path) -> None:
    if os.name != "nt":
        return
    import time

    from southbridged import gui

    lnk = tmp_path / "Southbridge Test.lnk"
    t0 = time.perf_counter()
    ok = gui._create_shortcut_com(
        lnk=lnk,
        target=sys.executable,
        arguments="--tray-only",
        workdir=str(tmp_path),
        description="Southbridge test shortcut",
    )
    elapsed_s = time.perf_counter() - t0
    assert ok is True
    assert lnk.is_file()
    assert lnk.stat().st_size > 100
    assert elapsed_s < 1.0


def test_gui_on_toggle_startup_never_calls_tk_from_worker(monkeypatch, tmp_path: Path) -> None:
    if os.name != "nt":
        return
    import threading
    import time
    import tkinter as tk

    from southbridged import gui

    fake_lnk = tmp_path / "Southbridge Daemon.lnk"
    monkeypatch.setattr(gui, "_startup_shortcut", lambda: fake_lnk)
    app = gui.SouthbridgeGUI(daemon=None)
    root = tk.Tk()
    root.withdraw()
    app.root = root
    after_threads: list[int] = []
    orig_after = root.after

    def _checked_after(ms, func=None, *args):
        after_threads.append(threading.get_ident())
        return orig_after(ms, func, *args)

    monkeypatch.setattr(root, "after", _checked_after)
    try:
        main_tid = threading.get_ident()
        app._on_toggle_startup(True)
        deadline = time.perf_counter() + 3.0
        while app._startup_busy and time.perf_counter() < deadline:
            root.update()
            time.sleep(0.01)
        assert not app._startup_busy
        assert fake_lnk.is_file()
        assert all(tid == main_tid for tid in after_threads)
    finally:
        root.destroy()


def test_volume_plugin_tick_is_nonblocking_and_uses_worker_thread(monkeypatch) -> None:
    import time

    from southbridged.plugins.volume import VolumePlugin
    from southbridged.protocol import Channel, Frame, MsgType

    class SlowEndpoint:
        def __init__(self) -> None:
            self.master = 0.5
            self.mute = False

        def GetMasterVolumeLevelScalar(self) -> float:
            time.sleep(0.08)
            return self.master

        def GetMute(self) -> int:
            return int(self.mute)

        def SetMasterVolumeLevelScalar(self, value: float, _ex) -> None:
            self.master = value

        def SetMute(self, value: int, _ex) -> None:
            self.mute = bool(value)

    plugin = VolumePlugin(enabled=True)
    plugin.poll_interval_s = 0.05
    endpoint = SlowEndpoint()
    monkeypatch.setattr(plugin, "_endpoint_volume", lambda: endpoint)
    monkeypatch.setattr(plugin, "_sessions", lambda: [])
    pushed: list[Frame] = []
    plugin.bind_sender(lambda f: pushed.append(f))
    plugin.start()
    try:
        t0 = time.perf_counter()
        plugin.tick(time.monotonic())
        tick_ms = (time.perf_counter() - t0) * 1000.0
        assert tick_ms < 5.0
        plugin.handle_frame(
            Frame(msg_type=int(MsgType.VOLUME_SET), channel=int(Channel.CONTROL), payload=b'{"master":0.25}')
        )
        deadline = time.perf_counter() + 2.0
        while not pushed and time.perf_counter() < deadline:
            time.sleep(0.02)
        assert pushed
        assert abs(endpoint.master - 0.25) < 1e-6
    finally:
        plugin.stop()


async def test_daemon_outbound_conflates_mirror_and_preserves_reliable(tmp_path, monkeypatch) -> None:
    import asyncio
    import struct

    from southbridged.config import Config
    from southbridged.daemon import SouthbridgeDaemon
    from southbridged.protocol import Channel, Flags, Frame, MsgType, StreamDecoder
    from southbridged.protocol.crypto import decrypt_payload
    from southbridged.transport.control_server import PeerSession

    monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
    cfg = Config()
    daemon = SouthbridgeDaemon(cfg)

    class SlowFakeWriter:
        def __init__(self) -> None:
            self.chunks: list[bytes] = []

        def write(self, data: bytes) -> None:
            self.chunks.append(bytes(data))

        async def drain(self) -> None:
            await asyncio.sleep(0.015)

        def is_closing(self) -> bool:
            return False

        def get_extra_info(self, *_):
            return ("127.0.0.1", 8710)

        def close(self) -> None:
            pass

    writer = SlowFakeWriter()
    session = PeerSession(
        device_id="phone-1",
        name="Pixel",
        writer=writer,
        session_key=b"\x07" * 32,
        send_counter=0,
    )
    daemon.control.sessions["phone-1"] = session

    try:
        for i in range(6):
            daemon._send_mirror(
                Frame(
                    msg_type=int(MsgType.MONITOR_FRAME),
                    channel=int(Channel.MONITOR),
                    payload=f"frame-{i}".encode(),
                )
            )
        daemon._broadcast_telemetry(
            Frame(msg_type=int(MsgType.CLIPBOARD_TEXT), channel=int(Channel.CLIPBOARD), payload=b"clip-a")
        )
        daemon._broadcast_telemetry(
            Frame(msg_type=int(MsgType.CLIPBOARD_TEXT), channel=int(Channel.CLIPBOARD), payload=b"clip-b")
        )
        daemon._send_mirror(
            Frame(
                msg_type=int(MsgType.MONITOR_CURSOR),
                channel=int(Channel.MONITOR),
                payload=struct.pack("<ff", 0.5, 0.25),
            )
        )

        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            sender = daemon._senders.get(id(session))
            if sender is not None and not sender.has_pending:
                await asyncio.sleep(0.05)
                break
            await asyncio.sleep(0.01)

        decoder = StreamDecoder()
        frames: list[Frame] = []
        for chunk in writer.chunks:
            frames.extend(decoder.feed(chunk))

        decrypted = [
            (
                f.msg_type,
                decrypt_payload(session.session_key, f.payload)
                if f.flags & Flags.ENCRYPTED
                else f.payload,
            )
            for f in frames
        ]
        clips = [p for mt, p in decrypted if mt == int(MsgType.CLIPBOARD_TEXT)]
        cursors = [p for mt, p in decrypted if mt == int(MsgType.MONITOR_CURSOR)]
        assert clips == [b"clip-a", b"clip-b"]
        assert len(cursors) == 1
        assert daemon.dropped_mirror_frames >= 1
    finally:
        for sender in list(daemon._senders.values()):
            sender.close()
        daemon._senders.clear()


def test_find_usb_tether_skips_netsh_when_win32_adapters_empty(monkeypatch) -> None:
    import os
    import subprocess

    from southbridged import usb_tunnel
    from southbridged.discovery import mdns

    if os.name != "nt":
        return
    called = False

    def _forbid_netsh(*_a, **_kw):
        nonlocal called
        called = True
        raise AssertionError("netsh fallback should not execute when get_local_adapters succeeds")

    monkeypatch.setattr(mdns, "get_local_adapters", lambda **_kw: [])
    monkeypatch.setattr(subprocess, "run", _forbid_netsh)
    assert usb_tunnel.find_usb_tether_info() is None
    assert called is False


def test_udp_heartbeat_echo_and_link_stats_and_gui_badge(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import struct

    from southbridged import gui
    from southbridged.config import Config
    from southbridged.daemon import SouthbridgeDaemon
    from southbridged.protocol import Channel, Flags, Frame, MsgType
    from southbridged.transport.control_server import PeerSession

    async def scenario() -> None:
        monkeypatch.setattr(Config, "path", property(lambda self: tmp_path / "config.json"))
        daemon = SouthbridgeDaemon(Config())

        sent_udp: list[tuple[Frame, tuple[str, int]]] = []
        daemon.udp = types.SimpleNamespace(rx_frames=0, send=lambda f, addr: sent_udp.append((f, addr)))

        class DummyWriter:
            def __init__(self) -> None:
                self.packets: list[bytes] = []

            def write(self, data: bytes) -> None:
                self.packets.append(data)

            async def drain(self) -> None:
                pass

            def is_closing(self) -> bool:
                return False

            def get_extra_info(self, *_):
                return ("192.168.1.5", 9000)

            def close(self) -> None:
                pass

        session = PeerSession(device_id="phone-1", name="Phone", writer=DummyWriter())
        daemon.control.sessions["phone-1"] = session

        # Stranger UDP heartbeat probes are ignored; active session host gets immediate REPLY echo.
        probe_payload = struct.pack("<QIq", 0x123456789ABCDEF0, 42, 987654321)
        probe_frame = Frame(
            msg_type=int(MsgType.HEARTBEAT),
            channel=int(Channel.CONTROL),
            flags=Flags.NONE,
            seq=42,
            payload=probe_payload,
        )
        daemon._on_udp_frame(probe_frame, ("192.168.1.99", 55555))
        assert sent_udp == []

        daemon._on_udp_frame(probe_frame, ("192.168.1.5", 55555))
        assert len(sent_udp) == 1
        echo, addr = sent_udp[0]
        assert addr == ("192.168.1.5", 55555)
        assert echo.msg_type == int(MsgType.HEARTBEAT)
        assert echo.flags & int(Flags.REPLY)
        assert echo.payload == probe_payload

        # cping -> cpong reply and link_stats ingestion update session & daemon status().
        writer = session.writer
        await daemon.control._dispatch(
            session,
            Frame(msg_type=int(MsgType.TEXT), channel=int(Channel.CONTROL), payload=b"cping:7:555"),
            writer,
        )
        assert b"cpong:7:555" in b"".join(session.writer.packets)

        stats_obj = {"rtt_ms": 14, "peak_ms": 190, "loss_pct": 5, "proto": "udp"}
        await daemon.control._dispatch(
            session,
            Frame(
                msg_type=int(MsgType.TEXT),
                channel=int(Channel.CONTROL),
                payload=("link_stats:" + json.dumps(stats_obj)).encode("utf-8"),
            ),
            writer,
        )
        assert session.link_stats == stats_obj
        assert daemon.status()["link_stats"] == stats_obj

    asyncio.run(scenario())

    idle_text, _ = gui._format_link_metrics(None, connected=False, is_usb_link=False)
    assert "PING --" in idle_text
    ok_text, ok_color = gui._format_link_metrics(
        {"rtt_ms": 8, "peak_ms": 12, "loss_pct": 0, "proto": "udp"},
        connected=True,
        is_usb_link=False,
    )
    assert ok_text == "PING 8ms · LOSS 0%"
    assert ok_color == gui.ACCENT_EMERALD
    loss_text, loss_color = gui._format_link_metrics(
        {"rtt_ms": 14, "peak_ms": 190, "loss_pct": 5, "proto": "udp"},
        connected=True,
        is_usb_link=False,
    )
    assert loss_text == "PING 14ms (PK 190ms) · LOSS 5%"
    assert loss_color == gui.ACCENT_ROSE
    blk_text, blk_color = gui._format_link_metrics(
        {"rtt_ms": 12, "loss_pct": 100, "proto": "udp_blocked"},
        connected=True,
        is_usb_link=False,
    )
    assert blk_text == "TCP 12ms · UDP BLOCKED"
    assert blk_color == gui.ACCENT_AMBER
