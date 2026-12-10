"""Pick the motion-frame JPEG profile closest to the sharp q90 frame."""
import io
import math
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, r"C:\Users\Raouf_Rayane\Documents\GitHub\southbridge\desktop")
from southbridged.platform_io.display import grab_display

DEV, BOUNDS = r"\\.\DISPLAY24", (1920, 0, 3200, 720)


def enc(im, q, sub):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=q, optimize=False, subsampling=sub)
    return buf.getvalue()


def load(data):
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), dtype=np.float32)


def psnr(a, b):
    mse = float(np.mean((a - b) ** 2))
    return 99.0 if mse == 0 else 10 * math.log10(255.0 * 255.0 / mse)


def ssim(a, b):
    h, w, _ = a.shape
    a = a[: h // 8 * 8, : w // 8 * 8]
    b = b[: h // 8 * 8, : w // 8 * 8]
    a = a.reshape(h // 8, 8, w // 8, 8, 3).transpose(0, 2, 1, 3, 4).reshape(-1, 8, 8, 3)
    b = b.reshape(h // 8, 8, w // 8, 8, 3).transpose(0, 2, 1, 3, 4).reshape(-1, 8, 8, 3)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    chans = []
    for ch in range(3):
        x, y = a[..., ch].astype(np.float64), b[..., ch].astype(np.float64)
        mx, my = x.mean(axis=(1, 2)), y.mean(axis=(1, 2))
        vx, vy = x.var(axis=(1, 2)), y.var(axis=(1, 2))
        cov = ((x - mx[:, None, None]) * (y - my[:, None, None])).mean(axis=(1, 2))
        chans.append(((2 * mx * my + c1) * (2 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2)))
    return float(np.mean(chans))


def main():
    kind, img = grab_display(DEV, BOUNDS, 1280, with_cursor=True)
    if img is None:
        raise SystemExit(f"no capture ({kind})")
    print(f"sample: {kind} {img.size}")
    ref = load(enc(img, 90, 0))
    print(f"{'profile':<16} {'bytes':>8} {'psnr':>8} {'ssim':>8}")
    for q, sub, name in [
        (90, 0, "sharp q90 444"),
        (85, 0, "q85 444"),
        (80, 0, "q80 444"),
        (75, 0, "q75 444 (now)"),
        (85, 1, "q85 422"),
        (80, 1, "q80 422"),
        (75, 1, "q75 422"),
        (85, 2, "q85 420"),
        (80, 2, "q80 420"),
    ]:
        data = enc(img, q, sub)
        arr = load(data)
        print(f"{name:<16} {len(data):>8} {psnr(ref, arr):>8.2f} {ssim(ref, arr):>8.4f}")


if __name__ == "__main__":
    main()
