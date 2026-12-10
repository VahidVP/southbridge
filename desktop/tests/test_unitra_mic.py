from __future__ import annotations

import asyncio
import json

from southbridged.config import Config
from southbridged.platform_io import audio_sink, unitra_mic
from southbridged.protocol import Channel, Flags, Frame, MsgType, StreamDecoder
from southbridged.transport import BiometricService, ControlServer


def test_bundled_unitra_driver_files_present() -> None:
    drv_dir = unitra_mic.unitra_driver_dir()
    assert drv_dir.is_dir()
    for name in (
        "VirtualAudioDriver.inf",
        "VirtualAudioDriver.sys",
        "virtualaudiodriver.cat",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
    ):
        path = drv_dir / name
        assert path.is_file(), f"missing bundled driver file: {path}"
        assert path.stat().st_size > 0
    inf_text = (drv_dir / "VirtualAudioDriver.inf").read_text(encoding="utf-16", errors="ignore")
    assert "Unitra Virtual Audio Cable" in inf_text
    assert "ROOT\\VirtualAudioDriver" in inf_text


def test_select_windows_render_device_matches_unitra_only() -> None:
    devices = [
        {"index": 0, "name": "CABLE Output (VB-Audio Virtual Cable)", "maxOutputChannels": 0},
        {"index": 1, "name": "Speakers (Unitra Virtual Audio Cable) [Loopback]", "maxOutputChannels": 2},
        {"index": 2, "name": "CABLE Input (VB-Audio Virtual Cable)", "maxOutputChannels": 8},
        {"index": 3, "name": "Speakers (Unitra Virtual Audio Cable)", "maxOutputChannels": 2},
        {"index": 4, "name": "Microphone Array (Unitra Virtual Audio Cable)", "maxOutputChannels": 2},
    ]
    picked, kind, capture = audio_sink.select_windows_render_device(devices, min_channels=1)
    assert picked is not None
    assert picked["index"] == 3
    assert kind == "unitra-virtual-mic"
    assert capture == audio_sink.UNITRA_CAPTURE_NAME


def test_select_windows_render_device_ignores_non_unitra_devices() -> None:
    devices = [
        {"index": 0, "name": "Speakers (Realtek Audio)", "maxOutputChannels": 2},
        {"index": 1, "name": "CABLE Input (VB-Audio Virtual Cable)", "maxOutputChannels": 8},
        {"index": 2, "name": "Microphone Array (Unitra Virtual Audio Cable)", "maxOutputChannels": 2},
    ]
    picked, kind, capture = audio_sink.select_windows_render_device(devices, min_channels=1)
    assert picked is None
    assert kind == "none"
    assert capture == ""


def test_install_unitra_mic_gates_unsupported_os(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(unitra_mic, "_result_file_path", lambda: tmp_path / "res.json")
    monkeypatch.setattr(
        unitra_mic,
        "is_os_supported",
        lambda: (False, "Requires Windows 10 build 19041+."),
    )
    res = unitra_mic.install_unitra_mic()
    assert res["ok"] is False
    assert "19041" in res["message"]
    assert (tmp_path / "res.json").is_file()


def test_install_unitra_mic_skips_when_healthy_devnode_already_exists(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(unitra_mic, "_result_file_path", lambda: tmp_path / "res.json")
    monkeypatch.setattr(unitra_mic, "is_os_supported", lambda: (True, "ok"))
    monkeypatch.setattr(unitra_mic, "is_admin", lambda: True)
    monkeypatch.setattr(
        unitra_mic,
        "_enumerate_unitra_devnodes",
        lambda: [{"devinst": 1, "started": True, "problem": 0, "has_driver": True, "desc": "Existing"}],
    )
    monkeypatch.setattr(unitra_mic, "_read_ownership_registry", lambda: (False, ""))
    ownership_writes: list[tuple[bool, str]] = []
    monkeypatch.setattr(
        unitra_mic,
        "_write_ownership_registry",
        lambda owned, oem="": ownership_writes.append((owned, oem)),
    )
    res = unitra_mic.install_unitra_mic()
    assert res["ok"] is True
    assert res["already_present"] is True
    assert ownership_writes == [(False, "")]


def test_install_unitra_mic_creates_node_and_restores_defaults(monkeypatch, tmp_path) -> None:
    class _FakeSetupApi:
        calls: list[str] = []

        @staticmethod
        def SetupCopyOEMInfW(_src, _loc, _style, _flags, dest_buf, _sz, _req, _comp):
            _FakeSetupApi.calls.append("SetupCopyOEMInfW")
            dest_buf.value = r"C:\Windows\INF\oem42.inf"
            return 1

        @staticmethod
        def SetupDiCreateDeviceInfoList(_guid, _hwnd):
            _FakeSetupApi.calls.append("SetupDiCreateDeviceInfoList")
            return 1234

        @staticmethod
        def SetupDiCreateDeviceInfoW(*_a):
            _FakeSetupApi.calls.append("SetupDiCreateDeviceInfoW")
            return 1

        @staticmethod
        def SetupDiSetDeviceRegistryPropertyW(*_a):
            _FakeSetupApi.calls.append("SetupDiSetDeviceRegistryPropertyW")
            return 1

        @staticmethod
        def SetupDiCallClassInstaller(dif, *_a):
            _FakeSetupApi.calls.append(f"SetupDiCallClassInstaller:{dif}")
            return 1

        @staticmethod
        def SetupDiDestroyDeviceInfoList(_h):
            _FakeSetupApi.calls.append("SetupDiDestroyDeviceInfoList")
            return 1

    class _FakeNewDev:
        @staticmethod
        def UpdateDriverForPlugAndPlayDevicesW(_hwnd, hwid, _inf, _flags, reboot_ptr):
            _FakeSetupApi.calls.append(f"UpdateDriver:{hwid}")
            reboot_ptr._obj.value = 0
            return 1

    monkeypatch.setattr(unitra_mic, "_result_file_path", lambda: tmp_path / "res.json")
    monkeypatch.setattr(unitra_mic, "is_os_supported", lambda: (True, "ok"))
    monkeypatch.setattr(unitra_mic, "is_admin", lambda: True)
    monkeypatch.setattr(unitra_mic, "_enumerate_unitra_devnodes", lambda: [])
    monkeypatch.setattr(unitra_mic, "_snapshot_default_endpoints", lambda: {(0, 0): "real-speaker"})
    monkeypatch.setattr(unitra_mic, "_setupapi_handles", lambda: (_FakeSetupApi(), None, _FakeNewDev()))
    monkeypatch.setattr(unitra_mic, "_wait_for_unitra_endpoints", lambda **_kw: True)
    monkeypatch.setattr(
        unitra_mic,
        "_restore_hijacked_defaults",
        lambda snap: 1 if snap == {(0, 0): "real-speaker"} else 0,
    )
    writes: list[tuple[bool, str]] = []
    monkeypatch.setattr(
        unitra_mic,
        "_write_ownership_registry",
        lambda owned, oem="": writes.append((owned, oem)),
    )

    res = unitra_mic.install_unitra_mic()
    assert res["ok"] is True
    assert res["installed"] is True
    assert res["already_present"] is False
    assert res["restored_defaults"] == 1
    assert res["oem_inf"] == "oem42.inf"
    assert writes == [(True, "oem42.inf")]
    assert "SetupDiCreateDeviceInfoW" in _FakeSetupApi.calls
    assert f"UpdateDriver:{unitra_mic.UNITRA_HARDWARE_ID}" in _FakeSetupApi.calls


def test_uninstall_unitra_mic_respects_ownership(monkeypatch) -> None:
    monkeypatch.setattr(unitra_mic.sys, "platform", "win32")
    monkeypatch.setattr(unitra_mic, "is_admin", lambda: True)
    monkeypatch.setattr(unitra_mic, "_read_ownership_registry", lambda: (False, ""))
    res = unitra_mic.uninstall_unitra_mic()
    assert res["ok"] is True
    assert res["removed"] is False


def test_welcome_includes_mic_driver_metadata(tmp_path, monkeypatch) -> None:
    async def _run() -> dict:
        monkeypatch.setattr(Config, "path", property(lambda _self: tmp_path / "cfg.json"))
        cfg = Config()
        cfg.host = "127.0.0.1"
        cfg.tcp_port = 0
        cfg.psk_hex = "11" * 32
        monkeypatch.setattr(
            "southbridged.transport.control_server.get_local_adapters",
            lambda *_a, **_kw: [{"name": "Ethernet", "ip": "127.0.0.1", "kind": "lan"}],
        )
        srv = ControlServer(cfg, BiometricService(cfg))
        srv.mic_info_provider = lambda: {
            "backend": "unitra",
            "render_device": audio_sink.UNITRA_RENDER_EXACT,
            "capture_device": audio_sink.UNITRA_CAPTURE_NAME,
        }
        await srv.start()
        try:
            port = srv._server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                hello = Frame(
                    msg_type=int(MsgType.HELLO),
                    channel=int(Channel.CONTROL),
                    flags=Flags.NONE,
                    seq=1,
                    payload=json.dumps(
                        {
                            "device_id": "phone1",
                            "device_name": "Phone",
                            "capabilities": ["mic"],
                            "client_random": ("22" * 32),
                        }
                    ).encode("utf-8"),
                )
                writer.write(hello.encode())
                await writer.drain()
                dec = StreamDecoder()
                while True:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=3.0)
                    assert chunk
                    frames = dec.feed(chunk)
                    if frames:
                        return json.loads(frames[0].payload.decode("utf-8"))
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            await srv.stop()

    received = asyncio.run(_run())
    assert received["mic_backend"] == "unitra"
    assert received["mic_capture_device"] == audio_sink.UNITRA_CAPTURE_NAME
