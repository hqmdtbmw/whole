#!/usr/bin/env python3
"""Generate Whole launch assets with the Python standard library only.

Outputs:
  launch/social-preview.png  (1280x640, pure-Python PNG encoder)
  launch/demo.gif            (960x540, pure-Python GIF/LZW encoder)

No downloaded fonts, no image libraries, no network. Text is drawn with
a small hand-defined stroke font so the result is reproducible anywhere
Python 3 runs.
"""

import math
import os
import struct
import zlib

#
#
STATS = {
    "tests": "1590 TESTS",
    "products": "10 PRODUCTS",
    "simulator": "SIMULATOR 603/603",
    "version": "1.0.0-rc5",
}

INK = (16, 16, 18)
INK_PANEL = (28, 28, 32)
YELLOW = (255, 212, 0)
WHITE = (255, 255, 255)
GREY = (178, 178, 184)
GREEN = (84, 214, 130)
RED = (255, 110, 96)

HERE = os.path.dirname(os.path.abspath(__file__))


def oval(cx, cy, rx, ry, n=28):
    pts = []
    for i in range(n + 1):
        a = 2 * math.pi * i / n
        pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    return pts


# Stroke glyphs on a unit box: x 0..0.7, y 0 (cap top) .. 1 (baseline).
# Lowercase x-height is y 0.35..1. Each glyph is a list of polylines.
GLYPHS = {
    "A": [[(0, 1), (0.35, 0), (0.7, 1)], [(0.17, 0.65), (0.53, 0.65)]],
    "B": [[(0, 0), (0, 1)], [(0, 0), (0.42, 0), (0.58, 0.14), (0.58, 0.36),
           (0.42, 0.5), (0, 0.5)], [(0, 0.5), (0.48, 0.5), (0.64, 0.64),
           (0.64, 0.86), (0.48, 1), (0, 1)]],
    "C": [[(0.66, 0.16), (0.46, 0.02), (0.2, 0.06), (0.02, 0.3),
           (0.02, 0.7), (0.2, 0.94), (0.46, 0.98), (0.66, 0.84)]],
    "D": [[(0, 0), (0, 1)], [(0, 0), (0.38, 0), (0.64, 0.26),
           (0.64, 0.74), (0.38, 1), (0, 1)]],
    "E": [[(0.6, 0), (0, 0), (0, 1), (0.6, 1)], [(0, 0.5), (0.5, 0.5)]],
    "F": [[(0.6, 0), (0, 0), (0, 1)], [(0, 0.5), (0.5, 0.5)]],
    "G": [[(0.66, 0.16), (0.46, 0.02), (0.2, 0.06), (0.02, 0.3),
           (0.02, 0.7), (0.2, 0.94), (0.46, 0.98), (0.66, 0.86),
           (0.66, 0.56), (0.42, 0.56)]],
    "H": [[(0, 0), (0, 1)], [(0.65, 0), (0.65, 1)], [(0, 0.5), (0.65, 0.5)]],
    "I": [[(0.32, 0), (0.32, 1)], [(0.08, 0), (0.56, 0)],
          [(0.08, 1), (0.56, 1)]],
    "J": [[(0.64, 0), (0.64, 0.78), (0.5, 0.98), (0.22, 1), (0.02, 0.86)]],
    "K": [[(0, 0), (0, 1)], [(0.64, 0), (0.02, 0.54)],
          [(0.16, 0.44), (0.64, 1)]],
    "L": [[(0, 0), (0, 1), (0.6, 1)]],
    "M": [[(0, 1), (0, 0), (0.35, 0.54), (0.7, 0), (0.7, 1)]],
    "N": [[(0, 1), (0, 0), (0.65, 1), (0.65, 0)]],
    "O": [oval(0.35, 0.5, 0.34, 0.5)],
    "P": [[(0, 1), (0, 0), (0.48, 0), (0.64, 0.16), (0.64, 0.4),
           (0.48, 0.55), (0, 0.55)]],
    "Q": [oval(0.35, 0.5, 0.34, 0.5), [(0.44, 0.74), (0.7, 1.04)]],
    "R": [[(0, 1), (0, 0), (0.48, 0), (0.64, 0.16), (0.64, 0.4),
           (0.48, 0.55), (0, 0.55)], [(0.34, 0.55), (0.64, 1)]],
    "S": [[(0.64, 0.16), (0.44, 0.02), (0.18, 0.08), (0.02, 0.26),
           (0.08, 0.44), (0.58, 0.58), (0.64, 0.78), (0.44, 0.98),
           (0.14, 0.94), (0, 0.84)]],
    "T": [[(0, 0), (0.7, 0)], [(0.35, 0), (0.35, 1)]],
    "U": [[(0, 0), (0, 0.74), (0.18, 0.97), (0.5, 0.97), (0.68, 0.74),
           (0.68, 0)]],
    "V": [[(0, 0), (0.35, 1), (0.7, 0)]],
    "W": [[(0, 0), (0.17, 1), (0.35, 0.36), (0.53, 1), (0.7, 0)]],
    "X": [[(0, 0), (0.65, 1)], [(0.65, 0), (0, 1)]],
    "Y": [[(0, 0), (0.35, 0.46), (0.7, 0)], [(0.35, 0.46), (0.35, 1)]],
    "Z": [[(0, 0), (0.65, 0), (0, 1), (0.65, 1)]],
    "a": [oval(0.28, 0.675, 0.27, 0.325), [(0.55, 0.35), (0.55, 1)]],
    "b": [[(0.02, 0), (0.02, 1)], oval(0.32, 0.675, 0.28, 0.325)],
    "c": [[(0.58, 0.46), (0.4, 0.36), (0.16, 0.42), (0.02, 0.62),
           (0.02, 0.8), (0.16, 0.96), (0.4, 0.99), (0.58, 0.9)]],
    "d": [oval(0.3, 0.675, 0.28, 0.325), [(0.6, 0), (0.6, 1)]],
    "e": [[(0.02, 0.66), (0.6, 0.66), (0.52, 0.44), (0.28, 0.36),
           (0.08, 0.46), (0.02, 0.66), (0.02, 0.84), (0.18, 0.98),
           (0.46, 0.98), (0.6, 0.88)]],
    "f": [[(0.48, 0.14), (0.32, 0.04), (0.16, 0.18), (0.16, 1)],
          [(0, 0.42), (0.42, 0.42)]],
    "g": [oval(0.3, 0.62, 0.28, 0.27), [(0.6, 0.35), (0.6, 0.94),
           (0.44, 1.1), (0.12, 1.08)]],
    "h": [[(0.02, 0), (0.02, 1)], [(0.02, 0.58), (0.16, 0.38),
           (0.44, 0.36), (0.6, 0.56), (0.6, 1)]],
    "i": [[(0.3, 0.35), (0.3, 1)], [(0.3, 0.1), (0.3, 0.16)]],
    "j": [[(0.46, 0.35), (0.46, 0.94), (0.3, 1.1), (0.06, 1.04)],
          [(0.46, 0.1), (0.46, 0.16)]],
    "k": [[(0.02, 0), (0.02, 1)], [(0.56, 0.35), (0.06, 0.7)],
          [(0.16, 0.6), (0.6, 1)]],
    "l": [[(0.3, 0), (0.3, 1), (0.46, 1)]],
    "m": [[(0.02, 1), (0.02, 0.35)], [(0.02, 0.56), (0.14, 0.37),
           (0.3, 0.37), (0.36, 0.56), (0.36, 1)], [(0.36, 0.56),
           (0.48, 0.37), (0.62, 0.4), (0.68, 0.58), (0.68, 1)]],
    "n": [[(0.02, 1), (0.02, 0.35)], [(0.02, 0.56), (0.16, 0.37),
           (0.44, 0.36), (0.6, 0.56), (0.6, 1)]],
    "o": [oval(0.32, 0.675, 0.3, 0.325)],
    "p": [[(0.02, 0.35), (0.02, 1.14)], oval(0.32, 0.58, 0.28, 0.23)],
    "q": [oval(0.3, 0.58, 0.28, 0.23), [(0.6, 0.35), (0.6, 1.14)]],
    "r": [[(0.02, 1), (0.02, 0.35)], [(0.02, 0.56), (0.2, 0.37),
           (0.46, 0.4)]],
    "s": [[(0.56, 0.46), (0.38, 0.36), (0.14, 0.42), (0.04, 0.58),
           (0.12, 0.7), (0.52, 0.78), (0.56, 0.9), (0.36, 0.99),
           (0.1, 0.94), (0.02, 0.86)]],
    "t": [[(0.3, 0.12), (0.3, 0.88), (0.46, 1)], [(0.02, 0.42),
           (0.58, 0.42)]],
    "u": [[(0.02, 0.35), (0.02, 0.8), (0.18, 0.98), (0.44, 0.98),
           (0.6, 0.8), (0.6, 0.35)], [(0.6, 0.35), (0.6, 1)]],
    "v": [[(0.02, 0.35), (0.32, 1), (0.62, 0.35)]],
    "w": [[(0, 0.35), (0.16, 1), (0.32, 0.54), (0.48, 1), (0.64, 0.35)]],
    "x": [[(0.04, 0.35), (0.6, 1)], [(0.6, 0.35), (0.04, 1)]],
    "y": [[(0.02, 0.35), (0.32, 0.74), (0.62, 0.35)],
          [(0.32, 0.74), (0.2, 1.14)]],
    "z": [[(0.04, 0.35), (0.6, 0.35), (0.04, 1), (0.6, 1)]],
    "0": [oval(0.34, 0.5, 0.32, 0.5)],
    "1": [[(0.18, 0.16), (0.4, 0), (0.4, 1)], [(0.14, 1), (0.64, 1)]],
    "2": [[(0.08, 0.18), (0.28, 0.02), (0.52, 0.06), (0.62, 0.26),
           (0.5, 0.48), (0.04, 1), (0.64, 1)]],
    "3": [[(0.08, 0.14), (0.34, 0.02), (0.56, 0.12), (0.56, 0.34),
           (0.38, 0.48), (0.14, 0.48)], [(0.38, 0.48), (0.58, 0.6),
           (0.58, 0.86), (0.36, 1), (0.08, 0.9)]],
    "4": [[(0.46, 1), (0.46, 0), (0.02, 0.66), (0.66, 0.66)]],
    "5": [[(0.62, 0), (0.06, 0), (0.06, 0.44), (0.44, 0.44),
           (0.62, 0.6), (0.62, 0.84), (0.42, 1), (0.06, 0.94)]],
    "6": [[(0.58, 0.14), (0.34, 0.02), (0.12, 0.22), (0.04, 0.6),
           (0.14, 0.92), (0.38, 1), (0.6, 0.88), (0.6, 0.64),
           (0.4, 0.52), (0.1, 0.6)]],
    "7": [[(0.02, 0), (0.66, 0), (0.32, 1)]],
    "8": [oval(0.34, 0.26, 0.26, 0.26), oval(0.34, 0.72, 0.3, 0.28)],
    "9": [[(0.1, 0.86), (0.34, 0.98), (0.56, 0.78), (0.64, 0.4),
           (0.54, 0.08), (0.3, 0), (0.08, 0.12), (0.08, 0.36),
           (0.28, 0.48), (0.58, 0.4)]],
    ".": [[(0.3, 0.96), (0.3, 1.0)]],
    ",": [[(0.32, 0.9), (0.24, 1.08)]],
    ":": [[(0.3, 0.32), (0.3, 0.38)], [(0.3, 0.92), (0.3, 0.98)]],
    ";": [[(0.3, 0.32), (0.3, 0.38)], [(0.32, 0.86), (0.24, 1.06)]],
    "-": [[(0.06, 0.56), (0.58, 0.56)]],
    "/": [[(0.58, 0), (0.1, 1)]],
    "_": [[(0.02, 1.08), (0.66, 1.08)]],
    "(": [[(0.5, 0), (0.26, 0.2), (0.2, 0.5), (0.26, 0.8), (0.5, 1)]],
    ")": [[(0.18, 0), (0.42, 0.2), (0.48, 0.5), (0.42, 0.8), (0.18, 1)]],
    "+": [[(0.34, 0.3), (0.34, 0.8)], [(0.08, 0.55), (0.6, 0.55)]],
    "=": [[(0.06, 0.42), (0.6, 0.42)], [(0.06, 0.66), (0.6, 0.66)]],
    ">": [[(0.1, 0.24), (0.56, 0.54), (0.1, 0.84)]],
    "<": [[(0.56, 0.24), (0.1, 0.54), (0.56, 0.84)]],
    "'": [[(0.32, 0.04), (0.26, 0.24)]],
    '"': [[(0.2, 0.04), (0.14, 0.24)], [(0.46, 0.04), (0.4, 0.24)]],
    "!": [[(0.32, 0), (0.32, 0.7)], [(0.32, 0.94), (0.32, 1.0)]],
    "?": [[(0.08, 0.18), (0.3, 0.02), (0.54, 0.1), (0.58, 0.32),
           (0.34, 0.52), (0.34, 0.68)], [(0.34, 0.94), (0.34, 1.0)]],
    "@": [oval(0.34, 0.52, 0.32, 0.48), oval(0.34, 0.54, 0.16, 0.24)],
    "#": [[(0.24, 0), (0.18, 1)], [(0.5, 0), (0.44, 1)],
          [(0.02, 0.38), (0.66, 0.38)], [(0.02, 0.66), (0.66, 0.66)]],
    "%": [oval(0.18, 0.2, 0.15, 0.18), [(0.62, 0), (0.08, 1)],
          oval(0.5, 0.8, 0.15, 0.18)],
    "&": [[(0.6, 0.9), (0.2, 0.5), (0.14, 0.24), (0.34, 0.04),
           (0.5, 0.2), (0.4, 0.44), (0.08, 0.74), (0.14, 0.96),
           (0.4, 0.98), (0.64, 0.72)]],
    "*": [[(0.34, 0.2), (0.34, 0.8)], [(0.1, 0.34), (0.58, 0.66)],
          [(0.58, 0.34), (0.1, 0.66)]],
    "[": [[(0.48, 0), (0.2, 0), (0.2, 1), (0.48, 1)]],
    "]": [[(0.2, 0), (0.48, 0), (0.48, 1), (0.2, 1)]],
    "|": [[(0.32, 0), (0.32, 1)]],
    "$": [[(0.6, 0.16), (0.38, 0.04), (0.14, 0.14), (0.1, 0.36),
           (0.56, 0.56), (0.6, 0.8), (0.36, 0.96), (0.08, 0.86)],
          [(0.34, 0), (0.34, 1)]],
}

_stamp_cache = {}


def stamp_offsets(r):
    key = round(r, 2)
    if key not in _stamp_cache:
        ri = int(math.ceil(r))
        _stamp_cache[key] = [(dx, dy) for dy in range(-ri, ri + 1)
                             for dx in range(-ri, ri + 1)
                             if dx * dx + dy * dy <= r * r + 0.5]
    return _stamp_cache[key]


class Canvas:
    """RGB canvas (indexed=False) or palette-index canvas (indexed=True)."""

    def __init__(self, w, h, bg, indexed=False, scale=1):
        self.w, self.h, self.indexed, self.scale = w, h, indexed, scale
        self.W, self.H = w * scale, h * scale
        if indexed:
            self.buf = bytearray([bg]) * (self.W * self.H)
        else:
            self.buf = bytearray(bytes(bg) * (self.W * self.H))

    def _set(self, x, y, color):
        if 0 <= x < self.W and 0 <= y < self.H:
            if self.indexed:
                self.buf[y * self.W + x] = color
            else:
                i = (y * self.W + x) * 3
                self.buf[i:i + 3] = bytes(color)

    def rect(self, x, y, w, h, color):
        s = self.scale
        x0, y0 = int(x * s), int(y * s)
        x1, y1 = int((x + w) * s), int((y + h) * s)
        for yy in range(max(0, y0), min(self.H, y1)):
            if self.indexed:
                a = yy * self.W + max(0, x0)
                b = yy * self.W + min(self.W, x1)
                self.buf[a:b] = bytes([color]) * (b - a)
            else:
                for xx in range(max(0, x0), min(self.W, x1)):
                    self._set(xx, yy, color)

    def line(self, x0, y0, x1, y1, color, width=2.0):
        s = self.scale
        x0, y0, x1, y1 = x0 * s, y0 * s, x1 * s, y1 * s
        r = max(0.6, width * s / 2.0)
        offs = stamp_offsets(r)
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, int(dist / max(1.0, r * 0.55)))
        for i in range(steps + 1):
            cx = int(round(x0 + (x1 - x0) * i / steps))
            cy = int(round(y0 + (y1 - y0) * i / steps))
            for dx, dy in offs:
                self._set(cx + dx, cy + dy, color)

    def polyline(self, pts, color, width=2.0):
        for a, b in zip(pts, pts[1:]):
            self.line(a[0], a[1], b[0], b[1], color, width)
        if len(pts) == 1:
            self.line(pts[0][0], pts[0][1], pts[0][0], pts[0][1], color, width)

    def circle(self, cx, cy, r, color, width=2.0, fill=None):
        if fill is not None:
            s = self.scale
            for yy in range(int((cy - r) * s), int((cy + r) * s) + 1):
                dy = yy / s - cy
                if abs(dy) <= r:
                    dx = math.sqrt(r * r - dy * dy)
                    self.rect(cx - dx, yy / s, 2 * dx, 1.0 / s, fill)
        pts = [(cx + r * math.cos(2 * math.pi * i / 48),
                cy + r * math.sin(2 * math.pi * i / 48)) for i in range(49)]
        self.polyline(pts, color, width)

    def _advance(self, ch, size, tracking):
        if ch == " ":
            return size * 0.42
        if ch in "il.,:;'|!":
            return size * 0.46 + tracking
        if ch in "mwMW":
            return size * 0.86 + tracking
        return size * 0.76 + tracking

    def text_width(self, text, size, tracking=0.0):
        return sum(self._advance(ch, size, tracking) for ch in text)

    def text(self, x, y, text, size, color, tracking=0.0, weight=0.11):
        """y is the cap top; glyph height equals size."""
        cx = x
        width = max(1.4, size * weight)
        for ch in text:
            if ch == " ":
                cx += self._advance(ch, size, tracking)
                continue
            glyph = GLYPHS.get(ch)
            if glyph is None:
                glyph = GLYPHS["?"]
            for stroke in glyph:
                pts = [(cx + gx * size, y + gy * size) for gx, gy in stroke]
                self.polyline(pts, color, width)
            cx += self._advance(ch, size, tracking)
        return cx

    def text_centered(self, cx, y, text, size, color, tracking=0.0,
                      weight=0.11):
        w = self.text_width(text, size, tracking)
        return self.text(cx - w / 2, y, text, size, color, tracking, weight)

    def downsampled_rgb(self):
        s = self.scale
        if s == 1:
            return bytes(self.buf)
        out = bytearray(self.w * self.h * 3)
        for y in range(self.h):
            for x in range(self.w):
                r = g = b = 0
                for dy in range(s):
                    base = ((y * s + dy) * self.W + x * s) * 3
                    for dx in range(s):
                        i = base + dx * 3
                        r += self.buf[i]
                        g += self.buf[i + 1]
                        b += self.buf[i + 2]
                o = (y * self.w + x) * 3
                n = s * s
                out[o], out[o + 1], out[o + 2] = r // n, g // n, b // n
        return bytes(out)


def write_png(path, w, h, rgb):
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw += rgb[y * stride:(y + 1) * stride]

    def chunk(kind, data):
        c = struct.pack(">I", len(data)) + kind + data
        return c + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


def make_social_preview():
    c = Canvas(1280, 640, INK, scale=2)
    c.rect(0, 0, 1280, 14, YELLOW)
    # Graph motif, right side: nodes are the product graph.
    nodes = [(1010, 120), (1130, 210), (990, 300), (1120, 390),
             (1015, 485), (1180, 95), (1190, 500)]
    edges = [(0, 1), (0, 2), (1, 3), (2, 3), (2, 4), (3, 4), (0, 5),
             (3, 6), (1, 5)]
    for a, b in edges:
        c.line(nodes[a][0], nodes[a][1], nodes[b][0], nodes[b][1],
               (70, 70, 76), 3)
    for i, (nx, ny) in enumerate(nodes):
        if i in (1, 4):
            c.circle(nx, ny, 17, YELLOW, 4, fill=YELLOW)
        else:
            c.circle(nx, ny, 15, WHITE, 4, fill=INK)
    # Kicker
    c.text(72, 64, "OPEN SOURCE", 30, YELLOW, tracking=6, weight=0.13)
    c.text(72 + c.text_width("OPEN SOURCE", 30, 6) + 26, 64,
           "/ APACHE-2.0", 30, GREY, tracking=6, weight=0.13)
    # Wordmark
    end = c.text(68, 118, "Whole", 168, WHITE, tracking=2, weight=0.115)
    c.rect(end + 6, 118 + 168 - 26, 26, 26, YELLOW)
    # Tagline
    c.text(72, 330, "THE PROGRAM IS THE", 54, WHITE, tracking=3,
           weight=0.12)
    c.text(72, 402, "WHOLE SYSTEM.", 54, YELLOW, tracking=3, weight=0.12)
    c.text(72, 478, "The compiler refuses fragments.", 34, GREY,
           tracking=1, weight=0.1)
    # Honest stat line
    stats = "  /  ".join([STATS["tests"], STATS["products"],
                           STATS["simulator"]])
    c.rect(72, 540, 760, 3, (70, 70, 76))
    c.text(72, 560, stats, 27, WHITE, tracking=2, weight=0.12)
    path = os.path.join(HERE, "social-preview.png")
    size = write_png(path, 1280, 640, c.downsampled_rgb())
    print("social-preview.png 1280x640", size, "bytes")
    return path


# --- GIF (palette indexed, LZW) -------------------------------------------

PALETTE = [INK, INK_PANEL, YELLOW, WHITE, GREY, GREEN, RED,
           (70, 70, 76)] + [(0, 0, 0)] * 248
P_INK, P_PANEL, P_YELLOW, P_WHITE, P_GREY, P_GREEN, P_RED, P_LINE = range(8)


def gif_lzw(indices, min_code=8):
    clear = 1 << min_code
    eoi = clear + 1
    code_size = min_code + 1
    table = {bytes([i]): i for i in range(clear)}
    next_code = eoi + 1
    out_bits = []

    def emit(code):
        out_bits.append((code, code_size))

    emit(clear)
    buf = bytes([indices[0]])
    for px in indices[1:]:
        cand = buf + bytes([px])
        if cand in table:
            buf = cand
        else:
            emit(table[buf])
            if next_code < 4096:
                table[cand] = next_code
                next_code += 1
                if next_code > (1 << code_size) and code_size < 12:
                    code_size += 1
            else:
                emit(clear)
                table = {bytes([i]): i for i in range(clear)}
                next_code = eoi + 1
                code_size = min_code + 1
            buf = bytes([px])
    emit(table[buf])
    emit(eoi)
    packed = bytearray()
    acc = 0
    acc_bits = 0
    for code, size in out_bits:
        acc |= code << acc_bits
        acc_bits += size
        while acc_bits >= 8:
            packed.append(acc & 0xFF)
            acc >>= 8
            acc_bits -= 8
    if acc_bits:
        packed.append(acc & 0xFF)
    return bytes(packed)


def write_gif(path, w, h, frames):
    """frames: list of (index_bytes, delay_centiseconds)."""
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", w, h, 0xF7, 0, 0)
    for rgb in PALETTE:
        out += bytes(rgb)
    out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"
    for indices, delay in frames:
        out += b"\x21\xF9\x04\x04" + struct.pack("<H", delay) + b"\x00\x00"
        out += b"\x2C" + struct.pack("<HHHHB", 0, 0, w, h, 0)
        data = gif_lzw(indices)
        out.append(8)
        for i in range(0, len(data), 255):
            block = data[i:i + 255]
            out.append(len(block))
            out += block
        out.append(0)
    out += b"\x3B"
    with open(path, "wb") as f:
        f.write(bytes(out))
    return len(out)


def terminal_frame(command_lines, output_lines, caption):
    c = Canvas(960, 540, P_INK, indexed=True)
    c.rect(0, 0, 960, 10, P_YELLOW)
    c.rect(48, 44, 864, 392, P_PANEL)
    c.rect(48, 44, 864, 4, P_LINE)
    for i, col in enumerate([P_RED, P_YELLOW, P_GREEN]):
        c.circle(84 + i * 34, 78, 9, col, 2, fill=col)
    c.text(220, 66, "whole - terminal", 24, P_GREY, weight=0.1)
    y = 122
    for i, line in enumerate(command_lines):
        if i == 0:
            c.text(80, y, ">", 30, P_YELLOW, weight=0.13)
        # Continuation lines are one wrapped command, not new prompts.
        c.text(122, y, line, 30, P_WHITE, weight=0.1)
        y += 46
    y += 8
    for text, col in output_lines:
        c.text(80, y, text, 27, col, weight=0.1)
        y += 42
    # Caption strip
    c.rect(0, 462, 960, 78, P_YELLOW)
    c.text_centered(480, 486, caption, 30, P_INK, tracking=1, weight=0.12)
    return bytes(c.buf)


def title_frame(lines, caption):
    c = Canvas(960, 540, P_INK, indexed=True)
    c.rect(0, 0, 960, 10, P_YELLOW)
    nodes = [(790, 110), (870, 200), (770, 300), (860, 390)]
    for a, b in [(0, 1), (0, 2), (1, 3), (2, 3)]:
        c.line(nodes[a][0], nodes[a][1], nodes[b][0], nodes[b][1],
               P_LINE, 3)
    for i, (nx, ny) in enumerate(nodes):
        col = P_YELLOW if i in (1, 2) else P_WHITE
        c.circle(nx, ny, 14, col, 4,
                 fill=P_YELLOW if i in (1, 2) else P_INK)
    y = 120
    for text, size, col in lines:
        c.text(64, y, text, size, col, tracking=2, weight=0.115)
        y += size + 34
    c.rect(0, 462, 960, 78, P_YELLOW)
    c.text_centered(480, 486, caption, 30, P_INK, tracking=1, weight=0.12)
    return bytes(c.buf)


#
SCENES = [
    (["python3 -m whole check",
      "examples/broken.whole"],
     [("8 error(s), 1 warning(s)", P_RED),
      ("W001 product missing targets", P_GREY),
      ("repair: add targets to product", P_GREY),
      ("exit 1 - refused, by design", P_YELLOW)],
     "A fragment does not compile."),
    (["python3 -m whole check",
      "examples/barbershop.whole"],
     [("0 error(s), 4 warning(s)", P_GREEN),
      ("warnings named, never hidden", P_GREY),
      ("open unknown stays visible", P_GREY)],
     "Whole scope, checked clean."),
    (["python3 -m whole simulate",
      "examples/barbershop.whole"],
     [("17/17 scenarios passed", P_GREEN),
      ("empty / error / offline branches", P_GREY),
      ("double-booking refused", P_GREY)],
     "Simulation before build."),
    (["python3 -m whole build",
      "examples/inventory.whole",
      "--out /tmp/whole-demo-build"],
     [("Built from 19 graph nodes", P_GREEN),
      ("index.html  app.css  app.js", P_GREY),
      ("manifests.json  graph.json", P_GREY)],
     "One graph becomes the product."),
    (["python3 -m whole registry-list"],
     [("8 verified modules", P_GREEN),
      ("booking  payments  inventory", P_GREY),
      ("fees  tracking  swiss  + 2 more", P_GREY)],
     "Capabilities pass the gate first."),
    (["python3 -m whole visual",
      "examples/barbershop.whole"],
     [("slop_score 0 - passed", P_GREEN),
      ("1 contrast warning, named", P_YELLOW),
      ("design is a checked property", P_GREY)],
     "Design defaults do not compile."),
    (["python3 -m whole eject",
      "examples/barbershop.whole",
      "--out /tmp/whole-eject"],
     [("Ejected: 7 files", P_GREEN),
      ("a human team can own them", P_GREY),
      ("no Whole dependency", P_GREY)],
     "No lock-in. Eject any time."),
    (["python3 -m whole",
      "model-benchmark briefs"],
     [("3 briefs, hidden checklists", P_WHITE),
      ("headline claim: UNPROVEN", P_YELLOW),
      ("zero model runs so far", P_GREY)],
     "We publish the result win or lose."),
]


def make_demo_gif():
    frames = []
    frames.append((title_frame(
        [("Whole", 120, P_WHITE),
         ("THE PROGRAM IS THE", 40, P_WHITE),
         ("WHOLE SYSTEM.", 40, P_YELLOW)],
        "The compiler refuses fragments."), 190))
    for cmd, out_lines, caption in SCENES:
        frames.append((terminal_frame(cmd, [], caption), 80))
        frames.append((terminal_frame(cmd, out_lines, caption), 170))
    frames.append((title_frame(
        [("Open source.", 64, P_WHITE),
         ("APACHE-2.0", 40, P_YELLOW),
         ("github.com/hqmdtbmw/whole", 30, P_GREY)],
        "Break it in public."), 240))
    path = os.path.join(HERE, "demo.gif")
    size = write_gif(path, 960, 540, frames)
    total = sum(d for _, d in frames) / 100.0
    print("demo.gif 960x540", len(frames), "frames", size, "bytes",
          "loop", total, "s")
    return path


if __name__ == "__main__":
    make_social_preview()
    make_demo_gif()
