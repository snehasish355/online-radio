"""Draws the app icons (PNG) with the standard library only. Run:  python tools/make_icons.py"""
import math
import struct
import sys
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "static" / "icons"


def png(path, size, rows):
    raw = b"".join(b"\x00" + bytes(r) for r in rows)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    path.write_bytes(data)


def pixel(u, v, rounded, scale):
    """RGBA of one sample at (u, v) in 0..1."""
    if rounded:
        r = 0.22
        cx, cy = min(max(u, r), 1 - r), min(max(v, r), 1 - r)
        if math.hypot(u - cx, v - cy) > r:
            return (0, 0, 0, 0)
    t = (u + v) / 2
    col = [250 + (255 - 250) * t, 45 + (122 - 45) * t, 92 + (69 - 92) * t]
    x, y = (u - 0.5) / scale, (v - 0.5) / scale
    d = math.hypot(x, y)
    white = d < 0.075
    if not white and abs(x) > 0.7 * d:                 # arcs to the left and right only
        for rad in (0.19, 0.31):
            if abs(d - rad) < 0.022:
                white = True
    return (255, 255, 255, 255) if white else (int(col[0]), int(col[1]), int(col[2]), 255)


def render(size, rounded, scale):
    ss = 3
    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    p = pixel((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size, rounded, scale)
                    for i in range(4):
                        acc[i] += p[i]
            n = ss * ss
            a = acc[3] / n
            row += [int(acc[0] / n), int(acc[1] / n), int(acc[2] / n), int(a)]
        rows.append(row)
    return rows


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size, rounded, scale in (("icon-192.png", 192, True, 1.0), ("icon-512.png", 512, True, 1.0),
                                       ("icon-maskable-512.png", 512, False, 1.25)):
        png(OUT / name, size, render(size, rounded, scale))
        print("wrote", OUT / name)


if __name__ == "__main__":
    sys.exit(main())
