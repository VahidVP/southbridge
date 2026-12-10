"""JPEG settings sweep at 960 px: cost, size, and crops for judging text.

    python tests\\bench_jpeg_text.py
"""

from __future__ import annotations

import io
import time

from PIL import Image

from southbridged.platform_io import duplication
from southbridged.platform_io.display import grab_display

OUT = r"C:\Users\Raouf_Rayane\AppData\Local\Temp\opencode"
CASES = (
    ("q80_420", dict(quality=80, subsampling=2)),
    ("q90_420", dict(quality=90, subsampling=2)),
    ("q80_444", dict(quality=80, subsampling=0)),
    ("q90_444", dict(quality=90, subsampling=0)),
    ("q95_444", dict(quality=95, subsampling=0)),
)
ROUNDS = 25


def main() -> None:
    kind, image = grab_display(r"\\.\DISPLAY1", (0, 0, 1920, 1080), 960, with_cursor=True)
    if image is None:
        raise SystemExit(f"grab failed ({kind})")
    print(f"source {image.size}")

    box = (30, 30, 330, 180)
    for name, opts in CASES:
        buf = io.BytesIO()
        t0 = time.perf_counter()
        for _ in range(ROUNDS):
            buf.seek(0)
            buf.truncate()
            image.save(buf, format="JPEG", optimize=False, **opts)
        ms = (time.perf_counter() - t0) * 1000 / ROUNDS
        print(f"  {name:10s} {ms:5.1f} ms  {buf.tell():6d} B")

        out = io.BytesIO(buf.getvalue())
        Image.open(out).crop(box).resize((600, 300)).save(f"{OUT}\\jpg_{name}.png")

    # how much would a sharpen pass add?
    from PIL import ImageFilter

    for radius, percent in ((1, 120), (1, 200)):
        t0 = time.perf_counter()
        for _ in range(ROUNDS):
            image.filter(ImageFilter.UnsharpMask(radius=radius, percent=percent, threshold=3))
        ms = (time.perf_counter() - t0) * 1000 / ROUNDS
        print(f"  unsharp r={radius} p={percent}   {ms:5.1f} ms")

    duplication.release()
    print(f"crops written to {OUT}\\jpg_*.png")


if __name__ == "__main__":
    main()
