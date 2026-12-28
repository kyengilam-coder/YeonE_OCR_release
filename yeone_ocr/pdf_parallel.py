"""Reconstruct independent medicinal lists printed in two parallel columns."""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path
from statistics import median
import json
import re

from .output_names import result_folder
from .ai_document_edit import _normalized


def _folder(original):
    if not getattr(original, "name", None):
        return None
    path = Path(original.name).resolve()
    folder = result_folder(path) / "작업자료"
    try:
        meta = json.loads((folder / "source.json").read_text(encoding="utf8"))
        if Path(meta["path"]).resolve() == path:
            return folder / "readings"
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return None


def _read(path, filename, number, record=None):
    try:
        d = record if record is not None else json.loads(path.read_text(encoding="utf8"))
        merged = d["merged"]
        if (d["file"] != filename or d["pdf_page"] != number
                or merged.get("pdf_page", number) != number):
            return []
        rows = []
        for region in merged["regions"]:
            if region.get("reading_direction") not in ("가로", "가로(좌→우)"):
                return []
            y, x, bottom, right = region["bbox"]
            t = "".join(c["text"] for p in region["paragraphs"] for c in p["columns"]).strip()
            if not t or (y >= 895 and (t == str(merged.get("print_page")) or not _normalized(t))):
                continue
            # Full-width headings or prose require a different section layout.
            if (not (0 <= x < right <= 1000 and 0 <= y < bottom <= 1000)
                    or right - x > 460 or (x < 475 and right > 530)):
                return []
            rows.append((x, (y + bottom) / 2, t))
        return rows
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def _query(rows):
    # Both columns must contain many independent entries, not merely marginalia.
    for side in (False, True):
        column = [text for x, _, text in rows if (x >= 475) == side]
        if len(column) < 10 or len(re.findall("[平温溫寒热熱凉涼]", "".join(column))) < 6:
            return ""
    return _normalized("".join(t for _, _, t in rows))


def _agrees(printed, source):
    # Preserve traditional glyphs. Variants such as 靑/青 do not shift offsets.
    return (bool(printed) and len(printed) == len(source)
            and sum(a != b for a, b in zip(printed, source)) <= len(printed) * .04)


_QUALITY = re.compile("[平温溫寒热熱凉涼]")


def _pdf_cells(page, *, detect=False):
    """One cell per printed half-line, in normalized OCR coordinates."""
    width, height = page.rect.width, page.rect.height
    if not width or not height:
        return []
    baselines = []
    for word in sorted(page.get_text("words"), key=lambda w: w[1] + w[3]):
        x, top, edge, bottom, text = word[:5]
        x, edge = 1000*x/width, 1000*edge/width
        y, h = 500*(top+bottom)/height, 1000*(bottom-top)/height
        if not _normalized(text) or ((y < 85 or y > 855) and re.fullmatch(r"[-—·\d ]+", text)):
            continue
        if not baselines or y - baselines[-1][0][0] > .63*h:
            baselines.append([])
        baselines[-1].append((y, x, edge, text))

    rows = []
    for baseline in baselines:
        if any(edge-x > 460 or (x < 475 and edge > 530) for _,x,edge,_ in baseline):
            if detect:
                continue
            return []
        for side in (False, True):
            cell = sorted((x, t) for _,x,_,t in baseline if (x >= 475) == side)
            if cell:
                rows.append((cell[0][0], baseline[0][0], "".join(t for _, t in cell)))
    # Require repeated, short independent entries on both sides of the gutter.
    for side in (False, True):
        cells = [t for x, _, t in rows if (x >= 475) == side]
        if not detect and len(cells) < 8:
            return []
        if sum(len(t) <= 14 and bool(_QUALITY.search(t)) for t in cells) < 4:
            return []
    return rows


def uncertain_columns(page):
    """Flag risky two-column pages even when text alignment is inconclusive."""
    return bool(_pdf_cells(page, detect=True))


def _cost(a, b):
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b))
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return max(len(a), len(b)) - sum(m.size for m in blocks) + .45*abs(len(a)-len(b))


def _align_cells(cells, source):
    """Fit OCR cells to immutable text, allowing within-row order changes only."""
    if not cells:
        return None
    words = [_normalized(t) for _,_,t in cells]
    if "".join(words) == source:
        return cells
    down = sorted(cells, key=lambda r: (r[0] >= 475, r[1]))
    if "".join(_normalized(t) for _,_,t in down) == source:
        return down
    if SequenceMatcher(None, "".join(words), source, autojunk=False).ratio() < .82:
        return None
    # Some embedded OCR layers substitute two glyphs for one, or put the
    # right-hand cell first. Keep a bounded set of possible source offsets.
    states = {0: (0, [])}
    for _, line in groupby(range(len(cells)), key=lambda i: cells[i][1]):
        row = tuple(line)
        next_states = {}
        for order in (row, row[::-1]) if len(row) == 2 else (row,):
            current = states
            for i in order:
                step = {}
                word = words[i]
                for offset, (cost, path) in current.items():
                    for length in range(max(1,len(word)-2), len(word)+3):
                        end = offset + length
                        if end > len(source):
                            continue
                        value = cost + _cost(word, source[offset:end]) + (.25 if order != row else 0)
                        if end not in step or value < step[end][0]:
                            step[end] = value, path + [(i, offset, end)]
                current = dict(sorted(step.items(), key=lambda pair: pair[1][0])[:5])
            for end, pair in current.items():
                if end not in next_states or pair[0] < next_states[end][0]:
                    next_states[end] = pair
        states = next_states
    if len(source) not in states or states[len(source)][0] > len(source)/8:
        return None
    result = []
    for i, start, end in states[len(source)][1]:
        a, b = words[i], source[start:end]
        # Changed cell widths need a matching trailing anchor. Never move a
        # terminal role marker into the next item on a guess.
        if a[-1] != b[-1] and (a[0] != b[0] or len(a) != len(b)
                                or a[-1] in "君臣使" or b[-1] in "君臣使"):
            return None
        result.append((*cells[i][:2], b))
    return result


def _matches(query, cells, book, boundaries, paragraphs, spans):
    slack = min(16, len(query)//10) if cells else 0
    if cells:
        # Exclude unrelated book sections before attempting the more costly fit.
        edges = (query[:45], query[-45:])
        anchors = [re.compile("|".join(re.escape(s[i:i+4]) for i in range(len(s)-3))) for s in edges]
    for offset, i in boundaries.items():
        size = offset + len(query)
        if cells and not anchors[0].search(book, offset, offset+50):
            continue
        for end in range(size-slack, size+slack+1):
            j = boundaries.get(end)
            if j is None:
                continue
            if cells:
                if not anchors[1].search(book, max(offset,end-50), end):
                    continue
                if not _align_cells(cells, book[offset:end]):
                    continue
            elif not _agrees(query, book[offset:end]):
                continue
            while j > i and not spans[j-1]:
                j -= 1
            yield tuple(paragraphs[i:j])


def parallel_ranges(doc, original, numbers=None):
    """Find complete unique ranges. Prefer the original local reading if present."""
    paragraphs = doc.paragraphs
    raw = "".join(p.text for p in paragraphs)
    if not any(len(_QUALITY.findall(raw[i:i+250])) >= 8 for i in range(0, len(raw), 125)):
        return {}
    folder = _folder(original)
    spans = [_normalized(p.text) for p in paragraphs]
    boundaries, length = {}, 0
    for i, s in enumerate(spans):
        if s:
            boundaries[length] = i
        length += len(s)
    boundaries[length] = len(spans)
    book = "".join(spans)
    result = {}
    pages = range(1, len(original)+1) if numbers is None else sorted(set(numbers))
    for n in pages:
        if not 1 <= n <= len(original):
            continue
        path = folder / f"p{n:03d}.json" if folder else None
        if path and path.is_file():
            cells = None
            query = _query(_read(path, Path(original.name).name, n))
        else:
            cells = _pdf_cells(original[n-1])
            query = _normalized("".join(t for _,_,t in cells))
        if not query:
            continue
        matches = _matches(query, cells, book, boundaries, paragraphs, spans)
        first = next(matches, None)
        if (first and not next(matches, None)
                and all(p.editable and p.section == first[0].section for p in first)):
            result[n] = first
    return result


def _column(lines):
    # The left edge of most lines marks an item; outdented lines are classifiers
    # and hanging lines continue the description above in the same column.
    margin = median(x for x, _ in lines)
    result = []
    for x, text in lines:
        if x > margin + 45:
            if result:
                prev_role, prev = result[-1]
                sep = " " if prev.endswith((",", ".", ":")) else ""
                result[-1] = prev_role, prev + sep + text
                continue
            role = "약재 계속"
        elif re.match(r"^(?:臣.{1,8}[謹谨]按|[『《])", text):
            role = "인용 표제"
        elif x < margin - 18:
            role = "분류 표제"
        else:
            role = "약재 항목"
        result.append((role, text))
    return result


def parallel_groups(page, selected, *, record=None):
    """Map local OCR or embedded word boxes to original slices, then read down each side."""
    folder = _folder(page.parent)
    n = page.number + 1
    path = folder / f"p{n:03d}.json" if folder else None
    raw = "".join(p.text for p in selected)
    if record is not None or (path and path.is_file()):
        rows = _read(path, Path(page.parent.name).name, n, record)
        query = _query(rows)
        if not _agrees(query, _normalized(raw)):
            return None
    else:
        query = _normalized(raw)
        rows = _align_cells(_pdf_cells(page), query)
        if not rows:
            return None
    offsets = [i for i, c in enumerate(raw) if c.isalnum()] + [len(raw)]
    if len(offsets) != len(query) + 1:
        return None
    # Keep opening marks with the next span, closing marks with the preceding one.
    columns = [[], []]
    start = pos = 0
    for x, y, t in rows:
        pos += len(_normalized(t))
        end = offsets[pos]
        while end > start and raw[end-1] in "『《「“‘【（(":
            end -= 1
        fragment = raw[start:end].strip()
        start = end
        if fragment:
            columns[int(x >= 475)].append((y, x, fragment))
    groups = []
    for col in columns:
        rows = []
        for y, x, t in sorted(col):
            if not rows or y - rows[-1][0][0] > 13:
                rows.append([])
            rows[-1].append((y, x, t))
        lines = [(min(x for _, x, _ in row), "".join(t for _, _, t in sorted(row, key=lambda v: v[1])))
                 for row in rows]
        if len(lines) < 8:
            return None
        block = _column(lines)
        if groups:
            block[0] = ("오른쪽 " + block[0][0], block[0][1])
        groups.extend(block)
    after = "".join(t for _, t in groups)
    if Counter("".join(raw.split())) != Counter("".join(after.split())):
        return None
    return groups
