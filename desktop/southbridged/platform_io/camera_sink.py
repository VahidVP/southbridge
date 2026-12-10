from __future__ import annotations

import contextlib
import ctypes
import logging
import mmap
import os
import shutil
import struct
import subprocess
import threading

log = logging.getLogger("southbridge.platform.camera")

SHM_NAME = "Local\\SouthbridgeCameraV1"
SHM_MAGIC = 0x4D434253  # "SBCM" little-endian
SHM_VERSION = 1
SHM_FMT_NV12 = 2
SHM_MAX_SLOT = 6 * 1024 * 1024
SHM_SLOTS = 2
SHM_BYTES = 64 + SHM_SLOTS * SHM_MAX_SLOT
_HEADER_STRUCT = struct.Struct("<IIIIIIIIIIQQII")
SOUTHBRIDGE_CAM_CLSID = "{7E3F9C41-8A52-4F6B-B8E1-29D4A1F7C301}"


def is_southbridge_camera_registered() -> bool:
    """Return True if the Southbridge Camera COM DLL is registered on Windows."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT,
            f"CLSID\\{SOUTHBRIDGE_CAM_CLSID}\\InprocServer32",
            0,
            winreg.KEY_READ,
        ) as key:
            dll_path, _ = winreg.QueryValueEx(key, None)
            return bool(dll_path and os.path.isfile(str(dll_path)))
    except OSError:
        return False


def _monotonic_us() -> int:
    if os.name == "nt":
        try:
            get_tick64 = ctypes.windll.kernel32.GetTickCount64
            get_tick64.restype = ctypes.c_uint64
            return int(get_tick64()) * 1000
        except Exception:
            pass
    import time

    return time.monotonic_ns() // 1000


class _WinCameraShmWriter:
    """Tear-free double-buffered writer feeding Local\\SouthbridgeCameraV1."""

    def __init__(self, width: int, height: int, fps: int) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self.owner_pid = os.getpid()
        self.active_slot = 0
        self.frame_seq = 0
        self._mmap: mmap.mmap | None = mmap.mmap(-1, SHM_BYTES, tagname=SHM_NAME, access=mmap.ACCESS_WRITE)
        self._write_header(frame_bytes=0, slot=0)

    def _write_header(self, *, frame_bytes: int, slot: int) -> None:
        if self._mmap is None:
            return
        self._mmap[:64] = _HEADER_STRUCT.pack(
            SHM_MAGIC,
            SHM_VERSION,
            self.width,
            self.height,
            self.fps,
            1,
            SHM_FMT_NV12,
            self.width,
            frame_bytes,
            slot,
            self.frame_seq,
            _monotonic_us() if self.owner_pid else 0,
            self.owner_pid,
            0,
        )

    def send_nv12(self, payload: bytes | bytearray | memoryview) -> None:
        if self._mmap is None:
            return
        size = len(payload)
        if size <= 0 or size > SHM_MAX_SLOT:
            return
        next_slot = 1 - self.active_slot
        offset = 64 + next_slot * SHM_MAX_SLOT
        self._mmap[offset : offset + size] = payload
        self.frame_seq += 1
        self.active_slot = next_slot
        self._write_header(frame_bytes=size, slot=next_slot)

    def close(self) -> None:
        if self._mmap is None:
            return
        self.owner_pid = 0
        with contextlib.suppress(Exception):
            self._write_header(frame_bytes=0, slot=self.active_slot)
        with contextlib.suppress(Exception):
            self._mmap.close()
        self._mmap = None


class CameraSink:
    """Feeds decoded phone video to an installed OS virtual-camera device."""

    def __init__(
        self,
        device: str = "",
        dump_path: str = "",
        width: int = 1280,
        height: int = 720,
        fps: int = 30,
    ) -> None:
        self._device = device or ("/dev/video10" if os.path.exists("/dev/video10") else "")
        self._dump_path = dump_path
        self.width = width
        self.height = height
        self.fps = fps
        self._fh = None
        self._proc: subprocess.Popen | None = None
        self._camera = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._stopping = threading.Event()
        self.kind = "none"

    @staticmethod
    def _ffmpeg_path() -> str | None:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            return ffmpeg
        try:
            import imageio_ffmpeg

            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None

    def open(self) -> None:
        if os.name == "nt":
            self._open_windows()
            return

        ffmpeg = self._ffmpeg_path()
        if self._device and ffmpeg:
            try:
                self._proc = subprocess.Popen(
                    [
                        ffmpeg,
                        "-loglevel", "error",
                        "-f", "h264",
                        "-i", "pipe:0",
                        "-f", "v4l2",
                        self._device,
                    ],
                    stdin=subprocess.PIPE,
                )
                self.kind = "ffmpeg-v4l2"
                log.info("camera sink: ffmpeg → %s", self._device)
                return
            except OSError as exc:
                log.warning("ffmpeg pipe failed: %s", exc)
                self._proc = None
        if self._device:
            try:
                self._fh = open(self._device, "wb", buffering=0)
                self.kind = "v4l2-raw"
                log.info("camera sink: %s (raw)", self._device)
                return
            except OSError as exc:
                log.warning("cannot open %s: %s", self._device, exc)
        if self._dump_path:
            self._fh = open(self._dump_path, "wb")
            self.kind = "file"
            log.info("camera sink: dump %s", self._dump_path)
        else:
            log.info("camera sink: disabled (no v4l2loopback target)")

    def _open_windows(self) -> None:
        ffmpeg = self._ffmpeg_path()
        if not ffmpeg:
            log.info("camera sink idle — bundled ffmpeg is unavailable")
            return
        try:
            self._camera = _WinCameraShmWriter(
                width=self.width,
                height=self.height,
                fps=self.fps,
            )
            self._proc = subprocess.Popen(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel", "warning",
                    "-flags", "low_delay",
                    "-threads", "1",
                    "-probesize", "32768",
                    "-analyzeduration", "100000",
                    "-f", "h264",
                    "-framerate", str(self.fps),
                    "-i", "pipe:0",
                    "-an",
                    "-vf", f"scale={self.width}:{self.height}",
                    "-pix_fmt", "nv12",
                    "-f", "rawvideo",
                    "pipe:1",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._stopping.clear()
            self._reader = threading.Thread(
                target=self._pump_windows_frames,
                daemon=True,
                name="southbridge-camera",
            )
            self._reader.start()
            self._stderr_reader = threading.Thread(
                target=self._drain_windows_stderr,
                args=(self._proc,),
                daemon=True,
                name="southbridge-camera-ffmpeg-log",
            )
            self._stderr_reader.start()
            self.kind = "southbridge-camera"
            registered = is_southbridge_camera_registered()
            log.info(
                "camera sink: phone video -> %s (DirectShow registered=%s)",
                SHM_NAME,
                registered,
            )
        except Exception as exc:
            log.info("camera sink idle — Southbridge Camera init failed: %s", exc)
            self._close_windows()

    def _pump_windows_frames(self) -> None:
        frame_size = self.width * self.height * 3 // 2
        output = self._proc.stdout if self._proc else None
        if output is None:
            return
        frames_sent = 0
        while not self._stopping.is_set():
            try:
                raw = self._read_exact(output, frame_size)
                if raw is None:
                    if not self._stopping.is_set():
                        return_code = self._proc.poll() if self._proc else None
                        log.warning("ffmpeg video decoder stopped (exit=%s)", return_code)
                    break
                if self._camera is None:
                    break
                self._camera.send_nv12(raw)
                frames_sent += 1
                if frames_sent == 1:
                    log.info("Southbridge Camera received its first decoded frame")
                elif frames_sent % (self.fps * 2) == 0:
                    log.info(
                        "Southbridge Camera health: delivered=%d frames (30 fps live stream)",
                        frames_sent,
                    )
            except Exception as exc:
                if not self._stopping.is_set():
                    log.warning("Southbridge Camera frame failed: %s", exc)
                break

    def _read_exact(self, output, size: int) -> bytearray | None:
        """Read a full raw frame; anonymous pipes may return short reads."""
        data = bytearray(size)
        view = memoryview(data)
        offset = 0
        while offset < size and not self._stopping.is_set():
            count = output.readinto(view[offset:])
            if not count:
                return None
            offset += count
        return data if offset == size else None

    @staticmethod
    def _drain_windows_stderr(proc: subprocess.Popen) -> None:
        if proc.stderr is None:
            return
        for line in proc.stderr:
            message = line.decode("utf-8", errors="replace").strip()
            if message:
                log.warning("ffmpeg camera decoder: %s", message)

    def _close_windows(self) -> None:
        self._stopping.set()
        proc, self._proc = self._proc, None
        if proc:
            with contextlib.suppress(Exception):
                if proc.stdin:
                    proc.stdin.close()
            try:
                proc.wait(timeout=2)
            except Exception:
                with contextlib.suppress(Exception):
                    proc.kill()
        reader, self._reader = self._reader, None
        if reader and reader is not threading.current_thread():
            reader.join(timeout=2)
        stderr_reader, self._stderr_reader = self._stderr_reader, None
        if stderr_reader and stderr_reader is not threading.current_thread():
            stderr_reader.join(timeout=2)
        camera, self._camera = self._camera, None
        if camera:
            with contextlib.suppress(Exception):
                camera.close()

    def close(self) -> None:
        if os.name == "nt":
            self._close_windows()
        elif self._proc:
            with contextlib.suppress(Exception):
                if self._proc.stdin:
                    self._proc.stdin.close()
            try:
                self._proc.wait(timeout=2)
            except Exception:
                self._proc.kill()
            self._proc = None
        if self._fh:
            self._fh.close()
            self._fh = None
        self.kind = "none"

    def write(self, data: bytes) -> None:
        target = self._proc.stdin if self._proc else self._fh
        if target:
            try:
                target.write(data)
                if self._proc and os.name == "nt":
                    target.flush()
            except (OSError, ValueError, BrokenPipeError) as exc:
                log.warning("camera write failed: %s", exc)
                self.close()
