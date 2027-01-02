#!/usr/bin/env python3
"""Draw the app icon source (1024 px) and the tray template icon with no dependencies.

    python3 app/scripts/make-icons.py && (cd app && npx tauri icon src-tauri/icons/source.png)

Supersampled signed-distance shapes, written as PNG with zlib.
"""

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"


def png(path, w, h, px):
    raw = b"".join(b"\x00" + bytes(px[y * w * 4 : (y + 1) * w * 4]) for y in range(h))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(data)


def rrect(x, y, cx, cy, hw, hh, r):
    """Signed distance to a rounded rectangle centred at cx, cy."""
    qx = abs(x - cx) - (hw - r)
    qy = abs(y - cy) - (hh - r)
    ox, oy = max(qx, 0.0), max(qy, 0.0)
    return (ox * ox + oy * oy) ** 0.5 + min(max(qx, qy), 0.0) - r


def circle(x, y, cx, cy, r):
    return ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 - r


def render(size, shade, ss=3):
    px = bytearray(size * size * 4)
    for j in range(size):
        for i in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sj in range(ss):
                for si in range(ss):
                    x = (i + (si + 0.5) / ss) / size
                    y = (j + (sj + 0.5) / ss) / size
                    c = shade(x, y)
                    if c:
                        a = c[3]
                        for k in range(3):
                            acc[k] += c[k] * a
                        acc[3] += a
            n = ss * ss
            a = acc[3] / n
            o = (j * size + i) * 4
            if a > 0:
                for k in range(3):
                    px[o + k] = max(0, min(255, round(acc[k] / acc[3])))
            px[o + 3] = max(0, min(255, round(a * 255)))
    return px


def app_icon(x, y):
    # macOS grid: 824/1024 body, 185 px corner radius.
    if rrect(x, y, 0.5, 0.5, 0.4023, 0.4023, 0.1807) > 0:
        return None
    t = y
    bg = (28 - 14 * t, 29 - 14 * t, 36 - 16 * t)
    # The island: a pill with a live dot and three wave bars.
    if rrect(x, y, 0.5, 0.5, 0.27, 0.085, 0.085) <= 0:
        if circle(x, y, 0.315, 0.5, 0.032) <= 0:
            return (52, 199, 89, 1.0)
        for k, hgt in enumerate((0.03, 0.05, 0.036, 0.022)):
            if rrect(x, y, 0.43 + k * 0.055, 0.5, 0.011, hgt, 0.011) <= 0:
                return (52, 199, 89, 1.0)
        return (250, 250, 252, 1.0)
    return (*bg, 1.0)


def tray_icon(x, y):
    # Template image: black + alpha. A pill outline with a filled dot.
    d = rrect(x, y, 0.5, 0.5, 0.42, 0.2, 0.2)
    if circle(x, y, 0.3, 0.5, 0.085) <= 0:
        return (0, 0, 0, 1.0)
    if -0.075 <= d <= 0:
        return (0, 0, 0, 1.0)
    return None


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    png(OUT / "source.png", 1024, 1024, render(1024, app_icon, ss=2))
    png(OUT / "tray.png", 44, 44, render(44, tray_icon, ss=4))
    print("wrote", OUT / "source.png", OUT / "tray.png")
