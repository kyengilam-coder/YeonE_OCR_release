"""Recover chapter, article and note breaks from horizontal OCR line boxes.

The boxes provide boundaries only.  Slice the actual writer output so script
conversion, editorial corrections, spacing and punctuation survive reflow.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from statistics import median

from .reading_columns import _key


_NUM = r"[一二三四五六七八九十百千〇零○上下中\d]+"
_VOLUME = re.compile(rf"(?:[\u3400-\u9fff]{{0,10}}[卷巻]之?{_NUM}|第{_NUM}[卷巻])$")
_CHAPTER = re.compile(rf"(?:第{_NUM}[章篇部]|[章篇]之?{_NUM})[\u3400-\u9fff]{{0,15}}$")
_BACK = re.compile(r"(?:校[註注])?(?:后記|後記|后记|跋|附[錄录]|索引|總書目|总书目|目[錄录]|序言|前言)$")
_NOTE = re.compile(r"^(?:[①-⑳㉑-㉟]|[\[〔【]\d{1,3}[\]〕】])")
_GRADE = re.compile(r"^(?:[上中下]品|[氣气味性][甘鹹咸苦辛酸淡澀涩平微大小溫温熱热寒涼凉冷香無无]|性味|[有無无]毒)")
_COMMENTARY = re.compile(r"^[\u3400-\u9fff]{2,8}曰[:：]")
_LABEL = re.compile(r"^[◎◉○●][\u3400-\u9fff豈-﫿가-힣]{1,12}$")
_SHORT = re.compile(r"^[\u3400-\u9fff豈-﫿가-힣][\u3400-\u9fff豈-﫿가-힣①-⑳]{0,15}$")
_NUM_ITEM = re.compile(r"(?<![\d.])(\d{1,4})[.．、]\s*(?=[\u3400-\u9fff]{1,10}(?:[氣气味性]|[上中下]品))")
_TABLE = re.compile(r"[.…⋯·]{2,}\s*[\d一二三四五六七八九十〇]+")


@dataclass
class _Line:
    y: float
    x: float
    bottom: float
    right: float
    text: str
    title: bool

    @property
    def height(self):
        return self.bottom - self.y

    @property
    def compact(self):
        return "".join(self.text.split())


def _boxes(record):
    result = []
    for region in record["merged"]["regions"]:
        if region.get("table_rows") or region.get("kind") in ("표", "그림"):
            return []
        if region.get("reading_direction", "") not in ("", "가로", "가로(좌→우)"):
            return []
        y, x, b, r = region["bbox"]
        if not (0 <= y < b <= 1000 and 0 <= x < r <= 1000):
            return []
        text = region.get("title_text") or region.get("text") or "".join(
            c["text"] for p in region.get("paragraphs", ()) for c in p["columns"])
        if text.strip():
            result.append(_Line(y, x, b, r, text, region.get("kind") == "제목"))
    return result


def _margin(line):
    # A running title or folio printed vertically outside the horizontal type.
    return ((line.right < 120 or line.x > 880) and line.right-line.x < 75
            and 200 < line.y < 730 and len(line.compact) <= 14
            and (line.height >= .85*(line.right-line.x)
                 or re.fullmatch(r"[\d一二三四五六七八九十〇○O零]+", line.compact)))


def _align(raw, boxes):
    # In some output presets the dots in an ellipsis are collapsed. They are
    # not anchors, but any present in the written HWPX stay in their slice.
    for rows in (boxes, [r for r in boxes if not _margin(r)]):
        source = "".join(r.text for r in rows)
        a, b = _key(source), _key(raw)
        if (not a or len(a) != len(b)
                or sum(x != y for x, y in zip(a, b)) > len(a)*.035):
            continue
        positions = [i for i, c in enumerate(raw) if not c.isspace() and c != "…"]
        lengths = [len(r.compact.replace("…", "")) for r in rows]
        if sum(lengths) != len(positions) or not all(lengths):
            continue
        positions.append(len(raw))
        off = 0
        for row, length in zip(rows, lengths):
            row.text = raw[positions[off]:positions[off+length]]
            off += length
        return rows
    return []


def _lines(raw, boxes):
    lines, headers = [], []
    for line in _align(raw, boxes):
        if _margin(line):
            headers.append(line.text.strip())
            continue
        if lines:
            last = lines[-1]
            if abs(line.y-last.y) < .5*min(line.height, last.height):
                # Split note marks and horizontally spaced names share one line.
                if (len(last.compact) == 1 and last.x >= line.right
                        and last.x-line.right <= 12 and line.right-line.x > 400):
                    # A final glyph occasionally has a taller box that sorts
                    # before its line. Move it only when the two edges touch.
                    line.text += last.text
                    line.right = last.right
                    lines[-1] = line
                    continue
                if line.x < last.x or line.x - last.right > 170:
                    return [], []
                last.text = last.text.rstrip()+" "+line.text
                last.right = line.right
                continue
            if line.y < last.y:
                return [], []
        lines.append(line)
    return lines, headers


def _numbered(raw):
    # In the absence of boxes require at least two consecutive article
    # numbers followed by drug-property descriptions, not stray references.
    refs = list(_NUM_ITEM.finditer(raw))
    if len(refs) < 2 or any(int(b[1]) != int(a[1])+1 for a,b in zip(refs,refs[1:])):
        return []
    groups = []
    if raw[:refs[0].start()].strip():
        groups.append(("계속", raw[:refs[0].start()].strip()))
    for i, match in enumerate(refs):
        limit = refs[i+1].start() if i+1 < len(refs) else len(raw)
        groups.append(("본문", raw[match.start():limit].strip()))
    return groups


def _structure(lines, active):
    wide = [r for r in lines if r.right-r.x > 350]
    explicit = any(_LABEL.fullmatch(a.compact) or
                   (_SHORT.fullmatch(a.compact) and _GRADE.match(b.compact))
                   for a, b in zip(lines, lines[1:]))
    if not wide:
        if (active and len(lines) == 2 and _SHORT.fullmatch(lines[0].compact)
                and lines[1].compact.startswith("主") and lines[0].height >= lines[1].height):
            return [("항목", lines[0].text.strip()), ("본문", lines[1].text.strip())]
        if not explicit:
            return []
        wide = lines
    left = min(r.x for r in lines)
    right = max(r.right for r in wide)
    width = right-left
    if (width < 380 and not explicit) or any(r.right > right+80 for r in lines):
        return []
    body = median(r.height for r in wide)
    groups = []
    notes = found = False
    for i, row in enumerate(lines):
        text = row.compact
        indented = row.x-left > .039*width
        centered = (row.x-left > .13*width and
                    abs((row.x+row.right)-(left+right)) < .16*width)
        following = lines[i+1].compact if i+1 < len(lines) else ""
        short = _SHORT.fullmatch(text)
        # A circled marker may also occur at the start of a body line.
        # A bottom note block starts after a gap. Occasionally the first
        # marker is missing in the OCR but the next numbered note survives.
        note_gap = i and row.y > 600 and row.y-lines[i-1].bottom > 1.1*body
        if note_gap and _NOTE.match(text) and any(r.compact.startswith(text[0]) for r in lines[i+1:]):
            note_gap = False
        missing_first = following.startswith("②") and re.match(r"^.{1,9}[:：]", text)
        role = None
        if not i and _VOLUME.fullmatch(text):
            role = "권제목"
            found = True
        elif _CHAPTER.fullmatch(text) and (centered or row.title or not i):
            role = "장제목"
            found = True
        elif text in ("校注", "校註", "注釋", "註釋", "注释", "주석") and (centered or row.title):
            role = "주석 표제"
            notes = True
        elif (_NOTE.match(text) and (notes or note_gap)) or (note_gap and missing_first):
            role = "주석"
            notes = True
        elif notes:
            pass
        elif (short and (centered or row.title)
              and re.search(r"(?:撰|著|纂|輯|辑|校|編|编)$", text)):
            role = "저자"
        elif _LABEL.fullmatch(text) or (short and _GRADE.match(following)
                                        and (indented or row.title or centered or not i or row.height > 1.1*body)):
            role = "항목"
            found = True
        elif short and (centered or (indented and re.search(
                r"(?:治.{1,10}[藥药]|[藥药]引用|[門门]|.{3,10}[藥药])$", text))):
            role = "분류"
        elif (short and (row.title or (indented and (row.height >= body*1.05 or following.startswith("主"))
                                       and row.x-left < width*.13))
              and len(text) <= 12 and " " not in row.text.strip()):
            role = "항목"
        elif groups and groups[-1][0] == "항목" and _GRADE.match(text):
            role = "약성 개요"
        elif not i and not indented:
            role = "계속"
        elif (not groups or indented or groups[-1][0] in ("권제목","장제목","분류","항목","저자")
              or (groups[-1][0] == "약성 개요" and lines[i-1].compact.endswith((".", "。"))
                  and row.height > 1.12*lines[i-1].height)):
            role = "소문" if row.height < .91*body and not _COMMENTARY.match(text) else "본문"
        if role or not groups:
            groups.append([role or "본문", row.text])
        else:
            groups[-1][1] += row.text
    if not active and not found:
        return []
    return [(role, text.strip()) for role, text in groups]


def classify(pages):
    """Return only confidently mapped body pages, keyed by source PDF number."""
    output = {}
    previous = None
    for number, (texts, record) in sorted(pages.items()):
        raw = "".join(texts)
        if not raw.strip() or len(_TABLE.findall(raw)) > 2:
            continue
        if not record:
            groups = _numbered(raw)
        else:
            if not isinstance(record, dict) or record.get("pdf_page", number) != number:
                continue
            try:
                if record["merged"].get("pdf_page", number) != number:
                    continue
                lines, headers = _lines(raw, _boxes(record))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if not lines or _BACK.fullmatch(lines[0].compact):
                continue
            groups = _structure(lines, previous == number-1)
            if groups and headers:
                groups.append(("쪽머리", " ".join(headers)))
        if groups and Counter("".join(raw.split())) == Counter(
                "".join("".join(t.split()) for _, t in groups)):
            output[number] = groups
            previous = number
    return output
