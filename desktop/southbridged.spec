# PyInstaller spec for the southbridged tray daemon (onedir bundle for Inno Setup).
# Build: pyinstaller southbridged.spec   (from the desktop/ directory)
# Output: dist/southbridged/southbridged.exe

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

extra_datas: list[tuple[str, str]] = [
    ("southbridged/assets", "southbridged/assets"),
    ("southbridged/drivers/unitra_mic", "southbridged/drivers/unitra_mic"),
]

sensor_host_exe = Path(SPECPATH) / "bin" / "Southbridge.SensorHost.exe"
if sensor_host_exe.is_file():
    extra_datas.append((str(sensor_host_exe), "bin"))
else:
    sensor_host_dir = Path(SPECPATH) / "sensor_host" / "publish"
    sensor_host_dll = sensor_host_dir / "Southbridge.SensorHost.dll"
    if not sensor_host_dll.is_file():
        raise FileNotFoundError(
            "Publish the bundled CPU sensor host before building southbridged: "
            f"{sensor_host_exe} or {sensor_host_dll}"
        )
    extra_datas.extend(
        (
            str(path),
            str(Path("sensor_host") / path.relative_to(sensor_host_dir).parent),
        )
        for path in sensor_host_dir.rglob("*")
        if path.is_file() and path.suffix.lower() != ".pdb"
    )

adb_dir = Path(SPECPATH) / "bin" / "adb"
if (adb_dir / "adb.exe").is_file():
    extra_datas.append((str(adb_dir), "bin/adb"))

a = Analysis(
    ["southbridged_launcher.py"],
    pathex=[],
    binaries=[],
    datas=collect_data_files("imageio_ffmpeg") + extra_datas,
    hiddenimports=[
        "zeroconf",
        "cryptography.hazmat.bindings._rust",
        "cryptography.hazmat.bindings.openssl.binding",
        "psutil",
        "pystray",
        "PIL",
        "southbridged.gui",
        "southbridged.usb_tunnel",
        "southbridged.platform_io.unitra_mic",
        "tkinter",
        "tkinter.ttk",
        "imageio_ffmpeg",
        "pyaudiowpatch",
        "numpy",
        # DXGI desktop duplication (second-monitor mirror at 60 fps).
        "dxcam",
        "comtypes",
        # Loaded with importlib inside dxcam, so PyInstaller cannot see it;
        # without it dxcam falls back to cv2, which we do not ship.
        "dxcam.processor._numpy_kernels",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["unittest", "pydoc_data", "pyvirtualcam"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="southbridged",
    icon="southbridged/assets/southbridge.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # tray app — no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="southbridged",
)
