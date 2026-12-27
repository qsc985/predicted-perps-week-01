"""Draw the Steady Perp Compass avatar as a PNG, stdlib only.

A navy disc, a brass compass ring, and a four-point needle whose north
half is teal and south half is coral. Run: python3 avatar_gen.py [out.png]
"""

from __future__ import annotations

import math
from pathlib import Path
import struct
import sys
import zlib

SIZE = 512
NAVY = (13, 27, 48)
BRASS = (201, 162, 75)
TEAL = (45, 212, 191)
CORAL = (251, 113, 133)
CREAM = (245, 240, 225)


def pixel(x: int, y: int) -> tuple[int, int, int]:
    cx = cy = SIZE / 2
    dx, dy = x - cx, y - cy
    dist = math.hypot(dx, dy)
    angle = math.atan2(dy, dx)

    if dist > SIZE * 0.49:
        return NAVY
    # Brass outer ring with tick marks every 30 degrees.
    if dist > SIZE * 0.44:
        tick = abs((angle % (math.pi / 6)) - math.pi / 12)
        if dist > SIZE * 0.465 and tick > 0.10:
            return NAVY
        return BRASS
    if dist > SIZE * 0.425:
        return CREAM

    # Four-point needle: width narrows toward each tip.
    for tip_angle, colour in ((-math.pi / 2, TEAL), (math.pi / 2, CORAL),
                              (0.0, CREAM), (math.pi, CREAM)):
        along = dx * math.cos(tip_angle) + dy * math.sin(tip_angle)
        across = abs(-dx * math.sin(tip_angle) + dy * math.cos(tip_angle))
        reach = SIZE * (0.40 if colour is not CREAM else 0.30)
        if 0 <= along <= reach and across <= (1 - along / reach) * SIZE * 0.075:
            return colour

    if dist < SIZE * 0.045:
        return BRASS
    if dist < SIZE * 0.065:
        return CREAM
    return NAVY


def write_png(path: Path) -> None:
    rows = bytearray()
    for y in range(SIZE):
        rows.append(0)  # filter: none
        for x in range(SIZE):
            rows.extend(pixel(x, y))
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
           + chunk(b"IEND", b""))
    path.write_bytes(png)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("avatar.png")
    write_png(out)
    print(f"wrote {out} ({out.stat().st_size} bytes)")
