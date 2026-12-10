from __future__ import annotations

from pathlib import Path

from southbridged import usb_tunnel
from southbridged.platform_io import camera_sink
from southbridged.plugins import telemetry_hud


def test_camera_shm_header_layout_and_double_buffering(monkeypatch) -> None:
    monkeypatch.setattr(camera_sink, "SHM_NAME", "Local\\SouthbridgeCameraTestV1")
    writer = camera_sink._WinCameraShmWriter(width=16, height=8, fps=30)
    try:
        hdr = camera_sink._HEADER_STRUCT.unpack_from(writer._mmap, 0)
        assert len(writer._mmap) == camera_sink.SHM_BYTES
        assert camera_sink._HEADER_STRUCT.size == 64
        assert hdr[0] == camera_sink.SHM_MAGIC
        assert hdr[1] == camera_sink.SHM_VERSION
        assert hdr[2] == 16
        assert hdr[3] == 8
        assert hdr[6] == camera_sink.SHM_FMT_NV12

        payload = b"\x80" * (16 * 8 * 3 // 2)
        writer.send_nv12(payload)
        hdr1 = camera_sink._HEADER_STRUCT.unpack_from(writer._mmap, 0)
        assert hdr1[8] == len(payload)
        assert hdr1[9] == 1
        assert hdr1[10] == 1

        writer.send_nv12(payload)
        hdr2 = camera_sink._HEADER_STRUCT.unpack_from(writer._mmap, 0)
        assert hdr2[9] == 0
        assert hdr2[10] == 2
    finally:
        writer.close()


def test_bundled_native_cam_adb_and_vdd_assets_exist() -> None:
    desktop_dir = Path(__file__).resolve().parents[1]
    assert (desktop_dir / "bin" / "cam" / "SouthbridgeCam64.dll").is_file()
    assert (desktop_dir / "bin" / "cam" / "SouthbridgeCam32.dll").is_file()
    assert (desktop_dir / "bin" / "adb" / "adb.exe").is_file()
    assert (desktop_dir / "bin" / "adb" / "AdbWinApi.dll").is_file()
    assert (desktop_dir / "bin" / "adb" / "AdbWinUsbApi.dll").is_file()
    assert (desktop_dir / "bin" / "adb" / "NOTICE.txt").is_file()

    vdd_dir = desktop_dir / "southbridged" / "drivers" / "vdd"
    for name in ("MttVDD.inf", "MttVDD.dll", "MttVDD.cat", "MttVDD.cer", "LICENSE"):
        assert (vdd_dir / name).is_file()
    assert not list(vdd_dir.glob("*.pfx"))


def test_sensor_helper_prefers_self_contained_exe(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(telemetry_hud.sys, "frozen", True, raising=False)
    monkeypatch.setattr(telemetry_hud.sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(telemetry_hud.sys, "executable", str(tmp_path / "southbridged.exe"))
    exe = tmp_path / "bin" / "Southbridge.SensorHost.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    assert telemetry_hud._sensor_helper() == exe


def test_find_adb_prefers_bundled_binary(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(usb_tunnel.sys, "frozen", True, raising=False)
    monkeypatch.setattr(usb_tunnel.sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(usb_tunnel.sys, "executable", str(tmp_path / "southbridged.exe"))
    adb = tmp_path / "bin" / "adb" / "adb.exe"
    adb.parent.mkdir(parents=True)
    adb.write_bytes(b"MZ")
    assert usb_tunnel.find_adb() == str(adb)
