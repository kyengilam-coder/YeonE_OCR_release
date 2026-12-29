"""A page in two columns, set one below the other in Tesseract's own copy.

Read as one block (--psm 6), the rows of two columns run together. Left to lay the page out itself (--psm 3) Tesseract
separates them, but on some pages of a single column it loses the order of the text. So the empty band between the
columns is looked for here, the picture is rearranged, read once, and every box is put back where it stands on the page."""
from __future__ import annotations

from dataclasses import dataclass

FULL = 0.6                       # share of its column's width that a line of running text fills
GAP = 2.0                        # paper between the pieces, in glyphs
NARROW = 16                      # a column of fewer glyphs is a verse or a term, read across with what stands beside it


@dataclass
class Piece:
    x: int                       # where its top left corner is on the page ...
    y: int
    left: int                    # ... and in the rearranged picture
    top: int
    width: int
    height: int


def pieces(image):
    """[(where its lines begin, corners)] of the parts of the page in reading order, and the glyph height; fewer than two: nothing to rearrange."""
    import cv2
    import numpy as np
    from yeone_ocr import line_places as lines
    from yeone_ocr.page_figures import _gutters
    gray = np.asarray(image.convert("L"))
    if min(gray.shape) < 200:
        return [], 0
    scale = min(1.0, lines.WORK / max(gray.shape))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    ink = lines._ink(small)
    edge = max(2, round(0.008 * max(ink.shape)))         # the scanner's border
    ink[:edge], ink[-edge:], ink[:, :edge], ink[:, -edge:] = False, False, False, False
    level, matrix = lines._turned(ink, lines._angle(ink))
    back = cv2.invertAffineTransform(matrix)
    ruled, level = level, lines._unframed(level)
    em = lines._pitch(level)
    if not em:
        return [], 0
    height, width = level.shape
    far = max(height, width)

    def running(part, count=5):
        """The width of a column of running text; 0 for the cells of a table, captions and pictures, read across."""
        found = lines._lines_of(part, 0, 0, em)
        if len(found) < count or _gutters(part, em) < 0.7:
            return 0
        reach = max(b[2] for b in found) - min(b[0] for b in found)
        return reach if sum(b[2] - b[0] >= FULL * reach for b in found) >= 0.5 * len(found) else 0

    def columns(part, cut, count=5):
        """Two columns of about one width: not the names of a list and what is said of them."""
        x, a, b = cut
        left, right = running(part[a:b, :x], count), running(part[a:b, x:], count)
        return (min(left, right) >= max(1, 0.6 * max(left, right)) and min(left, right) >= NARROW * em
                and not paired(part[a:b, :x], part[a:b, x:]))

    def paired(left, right):
        """Entries that begin side by side: they leave the same rows empty, or end short in the same rows (terms and
        their meanings, a text and its translation, the long cells of a table without rules)."""
        sides, last = [], []
        for side in (left, right):
            rows = lines._lines_of(side, 0, 0, em)
            steps = [(q[1] - p[3], p[3], q[1]) for p, q in zip(rows, rows[1:])]
            low, reach = min((b[0] for b in rows), default=0), max((b[2] for b in rows), default=0)
            last.append([(b[1] + b[3]) / 2 for b in rows if b[2] - low < 0.6 * (reach - low)])
            usual = np.median([s[0] for s in steps]) if steps else 0
            sides.append([s[1:] for s in steps if s[0] > max(1.6 * usual, usual + 0.45 * em)])
        fewer, more = sorted(last, key=len)
        if len(fewer) >= 5 and len(fewer) >= 0.6 * len(more) and \
                sum(any(abs(a - b) < 0.5 * em for b in more) for a in fewer) >= 0.8 * len(fewer):
            return True
        fewer, more = sorted(sides, key=len)
        shared = sum(any(abs(a - c) < 0.6 * em or abs(b - d) < 0.6 * em for c, d in more) for a, b in fewer)
        ends = sum(any(abs(b - d) < 0.4 * em for c, d in more) for a, b in fewer)
        return ends >= 3 and shared >= 0.6 * len(fewer) and len(fewer) >= 0.4 * len(more)

    def gutter(part):
        """Also a gutter whose right column has many indented lines, on a page with enough of them to be sure."""
        cut = lines._gutter(part, em)
        if cut is not None or part.shape[1] < 14 * em:
            return cut
        wide = max(3, round(1.3 * em))
        specks = cv2.boxFilter(part.astype("float32"), -1, (wide, 1), normalize=False)
        used = np.flatnonzero(part.sum(0) > 0.02 * part.shape[0])
        if not used.size:
            return None
        low, reach = used[0], used[-1] - used[0]
        best = max(((b - a, x, a, b) for x in range(round(low + 0.35 * reach), round(low + 0.65 * reach), max(1, wide // 4))
                    for a, b in lines._runs(~(specks[:, x] > 0.08 * wide))), default=(0,))
        return best[1:] if best[0] >= 0.4 * part.shape[0] and columns(part, best[1:], 14) else None

    def widened(part, cut):
        """The band again, past a line or two that end within the gutter but not in the right column's own line start."""
        x, a, b = cut
        begins = [line[0] for line in lines._lines_of(part[a:b, x:], 0, 0, em)]
        if not begins:
            return cut
        start = x + round(np.percentile(begins, 20))     # where the lines of the right column begin
        near = part[:, max(0, start - round(0.55 * em)):max(1, start - round(0.1 * em))].sum(1) > 0
        clear = lines._runs(~near)
        own = max(clear, key=lambda run: min(b, run[1]) - max(a, run[0]), default=None)
        if own is None or own[0] > a + 0.5 * em or own[1] < b - 0.5 * em:
            return cut
        usual = part[a:b, start:start + 4 * em].mean()
        first, last = a, b
        for step in (-1, 1):
            while True:
                # The rows that close the band here, and what follows them.
                wide = part[:, x - round(0.5 * em):x + round(0.5 * em)].sum(1) > 0
                at = first if step < 0 else last
                rows = range(at - 1, own[0] - 1, -1) if step < 0 else range(at, own[1])
                closed = next((r for r in rows if not wide[r:r + 1].any() and abs(r - at) > 0.5 * em), None)
                if closed is None or abs(closed - at) > 2.2 * em:
                    break
                p, q = min(at, closed), max(at, closed)
                line = np.flatnonzero(part[p:q, start - round(0.1 * em):start + 2 * em].any(0))
                if not line.size or line[0] > 0.8 * em or part[p:q, start:start + 4 * em].mean() < 0.5 * usual:
                    break                                # a heading or a dotted line across both columns
                more = 0
                while 0 <= closed + step * more < len(wide) and not wide[closed + step * more]:
                    more += 1
                if more < 3 * em:
                    break
                first, last = (closed - more + 1, last) if step < 0 else (first, closed + more)
        first, last = max(first, own[0]), min(last, own[1])
        return (start - round(0.3 * em), first, last) if (first, last) != (a, b) else cut

    def unruled(y0, y1, x):
        """The longest stretch of the gutter that no printed rule crosses (a table, the frame of a title)."""
        across = ruled[y0:y1, max(0, x - round(0.6 * em)):x + round(0.6 * em)].mean(1) > 0.95
        return max(lines._runs(~across), key=lambda run: run[1] - run[0], default=(0, 0))

    def parts(y0, y1, x0, x1, depth):
        part = level[y0:y1, x0:x1]
        cut = gutter(part) if depth < 4 else None
        if cut is not None:
            x, a, b = widened(part, cut)
            c, d = unruled(y0 + a, y0 + b, x0 + x)
            rows, (a, b) = part.sum(1), (a + c, a + d)
            long = b - a >= max(0.4 * len(rows), 6 * em)
            a = lines._quiet(rows, a, em) if a else 0     # the band may end within the line that closes it
            b = lines._quiet(rows, b, em) if b < len(rows) else b
            cut = (x, a, b) if long else None
        if cut is None or not columns(part, cut):
            return [(y0, y1, x0, x1)] if part.any() else []
        x, a, b = cut
        return [*(parts(y0, y0 + a, x0, x1, depth + 1) if a else []),
                *parts(y0 + a, y0 + b, x0, x0 + x, depth + 1), *parts(y0 + a, y0 + b, x0 + x, x1, depth + 1),
                *(parts(y0 + b, y1, x0, x1, depth + 1) if y0 + b < y1 else [])]
    found = []
    for y0, y1, x0, x1 in parts(0, height, 0, width, 0):
        across = x1 - x0 > 0.8 * width                   # else: where the lines of this column begin
        edge = None if across else (x0 + min((b[0] for b in lines._lines_of(level[y0:y1, x0:x1], 0, 0, em)), default=0)) / scale
        y0, x0 = y0 if y0 else -far, x0 if x0 else -far  # to the edge of the paper, however the page leans
        y1, x1 = y1 if y1 < height else far * 2, x1 if x1 < width else far * 2
        found.append((edge, [(back @ (x, y, 1)) / scale for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]))
    return found, em / scale


def stacked(image):
    """(picture, [Piece]) with the columns below each other, or None for a page to be read as it is."""
    import cv2
    import numpy as np
    from PIL import Image
    found, em = pieces(image)
    if len(found) < 2:
        return None
    page = np.asarray(image.convert("RGB"))
    height, width = page.shape[:2]
    paper = np.median(page[::4, ::4].reshape(-1, 3), axis=0).astype("uint8")     # white beside grey paper: the paper is read as ink
    cut = []
    for edge, corners in found:
        mask = np.zeros((height, width), "uint8")
        cv2.fillPoly(mask, [np.round(np.array(corners)).astype("int32")], 1)
        rows, columns = np.flatnonzero(mask.any(1)), np.flatnonzero(mask.any(0))
        if not rows.size:
            continue
        y0, y1, x0, x1 = rows[0], rows[-1] + 1, columns[0], columns[-1] + 1
        inside = page[y0:y1, x0:x1].copy()
        inside[mask[y0:y1, x0:x1] == 0] = paper
        cut.append((int(x0), int(y0), inside, None if edge is None else max(0, round(edge) - int(x0))))
    gap = round(GAP * em)
    # Columns whose lines begin at different places look to Tesseract like a new paragraph in every line.
    margin = max((edge for *_, edge in cut if edge is not None), default=0)
    lefts = [0 if edge is None else margin - edge for *_, edge in cut]
    total, wide = sum(c.shape[0] + gap for _x, _y, c, _e in cut), max(c.shape[1] + left for (_x, _y, c, _e), left in zip(cut, lefts))
    if total > 32000:                                    # Tesseract's limit
        return None
    sheet, places, top = np.full((total, wide, 3), paper, "uint8"), [], 0
    for (x, y, inside, _edge), left in zip(cut, lefts):
        high, across = inside.shape[:2]
        sheet[top:top + high, left:left + across] = inside
        places.append(Piece(x, y, left, top, across, high))
        top += high + gap
    return Image.fromarray(sheet), places


def on_page(box, places):
    """A box of the rearranged picture where it stands on the page."""
    x0, y0, x1, y1 = box
    middle = (y0 + y1) / 2
    piece = min(places, key=lambda p: max(p.top - middle, middle - p.top - p.height, 0))
    x0, x1 = (min(piece.width, max(0, x - piece.left)) + piece.x for x in (x0, x1))
    y0, y1 = (min(piece.height, max(0, y - piece.top)) + piece.y for y in (y0, y1))
    return [x0, y0, x1, y1]


BOXES = ("bbox", "original_bbox", "source_bbox")


def put_back(value, places):
    """``value`` with every box in it put back on the page."""
    if isinstance(value, dict):
        return {key: on_page(part, places) if key in BOXES and isinstance(part, (list, tuple)) and len(part) == 4
                else put_back(part, places) for key, part in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(put_back(part, places) for part in value)
    return value
