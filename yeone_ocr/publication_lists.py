"""Split editable contents, indexes and book lists using OCR row geometry.

The OCR record supplies boundaries only. Text, punctuation (including every
leader) and page references are copied exclusively from the HWPX. An isolated
number or running title must never become a reference on an unrelated row.
"""
from __future__ import annotations

from collections import Counter
import re
from statistics import median

from .collate.zh import VARIANTS
from .reading_lists import _CATEGORY, _CHAPTER, _INDEX, _TOC, _region_text
from .source_lists import key

_BOOKS = re.compile(r"(?:[總总]書目|[總总]书目|圖書目錄|图书目录|총서목록|도서목록)$")
_NUM = r"[\d一二三四五六七八九十百千〇零]{1,6}"
_REF = re.compile(r"(?:[（(]?" + _NUM + r"(?:\s*[-–—~～,，、·]\s*" + _NUM + r")*[)）]?|[ivxlcdmIVXLCDM]{1,7}|[Ⅰ-Ⅻⅰ-ⅻ])$")
_DOTS = re.compile(r"[.…⋯·．•・]+$")
_HEAD = re.compile(r"(?:.{1,4}部(?:[上中下]|.{1,4}類)?|卷之?[一二三四五六七八九十百零〇\d]+)$")
_VARIANTS = str.maketrans(VARIANTS)


def _compact(text):
    return "".join(text.split())


def _title(text):
    name = _compact(text)
    if len(name) <= 30:
        if _BOOKS.fullmatch(name):
            return "서목"
        if _TOC.fullmatch(name):
            return "차례"
        if _INDEX.search(name):
            return "색인"


def _project(texts, regions):
    """Map the HWPX stream onto OCR cells, allowing script and spacing changes."""
    cells = []
    owners = []
    for reg in regions:
        if reg.get("table_rows"):
            return
        parts = _region_text(reg)
        if not parts:
            continue
        box = reg.get("bbox")
        if (len(parts) != 1 or not isinstance(box, (list, tuple)) or len(box) != 4
                or not all(isinstance(v, (float, int)) for v in box)):
            return
        top, x, bottom, end = box
        if not (0 <= top < bottom <= 1000 and 0 <= x < end <= 1000):
            return
        owners.extend((c, len(cells)) for c in _compact(parts[0]))
        cells.append(((top + bottom) / 2, x, end))
    raw = "".join(c for c, i in owners)
    value = " ".join(texts)
    if not raw or key(raw.translate(_VARIANTS)) != key(value.translate(_VARIANTS)):
        return

    # Previous export steps may have collapsed long runs of dots to one
    # ellipsis. Match gaps between real letters/digits independently of length.
    chunks = [""] * len(cells)
    cursor = 0
    for ch in value:
        if ch.isspace():
            if cursor:
                chunks[owners[cursor - 1][1]] += ch
            continue
        if ch.isalnum():
            while cursor < len(owners) and not owners[cursor][0].isalnum():
                cursor += 1
            if cursor == len(owners):
                return
            slot = owners[cursor][1]
            cursor += 1
        elif cursor < len(owners) and not owners[cursor][0].isalnum():
            slot = owners[cursor][1]
            cursor += 1
        else:
            slot = owners[max(0, cursor - 1)][1]
        chunks[slot] += ch
    if any(c.isalnum() for c, _ in owners[cursor:]):
        return
    return [(*box, t.strip()) for box, t in zip(cells, chunks) if t.strip()]


def _rows(column):
    lines = []
    for cell in sorted(column):
        if not lines or cell[0] - lines[-1][0][0] > 9:
            lines.append([])
        lines[-1].append(cell)
    return [sorted(row, key=lambda c: c[1]) for row in lines]


def _row_text(row):
    text = row[0][3]
    for _, _, _, value in row[1:]:
        if re.search(r"[a-zA-Z가-힣]$", text) and re.match(r"[a-zA-Z가-힣]", value):
            text += " "
        text += value
    return text


def _detached(row):
    """A name may itself end in a numeral. Keep the printed gap as the boundary."""
    if len(row) < 2 or not _REF.fullmatch(row[-1][3]):
        return ""
    ref = row[-1][3]
    for i in range(len(row) - 2, 0, -1):
        value = row[i][3]
        if row[i + 1][1] - row[i][2] > 20 or not _REF.fullmatch(value + ref):
            break
        ref = value + ref
    return ref


def _tab(text, detached=""):
    """Require a separator or detached reference, never split a bare name."""
    # OCR can attach the first digit to a dotted leader while leaving the
    # remaining digits in another box. Keep that whole folio together.
    match = _REF.search(text)
    leader = match and _DOTS.search(text[:match.start()].rstrip())
    if detached and not leader and text.endswith(detached):
        label = text[:-len(detached)].rstrip()
        if any(c.isalpha() for c in label) and re.search(_NUM + "$", label):
            return label + "\t" + detached
    if _CHAPTER.fullmatch(text) or _CATEGORY.fullmatch(text):
        return text
    if match and match.start():
        label = text[:match.start()]
        if (detached or leader or label[-1].isspace()
                or match[0].startswith(("(", "（"))):
            if any(c.isalpha() for c in label):
                return label.rstrip() + "\t" + match[0]
    return text


def _entries(column, kind):
    rows = _rows(column)
    left = median(row[0][1] for row in rows)
    result = []
    for row in rows:
        y, x, _, _ = row[0]
        text = _row_text(row)
        role = kind + " 항목"
        if kind == "서목":
            if x >= left + 26 and len(text) <= 12:
                role = "서목 분류"
        elif kind == "색인" and _CATEGORY.fullmatch(text):
            role = "색인 표제"
        else:
            # A reference on its own baseline is a continuation only when
            # the preceding line is long, immediately above and unfinished.
            if result:
                prev_role, prev, prev_y = result[-1]
                if (prev_role == role and "\t" not in prev and len(prev) >= 9
                        and 12 <= y - prev_y <= 38 and x >= left + 15
                        and not _CHAPTER.fullmatch(text)):
                    result.pop()
                    text = prev + text
            text = _tab(text, _detached(row))
            label = _DOTS.sub("", _compact(text.split("\t")[0]))
            if kind == "차례" and (_CHAPTER.fullmatch(text) or (x + 12 < left and _HEAD.fullmatch(label))):
                role = "차례 상위"
        result.append((role, text, y))
    return [(role, text) for role, text, _ in result]


def _layout(cells, kind, title):
    out = []
    if title:
        out.append((kind + " 제목", cells[0][3]))
        cells = cells[1:]
    body = []
    margin = []
    right_margin = any(x > 900 and not _REF.fullmatch(t) for _, x, _, t in cells)
    for y, x, end, text in cells:
        if ((end < 100 or (right_margin and x > 900)) and len(text) <= 12
                or y > 925 and 400 < x < 560 and _REF.fullmatch(text)):
            margin.append((y, text))
        else:
            body.append((y, x, end, text))
    if not body:
        return
    if margin:
        pieces = [t for _, t in sorted(margin)]
        if len(pieces) >= 2 and _title("".join(pieces[:2])):
            pieces[:2] = ["".join(pieces[:2])]
        out.append(("쪽머리", " ".join(pieces)))
    columns = [body]
    for cut in (500, 490, 510, 480, 520):
        left = [c for c in body if c[2] <= cut]
        right = [c for c in body if c[1] >= cut]
        if (min(len(left), len(right)) >= 3 and len(left) + len(right) == len(body)
                and sum(c[1] < cut + 95 and not _REF.fullmatch(c[3]) for c in right) >= 3
                and max(min(c[0] for c in side) for side in (left, right))
                < min(max(c[0] for c in side) for side in (left, right))):
            columns = [left, right]
            break
    for j, col in enumerate(columns):
        entries = _entries(col, kind)
        if kind == "서목":
            if len(entries) < 4 or any(len(t) > 45 or "。" in t for _, t in entries):
                return
        else:
            count = sum("\t" in text for _, text in entries)
            if count < max(2, len(entries) * .30) or any(len(t) > 140 for _, t in entries):
                return
        for i, (role, text) in enumerate(entries):
            out.append((("오른쪽 " if j and not i else "") + role, text))
    return out


def _plain(texts, kind, title):
    """Without coordinates only accept already separated, explicit entries."""
    if kind == "서목":
        return
    out = []
    if title:
        out.append((kind + " 제목", texts[0]))
        texts = texts[1:]
    for line in texts:
        if kind == "색인" and _CATEGORY.fullmatch(line):
            out.append(("색인 표제", line))
        elif kind == "차례" and _CHAPTER.fullmatch(line):
            out.append(("차례 상위", line))
        else:
            value = _tab(line)
            if "\t" not in value or len(value) > 140:
                return
            out.append((kind + " 항목", value))
    if sum("\t" in t for _, t in out) >= 2:
        return out


def classify(pages):
    """Map a heading and verified consecutive list pages to editable entries."""
    output = {}
    previous = None
    active = None
    for n in sorted(pages):
        paragraphs, record = pages[n]
        texts = [line.strip() for p in paragraphs for line in p.splitlines() if line.strip()]
        if not texts:
            continue
        regions = ((record or {}).get("merged") or {}).get("regions") or []
        if record and (record.get("pdf_page", n) != n or (record.get("merged") or {}).get("pdf_page", n) != n):
            continue
        if any(r.get("table_rows") or r.get("kind") in ("단순표", "복잡한표") for r in regions):
            continue
        header = _region_text(regions[0]) if regions else []
        title = _title(header[0]) if header else _title(texts[0])
        kind = title or (active if previous is not None and n == previous + 1 else None)
        if not kind:
            continue
        cells = _project(texts, regions) if regions else None
        if cells:
            groups = _layout(cells, kind, title)
        elif regions and any(r.get("bbox") for r in regions):
            continue
        else:
            groups = _plain(texts, kind, _title(texts[0]))
        if groups and Counter(_compact("".join(texts))) == Counter(_compact("".join(t for _, t in groups))):
            output[n] = groups
            previous, active = n, kind
    return output
