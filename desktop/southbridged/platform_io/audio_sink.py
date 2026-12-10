from __future__ import annotations

import contextlib
import logging
import os
import queue
import shutil
import subprocess
import threading

log = logging.getLogger("southbridge.platform.audio")

FIFO_PATH = "/tmp/southbridge_mic.pcm"
SOURCE_NAME = "southbridge_mic"
UNITRA_RENDER_EXACT = "speakers (unitra virtual audio cable)"
UNITRA_RENDER_HINTS = ("unitra virtual audio cable", "unitra speaker")
UNITRA_CAPTURE_NAME = "Microphone Array (Unitra Virtual Audio Cable)"
MIC_FRAME_SAMPLES = 480  # 10 ms at 48 kHz.
UNITRA_CHANNELS = 2


def select_windows_render_device(
    devices: list[dict] | tuple[dict, ...],
    *,
    min_channels: int = 1,
) -> tuple[dict | None, str, str]:
    """Pick the built-in Unitra Virtual Audio Cable render endpoint on Windows.

    Returns ``(device_info_or_none, kind, paired_capture_name)`` where ``kind``
    is ``"unitra-virtual-mic"`` or ``"none"``.
    """
    valid: list[dict] = []
    for info in devices:
        if int(info.get("maxOutputChannels", 0) or 0) < min_channels:
            continue
        name = str(info.get("name", "")).lower()
        if "loopback" in name or "microphone" in name:
            continue
        valid.append(info)

    exact = next(
        (d for d in valid if str(d.get("name", "")).lower() == UNITRA_RENDER_EXACT),
        None,
    )
    if exact is not None:
        return exact, "unitra-virtual-mic", UNITRA_CAPTURE_NAME

    matched = next(
        (
            d
            for d in valid
            if any(hint in str(d.get("name", "")).lower() for hint in UNITRA_RENDER_HINTS)
        ),
        None,
    )
    if matched is not None:
        return matched, "unitra-virtual-mic", UNITRA_CAPTURE_NAME
    return None, "none", ""


def probe_windows_mic_backend() -> dict[str, str]:
    """Return active Windows virtual mic status without keeping streams open."""
    if os.name != "nt":
        return {
            "backend": "pulse" if shutil.which("pactl") else "none",
            "render_device": "",
            "capture_device": SOURCE_NAME,
        }
    devices: list[dict] = []
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.constants import CLSID_MMDeviceEnumerator, EDataFlow
        from pycaw.pycaw import AudioUtilities, IMMDeviceEnumerator

        with contextlib.suppress(Exception):
            comtypes.CoInitialize()
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        col = enum.EnumAudioEndpoints(EDataFlow.eRender.value, 1)  # DEVICE_STATE_ACTIVE
        for idx in range(col.GetCount()):
            dev = AudioUtilities.CreateDevice(col.Item(idx))
            name = getattr(dev, "FriendlyName", None)
            if name:
                devices.append({"index": idx, "name": str(name), "maxOutputChannels": 2})
    except Exception:
        try:
            import pyaudiowpatch as pyaudio

            pa = pyaudio.PyAudio()
            try:
                wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
                wasapi_index = wasapi.get("index") if wasapi else None
                for idx in range(pa.get_device_count()):
                    info = pa.get_device_info_by_index(idx)
                    if info.get("hostApi") == wasapi_index:
                        devices.append(info)
            finally:
                pa.terminate()
        except Exception:
            return {"backend": "none", "render_device": "", "capture_device": ""}

    selected, _kind, capture_name = select_windows_render_device(devices, min_channels=1)
    if selected is None:
        return {"backend": "none", "render_device": "", "capture_device": ""}
    return {
        "backend": "unitra",
        "render_device": str(selected.get("name", "")),
        "capture_device": capture_name,
    }


def _ensure_windows_render_unmuted(device_name: str) -> bool:
    """Unmute and restore low volume on the virtual render endpoint so audio flows to mic."""
    if os.name != "nt" or not device_name:
        return False
    target_lower = device_name.strip().lower()
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.constants import CLSID_MMDeviceEnumerator, EDataFlow
        from pycaw.pycaw import AudioUtilities, IMMDeviceEnumerator

        with contextlib.suppress(Exception):
            comtypes.CoInitialize()
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        col = enum.EnumAudioEndpoints(EDataFlow.eRender.value, 1)
        for idx in range(col.GetCount()):
            dev = AudioUtilities.CreateDevice(col.Item(idx))
            fname = str(getattr(dev, "FriendlyName", "") or "").strip()
            if fname.lower() != target_lower and target_lower not in fname.lower():
                continue
            vol = getattr(dev, "EndpointVolume", None)
            if vol is None:
                continue
            changed = False
            if int(vol.GetMute()):
                vol.SetMute(0, None)
                changed = True
            if float(vol.GetMasterVolumeLevelScalar()) < 0.05:
                vol.SetMasterVolumeLevelScalar(1.0, None)
                changed = True
            if changed:
                log.info("unmuted virtual audio endpoint %s for mic loopback", fname)
            return True
    except Exception as exc:
        log.debug("could not inspect EndpointVolume for %s: %s", device_name, exc)
    return False


class AudioSink:
    """Feeds phone PCM into a desktop virtual microphone.

    Linux  : creates a PulseAudio/PipeWire `module-pipe-source` exposed as the
             `southbridge_mic` source (select it as mic in any app).
    Windows: streams PCM into the built-in Unitra Virtual Audio Cable driver
             (exposed as Microphone Array (Unitra Virtual Audio Cable)).
    """

    def __init__(self, sample_rate: int = 48000, channels: int = 1) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self._fh = None
        self._stream = None
        self._windows_input_channels = channels
        self._windows_output_channels = channels
        self._module_id: str = ""
        self._write_queue: queue.Queue[bytes | None] | None = None
        self._writer_thread: threading.Thread | None = None
        self._dropped_chunks = 0
        self.kind = "none"
        self.device_name = ""
        self.capture_device_name = ""

    def open(self) -> None:
        if os.name == "nt":
            self._open_windows()
        else:
            self._open_pulsed()
        log.info(
            "audio sink ready (%d Hz, %d ch) backend=%s",
            self.sample_rate,
            self.channels,
            self.kind,
        )

    def _open_pulsed(self) -> None:
        pactl = shutil.which("pactl")
        if not pactl:
            log.info("pactl not found — mic sink disabled (install pulseaudio/pipewire-pulse)")
            return
        try:
            if os.path.exists(FIFO_PATH):
                os.remove(FIFO_PATH)
            os.mkfifo(FIFO_PATH)
            result = subprocess.run(
                [
                    pactl,
                    "load-module",
                    "module-pipe-source",
                    f"source_name={SOURCE_NAME}",
                    f"file={FIFO_PATH}",
                    "format=s16le",
                    f"rate={self.sample_rate}",
                    f"channels={self.channels}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self._module_id = result.stdout.strip()
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("pipe-source setup failed: %s", exc)
            return
        try:
            # O_RDWR|NONBLOCK: succeeds even before an app opens the source for read.
            self._fh = os.open(FIFO_PATH, os.O_RDWR | os.O_NONBLOCK)
            self.kind = "pulse-pipe-source"
        except OSError as exc:
            log.warning("fifo open failed: %s", exc)

    def _open_windows(self) -> None:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            log.info("mic sink idle — `pip install pyaudiowpatch` for a virtual mic")
            return
        try:
            pa = pyaudio.PyAudio()
            self._pa = pa
            wasapi_devices = []
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            wasapi_index = wasapi.get("index") if wasapi else None
            for index in range(pa.get_device_count()):
                info = pa.get_device_info_by_index(index)
                if info.get("hostApi") != wasapi_index or info.get("maxOutputChannels", 0) < self.channels:
                    continue
                wasapi_devices.append(info)
            target, selected_kind, capture_name = select_windows_render_device(
                wasapi_devices,
                min_channels=self.channels,
            )
            if target is None:
                log.info(
                    "Unitra Virtual Audio Cable render endpoint not found; re-run Southbridge Setup"
                )
                pa.terminate()
                self._pa = None
                return
            render_name = str(target.get("name", "unknown"))
            _ensure_windows_render_unmuted(render_name)
            log.info(
                "virtual mic render endpoint selected (%s): %s (%.0f Hz, capture=%s)",
                selected_kind,
                render_name,
                float(target.get("defaultSampleRate", self.sample_rate)),
                capture_name,
            )
            self._windows_output_channels = min(
                UNITRA_CHANNELS, int(target.get("maxOutputChannels", UNITRA_CHANNELS))
            )
            try:
                self._stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=self._windows_output_channels,
                    rate=self.sample_rate,
                    output=True,
                    output_device_index=target["index"],
                    frames_per_buffer=MIC_FRAME_SAMPLES,
                )
            except Exception:
                if self._windows_output_channels <= 1:
                    raise
                log.warning("virtual mic render rejected stereo PCM; retrying mono output")
                self._windows_output_channels = 1
                self._stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=self._windows_output_channels,
                    rate=self.sample_rate,
                    output=True,
                    output_device_index=target["index"],
                    frames_per_buffer=MIC_FRAME_SAMPLES,
                )
            # Low-latency queue: small bound avoids lag buildup while absorbing jitter.
            self._write_queue = queue.Queue(maxsize=16)
            self._writer_thread = threading.Thread(
                target=self._write_windows_audio,
                daemon=True,
                name="southbridge-mic-output",
            )
            self._writer_thread.start()
            self.kind = selected_kind
            self.device_name = render_name
            self.capture_device_name = capture_name
        except Exception as exc:
            log.warning("windows mic sink failed: %s", exc)

    def _write_windows_audio(self) -> None:
        output = self._stream
        pending = self._write_queue
        if output is None or pending is None:
            return
        written = 0
        while True:
            chunk = pending.get()
            if chunk is None:
                return

            # Zero-latency drain: if audio has backed up (> 1 chunk = > 10ms),
            # drain old chunks so the output is always 100% live in real-time.
            while pending.qsize() > 1:
                try:
                    chunk = pending.get_nowait()
                except queue.Empty:
                    break

            try:
                pcm = chunk
                if self._windows_input_channels == 1 and self._windows_output_channels == 2:
                    pcm = self._mono_to_stereo(chunk)
                output.write(pcm, exception_on_underflow=False)
                written += 1
                if written == 1:
                    log.info(
                        "Unitra mic received first phone audio chunk (%d mono bytes → %d output bytes)",
                        len(chunk),
                        len(pcm),
                    )
            except Exception as exc:
                log.warning("Unitra audio write failed: %s", exc)

    @staticmethod
    def _mono_to_stereo(pcm: bytes) -> bytes:
        """Duplicate signed 16-bit mono samples onto both Unitra output channels."""
        usable = len(pcm) & ~1
        stereo = bytearray(usable * 2)
        for source in range(0, usable, 2):
            target = source * 2
            stereo[target : target + 2] = pcm[source : source + 2]
            stereo[target + 2 : target + 4] = pcm[source : source + 2]
        return bytes(stereo)

    def close(self) -> None:
        pending, self._write_queue = self._write_queue, None
        writer, self._writer_thread = self._writer_thread, None
        if pending is not None:
            # Drop stale buffered audio on shutdown; queued speech should not play later.
            while True:
                try:
                    pending.get_nowait()
                except queue.Empty:
                    break
            with contextlib.suppress(queue.Full):
                pending.put_nowait(None)
        if writer is not None:
            writer.join(timeout=1.0)
        if self._fh is not None:
            with contextlib.suppress(OSError):
                os.close(self._fh)
            self._fh = None
        if self._module_id:
            pactl = shutil.which("pactl")
            if pactl:
                with contextlib.suppress(subprocess.SubprocessError, OSError):
                    subprocess.run(
                        [pactl, "unload-module", self._module_id],
                        check=False,
                        capture_output=True,
                        timeout=5,
                    )
            self._module_id = ""
            if os.path.exists(FIFO_PATH):
                with contextlib.suppress(OSError):
                    os.remove(FIFO_PATH)
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if getattr(self, "_pa", None):
            with contextlib.suppress(Exception):
                self._pa.terminate()
            self._pa = None
        self.kind = "none"
        self.device_name = ""
        self.capture_device_name = ""

    def write(self, data: bytes) -> None:
        if self._fh is not None:
            with contextlib.suppress(OSError):
                os.write(self._fh, data)
        elif self._stream is not None:
            pending = self._write_queue
            if pending is None:
                return
            try:
                pending.put_nowait(bytes(data))
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    pending.get_nowait()
                self._dropped_chunks += 1
                if self._dropped_chunks == 1 or self._dropped_chunks % 50 == 0:
                    log.warning("Unitra audio queue overrun; dropped %d chunks", self._dropped_chunks)
                with contextlib.suppress(queue.Full):
                    pending.put_nowait(bytes(data))
