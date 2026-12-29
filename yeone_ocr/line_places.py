"""Where a character of an AI page reading stands on the page, without an engine that read it.

An engine's word boxes place a character only where the engine read its neighbours: on faint scans and
on pages of two columns that is a small part of the page. The printed lines themselves are easy to
find from the ink; the reading has one entry per printed line, so the two lists are aligned by length
(and by the engine's boxes where there are some) and a character is measured off along its line.
"""
from __future__ import annotations

import unicodedata

WORK = 1400            # long edge of the reduced image the lines are looked for in
TRUST = 0.7            # share of the text whose lines must be as long as the printed ones
ANGLES = tuple(k / 5 for k in range(-10, 11))


def _ink(gray):
    """Bool array of the ink, measured against the paper around it (shadows, yellowed paper)."""
    import cv2
    import numpy as np
    size = max(gray.shape)
    paper = cv2.GaussianBlur(cv2.dilate(gray, np.ones((9, 9), np.uint8)), (0, 0), max(size / 60, 1))
    soft = cv2.GaussianBlur(gray, (0, 0), 0.8)
    contrast = paper.astype("int16") - soft
    strong = np.percentile(contrast, 99)
    return contrast > max(18, 0.38 * strong)


def _turned(ink, angle):
    import cv2
    height, width = ink.shape
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    return cv2.warpAffine(ink.astype("uint8"), matrix, (width, height), flags=cv2.INTER_NEAREST) > 0, matrix


def _angle(ink):
    """The turn that makes the lines level: the row sums then change most sharply."""
    import cv2
    import numpy as np
    small = cv2.resize(ink.astype("float32"), None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)

    def sharp(angle):
        rows = _turned(small > 0.3, angle)[0].sum(1).astype(float)
        return float((np.diff(rows) ** 2).sum())
    best = max(ANGLES, key=sharp)
    return best if sharp(best) > 1.05 * sharp(0) else 0


def _unframed(ink):
    """The ink without boxes drawn around a title or a passage: their sides look like lines, and tie columns together."""
    import cv2
    import numpy as np
    reach = round(0.1 * max(ink.shape))
    mask = ink.astype("uint8")
    level = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, reach), np.uint8))
    upright = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(12, reach // 4), 1), np.uint8))
    count, marks, stats, _centres = cv2.connectedComponentsWithStats(level | upright, connectivity=8)
    out = ink
    for k in range(1, count):
        x, y, width, height, area = stats[k]
        if width < 2 * reach or height < reach // 4 or area > 0.5 * width * height:
            continue
        own = marks[y:y + height, x:x + width] == k
        thick = max(2, round(0.12 * height))
        if min(own[:thick].any(0).mean(), own[-thick:].any(0).mean(), own[:, :thick].any(1).mean(), own[:, -thick:].any(1).mean()) < 0.8:
            continue                                      # not closed on four sides
        out = out.copy() if out is ink else out
        out[y:y + height, x:x + width] &= ~(cv2.dilate(own.astype("uint8"), np.ones((3, 3), np.uint8)) > 0)
    return out


def _runs(values):
    """[(start, end)] of the true stretches."""
    import numpy as np
    edges = np.flatnonzero(np.diff(np.concatenate(([0], np.asarray(values, "int8"), [0]))))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def _pitch(ink):
    """Usual height of a line's ink. Two columns set off against each other blur the rows of the whole page."""
    whole, half = _pitch_of(ink), ink.shape[1] // 2
    sides = [p for p in (_pitch_of(ink[:, :half]), _pitch_of(ink[:, half:])) if p]
    return min(sides) if len(sides) == 2 and max(sides) < 0.8 * whole else whole


def _pitch_of(ink):
    rows = ink.sum(1)
    heights = [b - a for a, b in _runs(rows > max(2, 0.12 * rows.max()))]
    heights = sorted(h for h in heights if h >= 5)
    return heights[len(heights) // 2] if heights else 0


def _lines_of(ink, top, left, em):
    """Lines of one text column: [x0, y0, x1, y1]."""
    import numpy as np
    if not ink.any():
        return []
    rows = ink.sum(1).astype(float)
    level = max(1.0, 0.1 * np.percentile(rows, 90))
    found = [[a, b] for a, b in _runs(rows > level)]
    joined = []
    for a, b in found:                                   # dots and broken strokes belong to the line beside them
        if joined and (a - joined[-1][1] < 0.15 * em) and (b - joined[-1][0] < 1.5 * em):
            joined[-1][1] = b
        else:
            joined.append([a, b])
    if ink.shape[1] > 12 * em:                           # splinters of a faint short line would hide it
        joined = _short_lines(ink, [r for r in joined if r[1] - r[0] >= 0.35 * em], em)
    out = []
    for a, b in joined:
        if b - a < 0.35 * em:
            continue
        parts = max(1, round((b - a) / (1.45 * em))) if b - a > 2.1 * em else 1
        for k in range(parts):                          # lines whose ink touches
            y0, y1 = a + (b - a) * k // parts, a + (b - a) * (k + 1) // parts
            column = ink[y0:y1].sum(0)
            window = max(3, round(em))                    # a glyph's worth of ink, not the scan's specks
            near = np.convolve(column, np.ones(window), "same")
            across = np.flatnonzero((column > 0) & (near > 0.07 * window * (y1 - y0)))
            if across.size and across[-1] - across[0] >= 0.3 * em:
                out.append([left + int(across[0]), top + y0, left + int(across[-1]) + 1, top + y1])
    return out


def _short_lines(ink, found, em):
    """``found`` and the lines of a glyph or two in the gaps between them (a heading, the last word of a
    paragraph): against the full lines of the page their rows hold next to no ink."""
    import cv2
    out, before = [], 0
    for a, b in [*found, [ink.shape[0]] * 2]:
        if a - before > 1.1 * em:
            window = max(3, round(1.6 * em))
            near = cv2.boxFilter(ink[before:a].astype("float32"), -1, (window, 1), normalize=False).max(1)
            for c, d in _runs(near > max(2, 0.16 * window)):
                if out and before + c - out[-1][1] < 0.15 * em and before + d - out[-1][0] < 1.5 * em and out[-1][0] >= before:
                    out[-1][1] = before + d
                else:
                    out.append([before + c, before + d])
            # ink left over from the line above or below is no line of its own
            out = [r for r in out if r[0] < before or r[1] - r[0] >= 0.6 * em]
        out.append([a, b])
        before = b
    return out[:-1]


def _gutter(ink, em, lists=False):
    """(x, y0, y1): an empty band between two text columns and the height it reaches over, or None.

    ``lists``: entries with dotted leaders, whose columns may be only a few lines high."""
    import cv2
    import numpy as np
    height, width = ink.shape
    if not height or not width:
        return None
    wide = max(3, round(1.3 * em))
    if width < 14 * em or height < 6 * em:
        if not lists or width < 14 * em:
            return None
    specks = cv2.boxFilter(ink.astype("float32"), -1, (wide, 1), normalize=False)
    best = None
    columns = np.flatnonzero(ink.sum(0) > 0.02 * height)
    if not columns.size:
        return None
    low, reach = columns[0], columns[-1] - columns[0]     # the margins are no gutter
    for x in range(round(low + 0.2 * reach), round(low + 0.8 * reach), max(1, wide // 4)):
        full = specks[:, x] > 0.08 * wide
        for a, b in _runs(~full):
            if best is None or b - a > best[1] - best[0]:
                best = (a, b, x)
    if best is None or best[1] - best[0] < (1.2 * em if lists else max(0.4 * height, 6 * em)):
        return None
    a, b, x = best
    if lists:                                            # a leader's dots leave most of their own line empty
        across = ink.sum(1)
        a, b = (0 if a == 0 else _quiet(across, a, em)), (height if b == height else _quiet(across, b, em))
        if b - a < 1.2 * em:
            return None
    left, right = ink[a:b, :x], ink[a:b, x:]
    if min(left.sum(), right.sum()) < max(1, 0.12 * (left.sum() + right.sum())):
        return None
    if right.any(1).sum() < 3 * em and np.flatnonzero(right.any(0))[0] + x - np.flatnonzero(left.any(0))[-1] < 1.3 * em:
        return None                                      # the space of one entry before its leader
    # The lines of a column begin below each other; what follows a gap between words does not.
    if lists:                                            # line by line: a row may hold no more than the top of a page number
        starts = np.array([right[p:q].any(0).argmax() for p, q in _runs(right.any(1)) if q - p > 0.4 * em])
        if not starts.size or (starts < starts.min() + 3 * em).mean() < 0.5:
            return None
    else:
        starts = right[right.any(1)].argmax(1)
        if (starts < starts.min() + 2 * em).mean() < 0.5:
            return None
    # Most of the page set in two columns needs fewer lines than a band somewhere in it.
    enough = 4 if ink[a:b].sum() > 0.95 * ink.sum() else 6
    if not lists and len([1 for p, q in _runs(right.sum(1) > 0.1 * em) if q - p > 0.4 * em]) < enough:
        return None                                      # a few lines whose words happen to end alike
    return x, a, b


def _quiet(rows, at, em):
    """The emptiest row near ``at``."""
    low, high = max(0, round(at - 0.9 * em)), min(len(rows), round(at + 0.9 * em) + 1)
    return min(range(low, high), key=lambda r: (rows[r], abs(r - at)))


def _blocks(ink, top, left, em, depth=0, lists=False):
    cut = _gutter(ink, em, lists) if depth < (9 if lists else 4) else None
    if cut is None:
        return _lines_of(ink, top, left, em)
    x, a, b = cut
    return [line for part, y, at in ((ink[:a], top, left), (ink[a:b, :x], top + a, left),
                                     (ink[a:b, x:], top + a, left + x), (ink[b:], top + b, left))
            for line in _blocks(part, y, at, em, depth + 1, lists)]


def printed_lines(image, direction):
    """(boxes in reading order, to_page): lines of the level page and the way back to page pixels."""
    return level_lines(image, direction)[:2]


def level_lines(image, direction, lists=False):
    """printed_lines and the ink of the level page the boxes are measured on.

    Vertical text is looked at turned a quarter, so that its columns are lines running right to left."""
    import cv2
    import numpy as np
    gray = np.asarray(image.convert("L"))
    height, width = gray.shape
    scale = min(1.0, WORK / max(gray.shape))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    vertical = direction == "vertical"
    if vertical:
        small = np.rot90(small)                         # right column on top, its first glyph at the left
    ink = _ink(small)
    edge = max(2, round(0.008 * max(ink.shape)))         # the scanner's border
    ink[:edge], ink[-edge:], ink[:, :edge], ink[:, -edge:] = False, False, False, False
    level, matrix = _turned(ink, _angle(ink))
    back = cv2.invertAffineTransform(matrix)
    level = _unframed(level)
    em = _pitch(level)
    boxes = _blocks(level, 0, 0, em, lists=lists) if em else []

    def to_page(box):
        x0, y0, x1, y1 = box
        points = [back @ (x, y, 1) for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
        if vertical:
            points = [(small.shape[0] - 1 - y, x) for x, y in points]
        xs, ys = [p[0] / scale for p in points], [p[1] / scale for p in points]
        return [max(0, min(xs)), max(0, min(ys)), min(width, max(xs)), min(height, max(ys))]
    return boxes, to_page, level


def _width(char):
    if char.isspace():
        return 0.35
    if unicodedata.east_asian_width(char) in "WF":
        return 1.0
    return 0.5


def _align(lengths, widths, prior, least=None, boxes=None):
    """[(first text line, last, first printed line, last)] of the cheapest monotone alignment.

    ``least``: for a line whose leader fills any measure, the least width it can have (None for the others).
    ``boxes``: the printed lines themselves; pieces of one text line stand beside each other."""
    n, m = len(lengths), len(widths)
    inf = float("inf")
    cost = [[inf] * (m + 1) for _ in range(n + 1)]
    came = [[None] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = 0
    steps = ((1, 1, 0), (1, 2, .12), (1, 3, .2), (2, 1, .2), (3, 1, .35), (1, 0, .55), (0, 1, .6))
    for i in range(n + 1):
        for j in range(m + 1):
            if cost[i][j] == inf:
                continue
            for di, dj, extra in steps:
                a, b = i + di, j + dj
                if a > n or b > m:
                    continue
                value = cost[i][j] + (0.3 if not di and j in (0, m - 1) else extra)     # running head, page number
                if boxes and dj > 1 and boxes[b - 1][1] >= boxes[j][3]:
                    value += .5
                if di and dj:
                    text, ink = sum(lengths[i:a]), sum(widths[j:b])
                    if di == dj == 1 and least and least[i] is not None:
                        value += max(0, least[i] - ink) / max(least[i], 4)
                    else:
                        value += abs(text - ink) / max(text, ink, 4) * (di + dj) / 2
                    value -= sum(prior.get((p, q), 0) for p in range(i, a) for q in range(j, b))
                if value < cost[a][b]:
                    cost[a][b], came[a][b] = value, (i, j)
    path, i, j = [], n, m
    while came[i][j] is not None:
        a, b = came[i][j]
        if a < i and b < j:
            path.append((a, i, b, j))
        i, j = a, b
    return path[::-1]


def places(image, text, direction, known=None):
    """where(start, end) -> page box around those characters (positions without whitespace), or None.

    ``known``: {position: box} of characters an engine placed."""
    boxes, to_page = printed_lines(image, direction)
    rows, position = [], 0
    for line in text.split("\n"):
        count = sum(not c.isspace() for c in line)
        if count:
            rows.append((position, line.strip()))
        position += count
    if not boxes or not rows or len(rows) * len(boxes) > 60000:
        return lambda _start, _end: None
    pages = [to_page(box) for box in boxes]
    lengths = [sum(map(_width, line)) for _at, line in rows]
    heights = sorted(b[3] - b[1] for b in boxes)
    em = 1.1 * heights[len(heights) // 2]
    prior = {}
    for index, (at, line) in enumerate(rows):
        for k in range(at, at + sum(not c.isspace() for c in line)):
            box = (known or {}).get(k)
            if box:
                x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                hit = next((j for j, b in enumerate(pages) if b[0] <= x <= b[2] and b[1] <= y <= b[3]), None)
                if hit is not None:
                    prior[index, hit] = min(0.6, prior.get((index, hit), 0) + 0.15)
    path = []
    for _round in range(3):
        path = _align(lengths, [(b[2] - b[0]) / em for b in boxes], prior)
        ratios = sorted((boxes[c][2] - boxes[c][0]) / lengths[a] for a, b, c, d in path
                        if b - a == d - c == 1 and lengths[a] >= 4)
        if not ratios or abs(ratios[len(ratios) // 2] - em) < 0.01 * em:
            break
        em = ratios[len(ratios) // 2]
    fits = sum(sum(lengths[a:b]) for a, b, c, d in path
               if abs(sum(lengths[a:b]) - sum(boxes[j][2] - boxes[j][0] for j in range(c, d)) / em)
               <= max(1.5, 0.15 * sum(lengths[a:b])))
    if fits < TRUST * sum(lengths):
        return lambda _start, _end: None                  # a table or a page of pictures: lines do not follow the text
    spots = {}
    for a, b, c, d in path:
        total, ink = sum(lengths[a:b]), sum(boxes[j][2] - boxes[j][0] for j in range(c, d))
        if min(total, ink / em) < 0.5 * max(total, ink / em) and max(total, ink / em) > 4:
            continue                                      # not the same line
        along = 0.0
        for at, line in rows[a:b]:
            k = at
            for char in line:
                step = _width(char)
                if not char.isspace():
                    spots[k] = (c, d, (along + step / 2) / total * ink)
                    k += 1
                along += step

    def where(start, end, around=5):
        spot = [spots[k] for k in range(start, end) if k in spots]
        if not spot:
            return None
        c, d, first = spot[0]
        last = spot[-1][2] if spot[-1][:2] == (c, d) else first
        middle = (first + last) / 2
        for j in range(c, d):
            box = boxes[j]
            if middle <= box[2] - box[0] or j == d - 1:
                break
            middle -= box[2] - box[0]
        half = (last - first) / 2 + around * em
        x = box[0] + middle
        low, high = max(box[0] - 0.5 * em, x - half), min(box[2] + 0.5 * em, x + half)
        pad = 0.3 * (box[3] - box[1])
        return to_page([low, box[1] - pad, max(high, low + em), box[3] + pad])
    return where
