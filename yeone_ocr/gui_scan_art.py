"""Vector artwork for the document workspace. No installed fonts or external files."""

from __future__ import annotations

from base64 import b64encode
from functools import lru_cache
from io import BytesIO


@lru_cache(maxsize=3)
def scan_art(size: int) -> str:
    """Transparent 3:2 illustration for a navy background, suitable for tk.PhotoImage."""
    width = int(size * 1.5)
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except ImportError:
        # The package installer is also reachable before Pillow is installed.
        from .gui_art import png_b64

        blank = [(0, 0, 0, 0)] * width
        rows = [blank[:] for _ in range(size)]

        def rect(x0, y0, x1, y1, color):
            x0, y0, x1, y1 = (round(v * size / 224) for v in (x0, y0, x1, y1))
            for row in rows[y0:y1]:
                row[x0:x1] = [color] * (x1 - x0)

        rect(58, 40, 173, 179, (255, 225, 169, 255))
        for x in range(77, 150, 15):
            rect(x, 58, x + 4, 161, (121, 78, 47, 255))
        rect(150, 29, 270, 192, (246, 253, 255, 255))
        for y in range(52, 170, 13):
            rect(169, y, 247, y + 4, (65, 93, 117, 255))
        rect(38, 109, 298, 113, (56, 239, 204, 255))
        return png_b64(width, size, rows)

    # Work in a fixed 336 × 224 drawing space. Supersample the small strokes.
    k = 3

    def xy(*coords):
        return tuple(round(v * k) for v in coords)

    def layer(w=336, h=224):
        return Image.new("RGBA", xy(w, h))

    def box(pen, rect, color, radius=0, outline=None, weight=1):
        pen.rounded_rectangle(xy(*rect), round(k * radius), color, outline, max(1, round(k * weight)))

    def path(pen, points, color, weight=1):
        pen.line(xy(*points), color, max(1, round(k * weight)), joint="curve")

    def polygon(pen, points, color):
        pen.polygon(xy(*points), color)

    def wen(pen, x, y, s, color):
        # 文, drawn as four tapered ink strokes on a 24-unit grid.
        for points in (
            (9, 1, 12, 2, 14, 4, 12, 6, 11, 5),
            (1, 6, 19, 6, 21, 4, 23, 7, 22, 8, 1.5, 8),
            (14, 8, 18, 9, 15, 14, 12, 17, 7, 20, 1, 22, 0.5, 21, 7, 18, 12, 13),
            (6, 9, 8, 9, 12, 14, 18, 18, 24, 20, 21, 23, 15, 20, 10, 15),
        ):
            polygon(pen, [v * s / 24 + (x if n % 2 == 0 else y) for n, v in enumerate(points)], color)

    canvas = layer()
    back = ImageDraw.Draw(canvas)
    for x in range(8, 336, 12):
        for y in range(4, 224, 12):
            strength = 1 - ((x - 168) / 170) ** 2 - ((y - 112) / 112) ** 2
            if strength > 0:
                back.ellipse(xy(x - 0.7, y - 0.7, x + 0.7, y + 0.7), (62, 218, 222, int(180 * strength**0.65)))
    glow = layer()
    ImageDraw.Draw(glow).ellipse(xy(64, 40, 293, 187), (7, 209, 190, 69))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(26 * k)))

    def place(sheet, x, y, angle):
        sheet = sheet.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        left, top = xy(x, y)
        left -= sheet.width // 2
        top -= sheet.height // 2
        shadow = layer()
        shadow.paste((0, 10, 30, 175), (left, top + 6 * k), sheet.getchannel("A"))
        canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(7 * k)))
        canvas.alpha_composite(sheet, (left, top))

    old = layer(122, 148)
    pen = ImageDraw.Draw(old)
    box(pen, (0, 3, 119, 147), "#ba8241", 4)
    box(pen, (2, 0, 121, 144), "#ffe1a9", 4, "#fff3ce")
    box(pen, (10, 10, 113, 134), None, outline="#986437", weight=1.4)
    box(pen, (13, 13, 110, 131), None, outline="#c69056", weight=0.6)
    for x in (28, 44, 60, 76, 92):
        path(pen, (x, 13, x, 131), "#ce995d", 0.6)
    for i in range(6):
        x = 16 + 16 * i
        for j in range((7, 9, 8, 9, 7, 9)[i]):
            y = 17 + 12.6 * j
            if (j + i * 3) % 5 == 0:
                box(pen, (x + 1, y, x + 8, y + 9), None, outline="#68482f", weight=1.3)
                path(pen, (x + 1, y + 4, x + 8, y + 4), "#68482f", 1.2)
            elif (j + i) % 4 == 0:
                path(pen, (x, y + 3, x + 9, y + 3), "#68482f", 1.3)
                path(pen, (x + 4, y, x + 4, y + 9), "#68482f", 1.3)
                path(pen, (x, y + 8, x + 4, y + 3, x + 9, y + 8), "#68482f", 1.15)
            elif (j + i) % 3 == 0:
                wen(pen, x, y, 9, "#68482f")
            else:
                path(pen, (x + 4.5, y, x + 4.5, y + 9), "#68482f", 1.3)
                if (j + i) % 2:
                    box(pen, (x + 0.5, y + 1.5, x + 8.5, y + 6.5), None, outline="#68482f", weight=1.2)
                else:
                    for pos in (0, 4.5, 9):
                        path(pen, (x, y + pos, x + 9, y + pos), "#68482f", 1.2)
    box(pen, (15, 110, 33, 128), "#c54630", 1.5)
    wen(pen, 17, 112, 14, "#ffe1a9")
    place(old, 124, 111, 12)

    modern = layer(128, 164)
    pen = ImageDraw.Draw(modern)
    for d, tone in ((8, "#568fb2"), (4, "#a5c9e1"), (0, "#f7fdff")):
        box(pen, (8 - d, d, 127 - d, 155 + d), tone, 6)
    box(pen, (24, 17, 63, 56), "#cefff4", 3, "#12a490")
    for x in (24, 63):
        for y in (17, 56):
            box(pen, (x - 1.8, y - 1.8, x + 1.8, y + 1.8), "#00977d", 0.8)
    wen(pen, 29, 21, 29, "#083651")
    for y, w, c in ((20, 40, "#183d57"), (32, 31, "#38bba8"), (44, 35, "#a6bfd0")):
        box(pen, (72, y, 72 + w, y + 5), c, 2)
    for i, w in enumerate((86, 78, 90, 73, 89, 84, 65)):
        y = 68 + 10 * i + (6 if i >= 4 else 0)
        box(pen, (24, y, 24 + w, y + 3), "#779cb4" if i < 4 else "#365772", 1.5)
    path(pen, (94, 130, 94, 141), "#067561", 1.6)
    for y in (130, 141):
        path(pen, (91.5, y, 96.5, y), "#067561", 1.3)
    place(modern, 201, 111, -8)

    laser = layer()
    pen = ImageDraw.Draw(laser)
    polygon(pen, (42, 111, 294, 111, 274, 88, 65, 88), (19, 255, 202, 44))
    path(pen, (39, 111, 297, 111), "#13ffca", 8)
    for x in (40, 296):
        pen.ellipse(xy(x - 7, 104, x + 7, 118), "#15ffce")
    canvas.alpha_composite(laser.filter(ImageFilter.GaussianBlur(5 * k)))
    pen = ImageDraw.Draw(canvas)
    path(pen, (35, 111, 301, 111), "#09eeb6", 3)
    path(pen, (39, 110.7, 297, 110.7), "#d1fff5", 1)
    for x in (40, 296):
        pen.ellipse(xy(x - 2.5, 108.5, x + 2.5, 113.5), "#bafff6")
    for x, dx in ((42, 1), (294, -1)):
        for y, dy in ((20, 1), (204, -1)):
            path(pen, (x, y + 17 * dy, x, y + 4 * dy, x + 4 * dx, y, x + 17 * dx, y), "#58f9dc", 2.5)
    output = BytesIO()
    canvas.resize((width, size), Image.Resampling.LANCZOS).save(output, format="PNG")
    return b64encode(output.getvalue()).decode("ascii")
