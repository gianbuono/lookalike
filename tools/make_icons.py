"""Draw the extension's shield icons (PNG, 16-128 px) with no image library: the site's holo shield, a tick inside.

    python tools/make_icons.py      # writes extension/icons/icon{16,32,48,128}.png
"""
import pathlib
import struct
import zlib

OUT = pathlib.Path(__file__).resolve().parent.parent / "extension" / "icons"
STOPS = [(0, (0x99, 0x45, 0xff)), (.35, (0x7d, 0x6b, 0xff)), (.65, (0x2f, 0xd8, 0xc0)), (1, (0x14, 0xf1, 0x95))]


def grad(t):
    for (a, ca), (b, cb) in zip(STOPS, STOPS[1:]):
        if t <= b:
            k = (t - a) / (b - a)
            return tuple(round(x + (y - x) * k) for x, y in zip(ca, cb))
    return STOPS[-1][1]


def shield(x, y):
    """Inside the shield outline (28-unit box, as in the site's logo)?"""
    if y < 2.5 or y > 25.5 or x < 4.5 or x > 23.5:
        return False
    top = 2.5 + (6 - 2.5) * abs(x - 14) / 9.5          # the shallow roof
    if y < top:
        return False
    if y <= 13:
        return True
    half = 9.5 * (1 - ((y - 13) / 12.5) ** 1.6)          # the curved sides down to the point
    return abs(x - 14) <= half


def tick(x, y):
    """The check mark: two thick strokes."""
    def seg(ax, ay, bx, by, w):
        dx, dy = bx - ax, by - ay
        t = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        return (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2 <= w * w
    return seg(9.5, 14, 12.6, 17.2, 1.55) or seg(12.6, 17.2, 18.8, 10.6, 1.55)


def png(size):
    ss = 4                                                # supersampling for smooth edges
    rows = []
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            cov = white = 0
            for sy in range(ss):
                for sx in range(ss):
                    x = (px + (sx + .5) / ss) * 28 / size
                    y = (py + (sy + .5) / ss) * 28 / size
                    if shield(x, y):
                        cov += 1
                        white += tick(x, y)
            n = ss * ss
            r, g, b = grad((px + py) / (2 * size))
            w = white / max(cov, 1)
            r, g, b = (round(c + (255 - c) * w) for c in (r, g, b))
            row += bytes([r, g, b, round(255 * cov / n)])
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", raw) + chunk(b"IEND", b"")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for s in (16, 32, 48, 128):
        (OUT / f"icon{s}.png").write_bytes(png(s))
    print("icons written to", OUT)
