"""Ruled tables of an AI-read page as native tables.

The AI reading has the text of a table as a run of printed lines, cell after cell, without saying so. The
rules are plain to see on the picture: they give rows, columns, merged cells, shading. The printed lines
inside each cell are then aligned with the lines that were read, as page_structure does for running text.
When the two do not fit, nothing is changed and the text stays text. No model is asked.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from statistics import median

from .line_places import _width

MAX_CELLS = 1200


@dataclass
class Cell:
    row: int
    column: int
    rows: int = 1
    columns: int = 1
    box: tuple = ()                                     # x0, y0, x1, y1 in the picture, inside the rules
    fill: str = ""
    edges: tuple = (1, 1, 1, 1)                         # left, right, top, bottom: 0 none, 1 thin, 2 thick
    slash: str = ""                                     # "\\" or "/": a cell cut by a diagonal
    lines: list = field(default_factory=list)           # printed lines (x0, y0, x1, y1)
    texts: list = field(default_factory=list)           # positions among the lines that were read


@dataclass
class Table:
    box: tuple
    xs: list
    ys: list
    cells: list
    doubt: bool = False                                 # the readings fill it as well in another order
    prose: bool = False                                 # rules around running text: a page frame, a rule between two columns


def _runs(flags):
    import numpy as np
    padded = np.concatenate([[0], np.asarray(flags, "int8"), [0]])
    step = np.flatnonzero(np.diff(padded))
    return list(zip(step[::2].tolist(), step[1::2].tolist()))


def _glyph(ink):
    """Usual glyph height of the page."""
    import cv2
    _n, _labels, stats, _c = cv2.connectedComponentsWithStats(ink.astype("uint8"))
    high = max(ink.shape)
    sizes = sorted(max(w, h) for _x, _y, w, h, _a in stats[1:].tolist() if high * .005 < max(w, h) < high * .035)
    return sizes[int(len(sizes) * .8)] if len(sizes) > 10 else high * .012


def _rules(gray, em):
    """(level rules, upright rules): masks of straight dark lines, faint ones included."""
    import cv2
    import numpy as np
    reach = int(em) | 1
    paper = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, np.ones((max(7, reach // 3),) * 2, np.uint8))
    dark = ((paper.astype("int16") - gray) > 28).astype("uint8")
    out = []
    for level, length in ((True, 2.2 * em), (False, 1.35 * em)):
        long, gap = max(12, int(length)), max(3, int(em / 6))
        size = (lambda n: (1, n)) if level else (lambda n: (n, 1))
        # A slightly slanted rule leaves its row of pixels: thicken it across before asking for length.
        mask = cv2.dilate(dark, np.ones((3, 1) if level else (1, 3), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones(size(gap), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones(size(long), np.uint8))
        out.append(mask)
    return out


def _segments(mask, level, em):
    """[(from, to, at, thickness)] of the rules in a mask."""
    import cv2
    _n, _labels, stats, _c = cv2.connectedComponentsWithStats(mask)
    out = []
    for x, y, w, h, area in stats[1:].tolist():
        long, thick = (w, h) if level else (h, w)
        if thick > max(8, .55 * em) or long < 1.3 * em:         # a black band or a picture, not a rule
            continue
        out.append(((x, x + w) if level else (y, y + h)) + ((y + h / 2) if level else (x + w / 2), max(1, area / long - 2)))
    return out


def _cluster(values, near):
    groups = []
    for value in sorted(values):
        if groups and value - groups[-1][-1] <= near:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(g) / len(g) for g in groups]


def _frames(level, upright, near):
    """Rules that touch each other, as [(level rules, upright rules)]."""
    items = [(True, s) for s in level] + [(False, s) for s in upright]
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, (_l, (a, b, y, _t)) in enumerate(items[:len(level)]):
        for j, (_u, (c, d, x, _s)) in enumerate(items[len(level):], len(level)):
            if a - near <= x <= b + near and c - near <= y <= d + near:
                parent[root(i)] = root(j)
    frames = {}
    for i, item in enumerate(items):
        frames.setdefault(root(i), ([], []))[0 if item[0] else 1].append(item[1])
    return [f for f in frames.values() if len(f[0]) >= 2 and f[1]]


def _promising(gray):
    """A quick look: two level rules and an upright one, or three long level ones, at all?"""
    import cv2
    high = max(gray.shape)
    level, upright = ([max(s[2], s[3]) for s in cv2.connectedComponentsWithStats(m)[2][1:].tolist()] for m in _rules(gray, high * .009))
    return sum(n > high * .02 for n in level) >= 2 and any(n > high * .02 for n in upright) or sum(n > high * .07 for n in level) >= 3


def _dark(gray):
    """line_places._ink with the paper's tone taken from a small copy: a wide blur is slow on a large picture."""
    import cv2
    import numpy as np
    high, wide = gray.shape
    small = cv2.resize(cv2.dilate(gray, np.ones((9, 9), np.uint8)), None, fx=.2, fy=.2, interpolation=cv2.INTER_AREA)
    paper = cv2.resize(cv2.GaussianBlur(small, (0, 0), max(max(gray.shape) / 300, 1)), (wide, high), interpolation=cv2.INTER_LINEAR)
    contrast = paper.astype("int16") - cv2.GaussianBlur(gray, (0, 0), .8)
    return contrast > max(18, .38 * np.percentile(contrast[::2, ::2], 99))


def _straight(image):
    """The picture turned so that its rules are level; the same one when it already is, or has no rules."""
    import cv2
    import numpy as np
    from PIL import Image

    from .line_places import _angle, _turned
    gray = np.asarray(image.convert("L"))
    scale = min(1.0, 2000 / max(gray.shape))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    if not _promising(small):
        return None
    ink = _dark(small)
    angle = _angle(ink)
    if angle:                                            # finer: over a page a tenth of a degree is a line's thickness
        def sharp(turn):
            return float((np.diff(_turned(ink, turn)[0].sum(1).astype(float)) ** 2).sum())
        angle = max((angle + k / 20 for k in range(-3, 4)), key=sharp)
    if abs(angle) < .04:
        return image
    paper = tuple(int(v) for v in np.percentile(np.asarray(image.convert("RGB"))[::9, ::9].reshape(-1, 3), 80, axis=0))
    return image.convert("RGB").rotate(angle, resample=Image.BICUBIC, fillcolor=paper)


def find_tables(image, odd=None):
    """[Table] of the page picture, from top to bottom; frames with a single cell are left out.

    ``odd``: gets [box] of the ruled grids that no rows and columns could be made of."""
    import cv2
    import numpy as np
    gray = np.asarray(image.convert("L"))
    scale = min(1.0, 2000 / max(gray.shape))
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if not _promising(gray):
        return []
    rough = float(np.median(np.abs(cv2.medianBlur(gray, 3).astype("int16") - gray)))
    if rough >= 2:                                       # the grain of a scan
        gray = cv2.GaussianBlur(gray, (0, 0), 1)
    color = np.asarray(image.convert("RGB").resize(gray.shape[::-1])) if scale < 1 else np.asarray(image.convert("RGB"))
    ink = _dark(gray)
    em = _glyph(ink)
    level_mask, upright_mask = _rules(gray, em)
    near = .45 * em
    # An upright stroke of a glyph is no rule: a rule ends at level rules.
    level = _segments(level_mask, True, em)
    upright = [s for s in _segments(upright_mask, False, em)
               if sum(any(abs(y - end) <= near and a - near <= s[2] <= b + near for a, b, y, _t in level) for end in s[:2]) == 2
               or s[1] - s[0] > 6 * em]
    upright = [s for s in upright if not _glyph_stroke(s, gray, em)]
    tables = []
    for flat, tall in _frames(level, upright, near):
        table = _table(flat, tall, near, em)
        if table and _look(table, color, gray, ink, em):
            if len(table.ys) == 2 and (sum(bool(c.lines) for c in table.cells) < 2 or table.ys[1] - table.ys[0] < 1.2 * em):
                continue                                 # the strokes of a large glyph, or a boxed line
            table.prose = _running(table, em)
            tables.append(table)
        elif not table and odd is not None and len(flat) >= 3 and len(tall) >= 3:
            box = min(s[0] for s in flat), min(s[2] for s in flat), max(s[1] for s in flat), max(s[2] for s in flat)
            if box[2] - box[0] > 8 * em and box[3] - box[1] > 3 * em and not _wordy(ink, box, em):
                odd.append(tuple(v / scale for v in box))
    for table in _three_ruled(level, ink, em):
        if not any(_touch(table.box, t.box) for t in tables) and _look(table, color, gray, ink, em):
            tables.append(table)
    tables.sort(key=lambda t: (t.box[1], t.box[0]))
    outer = [t for t in tables if not any(o is not t and _inside(t.box, o.box) for o in tables)]
    for table in outer:
        for part in (table, *table.cells):
            part.box = tuple(v / scale for v in part.box)
        for cell in table.cells:
            cell.lines = [tuple(v / scale for v in line) for line in cell.lines]
        table.xs, table.ys = [x / scale for x in table.xs], [y / scale for y in table.ys]
    return outer


def _glyph_stroke(stroke, gray, em):
    """In a low row the strokes of ㅏ or E stand almost as high as the row: a rule reaches the rules above and below it,
    a stroke stops short of them. Those of two rows may stand one below the other."""
    import numpy as np
    a, b, x, _thick = stroke
    if b - a > 4 * em:
        return False
    x = round(x)
    along = gray[max(0, a - 1):b + 1, max(0, x - 2):x + 3].min(axis=1).astype(float)
    paper, dark = np.percentile(along, 97), np.percentile(along, 25)
    if paper - dark < 40:
        return False
    white = along > paper - 0.25 * (paper - dark)
    inked = np.flatnonzero(~white)
    gaps = [(p, q) for p, q in _runs(white[inked[0]:inked[-1] + 1]) if q - p >= 2]
    length = inked[-1] - inked[0] + 1
    dark_parts = [q - p for p, q in _runs(~white[inked[0]:inked[-1] + 1])]
    if not gaps or max(dark_parts) < 0.6 * em and len(dark_parts) > 3:       # whole, or a rule of dashes
        return False
    return len(gaps) > 1 or gaps[0][0] < 0.35 * length or gaps[0][1] > 0.65 * length


def _running(table, em):
    """A few large cells whose lines are as long as the cell: running text within rules, no table."""
    if len(table.cells) > 6:
        return False
    full = count = 0
    for cell in table.cells:
        wide = cell.box[2] - cell.box[0]
        if len(cell.lines) >= 6 and wide > 9 * em:
            reach = max(line[2] for line in cell.lines) - min(line[0] for line in cell.lines)
            full += sum(line[2] - line[0] > .9 * reach for line in cell.lines) if reach > .75 * wide else 0
        count += len(cell.lines)
    return count >= 8 and full > .5 * count


def _wordy(ink, box, em):
    """Mostly lines of text as wide as the frame: a page within rules, not a table."""
    x0, y0, x1, y1 = (round(v) for v in box)
    rows = _printed(ink[y0 + 3:y1 - 3, x0 + 3:x1 - 3], em)
    long = 0
    for a, b, c, d in rows:
        part = ink[y0 + 3 + b:y0 + 3 + d, x0 + 3:x1 - 3].any(0)
        long += max((q - p for p, q in _runs(~part)), default=0) < 1.5 * em and c - a > .7 * (x1 - x0)
    return not rows or long > .4 * len(rows)


def _touch(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _three_ruled(level, ink, em):
    """Tables with a rule above and below the heading and one at the end, and nothing between the columns."""
    import numpy as np
    rules = sorted((s for s in level if s[1] - s[0] > 8 * em), key=lambda s: s[2])
    out, at = [], 0
    while at + 2 < len(rules):
        top, head = rules[at], rules[at + 1]
        same = lambda s: abs(s[0] - top[0]) < em and abs(s[1] - top[1]) < em
        if not same(head) or not .9 * em < head[2] - top[2] < 7 * em:
            at += 1
            continue
        end = next((k for k in range(at + 2, len(rules)) if same(rules[k])), None)
        if end is None:
            break
        table = _columns(top, head, rules[end], ink, em)
        if table:
            out.append(table)
            at = end + 1
        else:
            at += 1
    return out


def _columns(top, head, foot, ink, em):
    import numpy as np
    x0, x1 = round(min(top[0], head[0], foot[0])), round(max(top[1], head[1], foot[1]))
    gap = max(3, round(.16 * em))
    zones = [(round(top[2]) + gap, round(head[2]) - gap), (round(head[2]) + gap, round(foot[2]) - gap)]
    if zones[1][1] - zones[1][0] < 1.5 * em:
        return None
    # A specks' worth of ink does not close the gap between two columns.
    across = sum(ink[a:b, x0:x1].sum(0) for a, b in zones) > 1
    gaps = [(a, b) for a, b in _runs(~across) if b - a > .8 * em and a > 0 and b < x1 - x0]
    if not gaps or len(gaps) > 14:
        return None
    xs = [x0] + [x0 + (a + b) / 2 for a, b in gaps] + [x1]
    bands = [[zones[1][0] + a, zones[1][0] + b] for a, b in _runs(ink[zones[1][0]:zones[1][1], x0:x1].sum(1) > .1 * em)]
    lines = []
    for a, b in bands:
        if lines and (a - lines[-1][1] < .3 * em and b - lines[-1][0] < 1.3 * em):
            lines[-1][1] = b
        else:
            lines.append([a, b])
    lines = [l for l in lines if l[1] - l[0] > .3 * em]
    if len(lines) < 2:
        return None
    filled = lambda a, b, l, r: bool(ink[a:b, round(l) + 1:round(r) - 1].sum() > .05 * em * em)
    space = [b[0] - a[1] for a, b in zip(lines, lines[1:])]
    usual = sorted(space)[len(space) // 5]
    wide = [s > usual + .3 * em for s in space]
    starts = [k + 1 for k, w in enumerate(wide) if w] if any(wide) else \
        [k + 1 for k in range(len(space)) if filled(*lines[k + 1], xs[0], xs[1])]
    if not starts:
        return None
    ys = [top[2], head[2]] + [(lines[k - 1][1] + lines[k][0]) / 2 for k in starts] + [foot[2]]
    n, m = len(ys) - 1, len(xs) - 1
    held = [[filled(round(ys[i]) + gap, round(ys[i + 1]) - gap, xs[j], xs[j + 1]) for j in range(m)] for i in range(n)]
    if sum(held[0]) < max(2, m - 1) or sum(map(sum, held)) < .6 * n * m:
        return None
    # Lines of one cell follow each other evenly; a wider step is another row that the gaps did not show.
    steps, early = [], 0
    for i in range(1, n):
        for l, r in zip([x0] + [x0 + g[1] for g in gaps], [x0 + g[0] for g in gaps] + [x1]):
            own = [(a, b) for a, b in lines if ys[i] < (a + b) / 2 < ys[i + 1] and filled(a, b, l, r)]
            steps += [(c + d - a - b) / 2 for (a, b), (c, d) in zip(own, own[1:])]
            early += sum(np.flatnonzero(ink[a:b, round(l):round(r)].any(0))[-1] < .7 * (r - l) for a, b in own[:-1])
    if steps and (max(steps) > 1.3 * min(steps) or early > .3 * len(steps)):
        return None
    # Two columns of running text between the rules of a page: nearly every line is as long as its column.
    full = [0, 0]
    for a, b in lines:
        for l, r in zip([x0] + [x0 + g[1] for g in gaps], [x0 + g[0] for g in gaps] + [x1]):
            own = np.flatnonzero(ink[a:b, round(l):round(r)].any(0))
            if own.size:
                full[0] += own[-1] - own[0] > .9 * (r - l) and r - l > 9 * em
                full[1] += 1
    if full[0] > .5 * full[1]:
        return None
    cells = [Cell(i, j, 1, 1, (xs[j], ys[i], xs[j + 1], ys[i + 1]), edges=(0, 0, int(i < 2), int(i in (0, n - 1))))
             for i in range(n) for j in range(m)]
    return Table((x0, ys[0], x1, ys[-1]), xs, ys, cells)


def _inside(a, b):
    return b[0] - 2 <= a[0] and b[1] - 2 <= a[1] and a[2] <= b[2] + 2 and a[3] <= b[3] + 2


def _table(flat, tall, near, em):
    xs = _cluster([s[2] for s in tall], near)
    ys = _cluster([s[2] for s in flat], near)
    # Tables are often printed without the rules at the sides.
    left, right = min(s[0] for s in flat), max(s[1] for s in flat)
    open_left, open_right = xs[0] - left > 1.2 * em, right - xs[-1] > 1.2 * em
    xs = [left] * open_left + xs + [right] * open_right
    if len(xs) < 2 or len(ys) < 2 or (len(xs) - 1) * (len(ys) - 1) < 2 or (len(xs) - 1) * (len(ys) - 1) > MAX_CELLS:
        return None

    def ruled(rules, at, a, b):
        """Is there a rule at this place between a and b, and how thick is it?"""
        covered, thick, first, last = 0, 0, b, a
        for c, d, y, t in rules:
            if abs(y - at) <= 1.3 * near:
                part = min(b, d) - max(a, c)
                if part > 0:
                    covered += part
                    thick = max(thick, t)
                    first, last = min(first, c), max(last, d)
        if b - a < 7 * em and (first > a + .2 * em or last < b - .2 * em):
            return 0                                    # strokes of glyphs in a narrow cell stop short of its walls
        return (covered / (b - a) > .6) * max(thick, 1)
    # The strokes of glyphs side by side may look like a rule: one that parts no cells is none.
    ys = [y for y in ys if any(ruled(flat, y, a, b) for a, b in zip(xs, xs[1:]))]
    xs = [x for x in xs if x in (left, right) or any(ruled(tall, x, a, b) for a, b in zip(ys, ys[1:]))]
    if len(xs) < 2 or len(ys) < 2 or (len(xs) - 1) * (len(ys) - 1) < 2:
        return None
    n, m = len(ys) - 1, len(xs) - 1
    across = [[ruled(flat, ys[i], xs[j], xs[j + 1]) for j in range(m)] for i in range(n + 1)]
    down = [[ruled(tall, xs[j], ys[i], ys[i + 1]) for j in range(m + 1)] for i in range(n)]
    # Cells without a rule between them are one.
    owner = [[None] * m for _ in range(n)]
    cells = []
    for i in range(n):
        for j in range(m):
            if owner[i][j] is not None:
                continue
            area, todo = {(i, j)}, [(i, j)]
            while todo:
                r, c = todo.pop()
                for r2, c2, wall in ((r - 1, c, across[r][c]), (r + 1, c, across[r + 1][c]), (r, c - 1, down[r][c]), (r, c + 1, down[r][c + 1])):
                    if 0 <= r2 < n and 0 <= c2 < m and not wall and (r2, c2) not in area:
                        area.add((r2, c2))
                        todo.append((r2, c2))
            r0, r1 = min(r for r, _ in area), max(r for r, _ in area) + 1
            c0, c1 = min(c for _, c in area), max(c for _, c in area) + 1
            if len(area) != (r1 - r0) * (c1 - c0):
                return None                             # not a table: a drawing, a form with open corners
            for r, c in area:
                owner[r][c] = len(cells)
            sides = (max(down[r][c0] for r in range(r0, r1)), max(down[r][c1] for r in range(r0, r1)),
                     max(across[r0][c] for c in range(c0, c1)), max(across[r1][c] for c in range(c0, c1)))
            cells.append(Cell(r0, c0, r1 - r0, c1 - c0, (xs[c0], ys[r0], xs[c1], ys[r1]), edges=sides))
    if len(cells) < 2:
        return None
    return Table((xs[0], ys[0], xs[-1], ys[-1]), xs, ys, cells)


def _look(table, color, gray, ink, em):
    """Shading, diagonals and printed lines of every cell; False when a cell holds a picture."""
    import numpy as np
    page = np.percentile(color[::7, ::7].reshape(-1, 3), 85, axis=0)      # a shaded table may cover most of the page
    x0, y0, x1, y1 = (round(v) for v in table.box)
    out, wide = max(4, round(.25 * em)), max(4, round(.25 * em))
    strips = [color[max(0, y0 - out - wide):max(0, y0 - out), x0:x1], color[y1 + out:y1 + out + wide, x0:x1],
              color[y0:y1, max(0, x0 - out - wide):max(0, x0 - out)], color[y0:y1, x1 + out:x1 + out + wide]]
    if sum(not s.size or np.abs(np.median(s.reshape(-1, 3), axis=0) - page).max() < 24 for s in strips) < 4:
        return False                                    # lines within a photograph
    for cell in table.cells:
        x0, y0, x1, y1 = (round(v) for v in cell.box)
        gap = max(3, round(.16 * em))
        area = color[y0 + gap:y1 - gap, x0 + gap:x1 - gap]
        if area.size < 60:
            continue
        paper = np.percentile(area.reshape(-1, 3), 70, axis=0)
        inside = ink[y0 + gap:y1 - gap, x0 + gap:x1 - gap].copy()
        reverse = paper.mean() < 170 and np.percentile(area.mean(axis=2), 97) - paper.mean() > paper.mean() - np.percentile(area.mean(axis=2), 3)
        if reverse:                                     # light type on a dark ground: written dark on a light one
            inside = area.mean(axis=2) > (paper.mean() + max(float(np.percentile(area.mean(axis=2), 99)), paper.mean() + 40)) / 2
            cell.fill = "#D9D9D9"
        elif np.abs(paper - page).max() > 14 and paper.min() > 90:
            cell.fill = "#" + "".join(f"{round(v):02X}" for v in paper)
        shades = np.abs(area.astype("int16") - paper).max(axis=2)
        if (shades > 40).mean() > .45 or (shades > 14).mean() > .7 or ((shades > 25) & (area.max(axis=2) - area.min(axis=2) > np.ptp(paper) + 40)).mean() > .12:
            return False
        _unruled(inside, em)
        cell.slash = _diagonal(inside, gray[y0:y1, x0:x1], em)
        cell.lines = [(x0 + gap + a, y0 + gap + b, x0 + gap + c, y0 + gap + d)
                      for a, b, c, d in (_corners(inside, cell.slash, em) if cell.slash else _printed(inside, em))]
    _weigh(table, gray, em)
    return any(cell.lines for cell in table.cells)


def _unruled(inside, em):
    """Take out what is left of a double or a thick rule along the sides of a cell."""
    h, w = inside.shape
    reach = max(2, round(.5 * em))
    for area, long in ((inside[:reach], w), (inside[-reach:], w), (inside.T[:reach], h), (inside.T[-reach:], h)):
        full = area.sum(1) > .8 * long
        if long > 1.5 * em and full.any():
            for a, b in _runs(full):
                area[max(0, a - 1):b + 1] = False


def _weigh(table, gray, em):
    """Thin and thick rules, from the darkness across them: a rule is only a pixel or two wide."""
    import numpy as np
    reach = max(3, round(.22 * em))
    weights = []
    for cell in table.cells:
        x0, y0, x1, y1 = (round(v) for v in cell.box)
        row = []
        for (at, a, b, turned), there in zip(((x0, y0, y1, True), (x1, y0, y1, True), (y0, x0, x1, False), (y1, x0, x1, False)), cell.edges):
            third = (b - a) // 4
            low = max(0, at - reach)
            strip = gray[a + third:b - third, low:at + reach + 1].T if turned else gray[low:at + reach + 1, a + third:b - third]
            if not there or not strip.size:
                row.append(0.0)
                continue
            across = np.median(strip.astype("float32"), axis=1)
            paper = np.minimum(np.percentile(across, 85), 255)
            row.append(float(np.clip(paper - across, 0, None).sum() / max(paper, 1)) or .1)
        weights.append(row)
    walls = sorted(w for row in weights for w in row if w)
    thin = walls[len(walls) // 4] if walls else 1
    for cell, row in zip(table.cells, weights):
        cell.edges = tuple(0 if not w else 2 if w > 1.75 * thin else 1 for w in row)


def _diagonal(inside, gray, em):
    import numpy as np
    h, w = gray.shape
    if h < 1.5 * em or w < 1.5 * em or not inside.any():
        return ""
    t = np.linspace(.08, .92, 160)
    reach = max(1, round(.05 * em))
    dark = gray < np.percentile(gray, 70) - 40
    for name, x in (("\\", t * w), ("/", (1 - t) * w)):
        y, x = np.clip((t * h).astype(int), reach, h - reach - 1), np.clip(x.astype(int), reach, w - reach - 1)
        hit = np.zeros(len(t), bool)
        for d in range(-reach - 2, reach + 3):
            hit |= dark[y, np.clip(x + d, 0, w - 1)]
        if hit.mean() > .9:
            return name
    return ""


def _corners(inside, slash, em):
    """The words of a cell cut by a diagonal: the one above it, then the one below."""
    import cv2
    import numpy as np
    h, w = inside.shape
    rows, across = np.mgrid[0:h, 0:w]
    away = np.abs(across * h - (rows if slash == "\\" else h - rows) * w) / (h * h + w * w) ** .5
    inside = inside & (away > max(2, .14 * em))           # words that touch the diagonal
    _n, _labels, stats, _c = cv2.connectedComponentsWithStats(inside.astype("uint8"))
    parts = ([], [])
    for x, y, a, b, area in stats[1:].tolist():
        if a > .55 * w and b > .55 * h or b > 1.6 * em or max(a, b) > em and area < .16 * a * b or area < .01 * em * em:
            continue
        cx, cy = (x + a / 2) / w, (y + b / 2) / h
        parts[cy > (cx if slash == "\\" else 1 - cx)].append((x, y, x + a, y + b))
    return [(min(p[0] for p in part), min(p[1] for p in part), max(p[2] for p in part), max(p[3] for p in part)) for part in parts if part]


def _printed(inside, em):
    """Printed lines of a cell from the rows of ink."""
    import numpy as np
    rows = inside.sum(1) >= max(1, .04 * em)
    found = []
    for a, b in _runs(rows):
        if found and (a - found[-1][1] < .12 * em and b - found[-1][0] < 1.25 * em
                      # the strokes of 二 or 三 standing alone
                      or a - found[-1][1] < .5 * em and b - found[-1][0] < 1.05 * em and min(b - a, found[-1][1] - found[-1][0]) < .3 * em):
            found[-1][1] = b
        else:
            found.append([a, b])
    out = []
    for a, b in found:
        if b - a > 1.75 * em:                           # lines whose ink touches
            count = max(2, round((b - a) / (1.25 * em)))
            sums = inside[a:b].sum(1)
            cuts = [0]
            for k in range(1, count):
                at = (b - a) * k / count
                low, high = int(max(cuts[-1] + 1, at - .35 * em)), int(min(b - a - 1, at + .35 * em))
                cuts.append(low + int(sums[low:high + 1].argmin()) if high > low else int(at))
            pieces = [(a + p, a + q) for p, q in zip(cuts, [*cuts[1:], b - a])]
        else:
            pieces = [(a, b)]
        for p, q in pieces:
            across = np.flatnonzero(inside[p:q].any(0))
            if across.size and not (q - p < .15 * em and across[-1] - across[0] > 3 * em) and (q - p > .1 * em or across[-1] - across[0] > .3 * em):
                out.append((int(across[0]), p, int(across[-1]) + 1, q))
    if not out and len(found) == 1:                      # "-": nothing to report in this cell
        (a, b), across = found[0], np.flatnonzero(inside[found[0][0]:found[0][1]].any(0))
        if across.size and across[-1] - across[0] + 1 > max(.12 * em, 1.6 * (b - a)) and b - a < .2 * em and .2 * len(inside) < (a + b) / 2 < .8 * len(inside):
            out.append((int(across[0]), a, int(across[-1]) + 1, b))
    return out


# ---- the lines that were read, put into the cells

STEPS = ((1, 1, 0.0), (1, 2, .15), (1, 3, .3), (1, 4, .4), (1, 5, .5), (1, 6, .6), (1, 7, .7), (1, 8, .8), (2, 1, .2), (3, 1, .35), (4, 1, .5), (0, 1, .7))


def _orders(table):
    """Printed lines as (cell position, box) in the orders a reader may take them."""
    cells = table.cells
    yield [(k, line) for k, c in sorted(enumerate(cells), key=lambda e: (e[1].row, e[1].column)) for line in c.lines]
    yield [(k, line) for k, c in sorted(enumerate(cells), key=lambda e: (e[1].column, e[1].row)) for line in c.lines]
    # as a reader's eye goes down the page: a heading over two rows stands level with none of them
    yield _bands([(line, k) for k, c in enumerate(cells) for line in c.lines])
    # line by line across the whole row
    out = []
    for r in range(len(table.ys) - 1):
        out += _bands([(line, k) for k, c in enumerate(cells) if c.row == r for line in c.lines])
    yield out


def _bands(row):
    """Printed lines from the top down, those level with each other from left to right."""
    if not row:
        return []
    high = median([l[3] - l[1] for l, _k in row])
    bands = []
    for line, k in sorted(row, key=lambda e: e[0][1] + e[0][3]):
        middle = (line[1] + line[3]) / 2
        if bands and middle - bands[-1][0] < .6 * high:
            bands[-1][1].append((k, line))
        else:
            bands.append((middle, [(k, line)]))
    return [item for _m, band in bands for item in sorted(band, key=lambda e: e[1][0])]


def _level(spots, cells=()):
    """On one printed line; a cell over several rows has its text at its middle and is read with the first of them."""
    middles = [(line[1] + line[3]) / 2 for _k, line in spots]
    high = max(line[3] - line[1] for _k, line in spots)
    if max(middles) - min(middles) < .6 * high:
        return True
    own = [m for (k, _l), m in zip(spots, middles) if cells and cells[k].rows == 1]
    return (bool(own) and max(own) - min(own) < .6 * high
            and all(cells[k].rows == 1 or cells[k].box[1] < min(own) and max(own) < cells[k].box[3] for k, _l in spots))


def _shares(text, widths, em):
    """(cost, [(start, end)]) of one read line that runs through several cells, cut at its spaces."""
    import re
    words = [m.span() for m in re.finditer(r"\S+", text)]
    n, k = len(words), len(widths)
    if n < k:
        return None
    best = None
    for space in (.25, .35, .5):                         # how wide the type sets a space
        long, at = [0.0], 0.0
        for a, b in words:                               # width of the text up to the end of each word
            at += sum(map(_width, text[a:b])) + space
            long.append(at)
        costs, froms = [0.0] + [float("inf")] * n, []
        for j, wide in enumerate(widths):
            after, came = [float("inf")] * (n + 1), [0] * (n + 1)
            for b in (range(j + 1, n - (k - j - 1) + 1) if j < k - 1 else (n,)):
                for a in range(j, b):
                    if costs[a] < after[b]:
                        own = long[b] - long[a] - space
                        value = costs[a] + abs(own - wide) / max(own, wide, 3)
                        if value < after[b]:
                            after[b], came[b] = value, a
            costs = after
            froms.append(came)
        if best is None or costs[n] < best[0]:
            cuts, b = [], n
            for came in reversed(froms):
                cuts.append((words[came[b]][0], words[b - 1][1]))
                b = came[b]
            best = costs[n], cuts[::-1]
    return best


def _fit(texts, lengths, spots, em, expected, cells=()):
    """(cost per printed line, first text, [(texts from, to, spot from, to)]) for a run of the texts that fills the spots."""
    n, m = len(lengths), len(spots)
    widths = [(line[2] - line[0]) / em for _k, line in spots]
    inf = float("inf")
    cost = [[inf] * (m + 1) for _ in range(n + 1)]
    came = [[None] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        cost[i][0] = min(1.5, .12 * abs(i - expected))   # the table may begin anywhere, best where the picture has it
    last = expected + 2 * m + 14                        # text far below the table is not looked at
    for j in range(m):
        runs = []                                        # (step, number of cells it covers, on one printed line)
        for di, dj, extra in STEPS:
            if j + dj <= m:
                owners = len({k for k, _l in spots[j:j + dj]})
                if owners == 1:
                    runs.append((di, dj, extra, False))
        for dj in range(2, min(24, m - j) + 1):
            if len({k for k, _l in spots[j:j + dj]}) < dj or not _level(spots[j:j + dj], cells):
                break
            runs.append((1, dj, 0.0, True))
        for i in range(min(n, last) + 1):
            if cost[i][j] == inf:
                continue
            for di, dj, extra, shared in runs:
                a, b = i + di, j + dj
                if a > n:
                    continue
                if shared:
                    text, ink = lengths[i], sum(widths[j:b])
                    if abs(text - ink) > .6 * max(text, ink):
                        continue
                    if cut := _shares(texts[i], widths[j:b], em):
                        value = cost[i][j] + .1 + min(1.5, cut[0])
                        if value < cost[a][b]:
                            cost[a][b], came[a][b] = value, (i, j)
                    continue
                value = cost[i][j] + extra
                if di:
                    text, ink = sum(lengths[i:a]), sum(widths[j:b])
                    value += min(1.5, abs(text - ink) / max(text, ink, 3) * dj)
                if value < cost[a][b]:
                    cost[a][b], came[a][b] = value, (i, j)
    end = min(range(n + 1), key=lambda i: cost[i][m])
    if cost[end][m] == inf:
        return inf, 0, []
    path, i, j = [], end, m
    while j:
        a, b = came[i][j]
        path.append((a, i, b, j))
        i, j = a, b
    return cost[end][m] / m, i, path[::-1]


def fill(table, texts, start=0, expected=None):
    """Put a run of the texts into the cells; (first, last + 1) of the run or None when they do not fit.

    ``expected``: how many lines were read before the table, going by the picture."""
    expected = start if expected is None else expected
    lengths = [max(.5, sum(map(_width, t.strip()))) for t in texts]
    best, tried = None, []
    for order, spots in enumerate(_orders(table)):
        if not spots or len(spots) > len(texts) * 3 + 6 or len(spots) * len(texts) > 160000:
            continue
        em = median([line[3] - line[1] for _k, line in spots]) * 1.1
        for _round in range(4):
            cost, first, path = _fit(texts[start:], lengths[start:], spots, em, expected - start, table.cells)
            ratios = [(spots[c][1][2] - spots[c][1][0]) / lengths[start + a] for a, b, c, d in path if b - a == d - c == 1 and lengths[start + a] >= 4]
            if len(ratios) < 3 or abs(median(ratios) - em) < .015 * em:
                break
            em = median(ratios)
        plain = cost
        if order == 1:
            cost += .02                                  # hardly anyone reads a table column by column
        if path:
            tried.append((plain, {(start + t, spots[k][0]) for a, b, c, d in path for t in range(a, b) for k in range(c, d)}))
        if path and (best is None or cost < best[0] - 1e-9):
            own, true = tried[-1][1], plain
            best = cost, first, path, spots, em
    if not best or best[0] > .3:
        return None
    _cost, _first, path, spots, em = best
    table.doubt = any(cost < true + .004 and cells != own and _alike(table, texts, cells) >= _alike(table, texts, own) for cost, cells in tried)
    skipped = sum(a == b for a, b, _c, _d in path)
    if skipped > max(1, .06 * len(spots)):
        return None
    for cell in table.cells:
        cell.texts = []
    for a, b, c, d in path:
        if len({k for k, _line in spots[c:d]}) > 1:
            for (k, _line), (p, q) in zip(spots[c:d], _shares(texts[start + a], [(l[2] - l[0]) / em for _k, l in spots[c:d]], em)[1]):
                table.cells[k].texts.append((start + a, p, q))
        else:
            table.cells[spots[c][0]].texts.extend((i, 0, len(texts[i])) for i in range(start + a, start + b))
    used = [a for a, b, _c, _d in path for a in range(start + a, start + b)]
    return (used[0], used[-1] + 1) if used and used == list(range(used[0], used[-1] + 1)) else None


def _pieces(ink, box):
    """The parts of a printed line that stand far apart: labels side by side."""
    x0, y0, x1, y1 = box
    out = []
    for a, b in _runs(ink[y0:y1, x0:x1].sum(0) > 0):
        if out and a - out[-1][1] < 1.6 * (y1 - y0):
            out[-1][1] = b
        else:
            out.append([a, b])
    return [[x0 + a, y0, x0 + b, y1] for a, b in out] if len(out) > 1 else []


def _placed(table, texts, got, above, around, tables):
    """Do the readings next to the run that filled the table look like the lines printed next to the table?

    When a cell's print was not found, a run one reading too early or too late fits as well, and every cell would
    hold its neighbour's text."""
    first, last = got
    em = median([(l[2] - l[0]) / size for c in table.cells if len(c.lines) == len(c.texts) for l, (i, a, b) in zip(c.lines, c.texts)
                 if (size := sum(map(_width, texts[i][a:b].strip()))) >= 2] or [1.1 * median([l[3] - l[1] for c in table.cells for l in c.lines])])
    boxes = around + [tuple(l) for t in tables if t is not table for c in t.cells for l in c.lines]
    widest = max(l[2] - l[0] for c in table.cells for l in c.lines) / em
    long = lambda k: sum(map(_width, texts[k].strip()))
    apart = lambda k, box: abs(long(k) - (box[2] - box[0]) / em) > max(2, .3 * max(long(k), (box[2] - box[0]) / em))
    over = [b for b in boxes if b[3] <= table.box[1] + 2]
    under = [b for b in boxes if b[1] >= table.box[3] - 2]
    if first and long(first - 1) <= 1.15 * widest + 1:
        near = max((b[3] for b in over), default=None)
        if near is None or all(apart(first - 1, b) for b in over if near - b[3] < .6 * em):
            return False
    if last < len(texts) and long(last) <= 1.15 * widest + 1:
        near = min((b[1] for b in under), default=None)
        if near is None or all(apart(last, b) for b in under if b[1] - near < .6 * em):
            return False
    if first < above and over:                          # a line printed above the table is not in it
        near = max(b[3] for b in over)
        known = first and any(not apart(first - 1, b) for b in over if near - b[3] < .6 * em)      # that line is the reading before
        if not known and long(first) >= 12 and any(not apart(first, b) for b in over if near - b[3] < 1.5 * em) and not any(
                i == first and a == 0 and b >= len(texts[first].rstrip()) for c in table.cells for i, a, b in c.texts):
            return False
    return True


def _unframed(image, frames):
    """The picture without the rules of these frames, but with the text in them."""
    from PIL import ImageDraw
    image = image.convert("RGB")
    draw = ImageDraw.Draw(image)
    for table in frames:
        edge = max(3, round(max(image.size) * .0025))
        paper = tuple(int(v) for v in _tone(image))
        for cell in table.cells:
            x0, y0, x1, y1 = cell.box
            for kind, box in zip(cell.edges, ((x0, y0, x0, y1), (x1, y0, x1, y1), (x0, y0, x1, y0), (x0, y1, x1, y1))):
                if kind:
                    draw.rectangle((box[0] - edge, box[1] - edge, box[2] + edge, box[3] + edge), fill=paper)
    return image


def _tone(image):
    import numpy as np
    return np.percentile(np.asarray(image)[::7, ::7].reshape(-1, 3), 85, axis=0)


def cleared(image, tables):
    """The picture without the tables, for the lines around them."""
    from PIL import ImageDraw
    image = image.convert("RGB")
    draw = ImageDraw.Draw(image)
    for table in tables:
        x0, y0, x1, y1 = table.box
        edge = max(4, round(max(image.size) * .002))
        paper = max(image.crop((max(0, round(x0) - 3 * edge), max(0, round(y0) - 3 * edge), round(x1), max(1, round(y0) - edge))).getcolors(1 << 24) or [(1, (255, 255, 255))])[1]
        draw.rectangle((x0 - edge, y0 - edge, x1 + edge, y1 + edge), fill=paper)
    return image


# ---- what the document needs to know

def describe(table, texts, across, words=None):
    """The table as plain data: cells with their text, place, look; ``across``: width of the page's text in the picture."""
    from .page_structure import join_lines
    x0, y0, x1, y1 = table.box
    sizes = [line[3] - line[1] for c in table.cells for line in c.lines]
    ratios = [(line[2] - line[0]) / sum(map(_width, texts[i][a:b].strip())) for c in table.cells if len(c.lines) == len(c.texts)
              for line, (i, a, b) in zip(c.lines, c.texts) if sum(map(_width, texts[i][a:b].strip())) >= 3]
    em = median(ratios) if len(ratios) >= 3 else 1.1 * median(sizes)
    limits, cells = {}, []
    for c in table.cells:                               # how far the lines of a column reach
        if c.lines and not c.slash:
            key = c.column, c.columns
            limits[key] = max(limits.get(key, 0), max(line[2] for line in c.lines))
    for c in table.cells:
        parts = [texts[i][a:b].strip() for i, a, b in c.texts]
        placed = c.lines if len(c.lines) == len(parts) else []
        align = _alignment(c, em)
        text, reach = "", max(limits.get((c.column, c.columns), 0), c.box[2] - 1.2 * em if align == "CENTER" else 0)
        run = parts[:1]
        for k in range(1, len(parts)):
            head = min(_head(parts[k]), 6)
            if placed and not c.slash:
                room = (c.box[2] - c.box[0] - .8 * em - (placed[k - 1][2] - placed[k - 1][0])) if align == "CENTER" else reach - placed[k - 1][2]
                full = room < (head + .6) * em
            else:
                full = not c.slash and not placed
            if full:
                run.append(parts[k])
            else:
                text += join_lines(run, words) + "\n"
                run = [parts[k]]
        text += join_lines(run, words) if run else ""
        top = c.lines[0][1] - c.box[1] if c.lines else 0
        low = c.box[3] - c.lines[-1][3] if c.lines else 0
        cells.append(dict(row=c.row, column=c.column, rows=c.rows, columns=c.columns, text=text, pieces=[list(p) for p in c.texts],
                          align=align, top=bool(c.lines and low - top > 1.1 * em), fill=c.fill, edges=list(c.edges), slash=c.slash))
    _settle(cells)
    wide = max(across, x1 - x0)
    return dict(widths=[round((b - a) / (x1 - x0), 5) for a, b in zip(table.xs, table.xs[1:])],
                heights=[round((b - a) / em, 3) for a, b in zip(table.ys, table.ys[1:])],
                share=round((x1 - x0) / wide, 4), em=round(em / (x1 - x0), 6), cells=cells, header=_header(cells))


def _head(text):
    """Width of what would have to fit on the line before: a word of Latin letters or figures, else one glyph."""
    import re
    match = re.match(r"[A-Za-z0-9.\-]+|.", text)
    return sum(map(_width, match[0])) if match else 0


def _alignment(cell, em):
    """CENTER, RIGHT, LEFT or "" when the lines fill the cell and could be either."""
    if not cell.lines or cell.slash:
        return ""
    left = [line[0] - cell.box[0] for line in cell.lines]
    right = [cell.box[2] - line[2] for line in cell.lines]
    if all(abs(a - b) < max(.5 * em, .12 * (a + b)) for a, b in zip(left, right)):
        return "CENTER" if max(left) > .9 * em else ""
    if max(right) - min(right) < .4 * em and min(right) < .9 * em and max(left) > 1.5 * em and max(left) - min(left) > .5 * em or \
            len(left) == 1 and right[0] < .9 * em and left[0] > 2.5 * em:
        return "RIGHT"
    return "LEFT"


def _settle(cells):
    """A line that fills its cell says nothing of its own: go by the column, then the row."""
    for cell in cells:
        if not cell["align"] and cell["text"] and not cell["slash"]:
            near = [c["align"] for c in cells if c["align"] and c["column"] == cell["column"] and c["row"] > 0] or \
                   [c["align"] for c in cells if c["align"] and c["row"] == cell["row"]]
            cell["align"] = max(set(near), key=near.count) if near and "\n" not in cell["text"] else "LEFT"
    for cell in cells:
        cell["align"] = cell["align"] or "LEFT"


def _header(cells):
    """Number of heading rows: those the first cell spans, when they look like headings."""
    if max(c["row"] for c in cells) < 2:
        return 0
    first = next(c for c in cells if c["row"] == c["column"] == 0)
    count = max(c["row"] + c["rows"] for c in cells if c["row"] < first["rows"])
    top = [c for c in cells if c["row"] < count and c["text"]]
    if count >= max(c["row"] + c["rows"] for c in cells) or len(top) < 2:
        return 0
    return count if all(len(c["text"]) <= 24 for c in top) and (first["slash"] or all(c["fill"] == "#D9D9D9" for c in top) or sum(c["align"] == "CENTER" for c in top) > .5 * len(top)) else 0


def _alike(table, texts, spread):
    """How well each column keeps to figures or to words under its heading, for one way to fill the cells."""
    held = {}
    for t, k in spread:
        cell = table.cells[k]
        if cell.row:
            held.setdefault(cell.column, []).append(bool(re.fullmatch(r"[\d.,±%()<>~\s*-]+", texts[t])))
    return sum(max(sum(v), len(v) - sum(v)) for v in held.values())


def _complete(table, texts):
    """Whether every cell got what is printed in it: figures in the wrong cell are worse than a picture of the table."""
    size = lambda c: sum(sum(map(_width, texts[i][a:b].strip())) for i, a, b in c.texts)
    wide = lambda c: sum(line[2] - line[0] for line in c.lines)
    high = median([line[3] - line[1] for c in table.cells for line in c.lines])
    if any(wide(c) > .8 * high and not size(c) or size(c) and not c.lines for c in table.cells):
        return False
    pieces = lambda c: [texts[i][a:b].strip() for i, a, b in c.texts]
    if table.doubt or any(len(c.texts) > len(c.lines) and any(re.search(r"^[\d.,±%()\s]+$|^[-–—]$", t) for t in pieces(c))
                          or any(re.search(r"\d\S*\s+[-–—]$|^[-–—]\s+\S", t) for t in pieces(c)) for c in table.cells):
        return False                                    # the figures of two cells in one
    pitch = [wide(c) / size(c) for c in table.cells if size(c) >= 2]
    if len(pitch) < 3:
        return True
    usual = median(pitch)
    loose = lambda c: all(len(word) == 1 for t in pieces(c) for word in t.split())      # "수   율  %": set over the whole cell
    if any(size(c) and max(size(c), wide(c) / usual) >= 3 and not .58 * usual < wide(c) / size(c) < (3.5 if loose(c) and size(c) >= 2 else 1.7) * usual
           for c in table.cells):
        return False
    return sum(not .5 * usual < p < 2 * usual for p in pitch) <= .08 * len(pitch) + sum(size(c) >= 2 and loose(c) for c in table.cells)


def unfinished(image, texts):
    """([box as shares of the page] of the tables that cannot be set as tables, [(first text, last + 1)] of those that can,
    [box as shares] of these): a picture of the former goes into the document instead."""
    level = _straight(image)
    if level is None:
        return [], [], []
    odd = []
    tables = [t for t in find_tables(level, odd) if not t.prose]
    if not tables and not odd:
        return [], [], []
    broken = []
    found, _clear = tables_of(image, texts, broken=broken)
    width, height = level.size
    turn = 0 if level is image else .006                 # the page itself leans a little
    share = lambda box: (box[0] / width - turn, box[1] / height - turn, box[2] / width + turn, box[3] / height + turn)
    boxes = [t.box for t in broken] + [box for box in odd if not any(_touch(box, t.box) for t in tables)]
    good = [t.box for t in tables if not any(t.box == b.box for b in broken)]
    return [share(b) for b in sorted(boxes, key=lambda b: b[1])], [(a, b) for a, b, _t in found], [share(b) for b in good] if len(good) == len(found) else []


_CAPTION = re.compile(r"[<〈《【〔\[(（]?\s*(?:그림|표|도표|도해|사진|圖|表|图|Fig|Table)\s*\.?\s*[\d一二三四五六七八九十]")
_UNIT = re.compile(r"[(（\[][^()（）]{1,12}[)）\]]\s*$")


def read_inside(image, pictures, texts, tables=((), ())):
    """[(texts read inside this picture, its box)] for ``pictures``: [(box as shares of the page, is a table)].

    The readings are laid along the page from the top down: every line printed outside the pictures takes the reading as
    long as itself, a table its own, and only what is left over between them was read inside a picture. A line that has a
    place in print therefore never leaves the text. ``tables``: runs of the readings, and boxes, of the tables set as such."""
    from PIL import ImageDraw

    from .line_places import level_lines
    from .page_structure import STOP, _photoless
    level = _straight(image) or image
    width, height = level.size
    clear = level.convert("RGB")
    draw, paper = ImageDraw.Draw(clear), tuple(int(v) for v in _tone(clear))
    place = lambda box: (box[0] * width, box[1] * height, box[2] * width, box[3] * height)
    pad = 0 if level is image else .004 * height
    spots, set_ = [place(box) for box, _t in pictures], [place(box) for box in tables[1]]
    for spot in spots + set_:
        draw.rectangle((spot[0] - pad, spot[1] - pad, spot[2] + pad, spot[3] + pad), fill=paper)
    boxes, to_page, _ink_ = level_lines(_photoless(clear), "horizontal")
    around = [to_page(list(b)) for b in boxes]
    none = [((), box) for box, _t in pictures]
    if not texts or len(texts) * (len(around) + 9) > 200000 or len(set_) != len(tables[0]):
        return none
    middle = lambda b: (b[1] + b[3]) / 2
    sizes = [max(.5, sum(map(_width, t.strip()))) for t in texts]
    # What stands on the page, from the top down: (kind, number, height of its middle).
    things = sorted([("line", k, middle(b)) for k, b in enumerate(around)] + [("picture", k, middle(b)) for k, b in enumerate(spots)]
                    + [("table", k, middle(b)) for k, b in enumerate(set_)], key=lambda t: t[2])
    taken = {k for a, b in tables[0] for k in range(a, b)}
    held = []                                            # which readings may have been read in each picture
    for (box, table), spot in zip(pictures, spots):
        beside = any(spot[1] <= middle(b) <= spot[3] and b[2] - b[0] > .05 * width for b in around)
        held.append([not beside and k not in taken and not _CAPTION.match(t.strip()) and (table or size <= 14 and not STOP.search(t.strip()))
                     for k, (t, size) in enumerate(zip(texts, sizes))])       # beside text: which lines are whose is not certain
    em, count = _pitch_of(around, [z for k, z in enumerate(sizes) if k not in taken]), len(texts)
    for _round in range(3):
        long = [(b[2] - b[0]) / em for b in around]
        fits = lambda i, k: min(1.2, 1.5 * abs(sizes[i] - long[k]) / max(sizes[i], long[k], 2))
        costs, steps = [[0.0] + [float("inf")] * count], []
        for i in range(count):
            costs[0][i + 1] = costs[0][i] + 1
        for kind, k, _m in things:
            before = costs[-1]
            now, step = [float("inf")] * (count + 1), [None] * (count + 1)
            for i in range(count + 1):
                options = [(before[i] + (0 if kind == "picture" else 1 if kind == "line" else 3), "pass")]
                if kind == "line" and i and i - 1 not in taken:
                    options.append((before[i - 1] + fits(i - 1, k), "match"))
                if kind == "table" and i == tables[0][k][1]:
                    options.append((before[tables[0][k][0]], "table"))
                if i:
                    options.append((now[i - 1] + 1, "skip"))
                    if kind == "picture" and held[k][i - 1]:
                        options.append((now[i - 1] + .12, "inside"))
                now[i], step[i] = min(options)
            costs.append(now)
            steps.append(step)
        i, j, fate = count, len(things), {}
        while j:
            kind, k, _m = things[j - 1]
            what = steps[j - 1][i]
            if what in ("skip", "inside"):
                i -= 1
                if what == "inside":
                    fate.setdefault(("picture", k), []).append(i)
                continue
            if what == "match":
                i -= 1
                fate["line", k] = i
            elif what == "table":
                i = tables[0][k][0]
                fate["table", k] = i
            j -= 1
        ratios = [(around[k][2] - around[k][0]) / sizes[i] for (kind, k), i in fate.items() if kind == "line" and sizes[i] >= 6 and fits(i, k) < .5]
        if len(ratios) < 3 or abs(median(ratios) - em) < .01 * em:
            break
        em = median(ratios)
    order = {(kind, k): at for at, (kind, k, _m) in enumerate(things)}
    out = []
    for n, ((box, table), spot) in enumerate(zip(pictures, spots)):
        run, at = sorted(fate.get(("picture", n), ())), order["picture", n]
        near = [t for t in reversed(things[:at]) if t[0] != "picture"][:3] + [t for t in things[at + 1:] if t[0] != "picture"][:3]
        cost = lambda t: 1 if (i := fate.get(t[:2])) is None else 0 if t[0] == "table" else fits(i, t[1])
        sure = near and sum(map(cost, near)) < .3 * len(near)
        if not table and len(run) <= 2 and any(re.search(r"[가-힣\u3400-\u9fff]\s*[가-힣\u3400-\u9fff]\s*[가-힣\u3400-\u9fff]", texts[i]) for i in run):
            sure = False                                 # a heading whose print was not found looks just like this
        run = run if sure else []
        if run and not table:                            # "time (hr)" under the axis belongs to the chart
            for kind, k, _m in things[at + 1:at + 2]:
                line, i = around[k] if kind == "line" else None, fate.get((kind, k))
                if (line and i == run[-1] + 1 and _UNIT.search(texts[i]) and sizes[i] <= 14 and line[1] - spot[3] < 1.5 * (line[3] - line[1])
                        and line[0] > spot[0] and line[2] < spot[2]):
                    run.append(i)
                    box = (box[0], box[1], box[2], min(1, (line[3] + 3) / height + (0 if level is image else .006)))
        out.append((tuple(run), box))
    return out


def _pitch_of(around, sizes):
    """How wide a character is: the longest lines printed and read are the same ones."""
    long = sorted((b[2] - b[0] for b in around), reverse=True)[:9]
    read = sorted(sizes, reverse=True)[:9]
    return max(1, median(long) / max(1, median(read))) if long and read else 1


def tables_of(image, texts, words=None, broken=None):
    """([(first text, last + 1, description)], picture without the tables) for one page.

    ``broken``: gets the tables whose cells could not all be filled. Empty texts belong to something else on the page."""
    if not all(t.strip() for t in texts):
        kept = [k for k, t in enumerate(texts) if t.strip()]
        found, clear = tables_of(image, [texts[k] for k in kept], words, broken) if kept else ([], image)
        for _a, _b, spec in found:
            for cell in spec["cells"]:
                cell["pieces"] = [[kept[i], p, q] for i, p, q in cell["pieces"]]
        return [(kept[a], kept[b - 1] + 1, spec) for a, b, spec in found], clear
    from .line_places import level_lines
    from .page_structure import _photoless
    level = _straight(image)
    tables = find_tables(level) if level is not None else []
    if not tables:
        return [], image
    image = level
    if frames := [t for t in tables if t.prose]:
        image = _unframed(image, frames)
        tables = [t for t in tables if not t.prose]
        if not tables:
            return [], image
    clear = cleared(image, tables)
    boxes, to_page, ink = level_lines(_photoless(clear), "horizontal")
    around = [to_page(list(b)) for b in boxes]
    apart = [to_page(p) for b in boxes for p in _pieces(ink, b)]
    found, at, kept = [], 0, []
    for table in tables:
        above = sum(b[3] <= table.box[1] + 2 for b in around)
        above += sum(len(c.lines) for t in tables if t is not table and t.box[3] <= table.box[1] + 2 for c in t.cells)
        got = fill(table, texts, at, max(at, above))
        if got and _placed(table, texts, got, above, around + apart, tables) and _complete(table, texts):
            found.append((*got, table))
            kept.append(table)
            at = got[1]
        elif broken is not None:
            broken.append(table)
    sides = [b[0] for b in around] + [t.box[0] for t in kept], [b[2] for b in around] + [t.box[2] for t in kept]
    across = max(sides[1]) - min(sides[0]) if kept else 0
    out = []
    for a, b, table in found:
        spec = describe(table, texts, across, words)
        if min(spec["widths"]) * spec["share"] * 150 < 3.6:     # no room for a glyph in a column (mm on a page)
            if broken is not None:
                broken[:] = tables
            return [], image
        left, right = table.box[0] - min(sides[0]), max(sides[1]) - table.box[2]
        spec["middle"] = bool(abs(left - right) < .04 * across and left > .02 * across)
        out.append((a, b, spec))
    found = out
    return found, cleared(image, kept) if len(kept) < len(tables) else clear
