"""Editable title pages, publishing credits, prefaces and closing essays.

Region text is a matching aid.  Only the corresponding slices of the writer's
HWPX text enter the output, including uncommon spellings and punctuation.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from statistics import median

from .ai_document_edit import _normalized
from .publication_body import _align, _boxes, _NOTE


_IMPRINT = re.compile(r"(?<![A-Za-z])(?:ISBN|CIP)(?![A-Za-z])|版权|版權|在版編目|在版编目|판권|발행일|ⓒ|©", re.I)
_PUBLISHER = re.compile(r"出版社|出版局|書局|书局|출판사|발행처|펴낸곳|press$|publishing", re.I)
_CREDITS = re.compile(r"委[員员]|[組组][長长]|[顧顾][問问]|主任|[專专]家|[編编]輯|名[單单]|위원|편집|참여|명단")
_CHAPTER = re.compile(
    r"^(?:제\s*[\d一二三四五六七八九十百]+\s*[장부편권]|第[\d一二三四五六七八九十百]+[章篇部卷]|"
    r"(?:chapter|part|book|volume)\s+(?:\d+|[ivxlcdm]+)\b)", re.I)
_FOREWORD = re.compile(
    r"(?:前言|序[文言]?|.{0,9}[序叙敘跋]|校[註注]說明|校[註注]说明|凡例|引言|緒言|"
    r".{0,8}[后後][記记]|머리말|일러두기|들어가며|맺음말|후기|preface|foreword|afterword)$", re.I)
_SUBTITLE = re.compile(r"^(?:[一二三四五六七八九十]{1,3}[·、.．]|\d{1,2}[.．、](?!\d))")
_DATE = re.compile(r"^(?:[〇零○一二三四五六七八九十\d]{2,5}[年년][〇零○一二三四五六七八九十春夏秋冬月日월일\d]*"
                   r"|\d{4}[./-]\d{1,2}(?:[./-]\d{1,2})?\.?)$")
_FOLIO = re.compile(r"^[零〇一二三四五六七八九十百\d]+$")
_QUOTE = re.compile(r"^[《『].{1,21}[》』].{0,12}[:：][“「『]")
_END = re.compile(r"""[。.!?！？][”’」』"']*$""")


@dataclass
class _Row:
    y: float
    x: float
    bottom: float
    right: float
    text: str
    cue: str
    cells: int

    @property
    def height(self):
        return self.bottom-self.y

    @property
    def compact(self):
        return "".join(self.text.split())

    @property
    def centered(self):
        return abs(self.x+self.right-1000) <= 140


def _rows(raw, record, cues, examples):
    boxes = _boxes(record)
    if not boxes:
        return [], ""
    regions = record["merged"]["regions"]
    ids = [i for i, reg in enumerate(regions, 1) if (
        reg.get("title_text") or reg.get("text") or "".join(
            c["text"] for para in reg.get("paragraphs", ()) for c in para["columns"])).strip()]
    if len(ids) != len(boxes):
        return [], ""
    hints = {}
    for i, box in zip(ids, boxes):
        key = _normalized(box.text)
        hints[id(box)] = (cues.get(i) or examples.get(key, ""), len(key))
    aligned = _align(raw, boxes)
    # An isolated leading list number can have been removed by the first
    # writer. Use this exception only when every remaining cell still maps.
    if not aligned and re.fullmatch(r"\d{1,3}[.．、]", boxes[0].compact):
        aligned = _align(raw, boxes[1:])
    groups, headers = [], []
    for box in aligned:
        # Even if the overall letter sequence matches, punctuation inserted
        # in one row and removed in another could have shifted a boundary.
        if len(_normalized(box.text)) != hints[id(box)][1]:
            return [], ""
        if ((box.right < 120 or box.x > 880) and 200 < box.y < 730
                and box.right-box.x < 72 and len(box.compact) <= 14):
            headers.append(box)
            continue
        if groups:
            last = groups[-1][0]
            if abs(last.y-box.y) < .5*min(last.height, box.height):
                groups[-1].append(box)
                continue
            if box.y < last.y:
                return [], ""
        groups.append([box])

    rows = []
    for cells in groups:
        cells.sort(key=lambda c: c.x)
        first = cells[0]
        if any(a.right > b.x+25 for a, b in zip(cells, cells[1:])):
            return [], ""
        if len(cells) == 1:
            text = first.text
        else:
            gutter = " " if _NOTE.match(first.compact) else "  "
            text = gutter.join(c.text.strip() for c in cells)
        rows.append(_Row(min(c.y for c in cells), first.x, max(c.bottom for c in cells),
                         cells[-1].right, text, hints[id(first)][0], len(cells)))
    margin = ""
    for i, box in enumerate(headers):
        if i and (_FOLIO.fullmatch(box.compact) or box.y > headers[i-1].bottom+12):
            margin += " "
        margin += box.text.strip()
    return rows, margin


def _title(rows, kind):
    if not 2 <= len(rows) <= 12:
        return []
    title = max(rows, key=lambda r: r.height)
    largest = title.height / median(r.height for r in rows)
    main = rows.index(title)
    if (main > 2 or not title.centered or title.y > 570 or len(title.compact) > 32
            or largest < 1.25 or title.cells > 2):
        return []
    evidence = kind == "표제지" or title.cue == "책 제목"
    publisher = next((i for i,r in enumerate(rows) if i > main and r.y > 580
                      and (_PUBLISHER.search(r.compact) or r.cue == "발행처")), None)
    if (publisher is None or largest < 1.55) and not evidence:
        return []
    result = []
    for i, row in enumerate(rows):
        if i < main:
            role = "총서" if i == 0 else "분류"
        elif i == main:
            role = "책 제목"
        elif publisher is not None and i >= publisher:
            role = "발행처" if i == publisher else "발행지"
        else:
            role = "표제 저자" if i == main+1 else "저자"
        result.append((role, row.text.strip()))
    return result


def _imprint(rows, kind):
    if len(rows) < 4:
        return []
    lines = sum(bool(_IMPRINT.search(row.compact)) for row in rows)
    if (lines < 2 and not (lines and kind == "판권")) or len(rows[0].compact) > 36:
        return []
    result = []
    for i, row in enumerate(rows):
        # CIP data wraps onto a flush-left continuation. Contact and
        # printing information below it each occupies a standalone line.
        if (i > 1 and row.x < 280 and rows[i-1].x-row.x > 15
                and rows[i-1].right > 770 and not _END.search(rows[i-1].compact)):
            prev = result.pop()
            result.append((prev[0], prev[1]+row.text))
        else:
            result.append(("판권" if i else "판권 제목", row.text))
    return [(role, val.strip()) for role, val in result]


def _credits(rows):
    if not (rows[0].cells == 1 and rows[0].centered and rows[0].y < 320
            and sum(r.cells > 1 for r in rows) >= 2
            and any(_CREDITS.search(r.compact) for r in rows)
            and all(len(r.compact) <= 36 for r in rows)):
        return []
    ordinary = median(r.height for r in rows if r.cells > 1)
    result = [("명단 제목", rows[0].text.strip())]
    for row in rows[1:]:
        heading = (row.cells == 1 and row.centered and
                   (row.height > ordinary*1.07 or row.cue == "분류"))
        result.append(("분류" if heading else "명단", row.text.strip()))
    return result


def _essay(rows, active):
    # A multi-column list is unsafe to turn into horizontal prose.
    if any(r.cells > 1 and not _NOTE.match(r.compact) for r in rows):
        return []
    wide = [r for r in rows if r.right-r.x > 390 and r.x < 320]
    if len(rows)==1:
        only = rows[0]
        if (only.centered and len(only.text)<=48 and 110<only.y<630 and only.height>=30
                and (_CHAPTER.match(only.text) or _FOREWORD.fullmatch(only.compact)
                     or only.cue=="장제목" or only.cue=="권제목")):
            return [(only.cue if only.cue in ("장제목","권제목") else "장제목",only.text.strip())]
        return []
    if not wide:
        return []
    left = min(r.x for r in rows if r.right-r.x > 180)
    height = median(r.height for r in wide)
    first = rows[0]
    gap = rows[1].y-first.bottom
    fresh = (first.y < 340 and len(first.compact) <= 28 and gap > height*.75
             and not _END.search(first.compact)
             and (first.height >= height*1.22 or (_FOREWORD.fullmatch(first.compact)
                   or first.cue == "장제목" or _CHAPTER.match(first.text)) and (first.centered or gap > 1.8*height)))
    if not active and not fresh:
        return []
    out = []
    in_notes = False
    for i, row in enumerate(rows):
        text = row.compact
        indented = row.x > left+25
        gap = row.y-rows[i-1].bottom if i else 0
        numbered = _SUBTITLE.match(text)
        title = (len(text) <= 25 and not re.search(r"[,，;；。:：?!？！]", text)
                 and (numbered or row.cue == "분류" and (row.centered or row.height > height*1.12)))
        role = None
        if not i and fresh:
            role = "장제목"
        elif (_NOTE.match(text) and (in_notes or (row.y > 580 and gap > height)
                                     or (row.y > 560 and row.cue == "주석" and row.height < height))):
            role = "주석"
            in_notes = True
        elif in_notes:
            pass
        elif _DATE.fullmatch(text) and (row.x > 320 or row.cue == "날짜" and indented):
            role = "날짜"
        elif title and (indented or row.centered or not i):
            role = "분류"
        elif (i and indented and not _END.search(text)
              and ((row.x > 420 and row.right >= 650)
                   or (i+1 < len(rows) and _DATE.fullmatch(rows[i+1].compact))
                   or (row.cue == "서명" and row.x > 270 and row.right >= 650))):
            role = "서명"
        elif not i and not indented:
            role = "계속"
        elif (not out or indented or numbered or out[-1][0] in ("장제목", "분류")
              or row.cue == "본문" and gap > height):
            quoted = _QUOTE.match(text) or (row.cue == "인용" and
                                             text.startswith(("“", "「", "『", "《", '"')))
            role = "인용" if quoted else "본문"
        if role:
            out.append([role, row.text])
        else:
            if re.search("[가-힣A-Za-z]$",out[-1][1]) and re.match("[가-힣A-Za-z]",row.text):
                out[-1][1] += " "
            out[-1][1] += row.text
    return [(role, text.strip()) for role, text in out]


def _credit_spacing(groups, imprint):
    """Re-space names only when a neighboring imprint supplies the separator."""
    for index,(role,text) in enumerate(groups):
        if role not in ("저자","표제 저자"):
            continue
        compact = "".join(text.split())
        parts = re.fullmatch(r"([㐀-鿿]{4,8})(校注|校註|編著|校訂|合著|編|著)",compact)
        if not parts:
            continue
        names,job = parts.groups()
        pairs = [(names[:k],names[k:]) for k in range(2,len(names)-1)
                 if max(k,len(names)-k)<=4 and re.search(
                    re.escape(names[:k])+r"[,，、·]"+re.escape(names[k:]+job),imprint)]
        if len(pairs)==1:
            groups[index] = (role,"  ".join((*pairs[0],job)))


def classify(pages, design):
    """Return safe front/back matter groupings using optional visual cues."""
    result = {}
    prior = None
    for number, (texts, record) in sorted(pages.items()):
        raw = "".join(texts)
        spec = design.pages.get(number, {}) if design else {}
        kind = spec.get("kind")
        if (kind == "보류" or not raw.strip() or not isinstance(record, dict)
                or record.get("pdf_page", number) != number):
            continue
        try:
            if record["merged"].get("pdf_page", number) != number:
                continue
            rows, margin = _rows(raw, record, spec.get("roles", {}),
                                 design.examples if design else {})
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if not rows:
            continue
        groups = _title(rows, kind) or _imprint(rows, kind) or _credits(rows)
        essay = not groups
        if essay:
            groups = _essay(rows, prior == number-1)
        if not groups:
            continue
        if margin:
            groups.append(("쪽머리", margin))
        if Counter("".join(raw.split())) != Counter(
                "".join("".join(t.split()) for _, t in groups)):
            continue
        result[number] = groups
        if essay:
            prior = number
    for number, groups in result.items():
        following = result.get(number+1,[])
        if following and following[0][0]=="판권 제목" and any(r=="책 제목" for r,_ in groups):
            _credit_spacing(groups,"".join("".join(text.split()) for _,text in following))
    return result
