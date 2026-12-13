"""Recover two independent prose columns only when every source glyph is accounted for."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from statistics import median

from .ai_document_edit import _normalized
from .collate.zh import VARIANTS


@dataclass(frozen=True)
class _Box:
    index: int
    top: float
    left: float
    bottom: float
    right: float
    text: str
    heading: bool = False
    paragraph: bool = False

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def center(self):
        return (self.top + self.bottom) / 2


_VARIANTS = str.maketrans(VARIANTS)
_LIST = re.compile(r"^(?:[(（]?\d{1,5}\s*[)）.．、:]|[①-⑳]|[•●])|(?:[.·…]{2,}|\t)\s*\d+$")
_END = re.compile(r"[.!?。！？…][”’\"』」）)]*$")


def _key(text):
    return _normalized(text.translate(_VARIANTS))


def _boxes(record, page):
    if not record:
        if page is None or getattr(page, "rotation", 0):
            return []
        w, h = page.rect.width / 1000, page.rect.height / 1000
        regions = ({"bbox": [y/h, x/w, b/h, r/w], "text": text}
                   for x, y, r, b, text, *_ in page.get_text("words"))
    else:
        merged = record["merged"]
        if page is not None and any(d.get("pdf_page", page.number+1) != page.number+1
                                    for d in (record, merged)):
            return []
        regions = merged["regions"]
    boxes = []
    for region in regions:
        kind = region.get("kind", "본문")
        if kind in ("쪽번호", "머리말"):
            continue
        if (kind not in ("본문", "제목", "설명문") or region.get("table_rows")
                or region.get("reading_direction", "") not in ("", "가로", "가로(좌→우)")):
            return []
        y, x, bottom, right = region["bbox"]
        if not (0 <= y < bottom <= 1000 and 0 <= x < right <= 1000):
            return []
        title = kind == "제목"
        texts = ["".join(c["text"] for c in p["columns"]) for p in region.get("paragraphs", [])]
        if not texts:
            texts = [region.get("title_text") or region.get("text", "")]
        for i, t in enumerate(texts):
            t = t.strip()
            if not t or ((y > 885 or bottom < 90) and re.fullmatch(r"[-—·\d ]+", t)):
                continue
            # Multiple paragraphs in a single OCR box have explicit boundaries.
            step = (bottom-y) / len(texts)
            boxes.append(_Box(len(boxes), y+i*step, x, y+(i+1)*step, right, t,
                              title, len(texts) > 1))
    return boxes


def _rows(boxes):
    rows = []
    for box in sorted(boxes, key=lambda b: b.center):
        if rows:
            last = rows[-1][0]
            if abs(last.center-box.center) < .48*min(last.height, box.height):
                rows[-1].append(box)
                continue
        rows.append([box])
    return [sorted(row, key=lambda b: b.left) for row in rows]


def _split(boxes):
    """A real gutter stays empty over the full height of both columns."""
    by_x = sorted(boxes, key=lambda b: b.left)
    edge, gaps = 0, []
    for i, box in enumerate(by_x):
        if i and box.left-edge >= 18 and edge < 640 and box.left > 360:
            gaps.append((box.left-edge, i))
        edge = max(edge, box.right)
    if not gaps:
        return None
    _, cut = max(gaps)
    sides = by_x[:cut], by_x[cut:]
    widths = [max(b.right for b in col)-min(b.left for b in col) for col in sides]
    if min(widths) < max(135, .5*max(widths)):
        return None
    overlap = min(max(b.bottom for b in col) for col in sides) - max(min(b.top for b in col) for col in sides)
    if overlap < .45*min(max(b.bottom for b in c)-min(b.top for b in c) for c in sides):
        return None
    columns = [_rows(side) for side in sides]
    for lines, width in zip(columns, widths):
        if len(lines) < 3 and not all(row[0].paragraph for row in lines):
            return None
        # Repeated deep hanging indents are usually a list with name/description
        # pairs, even when the names have no numbers or tab stops.
        left = min(row[0].left for row in lines)
        if sum(row[0].left-left > .18*width for row in lines) > max(2, len(lines)*.3):
            return None
        text = ["".join(b.text for b in row) for row in lines]
        if (sum(bool(_LIST.search(t)) for t in text) >= 2
                or median(len(_key(t)) for t in text) < 7
                or sum(len(_key(t)) for t in text) < 24
                or sum(c.isdigit() for c in "".join(text)) > sum(map(len, text)) * .15):
            return None
        for row in lines:
            if any(b.left-a.right > width*.2 or a.right-b.left > .4*a.height
                   for a, b in zip(row, row[1:])):
                return None
    return columns


def _slices(raw, boxes, columns):
    """Allow input order, interleaved physical rows, or reading down the columns."""
    key = _key(raw)
    parts = [_key(b.text) for b in boxes]
    offsets = [i for i, c in enumerate(raw) if c.isalnum()] + [len(raw)]
    if not all(parts) or len(offsets) != len(key)+1:
        return None
    orders = {tuple(b.index for b in boxes),
              tuple(b.index for row in _rows(boxes) for b in row),
              tuple(b.index for col in columns for row in col for b in row)}
    layouts = set()
    for order in orders:
        if "".join(parts[i] for i in order) != key:
            continue
        values = [""] * len(boxes)
        start = pos = 0
        for j, i in enumerate(order):
            pos += len(parts[i])
            end = offsets[pos]
            opening = "『《「“‘【（(["
            if j+1 < len(order) and boxes[order[j+1]].text.startswith(('"', "'")):
                opening += boxes[order[j+1]].text[0]
            while end > start and raw[end-1] in opening:
                end -= 1
            values[i] = raw[start:end]
            start = end
        layouts.add(tuple(values))
    return layouts.pop() if len(layouts) == 1 else None


def _join(head, tail):
    # Keep printed hyphens and never introduce spaces between adjacent Han glyphs.
    space = (head[-1] not in "(-/‘“『「" and tail[0] not in ".,?!;:，。！？、”’』」"
             and (head[-1] in ".,?!;:" or re.search("[a-zA-Z가-힣]", head[-1]+tail[0])))
    return head + (" " if space else "") + tail


def _paragraphs(lines, pieces):
    left = min(row[0].left for row in lines)
    width = max(row[-1].right for row in lines) - left
    heights = [max(b.height for b in row) for row in lines]
    em = min(45, median(heights))
    steps = [b[0].center-a[0].center for a, b in zip(lines, lines[1:])]
    pitch = median(steps) if steps else em
    result = []
    for i, row in enumerate(lines):
        text = "".join(pieces[b.index] for b in row).strip()
        x, edge = row[0].left, row[-1].right
        centered = abs((x+edge)/2 - (left+width/2)) < width*.12
        if any(b.heading for b in row) or (heights[i] > 1.22*em and centered
                                          and edge-x < width*.78 and not _END.search(text)):
            result.append(("소제목", text))
            continue
        indented = x-left >= max(em*.72, width*.035)
        if (not i or row[0].paragraph or indented or result[-1][0] == "소제목"
                or steps[i-1] > 1.45*pitch
                or (lines[i-1][-1].right-left < width*.78 and _END.search(result[-1][1]))):
            result.append(("본문" if indented or i or row[0].paragraph else "이어지는 본문", text))
        else:
            role, previous = result[-1]
            result[-1] = role, _join(previous, text)
    return result


def reading_groups(record, selected, *, page=None):
    """Return editable prose in column order, or None for unsupported/unverified pages."""
    if not selected or any(not getattr(p, "editable", True) for p in selected):
        return None
    if len({getattr(p, "section", None) for p in selected}) > 1:
        return None
    raw = "".join(p if isinstance(p, str) else p.text for p in selected)
    if not raw.strip():
        return None
    try:
        boxes = _boxes(record, page)
    except (AttributeError, TypeError, ValueError, KeyError, ZeroDivisionError):
        return None
    columns = _split(boxes)
    if not columns:
        return None
    pieces = _slices(raw, boxes, columns)
    if not pieces:
        return None
    left, right = (_paragraphs(lines, pieces) for lines in columns)
    right[0] = "오른쪽 " + right[0][0], right[0][1]
    groups = left + right
    if Counter("".join(raw.split())) != Counter("".join("".join(t.split()) for _, t in groups)):
        return None
    return groups
