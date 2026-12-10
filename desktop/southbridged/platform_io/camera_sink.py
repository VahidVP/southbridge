from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import threading
import zlib

log = logging.getLogger("southbridge.platform.camera")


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
            import pyvirtualcam
            import numpy as np

            self._camera = pyvirtualcam.Camera(
                width=self.width,
                height=self.height,
                fps=self.fps,
                fmt=pyvirtualcam.PixelFormat.NV12,
                backend="obs",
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
                args=(np,),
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
            self.kind = "obs-virtual-camera"
            log.info("camera sink: phone video -> %s", self._camera.device)
        except ImportError:
            log.info("camera sink idle — install the Southbridge Windows extras and OBS Virtual Camera")
            self._close_windows()
        except Exception as exc:
            log.info("camera sink idle — OBS Virtual Camera is not ready: %s", exc)
            self._close_windows()

    def _pump_windows_frames(self, numpy) -> None:
        frame_size = self.width * self.height * 3 // 2
        shape = (self.height * 3 // 2, self.width)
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
                frame = numpy.frombuffer(raw, dtype=numpy.uint8).reshape(shape)
                self._camera.send(frame)
                frames_sent += 1
                if frames_sent == 1:
                    log.info("virtual camera received its first decoded frame")
                elif frames_sent % (self.fps * 2) == 0:
                    log.info(
                        "virtual camera health: delivered=%d frames (30 fps live stream)",
                        frames_sent,
                    )
            except Exception as exc:
                if not self._stopping.is_set():
                    log.warning("virtual camera frame failed: %s", exc)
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
