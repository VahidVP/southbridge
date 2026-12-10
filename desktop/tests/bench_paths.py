"""Compare frame paths: how long does one mirror frame really take?

    python tests\\bench_paths.py
"""

from __future__ import annotations

import time

import numpy as np
from PIL import Image

from southbridged.platform_io import duplication
from southbridged.platform_io.display import pick_display

ROUNDS = 40


def stat(values: list[float]) -> str:
    return f"mean={sum(values) / len(values):5.1f} ms  min={min(values):5.1f}  max={max(values):5.1f}"


def main() -> None:
    target = pick_display("")
    if target is None:
        raise SystemExit("no virtual display attached")
    device = target.device

    peek_copy: list[float] = []
    strided: list[float] = []
    fancy: list[float] = []
    fromarray_1920: list[float] = []
    nearest_1280: list[float] = []
    fromarray_960: list[float] = []
    encode_1280: list[float] = []
    encode_960: list[float] = []

    ys = (np.arange(720) * (1080 / 720)).astype(np.intp)
    xs = (np.arange(1280) * (1920 / 1280)).astype(np.intp)

    for _ in range(ROUNDS):
        t0 = time.perf_counter()
        frame = duplication.take_frame(device)[1]
        t1 = time.perf_counter()
        peek_copy.append((t1 - t0) * 1000)

        t0 = time.perf_counter()
        sub = np.ascontiguousarray(frame[::2, ::2])
        t1 = time.perf_counter()
        strided.append((t1 - t0) * 1000)

        t0 = time.perf_counter()
        picked = frame[ys][:, xs]
        t1 = time.perf_counter()
        fancy.append((t1 - t0) * 1000)

        t0 = time.perf_counter()
        big = Image.fromarray(frame)
        t1 = time.perf_counter()
        fromarray_1920.append((t1 - t0) * 1000)

        t0 = time.perf_counter()
        near = big.resize((1280, 720), Image.Resampling.NEAREST)
        t1 = time.perf_counter()
        nearest_1280.append((t1 - t0) * 1000)

        t0 = time.perf_counter()
        small = Image.fromarray(sub)
        t1 = time.perf_counter()
        fromarray_960.append((t1 - t0) * 1000)

        for _ in range(3):
            t0 = time.perf_counter()
            near.save(_buf(), "JPEG", quality=82)
            encode_1280.append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            small.save(_buf(), "JPEG", quality=82)
            encode_960.append((time.perf_counter() - t0) * 1000)
        del picked, big, near, small, sub
        time.sleep(0.004)

    duplication.release()

    print(f"take_frame (copy)     {stat(peek_copy)}")
    print(f"strided [:, ::2]      {stat(strided)}")
    print(f"fancy 1280x720        {stat(fancy)}")
    print(f"fromarray 1920        {stat(fromarray_1920)}")
    print(f"NEAREST -> 1280       {stat(nearest_1280)}")
    print(f"fromarray 960         {stat(fromarray_960)}")
    print(f"encode 1280           {stat(encode_1280)}")
    print(f"encode 960            {stat(encode_960)}")

    copy_path = np.mean(peek_copy) + np.mean(fromarray_1920) + np.mean(nearest_1280) + np.mean(encode_1280)
    view_path = np.mean(peek_copy) + np.mean(strided) + np.mean(fromarray_960) + np.mean(encode_960)
    print(f"PATH 1280 (copy+nearest) = {copy_path:.1f} ms -> {1000 / copy_path:.0f} fps")
    print(f"PATH 960  (copy+stride)   = {view_path:.1f} ms -> {1000 / view_path:.0f} fps")


def _buf():
    import io

    return io.BytesIO()


if __name__ == "__main__":
    main()
