"""Time the JPEG encode at several widths on a real 1080p frame.

    python tests\\bench_encode_widths.py
"""

from __future__ import annotations

import time

from southbridged.platform_io.display import grab_display, pick_display
from southbridged.plugins.monitor_stream import MonitorStreamPlugin

WIDTHS = (1920, 1600, 1280, 1152, 960, 720)
ROUNDS = 20


def main() -> None:
    target = pick_display("")
    if target is None:
        raise SystemExit("no virtual display attached")
    kind, image = grab_display(target.device, target.bounds, 4096, with_cursor=True)
    if image is None:
        raise SystemExit(f"grab failed ({kind})")
    print(f"source {image.size[0]}x{image.size[1]} kind={kind}")

    from PIL import Image

    plugin = MonitorStreamPlugin(enabled=True)
    for width in WIDTHS:
        frame = image if width >= image.width else image.resize(
            (width, round(image.height * width / image.width)), Image.Resampling.BILINEAR
        )
        plugin._last_payload = b""
        sizes = []
        for _ in range(3):
            t0 = time.perf_counter()
            for _ in range(ROUNDS):
                payload = plugin._encode(frame)
            per = (time.perf_counter() - t0) * 1000.0 / ROUNDS
            sizes.append(per)
        print(f"  width {width:4d}: encode {min(sizes):5.1f} ms  jpeg {len(payload):6d} B")


if __name__ == "__main__":
    main()
