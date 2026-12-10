"""Stage-by-stage timing of one mirror frame (capture -> 1280 JPEG).

    python tests\\bench_stages.py
"""

from __future__ import annotations

import importlib.util
import pathlib
import threading
import time

from southbridged.platform_io import duplication
from southbridged.platform_io.display import grab_display, pick_display
from southbridged.plugins.monitor_stream import MonitorStreamPlugin

ROUNDS = 60


def _motion(bounds):
    """Reuse the shuttling window from the ceiling bench so frames stay fresh."""
    spec = importlib.util.spec_from_file_location(
        "bench_ceiling", pathlib.Path(__file__).with_name("bench_ceiling.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stop = threading.Event()
    thread = threading.Thread(target=module.shuffle, args=(stop, bounds), daemon=True)
    thread.start()
    time.sleep(0.8)
    return stop, thread


def main() -> None:
    target = pick_display("")
    if target is None:
        raise SystemExit("no virtual display attached")
    device, bounds = target.device, target.bounds
    stop, thread = _motion(bounds)
    plugin = MonitorStreamPlugin(enabled=True)
    width = plugin.max_width

    from PIL import Image

    times: dict[str, list[float]] = {
        k: [] for k in ("take", "fromarray", "resize", "encode")
    }
    got = 0
    for _ in range(ROUNDS):
        t0 = time.perf_counter()
        taken = duplication.take_frame(device)
        t1 = time.perf_counter()
        if taken is None or taken[1] is None:
            continue
        frame = taken[1]
        image = Image.fromarray(frame)
        t2 = time.perf_counter()
        if image.width != width:
            image = image.resize(
                (width, max(1, round(image.height * width / image.width))),
                Image.Resampling.NEAREST,
            )
        t3 = time.perf_counter()
        plugin._encode(image)
        t4 = time.perf_counter()
        times["take"].append((t1 - t0) * 1000)
        times["fromarray"].append((t2 - t1) * 1000)
        times["resize"].append((t3 - t2) * 1000)
        times["encode"].append((t4 - t3) * 1000)
        got += 1
        time.sleep(0.004)

    duplication.release()

    print(f"fresh frames {got}/{ROUNDS}")
    for stage, values in times.items():
        if values:
            print(f"  {stage:10s} mean={sum(values) / len(values):6.1f} ms  max={max(values):6.1f} ms")

    # and the whole path exactly as the plugin does it
    started = time.monotonic()
    loops = 0
    kinds: dict[str, int] = {}
    while time.monotonic() - started < 6.0:
        kind, image = grab_display(device, bounds, width, with_cursor=True)
        kinds[kind] = kinds.get(kind, 0) + 1
        if image is not None:
            plugin._encode(image)
        loops += 1
        if kind == "idle":
            time.sleep(0.002)
    elapsed = time.monotonic() - started
    stop.set()
    thread.join(timeout=2)
    duplication.release()
    print(f"full loop {loops} iters in {elapsed:.1f}s = {loops / elapsed:.1f}/s kinds={kinds}")


if __name__ == "__main__":
    main()
