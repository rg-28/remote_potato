"""Regenerates src/icons/*.png (no Pillow needed). Run: python tools/make_icons.py"""

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "icons"
SS = 4  # supersampling factor for anti-aliasing


def inside(x, y):
    """Colour at normalised coords (0..1), or None for transparent."""
    # rounded-square background
    r = 0.2
    cx, cy = min(max(x, r), 1 - r), min(max(y, r), 1 - r)
    if (x - cx) ** 2 + (y - cy) ** 2 > r * r:
        return None
    color = (16, 18, 23)
    # potato
    if ((x - 0.5) / 0.33) ** 2 + ((y - 0.53) / 0.4) ** 2 <= 1:
        color = (201, 139, 63)
        # play triangle
        if 0.42 <= x <= 0.62 and abs(y - 0.55) <= (0.62 - x) * 0.6:
            color = (16, 18, 23)
    return color


def render(size):
    rows = []
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(SS):
                for sx in range(SS):
                    c = inside((px + (sx + 0.5) / SS) / size, (py + (sy + 0.5) / SS) / size)
                    if c:
                        acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]; acc[3] += 255
            n = SS * SS
            a = acc[3] // n
            k = max(1, acc[3] // 255)
            row += bytes([acc[0] // k, acc[1] // k, acc[2] // k, a]) if a else bytes(4)
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (16, 32, 48, 128):
        (OUT / f"icon-{size}.png").write_bytes(render(size))
        print("wrote", OUT / f"icon-{size}.png")
