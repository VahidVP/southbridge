# PyInstaller spec for the southbridged tray daemon.
# Build: pyinstaller southbridged.spec   (from the desktop/ directory)
# Output: dist/southbridged.exe (one-file, tray daemon with dashboard)

from PyInstaller.utils.hooks import collect_data_files
from pathlib import Path

block_cipher = None
sensor_host_dir = Path(SPECPATH) / "sensor_host" / "publish"
sensor_host_dll = sensor_host_dir / "Southbridge.SensorHost.dll"
if not sensor_host_dll.is_file():
    raise FileNotFoundError(
        "Publish the bundled CPU sensor host before building southbridged: "
        f"{sensor_host_dll}"
    )
sensor_host_datas = [
    (
        str(path),
        str(Path("sensor_host") / path.relative_to(sensor_host_dir).parent),
    )
    for path in sensor_host_dir.rglob("*")
    if path.is_file() and path.suffix.lower() != ".pdb"
]

a = Analysis(
    ["southbridged_launcher.py"],
    pathex=[],
    binaries=[],
    datas=collect_data_files("imageio_ffmpeg") + sensor_host_datas + [("southbridged/assets", "southbridged/assets")],
    hiddenimports=[
        "zeroconf",
        "cryptography.hazmat.bindings._rust",
        "cryptography.hazmat.bindings.openssl.binding",
        "psutil",
        "pystray",
        "PIL",
        "southbridged.gui",
        "southbridged.usb_tunnel",
        "tkinter",
        "tkinter.ttk",
        "pyvirtualcam",
        "imageio_ffmpeg",
        "pyaudiowpatch",
        "numpy",
        # DXGI desktop duplication (second-monitor mirror at 60 fps).
        "dxcam",
        "comtypes",
        # Loaded with importlib inside dxcam, so PyInstaller cannot see it;
        # without it dxcam falls back to cv2, which we do not ship, and the
        # capture thread dies on the first frame.
        "dxcam.processor._numpy_kernels",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["unittest", "pydoc_data"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="southbridged",
    icon="southbridged/assets/southbridge.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # tray app — no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
