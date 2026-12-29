"""Pen lines that a reader drew beside or under the print of a page.

A long stroke that no glyph has is traced along its middle, and only the width of the pen is lifted, so that the glyphs
it touches keep their strokes. A glyph stroke that lies wholly under the pen goes with it: the lifted picture is
for an engine that a line confuses, or for a second reading, never the only one."""
from __future__ import annotations

from dataclasses import dataclass

MARKED = 2                       # pen strokes that make a page one that a reader has written on
LONG = 2.2                       # glyphs a stroke must run along
WORK = 22                        # glyph height, in pixels, at which strokes are looked for


@dataclass
class Stroke:
    upright: bool
    start: int                   # along the stroke, in pixels of the page
    middle: object               # its middle across, for every pixel along
    width: float
    pen: bool = False            # drawn by hand; False: may be a printed rule

    @property
    def end(self):
        return self.start + len(self.middle)


def glyph(ink):
    """Usual glyph height of a page, 0 without print."""
    import cv2
    high = max(ink.shape)
    _n, _labels, stats, _c = cv2.connectedComponentsWithStats(ink)
    sizes = sorted(max(w, h) for _x, _y, w, h, _a in stats[1:].tolist() if high * .004 < max(w, h) < high * .035)
    return sizes[int(len(sizes) * .8)] if len(sizes) > 20 else 0


def _smooth(values, size):
    import numpy as np
    size = max(3, int(size) | 1)
    return np.median(np.lib.stride_tricks.sliding_window_view(np.pad(values, size // 2, mode="edge"), size), axis=1)


def _along(ink, em, upright):
    """Upright strokes of ``ink`` (turned by the caller for level ones)."""
    import cv2
    import numpy as np
    scale = min(1.0, WORK / em)
    small = ink if scale == 1 else (cv2.resize(ink * 255, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) > 90).astype("uint8")
    unit = em * scale
    length, found = max(8, int(1.6 * unit)), np.zeros_like(small)
    for lean in range(-2, 3):                            # a hand leans a little
        kernel = np.zeros((length, 2 * abs(lean) + 1), "uint8")
        cv2.line(kernel, (abs(lean) - lean, 0), (abs(lean) + lean, length - 1), 1, 1)
        found |= cv2.morphologyEx(small, cv2.MORPH_OPEN, kernel)
    found = cv2.morphologyEx(found, cv2.MORPH_CLOSE, np.ones((max(3, int(.5 * unit)), 3), "uint8"))
    count, labels, stats, _c = cv2.connectedComponentsWithStats(found)
    out = []
    for k in range(1, count):
        x, y, wide, high, _area = stats[k]
        if high < LONG * unit:
            continue
        here = (labels[y:y + high, x:x + wide] == k) & (small[y:y + high, x:x + wide] > 0)
        across = here.sum(1)
        if (across > 0).mean() < .8:
            continue
        width = float(np.median(across[across > 0]))
        plain = (across > 0) & (across <= 1.35 * width + 1)
        if width > .4 * unit or plain.mean() < .35:
            continue
        rows = np.arange(high)
        middle = np.interp(rows, rows[plain], ((here * np.arange(wide)).sum(1)[plain] / across[plain]))
        middle = x + _smooth(middle, .5 * unit)
        first = int(round(y / scale))
        rows = np.arange(min(int(round(high / scale)), ink.shape[0] - first))
        middle = np.interp(rows * scale, np.arange(high), (middle + .5) / scale - .5)
        width = _width(ink, first, middle, width / scale)
        stroke = Stroke(upright, first, middle, width)
        if not _of_large_type(stroke, ink, em):
            out.append(stroke)
    return out


def _of_large_type(stroke, ink, em):
    """The strokes of a title set close make one line through its glyphs; its type is far higher than that of the page."""
    import numpy as np
    if len(stroke.middle) > 12 * em:
        return False
    at, reach = int(np.median(stroke.middle)), int(3 * em)
    lines = ink[stroke.start:stroke.end, max(0, at - reach):at + reach]
    on = lines.sum(0) > max(1, .02 * len(lines))
    at = min(at, reach)
    a = b = min(at, len(on) - 1)
    while a > 0 and on[a - 1]:
        a -= 1
    while b < len(on) - 1 and on[b + 1]:
        b += 1
    return b - a + 1 > 1.5 * em


def _width(ink, first, middle, guess):
    """Median width of the bare stroke at the size of the page."""
    import numpy as np
    reach, widths = int(guess * 1.5) + 3, []
    for k in range(0, len(middle), 3):
        row, at = ink[first + k], int(round(middle[k]))
        if not 0 <= at < len(row) or not row[at]:
            continue
        left = row[max(0, at - reach):at][::-1]
        right = row[at + 1:at + 1 + reach]
        a = int(np.argmin(left)) if len(left) and not left.all() else reach
        b = int(np.argmin(right)) if len(right) and not right.all() else reach
        if a < reach and b < reach:
            widths.append(a + b + 1)
    return float(np.median(widths)) if widths else guess


def strokes(image):
    """([Stroke], glyph height) of a page picture; those with ``pen`` were drawn by a reader."""
    import numpy as np
    gray = np.asarray(image.convert("L"))
    ink = (gray < 170).astype("uint8")
    em = glyph(ink)
    if em < 10:
        return [], em
    upright, level = _along(ink, em, True), _along(ink.T, em, False)
    _tell(upright, level, ink, em)
    _tell(level, upright, ink.T, em)
    return upright + level, em


def _tell(mine, others, ink, em):
    """Set ``pen``. A printed rule joins other rules, runs the whole height of the print, or has its like beside it;
    a reader's line ends in the open, runs along some words and leans, bends or lies on the glyphs."""
    import numpy as np
    rows = np.flatnonzero(ink.sum(1) > 0)
    whole = rows[-1] - rows[0] + 1 if len(rows) else 1
    near = .6 * em
    for stroke in mine:
        first, last = stroke.start, stroke.end - 1
        joins = 0
        for place, across in ((first, stroke.middle[0]), (last, stroke.middle[-1])):
            joins += any(o.start - near <= across <= o.end + near and
                         abs(o.middle[min(len(o.middle) - 1, max(0, int(across) - o.start))] - place) <= near for o in others)
        alike = sum(o is not stroke and abs(o.start - first) <= near and abs(o.end - 1 - last) <= near for o in mine)
        if joins or alike or len(stroke.middle) > .92 * whole or stroke.width > .35 * em:
            continue
        stroke.pen = _beside(stroke, ink, em)


def _beside(stroke, ink, em):
    """Print close by one side of the stroke, along most of it. A short one with print on both sides is made of glyph
    strokes that touch from one glyph to the next."""
    import numpy as np
    reach, half = int(.45 * em), stroke.width / 2 + 2
    left = right = seen = 0
    for k in range(0, len(stroke.middle), max(1, int(.25 * em))):
        lines = ink[stroke.start + k:stroke.start + k + max(1, int(.25 * em))]
        at = stroke.middle[k]
        a, b = int(at - half), int(at + half) + 1
        left += bool(lines[:, max(0, a - reach):max(0, a)].any())
        right += bool(lines[:, b:b + reach].any())
        seen += 1
    return max(left, right) >= .5 * seen and (len(stroke.middle) >= 8 * em or min(left, right) <= .4 * seen)


def without_pen(image):
    """The page without its long lines, or None where no reader has drawn any.

    Where some lines are drawn, those that could as well be printed rules go too: measured on marked pages, an engine
    missed far more beside the lines left standing than it lost with a rule."""
    found, em = strokes(image)
    return lifted(image, (found, em)) if sum(stroke.pen for stroke in found) >= MARKED else None


def lifted(image, found=None):
    """The page without its long strokes, or None where it has none."""
    import numpy as np
    from PIL import Image
    marks, em = strokes(image) if found is None else found
    if not marks:
        return None
    page = np.asarray(image.convert("RGB")).copy()
    gray = np.asarray(image.convert("L"))
    ink = gray < 170
    paper = np.median(page[gray > np.percentile(gray, 50) - 12], axis=0).astype("uint8") if (gray > 0).any() else 255
    for stroke in marks:
        dark, out = (ink, page) if stroke.upright else (ink.T, page.transpose(1, 0, 2))
        half, wide = stroke.width / 2 + 1.5, dark.shape[1]
        for k, middle in enumerate(stroke.middle):
            y, a, b = stroke.start + k, max(0, int(round(middle - half))), min(wide, int(round(middle + half)) + 1)
            if a and b < wide and dark[y, a - 1] and dark[y, b]:
                continue                                 # a stroke of a glyph goes through here
            out[y, a:b] = paper
    return Image.fromarray(page)
