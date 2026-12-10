from __future__ import annotations

import logging
import shutil
import subprocess

log = logging.getLogger("southbridge.platform.backlight")


class BacklightController:
    def __init__(self) -> None:
        self._ddcutil = shutil.which("ddcutil")

    def open(self) -> None:
        log.info("backlight backend: %s", "ddcutil" if self._ddcutil else "none")

    def close(self) -> None:
        pass

    def set_brightness(self, percent: int) -> None:
        percent = max(0, min(100, percent))
        if self._ddcutil:
            try:
                subprocess.run(
                    [self._ddcutil, "setvcp", "10", str(percent)],
                    check=False,
                    capture_output=True,
                    timeout=3,
                )
                return
            except (subprocess.SubprocessError, OSError) as exc:
                log.warning("ddcutil failed: %s", exc)
        log.debug("backlight %d%% (no ddcutil backend)", percent)
