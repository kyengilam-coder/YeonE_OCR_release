"""Pictures printed among the text: drawings, diagrams, charts and photographs, wherever they stand on the page.

Text is what stands in lines with clear gutters between them. Whatever else covers more than a few glyphs in both
directions is a picture: a ring of characters, a compass, a map, a family tree, an engraving, a photograph."""
from __future__ import annotations

import hashlib
import json
import re

WORK = 1400                                              # longest side of the page while it is looked at
VERSION = 4
WHOLE = (0.0, 0.0, 1.0, 1.0)
INSIDE = "그림_속_글.txt"
SCALE = re.compile(r"(?:[\d.,]+\s*(?:cm|mm|㎝|㎜|μm|um)\s*)+")  # the bar beside a photograph


def _glyph(ink):
    """The usual size of a printed character: strokes that nearly touch, taken together."""
    import cv2
    import numpy as np
    near = cv2.dilate(ink.astype("uint8"), np.ones((3, 3), np.uint8))
    _count, _marks, stats, _centres = cv2.connectedComponentsWithStats(near, connectivity=8)
    big = max(ink.shape)
    long, sizes = np.maximum(stats[1:, 2], stats[1:, 3]), np.minimum(stats[1:, 2], stats[1:, 3])      # characters may touch along their line
    sizes = np.sort(sizes[(long >= 0.007 * big) & (sizes >= 0.004 * big) & (sizes <= 0.06 * big)])
    return float(np.percentile(sizes, 80)) - 2 if sizes.size >= 4 else 0.017 * big


def _rules(ink, em):
    """(level, upright) straight printed lines longer than a character."""
    import cv2
    import numpy as np
    mask = ink.astype("uint8")
    reach = max(9, round(1.6 * em))
    return (cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, reach), np.uint8)) > 0,
            cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((reach, 1), np.uint8)) > 0)


def _gutters(ink, em):
    """How much of this ink stands in lines: the share of its extent that belongs to lines of usual height with an
    empty row on both sides. Tried across the page and down it, and for the halves of a slanted block."""
    import numpy as np
    best = 0.0
    for part in (ink, ink.T):
        height, width = part.shape
        pieces = max(1, round(width / (9 * em)))          # a slant closes the gutters of a long line
        shares = []
        for k in range(pieces):
            strip = part[:, width * k // pieces:width * (k + 1) // pieces]
            rows = strip.sum(1).astype(float)
            total = rows.sum()
            if not total:
                continue
            level = 0.12 * np.percentile(rows[rows > 0], 85)
            edges = np.flatnonzero(np.diff(np.concatenate(([0], (rows > level).astype("int8"), [0]))))
            lined = sum(rows[a:b].sum() for a, b in zip(edges[::2], edges[1::2]) if b - a <= 2.1 * em)
            shares.append((lined, total))
        if shares:
            best = max(best, sum(a for a, _t in shares) / sum(t for _a, t in shares))
    return best


def _paper(gray):
    """The brightness of the paper over the whole page: a smooth surface, so that shadows are paper and pictures are not."""
    import cv2
    import numpy as np
    rows, columns = 24, 18
    small = cv2.resize(gray, (columns * 12, rows * 12), interpolation=cv2.INTER_AREA)
    blocks = small.reshape(rows, 12, columns, 12).transpose(0, 2, 1, 3).reshape(rows * columns, 144)
    light = np.percentile(blocks, 92, axis=1)
    y, x = (v.ravel() / (n - 1) * 2 - 1 for v, n in zip(np.mgrid[:rows, :columns], (rows, columns)))
    terms = np.stack([np.ones_like(x), x, y, x * y, x * x, y * y], 1).astype(float)
    use = light >= np.percentile(light, 40)
    for _round in range(6):
        fit = np.linalg.lstsq(terms[use], light[use], rcond=None)[0]
        use = light > terms @ fit - 12
        if use.sum() < 40:
            break
    surface = (terms @ fit).reshape(rows, columns).astype("float32")
    return np.minimum(cv2.resize(surface, gray.shape[::-1], interpolation=cv2.INTER_LINEAR), 255)


def _tinted(gray, scale):
    """Text or a table on an even ground of grey, not a photograph."""
    import cv2
    import numpy as np
    tones = np.bincount(gray.ravel(), minlength=256)
    even = np.convolve(tones, np.ones(9), "same").max() / gray.size
    size = max(5, round(9 * scale)) | 1
    square = np.ones((size, size), np.uint8)
    dark = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, square) > 50
    light = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, square) > 50
    return even > 0.45 and max(dark.mean(), light.mean()) > 0.03 or even > 0.9


def _large_type(box, others, em, parts):
    """One character of a line set in large type: others of its size stand beside it in a row."""
    x0, y0, x1, y1 = box
    size = max(x1 - x0, y1 - y0)
    if min(x1 - x0, y1 - y0) < 0.5 * size or size > max(9 * em, 0.11 * WORK) or parts > 12:
        return False
    row = 0
    for a, b, c, d in others:
        if (a, b, c, d) == tuple(box) or not 0.6 * size < max(c - a, d - b) < 2.6 * size or min(c - a, d - b) > 1.5 * size:
            continue
        level = abs(b + d - y0 - y1) < 0.6 * size and max(a - x1, x0 - c) < 1.5 * size
        upright = abs(a + c - x0 - x1) < 0.6 * size and max(b - y1, y0 - d) < 1.5 * size
        row += level or upright
    return row >= 1


def _drawn(ink, em):
    """Boxes of what is drawn with straight rules both ways and holds only a few labels: a tree, a plan, the nine palaces."""
    import cv2
    import numpy as np
    height, width = ink.shape
    level, upright = _rules(ink, em)
    solid = cv2.morphologyEx(ink.astype("uint8"), cv2.MORPH_OPEN, np.ones((max(3, round(0.3 * em)),) * 2, np.uint8)) > 0
    level, upright = level & ~solid, upright & ~solid
    joined = cv2.dilate((level | upright).astype("uint8"), np.ones((5, 5), np.uint8))
    _count, marks, stats, _c = cv2.connectedComponentsWithStats(joined, connectivity=8)
    out = []
    for k, (x, y, w, h, _a) in enumerate(stats[1:], 1):
        if min(w, h) < 2.6 * em or max(w, h) < 4 * em or w > 0.8 * width and h > 0.7 * height:
            continue
        own = marks[y:y + h, x:x + w] == k
        rows, columns = _stripes((level[y:y + h, x:x + w] & own).any(1)), _stripes((upright[y:y + h, x:x + w] & own).any(0))
        if min(rows, columns) < 1 or rows + columns < 4 or (rows, columns) == (2, 2):
            continue                                      # an underline, a corner, one frame around text
        x0, y0, x1, y1 = max(0, x - round(em)), max(0, y - round(em)), x + w + round(em), y + h + round(em)
        labels = ink[y0:y1, x0:x1] & ~(joined[y0:y1, x0:x1] > 0)
        if labels[y - y0:y - y0 + h, x - x0:x - x0 + w].mean() < 0.045 and labels.sum() > 0.1 * em * em:
            out.append((x, y, x + w, y + h))
    return out


def _labelled(box, others, em):
    """The drawing with the short labels that hang on its rules."""
    x0, y0, x1, y1 = box
    out = list(box)
    for a, b, c, d in others:
        if (min(c - a, d - b) < 3 * em and max(c - a, d - b) < 9 * em
                and a < x1 + 0.8 * em and c > x0 - 0.8 * em and b < y1 + 0.8 * em and d > y0 - 0.8 * em):
            out = [min(out[0], a), min(out[1], b), max(out[2], c), max(out[3], d)]
    return tuple(out)


def _around_nothing(inked, em):
    """Characters set around an empty middle: a wide ring of them, whose rows look like lines of text."""
    import cv2
    import numpy as np
    reach = max(3, round(1.3 * em)) | 1
    body = cv2.dilate(inked.astype("uint8"), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (reach, reach)))
    body = np.pad(body, 1)
    outside = body.copy()
    cv2.floodFill(outside, None, (0, 0), 1)
    hole = 1 - outside
    size = max(3, round(2 * em))
    hole = cv2.morphologyEx(hole, cv2.MORPH_OPEN, np.ones((size, size), np.uint8))
    return hole.mean() > 0.2 and cv2.connectedComponents(inked.astype("uint8"))[0] < 400


def _lines(ink, em):
    """The long straight lines of text of the page, either way."""
    import cv2
    import numpy as np
    out = np.zeros(ink.shape, bool)
    reach = round(1.3 * em) | 1
    for shape in ((1, reach), (reach, 1)):
        _count, marks, stats, _c = cv2.connectedComponentsWithStats(cv2.dilate(ink.astype("uint8"), np.ones(shape, np.uint8)), connectivity=4)
        along, across = (2, 3) if shape[0] == 1 else (3, 2)
        out |= np.isin(marks, 1 + np.flatnonzero((stats[1:, along] > 10 * em) & (stats[1:, across] < 1.9 * em)
                                                   & (stats[1:, across] > 0.6 * em)))
    return out


def _rings(loose, em):
    """Boxes of the wide circles made of single characters, too far apart to touch each other."""
    import cv2
    import numpy as np
    reach = max(3, round(0.35 * em)) | 1
    _count, _marks, stats, middles = cv2.connectedComponentsWithStats(cv2.dilate(loose.astype("uint8"), np.ones((reach, reach), np.uint8)))
    size = stats[1:, 2:4].max(1)
    spots = middles[1:][(size > 0.6 * em) & (size < 2.4 * em)]
    found, chance = [], np.random.default_rng(0)
    while 12 <= len(spots) <= 400 and len(found) < 4:
        picks = chance.integers(0, len(spots), (4000, 3))
        a, b, c = (spots[picks[:, k]] for k in range(3))
        cross = 2 * ((b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0])
        good = np.abs(cross) > em * em
        a, b, c, cross = a[good], b[good], c[good], cross[good]
        u, v = ((b - a) ** 2).sum(1), ((c - a) ** 2).sum(1)
        middle = a + np.stack((((c - a)[:, 1] * u - (b - a)[:, 1] * v) / cross, ((b - a)[:, 0] * v - (c - a)[:, 0] * u) / cross), 1)
        radius = np.hypot(*(a - middle).T)
        sound = (radius > 4 * em) & (radius < 0.6 * min(loose.shape))
        middle, radius = middle[sound], radius[sound]
        if not len(radius):
            break
        off = np.abs(np.hypot(spots[:, 0] - middle[:, :1], spots[:, 1] - middle[:, 1:]) - radius[:, None])
        on = off < 0.45 * em
        best = int(on.sum(1).argmax())
        mine, beside = on[best], ((off[best] >= 0.45 * em) & (off[best] < 1.8 * em)).sum()
        turn = np.sort(np.arctan2(*(spots[mine] - middle[best]).T))
        gaps = np.diff(np.append(turn, turn[0] + 2 * np.pi))
        if mine.sum() < 12 or beside > 0.2 * mine.sum() or gaps.max() > np.pi / 4:
            break                                             # characters all the way round, with nothing close beside them
        x, y, r = *middle[best], radius[best] + 0.8 * em
        found.append((max(0, int(x - r)), max(0, int(y - r)), min(loose.shape[1], int(x + r)), min(loose.shape[0], int(y + r))))
        spots = spots[np.hypot(*(spots - middle[best]).T) > r]
    return found


def _stripes(line):
    import numpy as np
    return int((np.diff(np.concatenate(([0], line.astype("int8")))) == 1).sum())


def _title(inked, em):
    """One line of large type whose characters nearly touch: as many pieces along it as its shape has room for."""
    import cv2
    import numpy as np
    along = inked.sum(0 if inked.shape[1] >= inked.shape[0] else 1).astype(float)
    ratio = max(inked.shape) / min(inked.shape)
    if ratio < 1.5 or not along.any():
        return False
    pieces = _stripes(along > 0.1 * np.percentile(along, 85))
    parts = cv2.connectedComponents(inked.astype("uint8"))[0] - 1
    return max(2, 0.6 * ratio) <= pieces <= 2.5 * ratio + 1 and parts <= 14 * ratio


def _set_large(inked):
    """Large type of a title: a few characters of one size, each filling its own square, in even rows and columns."""
    squares = _squares(inked)
    if not squares or not 2 <= len(squares) <= 12:
        return False
    sizes = [max(a, b) for a, b in squares]
    return max(sizes) < 1.9 * min(sizes) and len(squares) * max(sizes) ** 2 > 0.45 * inked.size


def _squares(inked, parts=4):
    """[(height, width)] of the characters the ink falls into along its gutters, or None."""
    import numpy as np
    down, across = np.flatnonzero(inked.any(1)), np.flatnonzero(inked.any(0))
    if not len(down):
        return None
    inked = inked[down[0]:down[-1] + 1, across[0]:across[-1] + 1]
    high, wide = inked.shape
    if parts < 4 and max(high, wide) < 0.13 * WORK and 0.6 < high / wide < 1.7:
        return [(high, wide)] if 0.08 < inked.mean() < 0.65 else None
    for part in (inked, inked.T) if parts else ():
        blank = np.flatnonzero(np.diff(np.concatenate(([0], (part.sum(0) <= 0.004 * part.shape[0]).astype("int8"), [0]))))
        for k in sorted(range(len(blank) // 2), key=lambda k: blank[2 * k] - blank[2 * k + 1])[:3]:
            one = _squares(part[:, :blank[2 * k]], parts - 1)
            two = one and _squares(part[:, blank[2 * k + 1]:], parts - 1)
            if two:
                return one + two
    return None


def _bars(inked, em):
    """Filled bars of a chart: most of the ink stands in a few solid rectangles, which rows of type never do."""
    import cv2
    import numpy as np
    solid = cv2.morphologyEx(inked.astype("uint8"), cv2.MORPH_OPEN, np.ones((max(3, round(0.8 * em)),) * 2, np.uint8))
    if solid.sum() < 0.45 * inked.sum():
        return False
    _count, _marks, stats, _c = cv2.connectedComponentsWithStats(solid, connectivity=4)
    return sum(area > 0.9 * w * h and area > 1.5 * em * em for _x, _y, w, h, area in stats[1:].tolist()) >= 3


def _thin(inked, em):
    """Drawn with a fine pen: large type of this height has strokes several times as wide (a small structural formula)."""
    import cv2
    import numpy as np
    if min(inked.shape) < 3 * em or not 0 < inked.mean() <= 0.14:
        return False
    deep = cv2.distanceTransform(np.pad(inked, 1).astype("uint8"), cv2.DIST_L2, 3)
    return 2 * float(np.percentile(deep[deep > 0], 90)) < 0.055 * min(inked.shape)


def _heading(inked, em):
    """A few large characters set wide apart, with the rule printed under or over them."""
    import cv2
    import numpy as np
    high, wide = inked.shape
    rule = cv2.morphologyEx(inked.astype("uint8"), cv2.MORPH_OPEN, np.ones((1, round(1.1 * high)), np.uint8))    # it may slant a little
    bare = inked & ~(cv2.dilate(rule, np.ones((5, 3), np.uint8)) > 0)
    down = np.flatnonzero(bare.sum(1) > 0.02 * wide)
    if not len(down) or wide < 2 * high:
        return False
    bare = bare[down[0]:down[-1] + 1]
    across = np.flatnonzero(np.diff(np.concatenate(([0], bare.any(0).astype("int8"), [0]))))
    parts = [bare[:, a:b] for a, b in zip(across[::2], across[1::2]) if b - a > 0.3 * em]
    marks = [p for p in parts if min(p.shape) > 0.5 * len(bare) and max(p.shape) < 1.6 * len(bare)]
    return (2 <= len(marks) <= 12 and len(marks) == len(parts) and len(bare) > 1.4 * em
            and all(0.16 < p.mean() < 0.8 for p in marks))


def _beside_type(inked, box, others, ink):
    """Some characters of a line of large type that touch each other: the rest of the line stands level beside them."""
    x0, y0, x1, y1 = box
    high = y1 - y0
    if x1 - x0 < 1.3 * high or inked.mean() < 0.2:
        return False
    return any(abs(b - y0) < 0.2 * high and abs(d - y1) < 0.2 * high and 0 <= max(a - x1, x0 - c) < 2 * high and ink[b:d, a:c].mean() > 0.18
               for a, b, c, d in others if (a, b, c, d) != tuple(box))


def _arrow(level, a, b, em):
    """Two drawings level with each other and an arrow from one to the other: one reaction."""
    a, b = sorted((a, b))
    top, bottom = max(a[1], b[1]), min(a[3], b[3])
    if not -em < b[0] - a[2] < 12 * em or bottom - top < 0.6 * max(a[3] - a[1], b[3] - b[1]):
        return False
    left = max(a[0], round(a[2] - 9 * em))                # the arrow may have been taken with the drawing before it
    return any(q - p > 3 * em and left + q > a[2] - em for row in level[top:bottom, left:b[0]] if row.any() for p, q in _spans(row))


def _spans(row):
    import numpy as np
    edges = np.flatnonzero(np.diff(np.concatenate(([0], row.astype("int8"), [0]))))
    return zip(edges[::2].tolist(), edges[1::2].tolist())


def _near(a, b, gap):
    """Parts of one drawing: next to each other, and level with each other in the other direction."""
    across = min(a[2], b[2]) - max(a[0], b[0])
    down = min(a[3], b[3]) - max(a[1], b[1])
    return min(across, down) > -gap and max(across, down) > 0


def _names(ink, lines, box, others, em):
    """The box with the name written right above or below the picture: a short row of characters, no line of the text."""
    import cv2
    import numpy as np
    x0, y0, x1, y1 = box
    reach, large = max(3, round(0.35 * em)) | 1, 4.2 * em
    left, right = max(0, round(x0 - 2 * em)), min(ink.shape[1], round(x1 + 2 * em))
    for above in (True, False):
        top, bottom = (max(0, round(y0 - 12 * em)), y0) if above else (y1, min(ink.shape[0], round(y1 + 12 * em)))
        for a, b, c, d in others:                         # not over another picture
            if a < right and c > left and (a, b, c, d) != box:
                top, bottom = (max(top, d if d <= y0 + 1 else 0), bottom) if above else (top, min(bottom, b if b >= y1 - 1 else bottom))
        if bottom - top < em:
            continue
        band = cv2.dilate(ink[top:bottom, left:right].astype("uint8"), np.ones((reach, reach), np.uint8))
        _count, _marks, stats, _c = cv2.connectedComponentsWithStats(band)
        parts = [(x, y, x + w, y + h) for x, y, w, h, _a in stats[1:] if max(w, h) > 0.6 * em]
        near = [p for p in parts if p[3] - p[1] <= large and min(p[2], x1 - left) > max(p[0], x0 - left)]
        if not near:
            continue
        first = max(near, key=lambda p: p[3]) if above else min(near, key=lambda p: p[1])
        middle = (first[1] + first[3]) / 2
        row = [p for p in parts if p[1] < middle < p[3] and p[3] - p[1] <= large]
        low, high = min(p[1] for p in row), max(p[3] for p in row)
        a, c = min(p[0] for p in row), max(p[2] for p in row)
        gap, beyond = (bottom - top - high, low) if above else (low, bottom - top - high)       # nearer to this picture than to the next
        if (not 2 <= len(row) <= 9 or high - low > large or any(p[2] - p[0] > large for p in row)
                or gap > 6.5 * em or gap > beyond or c - a < 0.4 * (x1 - x0)):
            continue
        rest = [p for p in parts if p not in row and p[0] < c and p[2] > a]
        if any(p[1] < middle < p[3] for p in rest):
            continue
        if any((p[1] < low and low - p[3] < 0.7 * em) if above else (p[3] > high and p[1] - high < 0.7 * em) for p in rest):
            continue                                      # it goes on: columns of the text
        if (low <= 1 and top > 0) if above else (high >= bottom - top - 1 and bottom < ink.shape[0]):
            continue
        x0, x1 = min(x0, left + a), max(x1, left + c)
        y0, y1 = (top + low, y1) if above else (y0, top + high)
    return x0, y0, x1, y1


def find(image, names=False):
    """[(x0, y0, x1, y1)] of the pictures on this page, as shares of its width and height, from the top down."""
    import cv2
    import numpy as np
    from .line_places import _ink, _unframed
    gray = np.asarray(image.convert("L"))
    if min(gray.shape) < 100:
        return []
    scale = min(1.0, WORK / max(gray.shape))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    height, width = small.shape
    if np.median(small) < 110:                            # a cover, or a photograph over the whole page
        return [WHOLE]
    ink = _ink(small)
    edge = max(2, round(0.012 * max(ink.shape)))
    ink[:edge], ink[-edge:], ink[:, :edge], ink[:, -edge:] = False, False, False, False
    under = _paper(small) - small
    clean = under[np.abs(under) < 25]
    grain = 1.5 * float(np.median(np.abs(clean - np.median(clean)))) if clean.size else 8.0
    tone = cv2.blur((under > min(max(9, 4 * grain), 25)).astype("float32"), (9, 9)) > 0.9    # photographs are toned all over
    tone[:edge], tone[-edge:], tone[:, :edge], tone[:, -edge:] = False, False, False, False
    framed, ink = ink, _unframed(ink)
    _count, marks, stats, _c = cv2.connectedComponentsWithStats(ink.astype("uint8"), connectivity=8)
    ink &= ~np.isin(marks, 1 + np.flatnonzero(stats[1:, 4] < 6))              # the scan's specks
    if not ink.any() and not tone.any() and not framed.any():
        return []
    em = _glyph(ink & ~cv2.dilate(tone.astype("uint8"), np.ones((9, 9), np.uint8)).astype(bool))
    found, loose = _drawn(framed, em), ink.copy()
    for x0, y0, x1, y1 in found:
        loose[y0:y1, x0:x1] = False
    lines = _lines(loose, em)
    boxes = []
    for spacing in (0.55, 1.3):                           # close together, then the loose ones: a wide ring of characters
        reach = max(3, round(spacing * em)) | 1
        looked = ink | tone
        if boxes:
            looked = ink & ~lines                          # a ring close under a line of text is not part of it
            for x0, y0, x1, y1 in found:
                looked[y0:y1, x0:x1] = False
        near = cv2.dilate(looked.astype("uint8"), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (reach, reach)))
        _count, marks, stats, _c = cv2.connectedComponentsWithStats(near, connectivity=8)
        here = [tuple(int(v) for v in (x, y, x + w, y + h)) for x, y, w, h, _a in stats[1:]]
        if not boxes:
            tight = here
            own = (marks > 0) & ink
            total, text = np.bincount(marks[own], minlength=len(stats)), np.bincount(marks[own & lines], minlength=len(stats))
            boxes = [box for k, box in enumerate(here, 1) if text[k] <= 0.5 * total[k]] or [(0, 0, 0, 0)]      # words of a line are no labels
            found = [_labelled(box, boxes, em) for box in found]
        for k, (x0, y0, x1, y1) in enumerate(here, 1):
            wide, high = x1 - x0, y1 - y0
            if min(wide, high) < 3.2 * em or wide * high < 0.004 * width * height:
                continue
            own = marks[y0:y1, x0:x1] == k
            inked, toned = own & ink[y0:y1, x0:x1] & looked[y0:y1, x0:x1], own & tone[y0:y1, x0:x1] & looked[y0:y1, x0:x1]
            if spacing < 1 and toned.sum() > 0.3 * own.sum():
                if min(x0 - edge, y0 - edge, width - edge - x1, height - edge - y1) <= reach and min(wide / width, high / height) < 0.12:
                    continue                              # the shadow along the edge of a scan
                if not _tinted(small[y0:y1, x0:x1], scale):
                    found.append((x0, y0, x1, y1))
                continue
            fine = _thin(inked, em)
            if not fine and (min(wide, high) < 7 * em and _title(inked, em) or _set_large(inked) or _heading(inked, em)
                             or _beside_type(inked, (x0, y0, x1, y1), here, ink)):
                continue
            if inked.sum() < 0.3 * em * em or _gutters(inked, em) >= 0.6 and not _around_nothing(inked, em) and not _bars(inked, em):
                continue
            parts = cv2.connectedComponents(inked.astype("uint8"))[0] - 1
            beside = here + [b for b in tight if here is not tight and not _near(b, (x0, y0, x1, y1), 0)]     # the loose look may have joined them
            if fine or not _large_type((x0, y0, x1, y1), beside, em, parts):
                found.append((x0, y0, x1, y1))
    apart = ink & ~lines
    for x0, y0, x1, y1 in found:
        apart[y0:y1, x0:x1] = False
    found += _rings(apart, em)
    merged = []
    for box in found:                                     # the parts of one drawing
        hit = True
        while hit:
            hit = next((m for m in merged if _near(box, m, 1.2 * em) and _one(box, m, em)), None)
            if hit:
                merged.remove(hit)
                box = min(box[0], hit[0]), min(box[1], hit[1]), max(box[2], hit[2]), max(box[3], hit[3])
        merged.append(box)
    whole = []
    for box in merged:                                    # what stands inside it or touches it belongs to it
        for a, b, c, d in boxes:
            inside = max(0, min(c, box[2]) - max(a, box[0])) * max(0, min(d, box[3]) - max(b, box[1]))
            if inside > (0.5 if max(c - a, d - b) > 8 * em else 0.08) * (c - a) * (d - b):      # a label is not cut through
                box = min(box[0], a), min(box[1], b), max(box[2], c), max(box[3], d)
        while hit := next((m for m in whole if _near(box, m, 0) and _one(box, m, em)), None):
            whole.remove(hit)
            box = min(box[0], hit[0]), min(box[1], hit[1]), max(box[2], hit[2]), max(box[3], hit[3])
        whole.append(box)
    level = _rules(ink, em)[0] if len(whole) > 1 else None
    while pair := next(((a, b) for i, a in enumerate(whole) for b in whole[:i] if _arrow(level, a, b, em)), None):
        a, b = pair
        whole = [box for box in whole if box not in pair] + [(min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))]
    if any((c - a) * (d - b) > 0.85 * width * height for a, b, c, d in whole):       # the whole page: a picture, or the grain of the paper
        return [WHOLE] if cv2.blur(small, (round(3 * em) | 1,) * 2).std() > 12 else []
    if names:
        whole = [tuple(map(int, _names(ink, lines, box, whole, em))) for box in whole]
    pad = round(0.15 * em)
    return sorted(((max(0, a - pad) / width, max(0, b - pad) / height, min(width, c + pad) / width, min(height, d + pad) / height)
                   for a, b, c, d in whole), key=lambda b: (b[1], b[0]))


def _one(a, b, em):
    """Whether two parts make one picture: two large ones that only meet at a corner have text beside them."""
    area = lambda c: (c[2] - c[0]) * (c[3] - c[1])
    if min(a[2] - a[0], a[3] - a[1], b[2] - b[0], b[3] - b[1]) < 5 * em:
        return True
    return area((min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))) < 1.4 * (area(a) + area(b))


def cut(image, box):
    """The picture as printed, for the document."""
    width, height = image.size
    part = image.crop((round(box[0] * width), round(box[1] * height), round(box[2] * width), round(box[3] * height)))
    part = part if part.mode in ("L", "RGB") else part.convert("L" if part.mode in ("1", "I", "F", "I;16") else "RGB")
    if max(part.size) > 2400:
        part.thumbnail((2400, 2400))
    return part


def _figures_of(record, load_image, folder, stamp):
    """[{"box", "file"}] of one page, looked for once and kept beside the reading."""
    from . import page_structure
    number, vertical = record["pdf_page"], record.get("mode") == "vertical"
    lines = [t for _i, t in page_structure._texts(record) or ()] if page_structure.eligible(record) and not vertical else []
    page = [stamp(record), vertical, hashlib.sha256("\n".join(lines).encode()).hexdigest() if lines else ""]
    kept = folder / f"p{number:03d}.json"
    try:
        saved = json.loads(kept.read_text(encoding="utf-8"))
        if saved["version"] == VERSION and saved["page"] == page and all((folder / item[k]).is_file() for item in saved["figures"] for k in ("file", "map")):
            return saved["figures"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    out = []
    with load_image(record) as image:
        boxes = find(image, names=vertical)                                    # across the page the name is a line of its own
        grids, broken, found_first, tables = [], [], list(boxes), ((), ())
        if lines and boxes != [WHOLE]:
            from .page_tables import unfinished
            try:
                broken, *tables = unfinished(image, lines)
            except Exception:                                                   # the pictures of the page do not depend on it
                broken = []
        if boxes and boxes != [WHOLE]:
            from .page_tables import _straight, find_tables
            grids = [t.box for t in find_tables(_straight(image) or image)]
            width, height = image.size
            grids = [(a / width, b / height, c / width, d / height) for a, b, c, d in grids]
            if not vertical:                                                    # these become tables of the document
                boxes = [b for b in boxes if not any(_share(b, g) > 0.5 for g in grids)]
        whole_tables = []
        for grid in broken:                                                     # a table that would come out wrong: as it is printed
            whole = grid
            for box in [b for b in found_first if _share(b, grid) > 0.5 or _share(grid, b) > 0.5]:      # with the labels round a chart
                whole = min(whole[0], box[0]), min(whole[1], box[1]), max(whole[2], box[2]), max(whole[3], box[3])
            boxes = [b for b in boxes if _share(b, whole) <= 0.5]
            pad = 0.004
            whole = max(0, whole[0] - pad), max(0, whole[1] - pad), min(1, whole[2] + pad), min(1, whole[3] + pad)
            boxes.append(whole)
            whole_tables.append(whole)
        boxes = sorted(boxes, key=lambda b: (b[1], b[0]))
        inside = [((), box) for box in boxes]
        if lines and boxes and boxes != [WHOLE]:
            from .page_tables import read_inside
            try:
                inside = read_inside(image, [(box, box in whole_tables) for box in boxes], lines, tables)
            except Exception:                                                   # the labels stay in the text as well
                pass
        folder.mkdir(parents=True, exist_ok=True)
        spread = f"p{number:03d}-map.png"
        if boxes:
            faint = ink_map(image)
            _save(folder / spread, lambda path: faint.save(path, "PNG"))
        for k, (box, (run, wide)) in enumerate(zip(boxes, inside), 1):
            name = f"p{number:03d}-{k}.jpg"
            table = box in whole_tables
            part = cut(image, box := wide)
            _save(folder / name, lambda path: part.save(path, "JPEG", quality=91))
            out.append({"box": [round(float(v), 4) for v in box], "file": name, "map": spread, "drawn": table or drawn(image, box),
                        "text": not table and any(_share(box, g) > 0.5 for g in grids), **({"read": list(run)} if run else {})})
    page[0] = stamp(record)                              # the picture of the page may have been drawn only now
    text = json.dumps({"version": VERSION, "page": page, "figures": out})
    _save(kept, lambda path: path.write_text(text, encoding="utf-8"))
    return out


def _save(path, write):
    from .state import write_atomic_with
    write_atomic_with(path, write)


def _share(box, other):
    """How much of ``box`` lies in ``other``."""
    across, down = min(box[2], other[2]) - max(box[0], other[0]), min(box[3], other[3]) - max(box[1], other[1])
    return max(0, across) * max(0, down) / max(1e-9, (box[2] - box[0]) * (box[3] - box[1]))


def _before(line, box, vertical):
    """1: this line is read before the picture, -1: after it, 0: cannot tell."""
    across = min(line[2], box[2]) - max(line[0], box[0])
    down = min(line[3], box[3]) - max(line[1], box[1])
    x, y = line[0] + line[2] - box[0] - box[2], line[1] + line[3] - box[1] - box[3]
    if across > 0.3 * min(line[2] - line[0], box[2] - box[0]):
        return 1 if y < 0 else -1
    if down > 0:
        return 1 if (x > 0) == vertical else -1
    if vertical:
        return 0 if (x > 0) != (y < 0) else 1 if y < 0 else -1
    return 1 if y < 0 else -1


def settle(lines, boxes, vertical, labels=()):
    """(indices of the lines that stand inside a picture, [number of lines read before each picture]).

    ``lines``: [(left, top, right, bottom) or None] as shares of the page, in reading order.
    ``labels``: the lines known to be read inside the pictures: a picture stands where they were read."""
    inside, places = set(), []
    for box in boxes:
        own = [k for k, line in enumerate(lines) if line and _share(line, box) > 0.7]
        inside.update(own)
        if own:
            places.append(own[len(own) // 2] if box != WHOLE else 0)
            continue
        sides = [_before(line, box, vertical) if line else 0 for line in lines]
        costs = [sum(s < 0 for s in sides[:k]) + sum(s > 0 for s in sides[k:]) for k in range(len(lines) + 1)]
        best = min(costs)
        equal = [k for k, c in enumerate(costs) if c == best] if sides and best < len(lines) else [0]
        read = [k + 1 for k in labels if k + 1 in equal]
        places.append(max(read or equal))
    return inside, places


def _set(place, text):
    """Whether the letters read fill the place of the line, as print does; what is read out of a drawing does not."""
    wide, high = place[2] - place[0], 1.4 * (place[3] - place[1])
    letters = sum(c.isalnum() for c in text)
    return letters >= 2 and letters * min(wide, high) > 0.45 * max(wide, high) and readable_line(text)


def ink_map(image):
    """Where the page has ink, small: about three cells to a character."""
    import cv2
    import numpy as np
    from PIL import Image
    from .line_places import _ink
    gray = np.asarray(image.convert("L"))
    scale = min(1.0, WORK / max(gray.shape))
    ink = _ink(cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray)
    size = [max(1, round(v * 200 / max(ink.shape))) for v in ink.shape[::-1]]
    return Image.fromarray(cv2.resize(ink.astype("uint8") * 255, size, interpolation=cv2.INTER_AREA))


def drawn(image, box):
    """Whether one stroke goes over most of the box: the rim or the grid of a diagram. A seal on the text is smaller."""
    import cv2
    import numpy as np
    from .line_places import _ink
    part = np.asarray(cut(image, box).convert("L"))
    scale = min(1.0, 700 / max(part.shape))
    ink = _ink(cv2.resize(part, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else part)
    ink = cv2.dilate(ink.astype("uint8"), np.ones((2, 2), np.uint8))
    _count, _marks, stats, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    return bool(((stats[1:, 2] > 0.6 * ink.shape[1]) & (stats[1:, 3] > 0.6 * ink.shape[0])).any())


def _printed(ink, place, box):
    """Whether the line goes on inside the box as it does outside: printed there, not read across a drawing."""
    import numpy as np
    high, wide = ink.shape
    x0, y0, x1, y1 = place[0] * wide, place[1] * high, place[2] * wide, place[3] * high
    down = y1 - y0 > x1 - x0
    a, b, c, d = (x0, x1, y0, y1) if down else (y0, y1, x0, x1)
    part = ink if down else ink.T                             # along the line first
    a, b = a + 0.2 * (b - a), b - 0.2 * (b - a)
    along = part[int(c):int(d) + 1, int(a):max(int(a) + 1, round(b))].mean(1).astype(float)
    if len(along) < 3:
        return True
    along = np.convolve(along, np.ones(3) / 3, "same")[1:-1]
    first, last = (box[1] * high, box[3] * high) if down else (box[0] * wide, box[2] * wide)
    spot = np.arange(int(c) + 1, int(c) + 1 + len(along))
    inner = (spot >= first) & (spot <= last)
    usual = np.median(along[~inner]) if (~inner).sum() >= 8 else np.median(ink[ink > 12])
    return bool(inner.any()) and float(((along[inner] > 0.3 * usual) & (along[inner] < 2.5 * usual)).mean()) > 0.8


def of_text(figure, lines):
    """Whether this "picture" is type the reading knows. ``lines``: [(its place or None, its text)]."""
    box = figure["box"]
    if tuple(box) == WHOLE or figure.get("drawn"):
        return False
    known = [(place, text) for place, text in lines if place]
    kept = body([place for place, _text in known], [text for _place, text in known])
    over = [place for k, (place, text) in enumerate(known) if _share(place, box) and _set(place, text) and (len(known) < 4 or k in kept)]
    size = lambda places: sum(_share(p, box) * (p[2] - p[0]) * (p[3] - p[1]) for p in places)
    enough = 0.35 * (box[2] - box[0]) * (box[3] - box[1])
    if size(over) <= enough:
        return False
    try:
        import numpy as np
        from PIL import Image
        with Image.open(figure["map"]) as image:
            ink = np.asarray(image.convert("L"))
    except (KeyError, OSError, ValueError):
        return True
    return size([place for place in over if _printed(ink, place, box)]) > enough


def readable(text):
    """Whether this reading of a dark page is text, not what an engine makes of cloth and leather."""
    from .garbled import NOISE_ALONE, _STRAY
    letters = sum(c.isalnum() for c in text)
    return letters >= 60 and len(_STRAY.findall(text)) < NOISE_ALONE * letters


def mark(records, load_image, folder, *, stamp=lambda _record: "", stop=lambda: False, log=print, step=lambda _k, _n: None):
    """record["_page_figures"] = [{"box", "file"}] for the pages that have pictures. Returns their number."""
    from concurrent.futures import ThreadPoolExecutor
    from .automatic_ocr import memory_status
    from .engine_pool import pages_at_once
    from .garbled import page_text
    from .schema import IMAGE_KINDS
    todo = [r for r in records if not any(region.get("kind") in IMAGE_KINDS for region in (r.get("merged") or {}).get("regions") or ())]
    failed = []

    def look(record):
        if stop():
            return []
        try:
            return _figures_of(record, load_image, folder, stamp)
        except Exception:                                # one odd page never keeps the book from being written
            failed.append(record["pdf_page"])
            return []
    count = 0
    with ThreadPoolExecutor(min(4, pages_at_once(memory=memory_status()))) as pool:
        for k, (record, found) in enumerate(zip(todo, pool.map(look, todo)), 1):
            if stop():
                raise InterruptedError
            step(k, len(todo))
            if found and tuple(found[0]["box"]) == WHOLE and readable(page_text(record)):
                found = []
            if found and not ((record.get("local_first") or {}).get("ai_page") or {}).get("used"):       # an AI's places are looked for later
                lines = list(zip(region_boxes(record), map(_region_text, record["merged"]["regions"])))
                found = [item for item in found if not of_text({**item, "map": str(folder / item["map"])}, lines)]
            if found:
                record["_page_figures"] = [{"box": item["box"], "file": str(folder / item["file"]), "map": str(folder / item["map"]), "drawn": bool(item.get("drawn")),
                                             "keep": bool(item.get("text")) or corrected(record), **({"read": item["read"]} if "read" in item else {})} for item in found]
                count += len(found)
    if failed:
        log(f"주의: {', '.join(map(str, sorted(failed)[:20]))}쪽은 그림이 있는지 확인하지 못했습니다.")
    return count


def corrected(record):
    """Whether someone set the lines of this page by hand: its text stays as it is, with the pictures between."""
    return bool(record.get("_output_repairs") or record.get("source_row_layout") == "measured")


def body(boxes, texts):
    """Indices of the lines set like the text of the page: as many letters as their length has room for."""
    pitch = {k: max(box[2] - box[0], 1.4 * (box[3] - box[1])) / n for k, (box, text) in enumerate(zip(boxes, texts))
             if box and (n := sum(c.isalnum() for c in text)) >= 8}
    if len(pitch) < 3:
        return set()
    usual = sorted(pitch.values())[len(pitch) // 2]
    return {k for k, v in pitch.items() if 0.8 * usual < v < 1.25 * usual and readable_line(texts[k])}


def readable_line(text):
    from .garbled import _STRAY
    return len(_STRAY.findall(text)) <= 0.05 * len(text)


def region_boxes(record):
    """The places of the text regions of a record that gives them, as shares of the page (None: not given)."""
    out = []
    for region in record["merged"]["regions"]:
        y0, x0, y1, x1 = (v / 1000 for v in region.get("bbox") or (0, 0, 1000, 1000))
        out.append(None if (x1 - x0) * (y1 - y0) > 0.9 else (x0, y0, x1, y1))
    return out


def _region_text(region):
    return " ".join(c.get("text") or "" for p in region.get("paragraphs") or () for c in p.get("columns") or ()) or region.get("title_text") or ""


def set_aside(record, indices):
    """What stands inside a picture is seen there: its reading leaves the text and is kept in the report."""
    regions = list(record["merged"]["regions"])
    texts = []
    for i in sorted(indices):
        region = regions[i]
        texts.append(_region_text(region).strip())
        regions[i] = {**region, "kind": "머리말", "_in_figure": True}
    if texts:
        record["merged"] = {**record["merged"], "regions": regions}
        record["_figure_text"] = [*(record.get("_figure_text") or ()), *filter(None, texts)]
        lost = {regions[i]["id"] for i in indices}
        for name in ("local_grades", "_local_grades"):
            if record.get(name):
                record[name] = [g for g in record[name] if g.get("region_id") not in lost]


def as_regions(records, places=None):
    """Pictures as regions of the reading, for every output but the new typesetting, which sets them itself.

    ``places``: {page: [box of each region or None]} where the reading itself has none."""
    for record in records:
        figures = record.get("_page_figures")
        if not figures:
            continue
        boxes = (places or {}).get(record["pdf_page"]) or region_boxes(record)
        kinds = [r.get("kind") for r in record["merged"]["regions"]]
        texts = [k for k, kind in enumerate(kinds) if kind not in ("머리말", "쪽번호")]
        figures = [f for f in figures if not of_text(f, [(boxes[k], _region_text(record["merged"]["regions"][k])) for k in texts])]
        if corrected(record) or not figures:
            continue
        inside, at = _settled(record, texts, [boxes[k] for k in texts], figures)
        set_aside(record, [texts[k] for k in inside])
        regions = list(record["merged"]["regions"])
        for k, (figure, before) in reversed(list(enumerate(zip(figures, at), 1))):
            x0, y0, x1, y1 = (round(1000 * v) for v in figure["box"])
            regions.insert(texts[before] if before < len(texts) else len(regions),
                           {"id": f"page-figure-{k}", "kind": "삽화", "bbox": [y0, x0, y1, x1], "reading_direction": "해당없음"})
        record["merged"] = {**record["merged"], "regions": regions}


def _settled(record, texts, boxes, figures):
    regions, inside = record["merged"]["regions"], record.pop("_inside_figures", None)
    if inside is not None:                                    # region indices (cli._figure_places)
        return {i for i, k in enumerate(texts) if k in inside}, settle(boxes, [tuple(f["box"]) for f in figures], record.get("mode") == "vertical", {i for i, k in enumerate(texts) if k in inside})[1]
    return take_out(boxes, [_region_text(regions[k]) for k in texts], figures, record.get("mode") == "vertical")


def take_out(boxes, texts, figures, vertical):
    """settle() for the figures of a page, without the lines that must stay in the text: those a seal or a pencil mark
    lies on, those of a table, and those of a page corrected by hand."""
    inside, places = settle(boxes, [tuple(f["box"]) for f in figures], vertical)
    if [tuple(f["box"]) for f in figures] == [WHOLE] and not figures[0].get("keep"):
        return set(range(len(texts))), places
    stay = body(boxes, texts)
    for figure in figures:
        if figure.get("keep"):
            stay |= {k for k in inside if _share(boxes[k], figure["box"]) > 0.7}
    return inside - stay, places


def settle_regions(record, boxes=None):
    """The same for a page whose regions the reading placed itself: figure["letters"] for publication_figures.place."""
    figures = record["_page_figures"]
    regions = record["merged"]["regions"]
    texts = [k for k, r in enumerate(regions) if r.get("kind") not in ("머리말", "쪽번호")]
    boxes = boxes or region_boxes(record)
    inside, at = _settled(record, texts, [boxes[k] for k in texts], figures)
    amount = [sum(c.isalnum() for p in regions[k].get("paragraphs") or () for c in "".join(x.get("text") or "" for x in p.get("columns") or ())) + sum(
        c.isalnum() for c in regions[k].get("title_text") or "") for k in texts]
    for figure, before in zip(figures, at):
        figure["letters"] = sum(n for k, n in enumerate(amount[:before]) if k not in inside)
    set_aside(record, [texts[k] for k in inside])


def keep_texts(records, folder):
    """The readings from inside the pictures, in a file beside the other working files."""
    path, chosen = folder / INSIDE, {r["pdf_page"] for r in records}
    kept = {r["pdf_page"]: " / ".join(" ".join(t.split()) for t in r["_figure_text"]) for r in records if r.get("_figure_text")}
    count = len(kept)
    try:                                                     # a part of the book leaves the other pages' entries
        kept.update({int(m[1]): m[2] for m in re.finditer(r"^\[(\d+)쪽\] (.*)$", path.read_text(encoding="utf-8"), re.M) if int(m[1]) not in chosen})
    except (OSError, ValueError):
        pass
    rows = [f"[{n}쪽] {kept[n]}" for n in sorted(kept)]
    if rows or path.is_file():
        try:
            path.write_text("그림 안에 인쇄된 글자를 판독한 글입니다. HWPX에는 그림으로 보이므로 본문에서 뺐습니다.\n\n" + "\n".join(rows or ["없음"]) + "\n", encoding="utf-8")
        except OSError:
            pass
    return count
