"""Measure + show the legibility of each downscale strategy on real text.

Saves three crops of the same screen area (source, nearest 1280, reduce 960)
and times each path.

    python tests\\bench_legibility.py
"""

from __future__ import annotations

import time

from PIL import Image

from southbridged.platform_io import duplication
from southbridged.platform_io.display import grab_display

OUT = r"C:\Users\Raouf_Rayane\AppData\Local\Temp\opencode"
ROUNDS = 20


def main() -> None:
    # text lives on the primary head; the virtual one is an empty desktop
    device, bounds = r"\\.\DISPLAY1", (0, 0, 1920, 1080)
    kind, image = grab_display(device, bounds, 4096, with_cursor=True)
    if image is None:
        raise SystemExit(f"grab failed ({kind})")
    source = image.copy()
    print(f"source {source.size} kind={kind}")

    # a busy text region (top-left of the desktop)
    box = (60, 60, 660, 360)
    source.crop(box).save(f"{OUT}\\text_source.png")

    nearest = source.resize((1280, 720), Image.Resampling.NEAREST)
    # same screen area, expressed in the resized frame's coordinates
    scale = 1280 / source.width
    near_box = tuple(int(round(v * scale)) for v in box)
    nearest.crop(near_box).save(f"{OUT}\\text_nearest1280.png")

    reduced = source.reduce(2)
    scale = 960 / source.width
    red_box = tuple(int(round(v * scale)) for v in box)
    reduced.crop(red_box).save(f"{OUT}\\text_reduce960.png")
    print(f"nearest={nearest.size} reduce={reduced.size}")

    for label, fn in (
        ("PIL NEAREST ->1280", lambda: source.resize((1280, 720), Image.Resampling.NEAREST)),
        ("PIL reduce(2) ->960", lambda: source.reduce(2)),
        ("PIL BOX ->1280", lambda: source.resize((1280, 720), Image.Resampling.BOX)),
        ("PIL HAMMING ->960", lambda: source.resize((960, 540), Image.Resampling.HAMMING)),
        ("PIL HAMMING ->1280", lambda: source.resize((1280, 720), Image.Resampling.HAMMING)),
    ):
        values = []
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            fn()
            values.append((time.perf_counter() - t0) * 1000)
        values.sort()
        print(f"  {label:24s} mean={sum(values) / len(values):5.1f} ms  min={values[0]:5.1f} ms")

    duplication.release()
    print(f"crops written to {OUT}\\text_*.png")


if __name__ == "__main__":
    main()
