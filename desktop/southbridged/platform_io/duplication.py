from __future__ import annotations

import contextlib
import logging
import threading
import time
from typing import Any

log = logging.getLogger("southbridge.platform.duplication")

# The duplicator is a process-wide resource: one camera per display, opened
# lazily while the mirror runs and closed again when it stops so the desktop
# is not duplicated in the background.
_lock = threading.Lock()
_camera: Any = None
_device = ""
_last_ticks: float | None = None
_last_frame: Any = None
_unavailable = False
_retry_after = 0.0
_retry_log_after = 0.0


def _lookup_output(device: str) -> tuple[int, int] | None:
    r"""Map a GDI device name (``\\.\DISPLAY41``) to DXGI device/output indexes."""
    import dxcam
    from dxcam.dxcam import Device, Output

    wanted = device.lower()
    for device_index, adapter in enumerate(dxcam.enum_dxgi_adapters()):
        for output_index, pointer in enumerate(Device(adapter).enum_outputs()):
            candidate = Output(pointer)
            candidate.update_desc()
            if (candidate.devicename or "").lower() == wanted:
                return device_index, output_index
    return None


def _close_locked() -> None:
    global _camera, _device, _last_ticks, _last_frame
    camera, _camera = _camera, None
    _device, _last_ticks, _last_frame = "", None, None
    if camera is not None:
        try:
            camera.stop()
            camera.release()
        except Exception:  # pragma: no cover - teardown is best effort
            pass


def _open_locked(device: str):
    global _camera, _device, _last_ticks, _unavailable, _retry_after, _retry_log_after
    if _camera is not None and _device == device:
        return _camera
    _close_locked()
    if _unavailable or not device:
        return None
    if time.monotonic() < _retry_after:
        return None
    try:
        import dxcam

        found = _lookup_output(device)
        if found is None:
            log.warning("desktop duplication: %s has no DXGI output; using GDI", device)
            _unavailable = True
            return None
        camera = dxcam.create(
            device_idx=found[0],
            output_idx=found[1],
            output_color="RGB",
            processor_backend="numpy",
            max_buffer_len=2,
        )
        camera.start(target_fps=60)
        # The capture thread can die on its first frame when dxcam's processor
        # extension is missing (it then falls back to cv2, which we do not
        # ship).  Catch that here instead of spinning forever on a camera that
        # will never deliver a frame - the caller falls back to GDI.
        for _ in range(25):
            if not camera.is_capturing:
                break
            if camera.latest_frame_time is not None:
                break
            time.sleep(0.01)
        if not camera.is_capturing:
            now = time.monotonic()
            if now >= _retry_log_after:
                log.warning("desktop duplication capture died; using GDI")
                _retry_log_after = now + 30.0
            with contextlib.suppress(Exception):  # teardown is best effort
                camera.release()
            _retry_after = now + 30.0
            return None
    except ImportError:
        log.info("dxcam is not installed; mirroring through GDI")
        _unavailable = True
        return None
    except Exception as exc:
        now = time.monotonic()
        if now >= _retry_log_after:
            log.warning("desktop duplication unavailable, using GDI: %s", exc)
            log.debug("desktop duplication setup failed", exc_info=True)
            _retry_log_after = now + 30.0
        _retry_after = now + 5.0
        return None
    _camera, _device, _last_ticks = camera, device, None
    log.info("desktop duplication started on %s", device)
    return camera


def take_frame(device: str) -> tuple[bool, Any] | None:
    """Copy the newest desktop frame for ``device``.

    ``None`` means duplication cannot be used here and the caller should fall
    back to GDI.  Otherwise ``(fresh, frame)``:

    * ``fresh`` is True when the desktop produced a frame newer than the last
      call and ``frame`` is a new copy owned by the caller;
    * ``fresh`` is False when nothing changed and ``frame`` is the frame the
      caller consumed last time (``None`` before the first one arrives).
    """
    global _last_ticks, _last_frame, _retry_after
    with _lock:
        camera = _open_locked(device)
        if camera is None:
            return None
        if not camera.is_capturing:
            # The thread stopped after the first frame (missing processor
            # backend, display mode change): drop it and use GDI for now.
            log.warning("desktop duplication stopped unexpectedly; using GDI")
            _close_locked()
            _retry_after = time.monotonic() + 5.0
            return None
        try:
            ticks = camera.latest_frame_time
            if ticks is None:
                return False, _last_frame
            if ticks == _last_ticks:
                return False, _last_frame
            frame = camera._peek_latest_buffered_frame(copy=True)
        except Exception as exc:
            log.warning("desktop duplication read failed, rebuilding: %s", exc)
            _close_locked()
            _retry_after = time.monotonic() + 5.0
            return None
        if frame is None:
            return False, _last_frame
        _last_ticks = ticks
        _last_frame = frame
        return True, frame


def release() -> None:
    """Stop duplicating; the next :func:`take_frame` reopens it if still needed."""
    with _lock:
        _close_locked()
