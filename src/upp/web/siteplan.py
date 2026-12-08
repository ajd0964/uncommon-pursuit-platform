"""Site plans (decision 0029): reading an uploaded plan's size, and drawing the invented plan
the demonstration uses. No imaging library is needed: PNG and JPEG headers are read directly,
and the demonstration plan is written as a plain PNG."""

from __future__ import annotations

import hashlib
import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_FRAMES = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


class PlanRefused(ValueError):
    """The file is not a PNG or JPEG image the plan can use."""


def image_facts(data: bytes) -> tuple[str, int, int]:
    """The media type, width and height of a PNG or JPEG, read from its header."""
    if data.startswith(PNG_SIGNATURE) and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return "image/png", w, h
    if data.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01, 0xFF) or 0xD0 <= marker <= 0xD7:
                i += 1 if marker == 0xFF else 2
                continue
            (length,) = struct.unpack(">H", data[i + 2 : i + 4])
            if marker in JPEG_FRAMES:
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return "image/jpeg", w, h
            i += 2 + length
    raise PlanRefused("not a PNG or JPEG image")


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _png(width: int, height: int, pixels: bytearray) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        return struct.pack(">I", len(body)) + kind + body + crc

    stride = width * 3
    raw = b"".join(b"\x00" + bytes(pixels[y * stride : (y + 1) * stride]) for y in range(height))
    return (
        PNG_SIGNATURE
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def _rect(px: bytearray, width: int, x0: int, y0: int, x1: int, y1: int, rgb) -> None:
    row = bytes(rgb) * (x1 - x0)
    for y in range(y0, y1):
        start = (y * width + x0) * 3
        px[start : start + len(row)] = row


# The invented community: six streets running east to west off a spine road, home sites on
# both sides, the clubhouse and pool at the entrance. Sites are placed in site-number order.
WIDTH, HEIGHT = 1600, 1040
STREET_Y = [130 + k * 150 for k in range(6)]
SITE_X0, SITE_STEP, PER_SIDE = 160, 70, 20


def demo_positions(count: int) -> list[tuple[float, float]]:
    """Where the demonstration plan puts its home sites, in site-number order, as fractions
    of the plan's width and height."""
    out = []
    for n in range(count):
        street, k = divmod(n, PER_SIDE * 2)
        side, i = divmod(k, PER_SIDE)
        if street >= len(STREET_Y):
            break
        y = STREET_Y[street] + (-40 if side == 0 else 40)
        x = SITE_X0 + i * SITE_STEP
        out.append((round(x / WIDTH, 5), round(y / HEIGHT, 5)))
    return out


def demo_plan(count: int) -> bytes:
    """A PNG of the invented community's plan, with a lot drawn for each of `count` sites."""
    ground, street, lot, line = (244, 242, 237), (205, 201, 193), (233, 229, 221), (190, 184, 174)
    green, building, water = (214, 224, 205), (216, 208, 222), (196, 220, 228)
    px = bytearray(bytes(ground) * (WIDTH * HEIGHT))
    _rect(px, WIDTH, 0, 0, WIDTH, 40, green)
    _rect(px, WIDTH, 0, HEIGHT - 40, WIDTH, HEIGHT, green)
    _rect(px, WIDTH, 92, 40, 116, HEIGHT - 40, street)
    for y in STREET_Y:
        _rect(px, WIDTH, 92, y - 11, WIDTH - 40, y + 11, street)
    for x, y in demo_positions(count):
        cx, cy = int(x * WIDTH), int(y * HEIGHT)
        _rect(px, WIDTH, cx - 31, cy - 26, cx + 31, cy + 26, line)
        _rect(px, WIDTH, cx - 30, cy - 25, cx + 30, cy + 25, lot)
    _rect(px, WIDTH, 14, 930, 80, 990, building)
    _rect(px, WIDTH, 14, 870, 80, 915, water)
    return _png(WIDTH, HEIGHT, px)
