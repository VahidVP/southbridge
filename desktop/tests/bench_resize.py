"""Compare downscale strategies on a real 1920x1080 desktop frame.

    python tests\\bench_resize.py
"""

from __future__ import annotations

import time

from PIL import Image

from southbridged.platform_io.display import pick_display


def timed(label: str, fn, rounds: int = 15) -> None:
    values = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        result = fn()
        values.append((time.perf_counter() - t0) * 1000.0)
        if result is None:
            return
    values.sort()
    print(f"  {label:38s} mean={sum(values) / len(values):6.1f} ms  min={values[0]:5.1f} ms")


def main() -> None:
    from southbridged.platform_io import duplication

    target = pick_display("")
    if target is None:
        raise SystemExit("no virtual display attached")
    taken = duplication.take_frame(target.device)
    duplication.release()
    if taken is None or taken[1] is None:
        raise SystemExit("no frame")
    frame = taken[1]
    image = Image.fromarray(frame)
    print(f"source {image.size} {image.mode}")

    # PIL resamplers, 1920 -> 1280
    for name in ("NEAREST", "BOX", "BILINEAR", "HAMMING", "BICUBIC"):
        resample = getattr(Image.Resampling, name)
        timed(
            f"PIL {name} ->1280",
            lambda resample=resample: image.resize((1280, 720), resample),
        )
    for gap in (2.0, 3.0):
        timed(
            f"PIL BILINEAR reducing_gap={gap}",
            lambda gap=gap: image.resize((1280, 720), Image.Resampling.BILINEAR, reducing_gap=gap),
        )
    timed(
        "PIL HAMMING reducing_gap=2.0",
        lambda: image.resize((1280, 720), Image.Resampling.HAMMING, reducing_gap=2.0),
    )

    # numpy approaches
    import numpy as np

    frame = np.asarray(image)
    ys = (np.arange(720) * (frame.shape[0] / 720)).astype(np.intp)
    xs = (np.arange(1280) * (frame.shape[1] / 1280)).astype(np.intp)
    timed("numpy nearest 1280x720 (precomputed idx)", lambda: frame[ys][:, xs])
    timed("numpy [:, ::2] view (960x540)", lambda: frame[::2, ::2])
    timed(
        "numpy 1280x720 then PIL encode-ready",
        lambda: Image.fromarray(frame[ys][:, xs]),
    )
    sub = frame[::2, ::2]
    timed("PIL fromarray of 960x540 view", lambda: Image.fromarray(sub))
    tiny = Image.fromarray(sub)
    timed("PIL encode 960x540", lambda: tiny.save(_buf(), "JPEG", quality=82))


def _buf():
    import io

    return io.BytesIO()


if __name__ == "__main__":
    main()
