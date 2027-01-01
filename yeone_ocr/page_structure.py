"""Paragraphs, headings, contents and index entries of an AI-read page, measured on the page picture.

An AI page reading has the right characters, one entry per printed line, but no positions: where the
local engine read the page very differently its boxes cannot be borrowed and every line of the record
covers the whole page. The layout steps then have no evidence and the page ends up as one paragraph.
The printed lines are easy to find from the ink, so the reading is aligned with them (line_places)
and the structure is read off the picture: indents, short last lines, gaps, glyph size, columns.

Nothing here changes a character. Works for horizontal and vertical print alike: vertical columns are
looked at as lines running from right to left. No model is asked.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import re
from statistics import median

from . import index_cells, page_entries
from .bilingual import is_korean, is_original
from .line_places import _align, _width, level_lines
from .word_gaps import Words

_NUM = r"[\dA-Za-z一二三四五六七八九十百千〇零○]{1,7}"
_PAGES = rf"{_NUM}(?:\s*[-–—~～,，、·]\s*{_NUM})*"
_DOT = "[.…⋯·・．‥•∙⋅_─—―ㆍ\\-]"
LEADER = re.compile(rf"\s*(?:(?:{_DOT}\s*){{3,}}|[…⋯‥]\s*|\t\s*)")
# "label ....... (12)", "label (12)" at the end of a line, "label ...... author"
REF = re.compile(rf"^(?P<label>.*?\S)\s*(?:(?P<gap>(?:{_DOT}\s*){{3,}}|(?:[…⋯‥]\s*)+|\t+\s*)(?P<ref>[(（]?\s*{_PAGES}\s*[)）]?)"
                 rf"|\s*(?P<ref2>[(（]\s*\d{{1,4}}(?:\s*[-–—~～,，、·]\s*\d{{1,4}})*\s*[)）])|\s{{2,}}(?P<ref3>\d{{1,4}}))$")
CREDIT = re.compile(rf"^(?P<label>.*?\S)\s*(?:(?:{_DOT}\s*){{3,}}|(?:[…⋯‥]\s*)+|\t+\s*)(?P<ref>[^\d(（].{{0,24}})$")
REF_ONLY = re.compile(rf"^(?:{_DOT}\s*)*[(（]?\s*\d{{1,4}}(?:\s*[-–—~～,，、·]\s*\d{{1,4}})*\s*[)）]?$")
CONTENTS = re.compile(r"(?:.{0,12}(?:目[錄录次]|[目목]\s*차|차\s*례)|(?:table\s*of\s*)?contents)$", re.I)
INDEX = re.compile(r"(?:.{0,14}(?:索引|색인|찾아보기|引得)|index)$", re.I)
BOOKS = re.compile(r".{0,14}(?:書目|书目|參考文獻|参考文献|引用文獻|참고\s*문헌|도서\s*목록|文獻目錄)$")
STROKES = re.compile(r"(?:[\[〔【(（]?\s*(?:[ㄱ-ㅎ]|[가나다라마바사아자차카타파하]|[A-Z])\s*[\]〕】)）]?|[\d一二三四五六七八九十廿卅]+\s*[畫画劃划획](?:[至到~\-]?[\d一二三四五六七八九十]*[畫画劃划획]?))$")
END = re.compile(r"[。.!?！？」』”’)）\]］〕】…:：;；]$")
STOP = re.compile(r"[。.!?！？][」』”’)）\]］〕】]*$")
# An item that opens a paragraph wherever it stands at the head of a printed line.
MARK = re.compile(r"^(?:[□■◇◆○●◎◉◈▣▲△▶▷☆★♣※§]\s*\S|[①-⑳㉑-㉟]|[\[［【〔][^\]］】〕]{1,8}[\]］】〕]\s*\S|\d{1,3}\s*[.．、)]\s*[『「《〈“])")
SYMBOL = re.compile(r"^[□■◇◆◎◉◈▣▲△▶▷☆★]\s*(?=\S)")
_CJK = "\u2e80-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"


@dataclass
class Line:
    text: str
    index: int                  # position among the reading's lines
    x0: float = 0.0             # along the line, in glyph widths of the page's usual type
    x1: float = 0.0
    y0: float = 0.0             # across the lines
    y1: float = 0.0
    size: float = 1.0           # glyph size, 1 = usual type of the page
    type: float = 0.0           # the same against the height of the page, comparable across pages
    placed: bool = False
    part: int = 0               # printed text column, in reading order
    page_box: tuple | None = None
    listed: bool = False        # the contents of the book names a chapter so
    small: bool = False         # read as small type
    told: tuple = ()            # (paragraph of the reading it stood in, does that go on from the page before)
    sign: str = ""              # the strokes over a group of an index, as the picture shows them

    @property
    def flat(self):
        flat = "".join(self.text.split())
        return flat.rstrip(page_entries.CIRCLED) if 1 < len(flat) <= 12 else flat      # a title that calls a note


@dataclass
class Group:
    role: str
    lines: list = field(default_factory=list)
    text: str = ""
    right: bool = False         # first entry of a right-hand column
    joins: bool = False         # goes on from the previous page
    columns: int = 1


def _length(text):
    return sum(map(_width, text.strip()))


def is_entry(text):
    return bool(LEADER.search(text) and (REF.match(text) or CREDIT.match(text)))


def measure(image, texts, direction):
    """[Line] for the reading's lines with positions from the ink; a line not found has placed=False."""
    lines = [Line(t.strip(), i) for i, t in enumerate(texts) if t.strip()]
    dotted = [is_entry(line.text) for line in lines]
    boxes, to_page, ink = level_lines(image, direction, lists=sum(dotted) > 0.5 * len(dotted))
    if not lines or not boxes or len(lines) * len(boxes) > 60000:
        return lines
    spans = [b[2] - b[0] for b in boxes]
    heights = sorted(b[3] - b[1] for b in boxes)
    tall = heights[len(heights) // 2]
    em = 1.1 * tall
    usual = median(spans)
    path = []
    for _round in range(4):
        # A dotted leader fills whatever room the measure leaves: such a line is as long as the others.
        lengths = [usual / em if d else max(0.5, _length(line.text)) for d, line in zip(dotted, lines)]
        least = [_length(re.sub(r"[.·…⋯•‧∙\s]{2,}", " ", line.text)) if d else None for d, line in zip(dotted, lines)]
        path = _align(lengths, [s / em for s in spans], {}, least, boxes)
        ratios = [spans[c] / lengths[a] for a, b, c, d in path
                  if b - a == d - c == 1 and lengths[a] >= 6 and not dotted[a]]
        if len(ratios) < 3 or abs(median(ratios) - em) < 0.01 * em:
            break
        em = median(ratios)
    # A running head or a speck beside the line it was counted to: the line alone fits better.
    path = [(a, b, *_single(spans, c, d, em, lengths[a])) if b - a == 1 and d - c > 1 else (a, b, c, d) for a, b, c, d in path]
    taken = {j for _a, _b, c, d in path for j in range(c, d)}
    for k, (a, b, c, d) in enumerate(path):               # a printed line that was not read, next to a heading that was
        if b - a == d - c == 1 and 2 <= lengths[a] <= 14 and not dotted[a]:
            high = boxes[c][3] - boxes[c][1]
            for j in (c - 1, c + 1):
                if (0 <= j < len(boxes) and j not in taken and boxes[j][3] - boxes[j][1] > 1.3 * max(tall, high)
                        and boxes[j][3] - boxes[j][1] < 3 * tall and 1.05 < spans[j] / em / lengths[a] < 2.2):
                    taken.add(j)
                    path[k] = a, b, j, j + 1
                    break
    for a, b, c, d in path:
        if b - a in (2, 3) and d - c == 1:              # one of them has a printed line of its own beside it
            for k, j in ((a, c - 1), (b - 1, c + 1)):
                if 0 <= j < len(boxes) and j not in taken and abs(spans[j] / em - lengths[k]) < max(1.2, 0.3 * lengths[k]):
                    taken.add(j)
                    _place(lines[k], boxes[j], em, to_page)
                    lines[k].size = _size(boxes[j], lengths[k], em, tall)
                    a, b = (a + 1, b) if k == a else (a, b - 1)
                    break
        if b - a > 1 and d - c == 1:
            box = boxes[c]
            if box[3] - box[1] > 1.5 * tall:            # printed lines whose ink touches
                for k, cut in zip(range(a, b), _cut_rows(ink, box, b - a)):
                    _place(lines[k], cut, em, to_page)
                    lines[k].size = lines[k].size if dotted[k] else _size(cut, lengths[k], em, tall)
                continue
            at, total = box[0], sum(lengths[a:b])       # several entries on one printed line
            for k in range(a, b):
                step = spans[c] * lengths[k] / total
                _place(lines[k], (at, box[1], at + step, box[3]), em, to_page)
                at += step
            continue
        for k in range(a, b):
            pick = boxes[c:d] if b - a == 1 else [boxes[min(d - 1, c + k - a)]]
            box = (min(p[0] for p in pick), min(p[1] for p in pick), max(p[2] for p in pick), max(p[3] for p in pick))
            _place(lines[k], box, em, to_page)
            if len(pick) == 1 and not dotted[k] and lengths[k] >= 2:
                lines[k].size = _size(box, lengths[k], em, tall)
    for line in lines:
        line.type = line.size * em / max(ink.shape) if line.placed else 0.0
    _parts(lines)
    return lines


def _single(spans, c, d, em, length):
    best = min(range(c, d), key=lambda j: abs(spans[j] / em - length))
    together = abs(sum(spans[c:d]) / em - length)
    return (best, best + 1) if abs(spans[best] / em - length) <= max(1.5, together) else (c, d)


def _cut_rows(ink, box, count):
    """The box cut into ``count`` lines at the emptiest rows, each as wide as its own ink."""
    x0, y0, x1, y1 = box
    area = ink[y0:y1, x0:x1]
    rows, height = area.sum(1), y1 - y0
    cuts = [0]
    for k in range(1, count):
        middle, reach = height * k / count, height / count / 3
        low, high = max(cuts[-1] + 1, round(middle - reach)), min(height - 1, round(middle + reach))
        cuts.append(low + int(rows[low:high + 1].argmin()) if high > low else round(middle))
    out = []
    for a, b in zip(cuts, [*cuts[1:], height]):
        across = area[a:b].any(0).nonzero()[0]
        out.append((x0 + int(across[0]), y0 + a, x0 + int(across[-1]) + 1, y0 + b) if across.size else (x0, y0 + a, x1, y0 + b))
    return out


def _place(line, box, em, to_page):
    line.x0, line.y0, line.x1, line.y1 = (value / em for value in box)
    line.placed = True
    line.page_box = tuple(to_page(list(box)))


def _size(box, length, em, tall):
    """Glyph size against the usual type. Spaced headings are long but not tall, a run of 一 is flat, and the
    spaces of Korean text make the length uncertain: only what both measures say counts."""
    wide, high = (box[2] - box[0]) / length / em, (box[3] - box[1]) / tall
    if (wide - 1) * (high - 1) <= 0:
        return 1.0
    return min(wide, high) if wide > 1 else max(wide, high)


def _parts(lines):
    part, before = 0, None
    for line in lines:
        if not line.placed:
            line.part = part
            continue
        if before is not None and line.y0 < before.y0 - 1.0:
            part += 1
        line.part, before = part, line


def coverage(lines):
    total = sum(len(line.flat) for line in lines)
    return sum(len(line.flat) for line in lines if line.placed) / total if total else 0.0


# ---------------------------------------------------------------- contents, index, list of books

def _entry(text):
    """(label, reference) of a contents, index or book-list line; reference "" where there is none."""
    match = REF.match(text)
    if match:
        ref = match["ref"] or match["ref2"] or match["ref3"]
    elif match := CREDIT.match(text):
        ref = match["ref"]
    else:
        return text.strip(), ""
    label = re.sub(rf"(?:\s*{_DOT}){{2,}}\s*$|\s*[…⋯‥]\s*$", "", match["label"]).strip()
    label = re.sub(rf"(?<=\S)\s*(?:(?:{_DOT}\s*){{3,}}|[…⋯‥]\s*)(?=[\u3400-\u9fff가-힣][\s\u3400-\u9fff가-힣]{{0,9}}$)", "  ", label)      # "title …… author (12)"
    if bare := re.fullmatch(r"[(（]\s*(\d{1,4})\s*[)）]", ref.strip()):
        ref = bare[1]
    return label, re.sub(r"\s+", "" if re.search(r"\d", ref) and not re.search(r"[A-Za-z가-힣]", ref) else " ", ref.strip())


def _title_at(lines):
    """Place of the line that calls the page a contents or an index, among its first three; None without one."""
    return next((k for k, line in enumerate(lines[:3]) if CONTENTS.match(line.flat) or INDEX.match(line.flat)), None)


def is_list(lines, before=""):
    """Contents, index and book lists: most lines end in a reference behind a leader (or in brackets)."""
    title = _title_at(lines)
    if title is not None and len(lines) > title + 1:         # a short one, under its title
        rest = [bool(_entry(line.text)[1]) for line in lines[title + 1:]]
        if sum(rest) >= 0.5 * len(rest):
            return True
    named = [line for line in lines if not STROKES.match(line.text.strip())] if before == "색인" else lines      # A, B, 가, 三畫 over the entries
    if before in ("차례", "색인") and len(lines) >= 6 and sum(bool(_entry(line.text)[1]) for line in named) >= 0.8 * max(1, len(named)):
        return True                                          # goes on from the page before
    if len(lines) < 4:
        return False
    marks = [bool(_entry(line.text)[1]) for line in lines]
    led = [is_entry(line.text) for line in lines]
    return sum(marks) >= 0.6 * len(lines) and sum(led) >= 0.4 * len(lines) or sum(led) >= 0.5 * len(lines)


def _set_apart(lines, before):
    """In a contents or an index "name 12" is an entry even where one blank only was read before its number."""
    if not lines or not (before in ("차례", "색인") or _title_at(lines) is not None):
        return
    texts = [line.text for line in lines]
    single = re.compile(r"\s*[/／]\s*(?=\d{1,4}(?:\s*[,，、\-–~]\s*\d{1,4})*$)|(?<=[^\s\d]) (?=\d{1,4}$)")      # "name / 12", "name 12"
    named = [l for l in lines if not STROKES.match(l.text.strip())] if before == "색인" else lines
    if sum(bool(single.search(l.text.strip()) or _entry(l.text)[1]) for l in named) >= (0.8 if before else 0.5) * max(1, len(named)):
        for line in lines:
            line.text = single.sub("  ", line.text.strip())
        if not is_list(lines, before):
            for line, text in zip(lines, texts):
                line.text = text


def _list_groups(lines, before):
    placed = [line for line in lines if line.placed]
    if placed and len(placed) >= 0.6 * len(lines):
        low, high = min(l.x0 for l in placed), max(l.x1 for l in placed)
    else:
        low, high = 0, 0
    span, middle = high - low, (low + high) / 2
    credit = [bool(ref) and not re.search(r"\d", ref) for ref in (_entry(l.text)[1] for l in lines)]
    flat = [l.flat for l in lines]
    if any(BOOKS.match(t) for t in flat[:3]) or sum(credit) > 0.5 * len(lines):
        kind = "서목"
    elif any(INDEX.match(t) for t in flat[:3]) or any(STROKES.match(l.text.strip()) for l in lines):
        kind = "색인"
    elif any(CONTENTS.match(t) for t in flat[:3]):
        kind = "차례"
    else:
        kind = before or "차례"
    # Merge an entry printed over two lines: the first has no reference and fills its column.
    rows = []
    for line in lines:
        label, ref = _entry(line.text)
        last = rows[-1] if rows else None
        if REF_ONLY.match(line.text) and last and not last[2]:
            last[2], last[3] = re.sub(rf"^(?:{_DOT}\s*)*", "", line.text).replace(" ", ""), [*last[3], line]
            continue
        rows.append([line, label, ref, [line]])
    merged = []
    for row in rows:
        last = merged[-1] if merged else None
        if (last and not last[2] and row[2] and last[3][-1].placed and row[0].placed and len(last[1]) >= 8
                and last[3][-1].part == row[0].part and not STROKES.match(last[1])
                and row[0].x0 >= last[0].x0 - 0.5 and last[3][-1].x1 - last[0].x0 > 0.62 * _column(last[0], low, high, middle)
                and not re.match(r"^(?:\d+|[一二三四五六七八九十]+)[.．、·]", row[1])):
            last[1], last[2] = join_lines([last[1], row[1]]), row[2]
            last[3].append(row[0])
        else:
            merged.append(row)
    if kind == "색인":                                    # "Anemarrhenae" over "Rhizoma  29": the alphabet tells that they are one
        for k in range(len(merged) - 2, 0, -1):
            (line, name, ref, _u), (below, rest, number, used) = merged[k:k + 2]
            around = [r[1].casefold() for r in (merged[k - 1], merged[k + 2] if k + 2 < len(merged) else [0, "\uffff"])]
            if (not ref and number and re.match(r"[A-Za-z][a-z]{2}", name) and re.match(r"[A-Za-z]{3}", rest) and line.part == below.part
                    and merged[k - 1][2] and around[0] <= name.casefold() <= around[1] and not name.casefold() <= rest.casefold() <= around[1]):
                merged[k:k + 2] = [[line, f"{name} {rest}", number, [line, *used]]]
    groups = []
    narrow = [r[0].placed and span and r[0].x1 - r[0].x0 < 0.6 * span and not (r[0].x0 < middle - 0.1 * span and r[0].x1 > middle + 0.1 * span)
              for r in merged]
    for k in range(1, len(merged) - 1):                  # one short entry among those of a column, counted out over two printed lines
        if kind == "색인" and narrow[k - 1] and narrow[k + 1] and not narrow[k] and merged[k][2] and span and _length(merged[k][1]) < 0.45 * span:
            narrow[k] = True
    right = [n and r[0].x0 > middle - 0.04 * span for n, r in zip(narrow, merged)]
    for k in range(1, len(merged)):                     # an entry whose print was not found goes with the one before it
        if not merged[k][0].placed and merged[k][2] and narrow[k - 1]:
            narrow[k], right[k] = True, right[k - 1]
    if not any(right):
        narrow = [False] * len(merged)
    for k, (line, label, ref, used) in enumerate(merged):
        text = "".join(label.split())
        group = Group("", used, label + ("\t" + ref if ref else ""))
        if not ref:
            title = CONTENTS if kind == "차례" else INDEX if kind == "색인" else BOOKS
            if title.match(text.rstrip(page_entries.CIRCLED)) and (k < 3 or line.size >= 1.2):
                group.role = kind + " 제목"
            elif STROKES.match(label):
                group.role = "색인 표제"
            elif re.search(r"[。.!?！？]$", label) and len(text) > 20:
                group.role = "차례 요약"
            else:
                centred = line.placed and span and abs((line.x0 + line.x1) / 2 - middle) < 0.06 * span
                group.role = "차례 표제" if centred or not narrow[k] else kind + " 분류"
        elif narrow[k]:
            group.role = kind + " 항목"
        else:
            group.role = {"차례": "차례 한 단", "색인": "색인 한 단", "서목": "서목 한 단"}[kind]
        group.right = right[k]
        groups.append(group)
    wide = [g for g, n in zip(groups, narrow) if not n and g.role.endswith("한 단") and g.lines[0].placed]
    edge = min((g.lines[0].x0 for g in wide), default=0)
    inner = [g for g in wide if g.lines[0].x0 - edge >= 0.9]
    if 2 <= len(inner) <= 0.9 * len(wide):
        for group in inner:
            group.role = "차례 하위"
        if any(g.role == kind + " 제목" for g in groups[:groups.index(wide[0])]):
            wide[0].role = kind + " 한 단"                # right under 目錄 nothing is above it yet: printed a little further in, no more
    for group, slim, following in zip(groups, narrow, narrow[1:]):
        if group.role == "차례 한 단" and following and not slim:
            group.role = "차례 부류"
    # Side by side columns: every run of narrow entries is read left column first.
    out, run = [], []
    for group, slim in [*zip(groups, narrow), (None, False)]:
        if group is not None and (slim or run and group.role in ("색인 표제", "색인 분류", "서목 분류", "차례 분류")):
            run.append(group)
            continue
        if run:
            sides = [g.right for g in run]
            if sides != sorted(sides) and sum(a != b for a, b in zip(sides, sides[1:])) > len(run) / 2:
                down = sorted(run, key=lambda g: (g.right, g.lines[0].y0))
                if _falls(down) <= _falls(run):          # the reading went across the columns
                    run = down
            for g in run:
                g.columns = 2
            out.extend(run)
            run = []
        if group is not None:
            group.columns = 1
            out.append(group)
    return kind, out


def _falls(groups):
    """How often the page numbers of these entries go back: the order of a contents that was read rightly has few."""
    refs = [int(m[1]) for g in groups if (m := re.search(r"\t\D*(\d{1,5})\D*$", g.text))]
    return sum(b < a for a, b in zip(refs, refs[1:]))


def _column(line, low, high, middle):
    return (middle - low if line.x0 < middle else high - middle) if line.x1 - line.x0 < 0.6 * (high - low) else high - low


# ---------------------------------------------------------------- running text

_CLOSED = {"(": ")", "（": "）", "『": "』", "「": "」", "《": "》", "〈": "〉", "〔": "〕", "［": "］", "[": "]", "“": "”"}
CHAPTER = re.compile(r"^(?:第\s*[一二三四五六七八九十百\d]+\s*[章編篇卷部]|卷\s*[之第]?\s*[上中下一二三四五六七八九十百\d]+|.{0,10}卷[之第]?[上中下一二三四五六七八九十]+$|"
                     r"제\s*\d+\s*[장편부권]|(?:自|原|重刊|初刊)?序(?:文|言)?$|跋(?:文)?$|前言$|凡例$|緖論$|緒論$|서\s*문$|머리말$|일러두기$|後記$)")
SECTION = re.compile(r"^(?:(?:[■□◆◇●○]\s*)?[^\s,.，。()（）『』]{2,14}第[一二三四五六七八九十百]+$|第\s*[一二三四五六七八九十百\d]+\s*[節节]|제\s*\d+\s*절)")
NUMBERED = re.compile(r"^(?:[가나다라마바사아자차카타파하][.),]|\d{1,3}(?:[.]\d{1,2})*[.)、．]|[一二三四五六七八九十]{1,3}[.,，、．]|[(（](?:\d{1,2}|[一二三四五六七八九十]{1,3})[)）]|[甲乙丙丁戊己庚辛壬癸][.、．])\s*\S")
# Endings after which Korean text goes on with a new word, and beginnings that belong to the word before.
_ENDING = set("은는을를가에의고며면서다로와과도만게지한할된될인일든나니라요")
_WORD = re.compile(r"(?:^|\s|[\u3400-\u9fff])(?:모두|다시|또|및|때|것|수|즉|못|안|더|더욱|매우|곧|그|저|각|여러|만약|다만|조금|보통|약간|대부분|비교적|아주|가장)$")
_PARTICLE = re.compile(r"^(?:은|는|을|를|에|에서|에게|의|로|으로|와|과|도|만|이|가|이다|이며|이고|이라|라|한다|한|하고|하며|하여|하는|하면|하게|할|된다|된|되는|되어|되면|다|요|음|히|스럽게|롭게|까지|부터|처럼|보다|이나|나|란|이란|든지|므로|하므로|이므로|인|일|임|함|됨)(?=$|[\s,.;:!?)])")


# A word of Korean cut after a syllable that is also a particle.
_SPLIT = re.compile(r"(?:가(?:운데|장|루|지|끔|벼|늘|득|슴|능)|과(?:정|목|실|거|일|로)|의(?:미|사|학|서|원|하여)|로(?:부터|서)|은(?:행|은)|와(?:야|서)|을(?:지|무)|에(?:너))")


def words_of(lines, learn=True):
    """Short words that stand between spaces or marks inside a printed line, and how this book spaces its Korean."""
    lines = list(lines)
    found = Words()
    for text in lines:
        for word in re.findall(rf"(?<=[\s、,，)）])[{_CJK}]{{2,4}}(?=[\s、,，(（])", text):
            found[word] = found.get(word, 0) + 1
        for word in re.findall(r"(?<=\s)[가-힣]{1,8}(?=[\s,.)(])", text):          # not at the ends: a line may cut a word in two
            found[word] = found.get(word, 0) + 1
    return found.learn(lines, lambda a, b: plain_gap(a, b, found)) if learn else found


_LAST = re.compile(r"(?:^|[\s(\[)\]])([가-힣]{1,8})$")
_FIRST = re.compile(r"^([가-힣]{1,8})(?=$|[\s,.)(])")


def _korean_gap(out, text, words):
    """" " or "" when the book itself writes the two pieces as two words or as one; None when it does not say."""
    if re.match(r"(?:및|또는|내지|혹은|그리고)\s", text) and re.search(r"[가-힣)）」』]$", out):
        return " "
    if out[-1] in "라다" and re.match(r"고\s*[한하부불]", text):
        return ""
    if re.search(r"[)）]$", out) and re.match(rf"[가-힣]{{2,8}}[(（][{_CJK}]", text):
        return " "
    if re.search(r"[를을]$", out) and (text[0] in "“‘『「" or text[0] == '"' and out.count('"') % 2 == 0):
        return " "                                        # 말하기를 "…"
    if re.search(r"[)）]에$", out) and re.match(r"서(?=[\s,.]|$)", text):
        return ""
    last, first = _LAST.search(out), _FIRST.match(text)
    if last and first and last[1] + first[1] in (words or ()):
        return ""
    if (after := re.search(r"[)）](은|는|을|를|과|와|의|이|가|에|로|으로)$", out)) and re.match(r"[가-힣]{2}", text) and not _PARTICLE.match(text) and not (
            _SPLIT.match(after[1] + text) or after[1] in "이가에로으로" and re.match(r"[라며다고나면지니었란든므서게써부는도]", text)):
        return " "                                        # a word in Chinese characters, its particle, the next word
    if re.search(r"\s[고나라며면지는은을]$", out) or re.match(r"지\s*(?:않|못|말)", text):       # a syllable left over from a word cut in two
        return ""
    if last and first and words:                          # one syllable is a word of its own only in a few cases
        if all(w[1] in words and (len(w[1]) > 1 or w[1] in "이그저및등수것때잎맛") for w in (last, first)) and len(last[1]) + len(first[1]) > 2 \
                and not re.match(r"(?:하[여는고며]|씩|자리)", first[1]):
            return " "
    return None


_TAIL = re.compile(rf"(?:^|[\s、,，)）])([{_CJK}]{{2,4}})$|[)）]$")
_HEAD = re.compile(rf"^([{_CJK}]{{2,4}})(?=$|[\s、,，(（])")


def plain_gap(out, text, words=None):
    """Whether a space goes between two printed pieces, by rule."""
    a, b = out[-1], text[:1]
    if a in ",;:!?" and b not in ")]』」》〉）］〕”":
        return True
    if a == "." and b not in ".…)]』」》〉）］〕”":
        return True
    if (known := _korean_gap(out, text, words)) is not None:
        return bool(known)
    if (words and (tail := _TAIL.search(out)) and (head := _HEAD.match(text)) and (head[1] in words or tail[1] and text[len(head[1]):][:1] in ("(", "（"))
          and (tail[1] is None or tail[1] in words and tail[1] + head[1] not in words)
          and len(re.findall(rf"[{_CJK})）] +(?=[{_CJK}])", out + "\n" + text)) >= 2):
        return True
    if re.match(rf"[{_CJK}]이$", out[-2:]) and re.match(rf"[가-힣{_CJK}]", b) and not _PARTICLE.match(text) and not re.match(r"[라며고다면니]", text):
        return True
    if a == "지" and not re.match(r"(?:않|못|말|아니|마)", text):
        return False
    if re.match(r"[A-Za-z0-9]", a) and re.match(r"[A-Za-z0-9(]", b) or a in ")）" and re.match(r"[A-Za-z]", b):
        return True
    if re.match(r"[가-힣]", a) and re.match(r"(?:있|없|않|못하|것|수\s|때|바\s|및\s|또는\s|그리고\s|등\s)", text) or _WORD.search(out[-5:]) and not _PARTICLE.match(text) and not re.match(r"씩|자리", text):
        return True
    if re.match(r"[가-힣]", a) and re.match(rf"[가-힣{_CJK}(（『「A-Za-z0-9]", b) and a in _ENDING and not _PARTICLE.match(text):
        return True
    return False


def join_lines(texts, words=None):
    """One paragraph out of printed lines: words of Latin script and Korean keep their space.

    ``words``: names the book sets apart by spaces (a prescription's drugs); two of them stay two."""
    out = ""
    for text in texts:
        text = text.strip()
        if not out or not text:
            out += text
            continue
        gap = plain_gap(out, text, words)
        if _parted(out, text):
            gap = True
        elif isinstance(words, Words) and (learnt := words.spaced(out, text, gap)) is not None:
            gap = learnt
        out += " " * gap + text
    return out


# Endings after which hardly any book goes on without a space, but for the syllables that make a longer ending of them.
_DONE = re.compile(r"(?:하여|되어|있어|없어|않아)$")
_LONGER = re.compile(r"[야져금서도튼라진질졌집간온나요선면]|지(?:[는고면다며만도않못]|\s|$)")
_AT = re.compile(r"(?<![가-힣])[가-힣]{2,}에$")
_AT_MORE = re.compile(r"[서게는도만의로선다요까나너스테탄칠페피틸멘센라르메델든야워]|이[즈스전]|어")


def _parted(out, text):
    """Two words for certain, whatever the few lines of a short book have taught."""
    if text[0] in "【■□◆◇●○◎▶":
        return True
    return bool(re.match(r"[가-힣]{2}", text) and (_DONE.search(out) and not _LONGER.match(text) or _AT.search(out) and not _AT_MORE.match(text)))


def _open(text):
    """Brackets still open at the end of ``text``."""
    stack = []
    for char in text:
        if char in _CLOSED:
            stack.append(_CLOSED[char])
        elif stack and char == stack[-1]:
            stack.pop()
    return bool(stack)


def _edges(part):
    """(left, right, justified) of a text column: where most lines begin and end."""
    long = [l for l in part if l.x1 - l.x0 > 0.5 * max(p.x1 - p.x0 for p in part)]
    starts = sorted(l.x0 for l in long)
    count = lambda x: sum(abs(s - x) < 0.35 for s in starts)
    left = max(starts, key=lambda x: (count(x), -x))
    # Two levels of beginnings: the first lines of the paragraphs are the ones that follow an ended one.
    others = [x for x in starts if 0.6 < abs(x - left) < 4 and count(x) >= max(2, 0.15 * len(starts))]
    if others:
        other = max(others, key=count)
        low, high = min(left, other), max(left, other)
        ended = {low: [], high: []}
        for before, line in zip(part, part[1:]):
            for level in ended:
                if abs(line.x0 - level) < 0.35:
                    ended[level].append(bool(STOP.search(before.text)))
        share = {k: sum(v) / len(v) if v else 0 for k, v in ended.items()}
        left = high if share[low] > share[high] + 0.3 else low
    else:
        # Paragraphs of two lines: their short last lines alone stand at the edge, each after an unfinished one.
        pairs = [(before, line) for before, line in zip(part, part[1:]) if 0.6 < left - line.x0 < 2.5]
        level = median(line.x0 for _b, line in pairs) if pairs else left
        pairs = [(before, line) for before, line in pairs if abs(line.x0 - level) < 0.35]
        going = sum(not STOP.search(before.text) and before.x1 - before.x0 > 0.8 * (max(l.x1 for l in part) - level) for before, _l in pairs)
        if len(pairs) >= 2 and going >= 0.7 * len(pairs):
            left = level
    ends = sorted(l.x1 for l in long)
    right = ends[min(len(ends) - 1, int(0.8 * len(ends)))]
    if sum(abs(e - right) < 1.6 for e in ends) >= 0.45 * len(ends):
        return left, right, True
    # Paragraphs of two lines: only the lines another one goes on from need to fill the measure.
    going = [a for a, b in zip(part, part[1:]) if abs(b.x0 - left) < 0.35 and not STOP.search(a.text) and a.text[0] not in "*＊※"]
    return left, right, len(going) >= 3 and sum(abs(l.x1 - right) < 2 for l in going) >= 0.8 * len(going)


def _prose(lines):
    """Running text: most of its lines come near the longest, and its sentences end here and there, not line by line as in a verse."""
    titles = titled(lines)
    rest = [l for l in lines if id(l) not in titles]
    long, ended = max((len(l.flat) for l in rest), default=0), sum(bool(END.search(l.text)) for l in rest)
    near = sum(len(l.flat) >= 0.55 * long for l in rest)
    closed = [len(l.flat) for l in rest if END.search(l.text) and len(l.flat) >= 0.55 * long]
    wide = [len(l.flat) for l in rest]
    uneven = closed and max(closed) - min(closed) >= 4 or len(wide) >= 4 and max(wide) - sorted(wide)[1] >= 5 and sorted(wide)[1] >= 0.4 * long
    most = 0.85 if titles and uneven else 0.5             # the lines of a verse are of one length
    return not rest or len(rest) <= 2 and len(rest) < len(lines) and (long >= 14 or len(rest) == 1) or long >= 14 and near >= (0.4 if any(l.size >= 1.2 for l in lines if id(l) in titles) else 0.6 if len(rest) > 3 else 0.5) * len(rest) and 0 < ended <= most * len(rest)


def _body_groups(lines, big, words=None, goes_on=False):
    """[Group] of a page of running text, or None where the picture gives no clear answer."""
    from .pdf_outline import named
    placed = [l for l in lines if l.placed]
    if len(placed) < 2 or coverage(lines) < 0.8:
        return None
    parts = {}
    for line in placed:
        parts.setdefault(line.part, []).append(line)
    edges = {}
    for key, part in parts.items():
        edges[key] = _edges(part)
    full = max(right - left for left, right, _ in edges.values())
    for key, part in parts.items():                       # a column of two or three lines takes the measure of its like
        if len(part) < 4 or edges[key][1] - edges[key][0] < 0.7 * full:
            near = [e for k, e in edges.items() if len(parts[k]) >= 4 and abs(e[0] - edges[key][0]) < 3]
            left = min(l.x0 for l in part)
            edges[key] = near[0] if near else (left if left - edges[key][0] < -0.5 else edges[key][0], left + full, True)
    even = sum(len(parts[k]) for k, e in edges.items() if e[2])
    if even < 0.5 * len(placed):
        return None
    # An imprint, a title page, a table: hardly any line fills the measure.
    if sum(l.x1 - l.x0 > 0.75 * (edges[l.part][1] - edges[l.part][0]) for l in placed) < 0.4 * len(placed):
        return None
    # Labels beside a picture: short lines that begin far inside the measure, none of them in its middle.
    beside = 0
    for l in placed:
        left, right, _ = edges[l.part]
        lead, trail = l.x0 - left, right - l.x1
        beside += lead > 0.4 * (right - left) and abs(lead - trail) > 0.15 * (right - left)
    if beside >= max(3, 0.25 * len(placed)):
        return None
    gaps = sorted(b.y0 - a.y0 for part in parts.values() for a, b in zip(part, part[1:]) if b.y0 - a.y0 > 0.5)
    if sum(g < 1.05 for g in gaps) > 0.25 * len(gaps):    # closer than glyphs are tall: a picture was read as lines
        return None
    pitch = median(gaps) if gaps else 1.6
    fine = {}                                             # column: how far its lines stand from its edge
    for key, part in parts.items():
        indents = [l.x0 - edges[key][0] for l in part if l.text[0] not in _LEAN]
        if _fine(indents):
            fine[key] = _flush(indents)
    # A boxed note printed in the middle of a paragraph: the paragraph goes on, the note follows it.
    notes = [(before, line) for before, line in zip(lines, lines[1:]) if re.match(r"[*＊※]", line.text) and line.placed
             and not STOP.search(before.text) and line.x0 - edges[line.part][0] > 3]
    lines = [l for l in lines if not any(l is note for _b, note in notes)]
    starts = []
    # A numbered line far shorter than the others is a heading wherever its ink was found (pen marks join columns).
    usual = median(len(l.flat) for l in lines)
    brief = lambda l: bool(NUMBERED.match(l.text)) and len(l.flat) <= min(14, 0.45 * usual) and not STOP.search(l.text)
    before = None
    context = ""
    titles = titled(lines, goes_on)
    for line in lines:
        if before is not None and (told := _told_start(line, before, context)) is not None:
            starts.append(told)
        elif before is None or id(line) in titles or id(before) in titles and not (
                min(line.size, before.size) >= 1.2 and abs(line.size - before.size) < 0.15 and not NUMBERED.match(line.text)):      # a large title over two lines
            starts.append(True)
        elif brief(before) or brief(line) and (STOP.search(before.text) or starts[-1]):
            starts.append(True)
        elif not line.placed or not before.placed:
            starts.append(bool(MARK.match(line.text) and STOP.search(before.text)))
        else:
            starts.append(_starts(line, before, edges, pitch, context, fine.get(line.part)))
        context = line.text if starts[-1] else context + line.text
        before = line
    groups = []
    for line, new in zip(lines, starts):
        if new or not groups:
            groups.append(Group("본문", [line]))
        else:
            groups[-1].lines.append(line)
    first = groups[0]
    line = first.lines[0]
    if line.placed:
        left, right, _ = edges[line.part]
        first.joins = line.x0 - left < 0.38 and not MARK.match(line.text)
    for group in groups:
        group.text = join_lines([l.text for l in group.lines], words)
    groups = _credits(groups, edges)
    _headings(groups, edges, big, pitch)
    for group in groups:
        if group.role in ("장제목", "분류") and re.match(r"\s*[第제]", group.text) and not group.lines[0].size >= 1.2 and named(group.text) is None:
            group.role = "본문"                              # 제3장에서 말하였다
        if (len(group.lines) == 1 or len(group.lines) == 2 and group.lines[1].size >= 1.2) and id(group.lines[0]) in titles and group.role in ("본문", "소제목", "항목", "약재명", "왼 제목"):
            group.role, group.joins = titles[id(group.lines[0])], False
    for before, note in notes:
        at = next(k for k, g in enumerate(groups) if any(l is before for l in g.lines))
        groups.insert(at + 1, Group("주석", [note], note.text))
    return groups


_SAID = re.compile(r"[所者也矣焉乃而]|(?:다|며|면서|하고|하여|하니|에서|으로|처럼|같이|부터|까지)$|^(?:에서|에는|에도|에게|에|의|은|는|을|를|이|가|와|과|도|만|까지|부터|으로|로)\s")


def titled(lines, goes_on=False):
    """The lines that are the title of a volume, chapter or section and nothing else, in whatever type they were set.
    ``goes_on``: the page before stopped in the middle of a sentence, whose next line would fill the measure."""
    from .pdf_outline import named
    usual = sorted(len(l.flat) for l in lines)[int((0.75 if len(lines) >= 8 else 1) * (len(lines) - 1))] if lines else 0
    out, before = {}, None
    item = len(lines) > 1 and bool(MARK.match(lines[1].text) or NUMBERED.match(lines[1].text) or re.match(r"\s*[第제]", lines[1].text) and named(lines[1].text))
    if item:
        goes_on = False                                  # a sentence that stopped over the page never goes on with one line and a new item
    pairs = _opened(lines)
    for line in lines:
        name = named(line.text) if re.match(r"\s*(?:[第제卷]|\d{1,3}\s?[장편권]\s)", line.text) and len(line.flat) <= 30 and not re.search(r"[。.!?！？,，;；:：、]\s*$", line.text) else None
        if name and (line.listed or id(line) in pairs):      # word for word as its contents names it, or 卷之二 over 第一篇
            out[id(line)] = "분류" if name[1] == "절" else "장제목"
            before = line
            continue
        if name and line.size < 1.2 and ((said := _SAID.search(name[4].strip())) and not (
                before is None and said.start() and said.end() == len(name[4].strip()) and len(line.flat) <= 0.6 * usual) or before is None and goes_on and len(line.flat) >= 0.8 * usual or re.match(r"\s*\d", line.text) and not (before is None or id(before) in out)):
            name = None                                      # words of the text that name a chapter
        if name and (before is None or id(before) in out or END.search(before.text) or len(before.flat) < 0.8 * usual) and (
                before is None and item or len(line.flat) < (0.95 if before is None or id(before) in out else 0.8) * usual or len(lines) < 4 and len(line.flat) <= 24 or line.size >= 1.2):
            out[id(line)] = "분류" if name[1] == "절" else "장제목"
        elif not name and before is not None and id(before) in out and re.match(r"\s*[第제]", line.text) and len(line.flat) <= 16 and re.search(r"보라|같다|말하", line.text):
            continue                                      # 제2권을 보라, between a volume and its chapter
        before = line
    return out


def _opened(lines):
    """A volume right over its first chapter, or a chapter over its first section: neither is a sentence."""
    from .pdf_outline import named
    names = [named(l.text) if re.match(r"\s*(?:[第제卷]|\d{1,3}\s?[장편권]\s)", l.text) and len(l.flat) <= 30 and not re.search(r"[。.!?！？,，;；:：、]\s*$", l.text) else None for l in lines]
    return {id(l) for k, (a, b) in enumerate(zip(names, names[1:])) if a and b and b[0] > a[0] and b[2] == 1 for l in lines[k:k + 2]}


def _sure(lines):
    """A page with a title beyond doubt and lines of text under it: set by its sentences even where its places are unclear."""
    pairs = _opened(lines)
    return any(l.listed for l in lines) or bool(pairs) and max((len(l.flat) for l in lines if id(l) not in pairs), default=0) >= 12


def _plain_groups(lines, words, goes_on=False):
    """Paragraphs by their sentences alone, for a vertical page whose places give no clear answer:
    without them its columns would stand in the document one by one."""
    from .pdf_outline import named
    groups, before, titles = [], None, titled(lines, goes_on)
    for line in lines:
        far = [l.x1 for l in lines if l.placed and l.part == line.part]
        short = before is not None and before.placed and far and max(far) - before.x1 > 2.2
        told = None if before is None else _told_start(line, before, "".join(l.text for l in groups[-1].lines))
        if told is not None:
            if told:
                groups.append(Group("본문", [line]))
            else:
                groups[-1].lines.append(line)
        elif before is None or id(line) in titles or id(before) in titles or MARK.match(line.text) or NUMBERED.match(line.text) and len(line.flat) <= 24 or len(before.flat) <= 24 and NUMBERED.match(before.text) or (
                short and END.search(before.text)):
            groups.append(Group("본문", [line]))
        else:
            groups[-1].lines.append(line)
        before = line
    for k, group in enumerate(groups):
        group.text = join_lines([l.text for l in group.lines], words)
        flat = "".join(group.text.split())
        if len(group.lines) == 1 and id(group.lines[0]) in titles:
            group.role = titles[id(group.lines[0])]
        elif len(group.lines) == 1 and len(flat) <= 24 and k + 1 < len(groups) and not END.search(flat) and (NUMBERED.match(group.text) or SECTION.match(flat) or CHAPTER.match(flat)):
            if NUMBERED.match(group.text) or not re.match("[第제]", flat) or named(group.text):      # not 제3장을 보라
                group.role = "장제목" if CHAPTER.match(flat) else "분류" if SECTION.match(flat) else "소제목"
    return groups


_CREDIT = re.compile(r"(?:[著着撰編编輯辑訂订校註注譯译述纂]|지음|엮음|옮김)$")


def _credits(groups, edges):
    """The author and those who revised the book, one below the other at the right of the page under its title."""
    out = []
    for k, group in enumerate(groups):
        lines = group.lines
        if k < 4 and len(lines) <= 4 and all(l.placed and len(l.flat) <= 20 and _CREDIT.search(l.flat)
                                            and l.x0 - edges[l.part][0] > 0.3 * (edges[l.part][1] - edges[l.part][0]) for l in lines):
            out += [Group("저자", [line], line.text.strip()) for line in lines]
        else:
            out.append(group)
    return out


def _told_start(line, before, context):
    """Does this line open a paragraph, by what it says and what the reading said of it? None: look at the page."""
    said = page_entries.labels(line.text)
    if said and (page_entries.opens(context) or page_entries.qualities(context)) and not page_entries.ended(context) and not (
            said[0] in page_entries.labels(context) and page_entries.opens(line.text)):
        return False                                      # the qualities run on, though the line begins with a label
    if page_entries.opens(line.text):
        return True
    if line.small != before.small:
        return True
    if line.told and before.told and line.told[0] != before.told[0] and min(line.told[0], before.told[0]) < 0:
        return True                                       # a heading of the reading
    if line.told and before.told and line.told[0] != before.told[0] and (STOP.search(before.text) or page_entries.ended(context)):
        return True
    return None


def _told_groups(lines, words):
    """The paragraphs of the reading itself, where neither the places nor the sentences of the page tell them."""
    groups, before = [], None
    for line in lines:
        start = before is None or _told_start(line, before, "".join(l.text for l in groups[-1].lines))
        if start or start is None and line.told[0] != before.told[0]:
            groups.append(Group("본문", [line]))
        else:
            groups[-1].lines.append(line)
        before = line
    for group in groups:
        group.text = join_lines([l.text for l in group.lines], words)
    groups[0].joins = lines[0].told[1]
    return groups


def _last(groups):
    """The last paragraph of the text of a page, above its notes."""
    return next((g for g in reversed(groups) if g.role != "주석"), groups[-1])


def _line_groups(lines, titles):
    """The titles of the page, and every other line as it stands."""
    return [Group(titles.get(id(line), "본문"), [line], line.text.strip()) for line in lines]


_LEAN = "『「《〈〔［[(（“‘·'\"□■◇◆"


def _flush(indents):
    near = sorted(i for i in indents if abs(i) < 0.3)
    return near[len(near) // 2] if near else 0


def _fine(indents):
    """The first lines of the paragraphs are set in by half a glyph only, all of them alike."""
    base = _flush(indents)
    indents = [i - base for i in indents]
    flush, half = [i for i in indents if abs(i) < 0.2], [i for i in indents if 0.3 <= i < 0.7]
    return len(half) >= 3 and len(flush) >= 5 and len(flush) + len(half) >= 0.85 * len(indents)


def _starts(line, before, edges, pitch, context, fine=None):
    left, right, even = edges[line.part]
    p_left, p_right, p_even = edges[before.part]
    indent, short = line.x0 - left, p_right - before.x1
    ended = bool(STOP.search(before.text) or END.search(before.text))
    if line.text[0] in _LEAN:
        indent -= 0.45                                    # the blank half of an opening bracket
    if ended and is_original(context) != is_original(line.text) and (is_korean(context) or is_korean(line.text)) and (indent >= 0.36 or short > 1.2):
        return True                                       # a passage of classical Chinese and its translation
    half = fine is not None and indent - fine >= 0.3 and line.text[0] not in _LEAN and before.part == line.part
    if _open(context) and not (half and ended) and not (indent > 0.75 and short > 2) and not (indent >= 0.36 and ended and short > 2.2) and len(context) < 1500:
        return bool(SYMBOL.match(line.text)) or line.size >= 1.3 * before.size
    if line.part == before.part:
        jump = (line.y0 - before.y0) / pitch
        if jump > 1.75 and (short > 1.2 or ended):
            return True
        if line.y0 - before.y0 < 0.3:                     # two entries on one printed line
            return False
    if SYMBOL.match(line.text) or SYMBOL.match(before.text) and len(before.text) < 25:
        return True
    if line.size >= 1.3 * before.size and len(line.flat) >= 2 or before.size >= 1.3 * line.size and short > 3:
        return True
    if indent < -0.7:                                     # hanging paragraphs: the first line stands out
        return True
    if short > 4 and (even or p_even):
        return True
    if indent >= 0.7:
        return ended or short > 1.2
    if half:
        return ended or short > 1.2
    if indent >= 0.36:
        return ended and short > 0.8 or short > 1.5
    if MARK.match(line.text) or NUMBERED.match(line.text):
        return bool(STOP.search(before.text)) and (short > 1.2 or bool(MARK.match(line.text)))
    return ended and short > 2.2


def _apart(groups, k, pitch):
    """A short line set in the same type is a heading only with room above it, or none of the usual indent."""
    if not k:
        return True
    before, line = groups[k - 1].lines[-1], groups[k].lines[0]
    if not before.placed or before.part != line.part or not pitch:
        return True
    return line.y0 - before.y0 > 1.25 * pitch


def _punctuated(groups):
    text = "".join(g.text for g in groups)
    return len(re.findall(r"[,.，。、;；]", text)) > len(text) / 150


def _headings(groups, edges, big, pitch):
    """Roles for the short paragraphs that stand on their own."""
    for k, group in enumerate(groups):
        line, text = group.lines[0], group.text
        flat = "".join(text.split())
        if group.role == "저자" or len(group.lines) > 2 or len(flat) > 40 or not line.placed or group.joins and k == 0 and line.size < 1.2:
            continue
        left, right, _ = edges[line.part]
        room = right - left
        width = max(l.x1 for l in group.lines) - min(l.x0 for l in group.lines)
        if len(group.lines) == 1 and NUMBERED.match(text):
            width = min(width, 1.3 * len(flat))
        lead, trail = min(l.x0 for l in group.lines) - left, right - max(l.x1 for l in group.lines)
        centred = lead > 0.12 * room and abs(lead - trail) < 2 + 0.07 * room
        size = median(l.size for l in group.lines)
        after = groups[k + 1] if k + 1 < len(groups) else None
        stopped = bool(re.search(r"[。.!?！？,，;；:：]$", text))
        numbered = SECTION.match(text) or CHAPTER.match(text) or NUMBERED.match(text)
        previous = groups[k - 1].role if k else ""
        if previous in ("왼 제목", "소제목", "약재명", "항목") and width < 0.62 * room and len(flat) <= 24 and size < 1.15 and (
                re.search(r"[)）]$", text)):
            group.role = "출전"
        elif stopped and not (numbered and len(flat) <= 24 and (SECTION.match(text) or CHAPTER.match(text))) and size < 1.3:
            continue
        elif re.match(r"^[(（\[［【〔].*[)）\]］】〕]$", flat) and size < 1.2:
            if centred:
                group.role = "저자" if len(flat) <= 14 else "중앙 개요"
        elif centred:
            top = k == 0 or groups[k - 1].role in ("장제목", "권제목")
            if CHAPTER.match(flat) and size >= 1.0:
                group.role = "장제목"
            elif SECTION.match(flat):
                group.role = "분류"
            elif size >= 1.75 and top and big >= 1.75:
                group.role = "장제목"
            else:
                group.role = "약재명" if size >= 1.12 or len(flat) <= 8 else "항목"
        elif width < 0.72 * room and len(flat) <= 30:
            if re.fullmatch(r"[『《「〈][^』》」〉]{1,16}[』》」〉]", flat):
                group.role = "소제목"
            elif SECTION.match(flat):
                group.role = "분류"
            elif SYMBOL.match(text) or size >= 1.3:
                group.role = "왼 제목"
            elif CHAPTER.match(flat) and re.match(r"^(?:第|제|卷)", flat):
                group.role = "장제목"
            elif SECTION.match(flat):
                group.role = "분류"
            elif (after is not None and len(after.text) > len(text) and not re.search(r"[,，、]", text[3:])
                  and (numbered or not re.search(r"[다요]$", flat) and (_apart(groups, k, pitch) or len(flat) <= 12 and not re.search(r"[()（）]", flat)) and (k == 0 and not group.joins or k and (
                      STOP.search(groups[k - 1].text) or groups[k - 1].role != "본문" or not _punctuated(groups) and _apart(groups, k, pitch))))
                  or numbered and (after is not None or k and len(flat) <= 24 and not re.search(r"[다요은는을를이가의에와과]$", flat)) and not re.search(r"[,，、]", text[3:])):
                group.role = "소제목"


# ---------------------------------------------------------------- the whole book

VERSION = "page-structure-v8"
_LEVELS = ("약재명", "항목", "소제목")
RUNNING = re.compile(r"^(?:[-–—]?\s*\d{1,4}\s*[-–—]?\s*(?P<a>\D{2,20})|(?P<b>\D{2,20}?)\s*[-–—]?\s*\d{1,4}\s*[-–—]?)$")


def plan(pages, book_title="", vertical=()):
    """{page: (kind, columns, [Group])} for measured pages {page: [Line]}; pages without a clear answer are left out."""
    titles = {}
    for number, lines in pages.items():
        for line in (lines[0], lines[-1]) if len(lines) > 2 else ():
            match = RUNNING.match(line.text.strip())
            if match and not is_entry(line.text):         # the printed number keeps step with the pages of the file
                name = "".join((match["a"] or match["b"]).split())
                titles.setdefault((name, int(re.search(r"\d+", line.text)[0]) - number), set()).add(number)
    running = {t for (t, _step), where in titles.items() if len(where) >= 2 and not re.search(r"[,.，。:：;；)）(（]", t)}
    if book_title:
        running.add("".join(book_title.split()))
    _find_listed(pages)
    out, before, last = {}, "", None
    words = words_of(l.text for lines in pages.values() for l in lines)
    counts = {}
    for line in (l for lines in pages.values() for l in lines):
        if line.type and len(line.flat) >= 10 and not is_entry(line.text):
            counts[round(line.type * 1500)] = counts.get(round(line.type * 1500), 0) + len(line.flat)
    usual = max(counts, key=lambda c: sum(counts.get(c + d, 0) for d in (-1, 0, 1))) / 1500 if counts else 0
    for number in sorted(pages):
        lines, heads = [], []
        for line in pages[number]:
            match = RUNNING.match(line.text.strip()) if line is pages[number][0] or line is pages[number][-1] else None
            mine = match and "".join((match["a"] or match["b"]).split()) in running and not is_entry(line.text)
            (heads if mine else lines).append(line)
        if not lines:
            continue
        lines, notes = page_entries.footnotes(lines)
        listed = before if last == number - 1 else ""
        cells = index_cells.arrange(lines, Group, INDEX, listed, lambda texts: join_lines(texts, words))
        if not cells:
            _set_apart(lines, listed)
        if cells:                                            # names and numbers in boxes of their own
            kind, groups, columns = "색인", cells, cells[-1].columns
            before, last = kind, number
        elif is_list(lines, listed):
            kind, groups = _list_groups(lines, before if last == number - 1 else "")
            before, last = kind, number
            columns = 2 if any(g.columns == 2 for g in groups) else 1
        else:
            big = max((l.size for l in lines if l.placed and len(l.flat) > 1), default=1)
            ahead = out.get(number - 1)
            goes_on = bool(ahead and ahead[0] == "본문" and "본문" in _last(ahead[2]).role and not END.search(_last(ahead[2]).text))
            groups, kind = _body_groups(lines, big, words, goes_on), "본문"
            if not groups and (number in vertical or titled(lines, goes_on) and (_prose(lines) or _sure(lines))):
                groups = _plain_groups(lines, words, goes_on)
            elif not groups and not listed and id(lines[0]) in (sure := titled(lines, goes_on)) and (
                    len(lines) <= 6 or len(sure) <= 0.3 * len(lines) or _opened(lines)) and max(len(l.flat) for l in lines if id(l) not in sure) >= 10:
                groups = _line_groups(lines, sure)           # neither its places nor its sentences are clear, only its title
            if not groups and all(l.told for l in lines):
                groups = _told_groups(lines, words)
            if not groups:
                continue
            columns = _text_columns(lines)
            for group in groups:
                group.columns = columns
                sizes = [l.type for l in group.lines if l.type and len(l.flat) >= 6]
                if usual and sizes and group.role == "본문" and sum(l.placed and len(l.flat) >= 10 for l in lines) >= 5:
                    scale = sorted(sizes)[int(0.75 * (len(sizes) - 1) + 0.5)] / usual      # small notes within do not count
                    group.role = "작은 본문" if group.lines[0].small else "작은 본문" if scale < 0.9 else "큰 본문" if scale > 1.1 else "본문"
            for a, b, c in zip(groups, groups[1:], groups[2:]):    # one paragraph never differs from those around it
                if not b.lines[0].small and a.role == c.role and {a.role, b.role} <= {"본문", "작은 본문", "큰 본문"}:
                    b.role = a.role
            earlier = out.get(number - 1)
            if groups[0].joins and (not earlier or _last(earlier[2]).role in _LEVELS or earlier[0] != "본문" or _finished(_last(earlier[2]), pages[number - 1])):
                groups[0].joins = False
            for group in groups:
                if group.lines[0].small and group.role in ("본문", "큰 본문"):
                    group.role = "작은 본문"
            head = groups[0]
            if earlier and page_entries.go_on(_last(earlier[2]).text, head.text, groups[1].text if groups[1:] else ""):
                head.joins, head.role = True, "약성 개요"
            elif earlier and (page_entries.opens(_last(earlier[2]).text) or page_entries.qualities(_last(earlier[2]).text)) and not page_entries.ended(
                    _last(earlier[2]).text) and not page_entries.opens(head.text) and (page_entries.labels(head.text[:4]) or head.lines[0].x0 < 0.38):
                head.joins, head.role = True, "약성 개요"      # the qualities of an entry go on over the page
        groups = [Group("쪽머리", heads, " ".join(h.text for h in heads))] * bool(heads) + groups + [
            Group("주석", note, join_lines([l.text for l in note], words)) for note in notes]
        out[number] = (kind, columns, groups)
    _agree(out)
    _levels(out)
    return out


def _find_listed(pages):
    """Mark the lines that the contents of the book names word for word as a volume, chapter or section."""
    from .pdf_outline import named
    names, bare = set(), lambda text: re.sub(r"[\W_]", "", text)
    for lines in pages.values():
        entries = [_entry(l.text)[0] for l in lines if _entry(l.text)[1]]
        if len(entries) >= 3 and len(entries) >= 0.5 * len(lines):
            names.update(bare(label) for label in entries if named(label))
    for lines in pages.values():
        for line in lines:
            line.listed = bool(names) and bare(line.text) in names and not _entry(line.text)[1]


def _finished(group, lines):
    """The last paragraph of a page ends there: a short last line that closes a sentence, or a heading."""
    line = group.lines[-1]
    rights = sorted(l.x1 for l in lines if l.placed and l.part == line.part)
    short = line.placed and rights and rights[int(0.8 * (len(rights) - 1))] - line.x1 > 2.2
    return "본문" not in group.role or bool(short and STOP.search(line.text))


def _agree(out):
    """The same kind of heading gets the same level all through the book; so do the columns of running text."""
    body = [columns for kind, columns, _ in out.values() if kind == "본문"]
    if body and 0 < body.count(2) < len(body):
        usual = 2 if body.count(2) * 2 >= len(body) else 1
        for number, (kind, columns, groups) in out.items():
            if kind == "본문":
                out[number] = kind, usual, groups
                for group in groups:
                    group.columns = usual
    seen = {}
    pairs = [(a, b) for kind, _, groups in out.values() if kind == "본문" for a, b in zip(groups, groups[1:]) if a.role in _LEVELS]
    for a, b in pairs:
        seen.setdefault(_opening(b.text), []).append(a)
    for sign, heads in seen.items():
        roles = [h.role for h in heads]
        usual = max(_LEVELS, key=roles.count)
        if sign and len(heads) >= 3 and roles.count(usual) >= 0.6 * len(heads):
            for head in heads:
                head.role = usual


_KOREAN, _CHINESE, _STEMS = "가나다라마바사아자차카타파하", "一二三四五六七八九", "甲乙丙丁戊己庚辛壬癸"
_SYSTEMS = (("korean", re.compile(rf"^([{_KOREAN}])[.),]")), ("chinese", re.compile(r"^([一二三四五六七八九十]{1,3})[.,，、．]")),
            ("decimals", re.compile(r"^(\d{1,3}(?:[.]\d{1,2})+)[.)、．]?\s")), ("digits", re.compile(r"^(\d{1,3})[.)、．]")), ("stems", re.compile(rf"^([{_STEMS}])[.、．]")),
            ("bracketed", re.compile(r"^[(（](\d{1,2}|[一二三四五六七八九十]{1,3})[)）]")))


def _system(text):
    """(kind of numbering, number) of a heading, or ("", 0)."""
    for name, pattern in _SYSTEMS:
        if match := pattern.match(text.strip()):
            sign = match[1]
            if name == "decimals":
                return f"decimals{sign.count('.')}", int(sign.rsplit(".", 1)[1])
            if sign.isdecimal():
                return name, int(sign)
            if name == "korean":
                return name, _KOREAN.index(sign) + 1
            if name == "stems":
                return name, _STEMS.index(sign) + 1
            tens, ten, ones = sign.rpartition("十")
            return name, ((_CHINESE.find(tens) + 1 or 1) * 10 if ten else 0) + _CHINESE.find(ones[-1:] or "?") + 1
    return "", 0


def _levels(out):
    """Numbered headings that stand under other numbered headings are set smaller than those.

    The book itself shows the order: a numbering that starts from one between two neighbouring numbers of another
    belongs under it, and so does one that starts after the first number of another. Anything less is no evidence:
    the pages read may begin in the middle of a chapter."""
    heads, chapter, votes = [], [], {}

    def count():
        for a, (system, number) in enumerate(chapter):
            follows = next((b for b in range(a + 1, len(chapter)) if chapter[b][0] == system), None)
            if follows is not None and chapter[follows][1] != number + 1 or follows is None and number != 1:
                continue
            for other in {s for s, n in chapter[a + 1:follows] if n == 1 and s != system}:
                votes[system, other] = votes.get((system, other), 0) + 1
        chapter.clear()

    for number in sorted(out):
        if out[number][0] != "본문":
            continue
        for group in out[number][2]:
            if group.role in ("장제목", "권제목", "분류"):
                count()
            elif group.role in ("소제목", "왼 제목", "항목") and (found := _system(group.text))[0]:
                chapter.append(found)
                heads.append((group, found[0]))
    count()
    above = {}
    for (upper, lower), n in votes.items():
        if n > votes.get((lower, upper), 0):
            above.setdefault(lower, set()).add(upper)

    def depth(system, seen=()):
        return max((depth(u, (*seen, system)) + 1 for u in above.get(system, ()) if u not in seen), default=0)

    if above:
        for group, system in heads:
            group.role = ("소제목", "작은 제목", "세부 제목")[min(2, depth(system))]


def _opening(text):
    match = re.match(r"\s*(?:1\s*[.．]\s*[『「《]|[『「《]|[(（])", text)
    return re.sub(r"\s", "", match[0]) if match else ""


def _text_columns(lines):
    parts = {}
    for line in lines:
        if line.placed:
            parts.setdefault(line.part, []).append(line)
    spans = [(median(l.x0 for l in p), median(l.x1 for l in p), min(l.y0 for l in p), max(l.y1 for l in p), len(p)) for p in parts.values()]
    for a, b in zip(spans, spans[1:]):
        if a[1] <= b[0] + 0.5 and b[0] - a[1] < 8 and min(a[3], b[3]) - max(a[2], b[2]) > 5 and min(a[4], b[4]) >= 4:
            return 2
    return 1


# ---------------------------------------------------------------- records of the output view

def _texts(record):
    """[(region index, text)] when every text region is a printed line of the reading, else None."""
    from .schema import IMAGE_KINDS, SKIP_KINDS, TEXT_KINDS
    out = []
    for i, region in enumerate(record["merged"]["regions"]):
        kind = region.get("kind")
        if kind in IMAGE_KINDS or kind in SKIP_KINDS:
            continue
        if record.get("_lines_of_paragraphs") and kind == "단순표" and region.get("table_rows"):
            continue                                          # between the lines, as it was read
        paragraphs = region.get("paragraphs") or []
        if kind not in TEXT_KINDS or not region["id"].startswith("local-line-") or len(paragraphs) != 1 or region.get("table_rows"):
            return None
        columns = sorted(paragraphs[0]["columns"], key=lambda c: c.get("col_from_right", 0))
        out.append((i, "".join(c["text"] for c in columns)))
    return out


def eligible(record):
    by_ai = ((record.get("local_first") or {}).get("ai_page") or {}).get("used") or record.get("_lines_of_paragraphs")
    if not by_ai and record.get("mode") != "vertical" and len([r for r in (record.get("merged") or {}).get("regions") or () if r.get("paragraphs")]) < 6:
        return False                                          # a few lines of an engine: nothing to tell apart
    return bool((by_ai or engine_places(record) or _engine_text(record))
                and not record.get("_output_repairs") and record.get("source_row_layout") != "measured")


def engine_columns(record):
    """A vertical page read by a local engine alone: its regions are the printed columns, with their places."""
    return record.get("mode") == "vertical" and engine_places(record)


def engine_places(record):
    """A page read by a local engine alone: its regions are the printed lines, with their places."""
    if ((record.get("local_first") or {}).get("ai_page") or {}).get("used"):
        return False
    regions = [r for r in (record.get("merged") or {}).get("regions") or () if r.get("paragraphs")]
    if not regions or not all(str(r.get("id", "")).startswith("local-line-") and len(r.get("bbox") or ()) == 4 for r in regions):
        return False
    # Corrected lines may have no place of their own: then the ink tells it, as for the lines of an AI.
    return record.get("mode") == "vertical" or not any((r["bbox"][2] - r["bbox"][0]) * (r["bbox"][3] - r["bbox"][1]) > 900000 for r in regions)


def _engine_text(record):
    """A horizontal page of printed lines that lost their places when a person corrected them."""
    return record.get("mode") != "vertical" and bool(record.get("local_first")) and bool(_texts(record))


def apart(texts):
    """Whether the engine set every glyph of this page apart."""
    glyph = re.compile(rf"[{_CJK}가-힣]")
    tokens = [t for text in texts for t in text.split()]
    return sum(len(t) == 1 and bool(glyph.match(t)) for t in tokens) >= max(8, 0.4 * len(tokens))


def unspaced(text):
    """The text of an engine that sets a space after every glyph, without those spaces."""
    tokens = text.split()
    glyph = re.compile(rf"[{_CJK}가-힣]")
    single = [len(t) == 1 and bool(glyph.match(t)) for t in tokens]
    if len(tokens) < 4 or sum(single) < 0.4 * len(tokens):
        return text
    out = tokens[0]
    for k in range(1, len(tokens)):
        a, b = tokens[k - 1], tokens[k]
        korean = "가" <= a[-1] <= "힣" and "가" <= b[0] <= "힣"
        near = glyph.match(a[-1]) and glyph.match(b[0]) and (single[k - 1] and single[k] if korean else single[k - 1] or single[k])
        out += ("" if near or b[0] in ".,。，、)）" else " ") + b
    return out


def _placed(record, lines, size):
    """[Line] at the places the engine gives; the columns of a vertical page run from right to left."""
    width, height = size
    boxes = {}
    for i, region in enumerate(record["merged"]["regions"]):
        y0, x0, y1, x1 = region.get("bbox") or (0, 0, 0, 0)
        if record.get("mode") == "vertical":
            boxes[i] = y0 * height / 1000, (1000 - x1) * width / 1000, y1 * height / 1000, (1000 - x0) * width / 1000
        else:
            boxes[i] = x0 * width / 1000, y0 * height / 1000, x1 * width / 1000, y1 * height / 1000
    # Whether the engine sets every glyph apart shows on the page, not in one line: "이 두 산 사이" is a phrase.
    spread = apart(text for _i, text in lines)
    found = [(Line(unspaced(text.strip()) if spread else text.strip(), k), boxes[i]) for k, (i, text) in enumerate(lines) if text.strip()]
    found = [(line, box) for line, box in found if box[2] > box[0] and box[3] > box[1]]
    if not found:
        return []
    tall = median(b[3] - b[1] for _l, b in found)
    ratios = [(b[2] - b[0]) / _length(l.text) for l, b in found if _length(l.text) >= 6]
    em = median(ratios) if len(ratios) >= 3 else tall
    em = min(max(em, (0.6 if record.get("mode") == "vertical" else 0.35) * tall), 1.6 * tall)     # rows set wide apart get tall boxes
    for line, box in found:
        _place(line, box, em, lambda b: b)
        line.page_box = tuple(round(v) for v in record["merged"]["regions"][lines[line.index][0]]["bbox"])
        if _length(line.text) >= 2:
            line.size = _size(box, _length(line.text), em, tall)
        line.type = line.size * em / max(size)
    found = [line for line, _box in found]
    _parts(found)
    return found


def _measured(record, texts, load_image, cache, words=(), covered=()):
    """(lines around the tables, tables, share of photographs) with the result kept beside the reading: the picture is looked at once."""
    import hashlib
    import json
    from dataclasses import asdict, fields
    number, vertical = record["pdf_page"], record.get("mode") == "vertical"
    if engine_columns(record):
        with load_image(number) as image:
            return _placed(record, texts, image.size), [], 0
    engine = engine_places(record)
    lines = [t for _i, t in texts]
    key = hashlib.sha256(json.dumps([VERSION, vertical, lines, *([covered] if covered else []), *(["engine", [r.get("bbox") for r in record["merged"]["regions"]]] if engine else [])], ensure_ascii=False).encode()).hexdigest()
    joined = hashlib.sha256(json.dumps([sorted(words), getattr(words, "digest", "")], ensure_ascii=False).encode()).hexdigest()
    path = cache / f"p{number:03d}{'-bare' if covered else ''}.json" if cache else None
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None
        if saved and saved["key"] == key and (not saved["tables"] or saved["words"] == joined):      # only the cells of a table are joined here
            return [Line(**{f.name: tuple(v) if f.name == "page_box" and v else v for f in fields(Line) for v in [row[f.name]]})
                    for row in saved["lines"]], saved["tables"], saved["photo"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    with load_image(number) as image:
        width, height = image.size
        tables, photo = [], round(_photo(image), 3)
        if not vertical:
            from .page_tables import tables_of
            tables, image = tables_of(image, lines, words)
        inside = {i for first, last, _table in tables for i in range(first, last)}
        left = ["" if i in inside else line for i, line in enumerate(lines)]
        found = (_placed(record, [(i, line) for (i, _t), line in zip(texts, left)], image.size) if engine else
                 measure(_photoless(image) if photo else image, left, "vertical" if vertical else "horizontal"))
        if engine and index_cells.may_be(left):
            for line in found:
                if index_cells.is_sign(line.text):
                    y0, x0, y1, x1 = line.page_box
                    line.sign = index_cells.sign_of(image, (x0 * width / 1000, y0 * height / 1000, x1 * width / 1000, y1 * height / 1000))
    for line in found:
        if line.page_box and not engine:
            x0, y0, x1, y1 = line.page_box
            line.page_box = tuple(round(v) for v in (1000 * y0 / height, 1000 * x0 / width, 1000 * y1 / height, 1000 * x1 / width))
        for name in ("x0", "x1", "y0", "y1", "size", "type"):
            setattr(line, name, round(float(getattr(line, name)), 6))
    if path:
        from .state import write_atomic
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(path, json.dumps({"key": key, "words": joined, "lines": [asdict(l) for l in found], "tables": tables, "photo": photo}, ensure_ascii=False))
        except OSError:
            pass
    return found, tables, photo


def line_spots(record, texts, lines, tables):
    """[(left, top, right, bottom) or None] of the lines as shares of the page: only where a line really stands."""
    where, spans = [None] * len(texts), {k for a, b, _t in tables for k in range(a, b)}
    placed = [line for line in lines if line.page_box and line.placed and line.index not in spans]
    long = {line.index: max(line.page_box[3] - line.page_box[1], 1.4 * (line.page_box[2] - line.page_box[0])) / max(0.5, _length(line.text)) for line in placed}
    usual = median(long.values()) if long else 0
    for line in placed:
        if engine_places(record) or 0.5 * usual < long[line.index] < 2 * usual:       # a line an AI read is only where its length fits
            y0, x0, y1, x1 = line.page_box
            where[line.index] = tuple(v / 1000 for v in (x0, y0, x1, y1))
    return where


def around_figures(record, texts, load_image, cache=None, words=()):
    """_measured() for a page with pictures, and record["_page_figures"] without those that are type after all.

    An AI gives no places: its lines are counted out over the printed lines. The pictures are covered first, so that every
    line printed beside them finds its own; what finds none was read inside a picture (record["_inside_figures"])."""
    from .page_figures import WHOLE, of_text
    found = _measured(record, texts, load_image, cache, words)
    where = line_spots(record, texts, *found[:2])
    figures = record["_page_figures"] = [f for f in record["_page_figures"] if not of_text(f, [(w, t) for w, (_i, t) in zip(where, texts)])]
    boxes = [f["box"] for f in figures if not f.get("keep")]
    if engine_places(record) or not boxes or [tuple(b) for b in boxes] == [WHOLE]:
        return found

    def bare(number):
        import numpy as np
        from PIL import Image
        with load_image(number) as image:
            gray = np.array(image.convert("L"))
        paper, (high, wide) = round(float(np.percentile(gray[::4, ::4], 75))), gray.shape
        for x0, y0, x1, y1 in boxes:
            gray[int(y0 * high):int(y1 * high) + 1, int(x0 * wide):int(x1 * wide) + 1] = paper
        return Image.fromarray(gray)
    read = {k for f in figures if not f.get("keep") for k in f.get("read", ())} - {k for a, b, _t in found[1] for k in range(a, b)}
    found = _measured(record, [(i, "" if k in read else t) for k, (i, t) in enumerate(texts)], bare, cache, words, tuple(map(tuple, boxes)))
    where, spans = line_spots(record, texts, *found[:2]), {k for a, b, _t in found[1] for k in range(a, b)}
    size = [letters(t) for _i, t in texts]
    lost = {k for k, w in enumerate(where) if w is None and k not in spans and k not in read and size[k]}
    if sum(size[k] for k in lost) <= 0.3 * sum(size) or len(texts) - len(lost) <= 3:           # else the lines were not told apart: all stay
        # A sentence, a numbered heading and the few words of a title page are never a label, wherever they were read.
        # Nor is a word of five Latin letters or more: the name of a compound stands under its formula.
        record["_inside_figures"] = {k for k in lost if not re.search("[,.，。!?]|[A-Za-z]{5}", texts[k][1]) and (
            size[k] <= 4 or not re.search("[가-힣]", texts[k][1]))} if sum(size) >= 60 else set()
    else:
        record["_inside_figures"] = set()
    record["_inside_figures"] |= _round_about([t for _i, t in texts], lost)
    tabled = {k for a, b, _t in found[1] for k in range(a, b)}
    for figure in figures:                               # a table or a chart shown as a picture: its cells and labels are not text of the page as well
        if figure.get("read") and not figure.get("keep") and figure in record["_page_figures"]:
            record["_inside_figures"].update(k for k in figure["read"] if k not in tabled)
    return found


MOUNTAINS = "壬子癸丑艮寅甲卯乙辰巽巳丙午丁未坤申庚酉辛戌乾亥戊己"    # the directions round a compass


def _round_about(lines, lost):
    """The lines read off the rim of a diagram: the directions of a compass, or one short label after another.

    A list in the text is also short lines: a run counts only when most of it has no printed place beside the pictures (lost)."""
    from itertools import groupby
    out = {k for k, line in enumerate(lines) if len(set(flat := "".join(line.split()))) >= 12 and all(c in MOUNTAINS for c in flat)}
    short = lambda k: k in out or (1 <= letters(lines[k]) <= 3 and not re.search("[가-힣,.，。!?()]", lines[k]))
    for yes, run in groupby(range(len(lines)), short):
        run = list(run)
        if yes and len(run) >= 6 and 2 * len(lost.intersection(run)) >= len(run):
            out.update(run)
    return out


def structure_records(records, load_image, *, cache=None, title="", keep=None, stop=lambda: False, progress=lambda _k, _n: None, editor=None):
    """Rewrite the output view of AI-read pages as paragraphs, headings and list entries with their roles.

    record["_page_structure"] = {"kind", "columns", "groups": [[role, columns, joins, letters]]}.
    ``editor``: takes {page: [line]} and the book's words, gives {page: (lines, kind, columns, groups)} (ai_editor).
    Returns {page: kind}; a page whose picture gives no clear answer is left as it was."""
    from .old_readings import as_read
    texts, pages, tables, photos = {}, {}, {}, {}
    chosen = [r for r in records if eligible(r)]
    words = words_of(t for r in chosen for _i, t in _texts(r) or ())
    if keep is not None:
        keep["words"] = words
    readings = [(record, lines) for record in chosen if (lines := _texts(record))]

    def look(item):
        if stop():
            return None
        try:
            return (around_figures if item[0].get("_page_figures") else _measured)(*item, load_image, cache, words)
        except Exception:                                # one odd picture never keeps the book from being written
            return None

    from concurrent.futures import ThreadPoolExecutor
    from .automatic_ocr import memory_status
    from .engine_pool import pages_at_once
    with ThreadPoolExecutor(min(4, pages_at_once(memory=memory_status()))) as pool:                # a page is looked at on its own
        for k, ((record, lines), found) in enumerate(zip(readings, pool.map(look, readings))):
            if stop():
                raise InterruptedError
            progress(k, len(readings))
            if found:
                number = record["pdf_page"]
                pages[number], tables[number], photos[number] = found
                texts[number] = lines
                if record.get("_page_figures"):
                    texts[number], pages[number], tables[number] = _without_figures(record, lines, *found[:2])
                if told := record.get("_line_parts"):
                    for line in pages[number]:
                        part = told.get(record["merged"]["regions"][texts[number][line.index][0]]["id"])
                        if part:
                            line.told, line.small = (part[0], part[2]), part[1]
    plans = plan({n: lines for n, lines in pages.items() if lines}, title, {r["pdf_page"] for r in chosen if r.get("mode") == "vertical"})
    from .garbled import garbled_pages
    noise = set(garbled_pages(chosen))
    for record in chosen:
        if found := plans.get(record["pdf_page"]):
            found[2][:] = _plain_titles(_told_titles(record, texts[record["pdf_page"]], found[2], words), record["pdf_page"] in noise)
    edited = {}
    if editor:
        # Pictures and tables need the page itself; a contents page measured line by line has its columns already.
        plain = [r for r in chosen if (n := r["pdf_page"]) in texts and not tables.get(n) and not _captions(pages[n], photos[n])
                 and (engine_columns(r) or plans.get(n, ("본문",))[0] == "본문")]
        edited = editor({r["pdf_page"]: [t for _i, t in texts[r["pdf_page"]]] for r in plain}, words)
    # A book of drugs: remarks in brackets below an entry are set small wherever they stand.
    drugs = sum(bool(page_entries.opens(g.text)) for found in plans.values() for g in found[2]) >= 2
    page_entries.agree({n: found[3] for n, found in edited.items()}, drugs)
    cut = {}
    for record in chosen:
        number = record["pdf_page"]
        if number in edited:
            lines, *plans[number] = edited[number]
            texts[number] = [(texts[number][k][0], piece) for k, piece in lines]
            grids = ()
        elif grids := tables.get(number):
            try:
                plans[number] = _around(plans.get(number), pages[number], grids, words)
            except Exception:                            # the page keeps its text without the tables' places
                plans.pop(number, None)
                continue
        elif number in pages and plans.get(number, ("본문",))[0] == "본문" and (labels := _captions(pages[number], photos[number])):
            plans[number] = "도판", 1, labels
        if found := plans.get(number):
            if not grids and found[0] == "본문":
                try:
                    lines = texts[number]
                    texts[number], found[2][:] = page_entries.split(lines, copy.deepcopy(found[2]), Group, drugs)
                    cut[number] = _came_from(lines, texts[number])
                except Exception:                        # the page keeps its groups as they were
                    pass
            kept = {k: record[k] for k in ("merged", "local_grades", "_local_grades") if k in record}
            if not grids and record.get("_lines_of_paragraphs"):
                found[2][:] = _parted_by_tables(record, texts[number], found[2], words)
            try:
                _rewrite(record, texts[number], *found, grids or ())
                if number in edited:
                    record["_page_structure"]["edited"] = True
            except Exception:                            # as it was read
                record.update(kept)
                record.pop("_page_structure", None)
                record.pop("_page_tables", None)
                plans.pop(number)
    for record in chosen:
        if record.get("_page_figures") and record["pdf_page"] in texts:
            _place_figures(record, texts.get(record["pdf_page"]), plans.get(record["pdf_page"]), edited.get(record["pdf_page"]), cut.get(record["pdf_page"]))
    for record in chosen:
        if not record.get("_page_structure"):
            as_read(record)
        elif record.pop("_lines_of_paragraphs", None):
            record.pop("_as_read", None)
            record.pop("_line_titles", None)
            record.pop("_line_parts", None)
    return {number: kind for number, (kind, _columns, _groups) in plans.items()}


_TITLE_ROLES = {"권제목", "장제목", "분류", "소제목", "약재명", "항목", "왼 제목", "작은 제목", "세부 제목"}


def _plain_titles(groups, noise=False):
    """What only looks like a heading, a scrap out of a drawing or a sentence set apart, is text."""
    from .pdf_outline import named, running_text
    for group in groups:
        if group.role in _TITLE_ROLES and not named(group.text) and (noise or running_text(group.text)):
            group.role = "본문"
    return groups


def _told_titles(record, texts, groups, words):
    """The headings an earlier reading named itself, where the page did not show them."""
    told = record.get("_line_titles")
    if not told:
        return groups
    level = [told.get(record["merged"]["regions"][i]["id"]) for i, _t in texts]
    out = []
    for group in groups:
        if group.role not in ("본문", "작은 본문", "큰 본문") or not any(level[line.index] for line in group.lines):
            out.append(group)
            continue
        runs = []
        for line in group.lines:
            if not runs or runs[-1][0] != level[line.index]:
                runs.append((level[line.index], []))
            runs[-1][1].append(line)
        for k, (depth, lines) in enumerate(runs):
            role = {1: "장제목", 2: "분류"}.get(depth, "소제목") if depth else group.role
            out.append(Group(role, lines, join_lines([l.text for l in lines], words), columns=group.columns, joins=group.joins and not k and not depth))
    return out


def _without_figures(record, texts, lines, tables):
    """The page's lines without those printed inside its pictures; the pictures get their place among the others."""
    from .page_figures import SCALE, set_aside, settle, take_out
    figures, where, spans = record["_page_figures"], line_spots(record, texts, lines, tables), {k for a, b, _t in tables for k in range(a, b)}
    inside, places = take_out(where, [text for _region, text in texts], figures, record.get("mode") == "vertical")
    if "_inside_figures" in record:
        inside = record.pop("_inside_figures")
        places = settle(where, [tuple(f["box"]) for f in figures], record.get("mode") == "vertical", inside)[1]
    inside |= {k for k, (_region, text) in enumerate(texts) if figures and k not in spans and SCALE.fullmatch(text.strip())}
    for figure, before in zip(figures, places):
        figure["after"] = before
    if not inside:
        return texts, lines, tables
    set_aside(record, [texts[k][0] for k in inside])
    kept = [k for k in range(len(texts)) if k not in inside]
    new = {k: i for i, k in enumerate(kept)}
    for figure in figures:
        figure["after"] = sum(k < figure["after"] for k in kept)
    out = []
    for line in lines:
        if line.index in new:
            line.index = new[line.index]
            out.append(line)
    return [texts[k] for k in kept], out, [(new[a], new[b - 1] + 1, dict(t, cells=[dict(c, pieces=[[new[i], p, q] for i, p, q in c["pieces"]]) for c in t["cells"]]))
                                                       for a, b, t in tables]


def _parted_by_tables(record, texts, groups, words):
    """No paragraph runs over a table that was read as one and stays between the lines."""
    tables = [i for i, r in enumerate(record["merged"]["regions"]) if r.get("kind") == "단순표" and r.get("table_rows")]
    out = []
    for group in groups:
        runs = {}
        for line in group.lines:
            runs.setdefault(sum(at < texts[line.index][0] for at in tables), []).append(line)
        if len(runs) < 2:
            out.append(group)
            continue
        for k, lines in enumerate(runs.values()):
            part = copy.copy(group)
            part.lines, part.text, part.joins = lines, join_lines([texts[line.index][1].strip() for line in lines], words), group.joins and not k
            out.append(part)
    return sorted(out, key=lambda g: sum(at < texts[g.lines[0].index][0] for at in tables)) if tables else out


def _came_from(lines, pieces):
    """[line each piece was cut from], for lines cut in place."""
    out, k, used = [], 0, 0
    for _region, text in pieces:
        out.append(k)
        used += len(text)
        if used >= len(lines[k][1]):
            k, used = k + 1, 0
    return out


def _place_figures(record, texts, plan, edited, cut=None):
    """figure["letters"]: how much of the page's running text stands before the picture (publication_figures.place)."""
    for figure in record["_page_figures"]:
        before = figure.pop("after", None)
        if plan is None:
            figure["letters"] = sum(letters(t) for k, (_i, t) in enumerate(texts) if k < before)
            continue
        origin = [k for k, _piece in edited[0]] if edited else range(len(texts))
        origin = [origin[k] for k in cut] if cut else origin
        figure["letters"] = sum(letters(texts[line.index][1]) for group in plan[2] if group.role != "쪽머리"
                                for line in group.lines if origin[line.index] < before)


def _beside(a, b):
    """Two printed lines next to each other on the page (page_box: top, left, bottom, right)."""
    if not a.page_box or not b.page_box:
        return False
    p, q = sorted((a.page_box, b.page_box), key=lambda box: box[1])
    return q[1] >= p[3] and min(p[2], q[2]) - max(p[0], q[0]) > 0.5 * min(p[2] - p[0], q[2] - q[0])


def _patches(image):
    """(which patches of the page are toned all over, the small picture): tones between paper and ink."""
    import numpy as np
    small = np.asarray(image.convert("L").resize((240, max(1, round(240 * image.size[1] / image.size[0])))), dtype="float32")
    paper = np.percentile(small, 90)
    rows, columns = small.shape[0] // 6, small.shape[1] // 6
    patches = small[:rows * 6, :columns * 6].reshape(rows, 6, columns, 6).transpose(0, 2, 1, 3).reshape(rows, columns, 36)
    toned = ((patches < paper - 25) & (patches > 30)).mean(axis=2)
    return toned > 0.9, small


def _photo(image):
    """The share of the page that photographs cover."""
    return float(_patches(image)[0].mean())


def _strokes(image, x, y, wide, high):
    """The share of thin dark strokes in these patches: much in text, little in a photograph."""
    import cv2
    import numpy as np
    step = 6 * image.size[0] / 240
    part = image.convert("L").crop(tuple(round(v * step) for v in (x, y, x + wide, y + high)))
    part = np.asarray(part.resize((25 * wide, 25 * high)))
    return float((cv2.morphologyEx(part, cv2.MORPH_BLACKHAT, np.ones((9, 9), np.uint8)) > 50).mean())


def _photoless(image):
    """The page without its photographs, whose shapes and edges would be taken for lines of text.

    Only a compact picture of many tones that stands inside the page goes: not a tinted box around text, nor the
    shadow along the edge of a scan."""
    import cv2
    import numpy as np
    toned, small = _patches(image)
    paper = np.percentile(small, 90)
    count, marks, stats, _centres = cv2.connectedComponentsWithStats(toned.astype("uint8"), connectivity=8)
    out = None
    for k in range(1, count):
        x, y, wide, high, area = stats[k]
        if area < 0.012 * toned.size or area < 0.6 * wide * high or min(x, y) < 1 or x + wide >= toned.shape[1] or y + high >= toned.shape[0]:
            continue
        own = marks == k
        tones = small[:toned.shape[0] * 6, :toned.shape[1] * 6][np.repeat(np.repeat(own, 6, 0), 6, 1)]
        ground = np.bincount(tones.astype(int), minlength=256)
        even = np.convolve(ground, np.ones(5), "same").max() / tones.size     # an even ground: a tinted box with text
        if even > 0.3 and _strokes(image, x, y, wide, high) > 0.09 or np.subtract(*np.percentile(tones, [75, 25])) < 8:
            continue
        out = np.zeros(small.shape, "uint8") if out is None else out
        part = np.repeat(np.repeat(own, 6, 0), 6, 1).astype("uint8")
        # up to its true edge, but not into a caption that stands off from it
        inner = small[:part.shape[0], :part.shape[1]] < paper - 8
        near = inner & (cv2.dilate(part, np.ones((13, 13), np.uint8)) > 0) | (part > 0)
        joined = cv2.connectedComponents(near.astype("uint8"), connectivity=4)[1]
        out[:part.shape[0], :part.shape[1]] |= np.isin(joined, np.unique(joined[part > 0])).astype("uint8")
    if out is None:
        return image
    gray = np.array(image.convert("L"))
    mask = cv2.dilate(cv2.resize(out, gray.shape[::-1], interpolation=cv2.INTER_NEAREST), np.ones((round(gray.shape[1] / 120) | 1,) * 2, np.uint8))
    gray[mask > 0] = round(float(np.percentile(gray[::4, ::4], 90)))
    from PIL import Image
    return Image.fromarray(gray)


def _captions(lines, photo):
    """A page of photographs with nothing but short labels. One paragraph each."""
    if photo >= 0.15 and 2 <= len(lines) <= 40 and all(2 <= len(l.flat) <= 40 and not STOP.search(l.text) for l in lines):
        return [Group("그림 설명", [line], line.text) for line in lines]
    return None


def _around(found, lines, tables, words):
    """The plan of a page with tables: nothing runs through a table, and the line above one is its title."""
    kind, columns, groups = found or ("본문", 1, [Group("본문", [line], line.text) for line in lines])
    starts = [first for first, _last, _table in tables]
    out = []
    for group in groups:
        run = []
        for line in group.lines:
            before = run[-1] if run else None
            beside = before and _beside(before, line)
            if before and (beside or any(before.index < s <= line.index for s in starts)):
                out.append((group, run))
                run = []
            run.append(line)
        out.append((group, run))
    whole = []
    for group, run in out:
        same = len(run) == len(group.lines)
        part = group if same else Group(group.role, run, join_lines([l.text for l in run], words), columns=group.columns, joins=group.joins and run[0] is group.lines[0])
        titled = len(run) == 1 and run[0].size < 1.3 and part.role != "출전" and any(s == run[0].index + 1 for s in starts)
        if len(run) == 1 and (titled or part.role in ("본문", "작은 본문", "큰 본문", "소제목")):
            text, last = run[0].text.strip(), run[0].index
            if re.fullmatch(r"[\[［【〔<〈《][^\]］】〕>〉》]{1,16}[\]］】〕>〉》]", text):
                part.role, part.joins = "소제목", False
            elif any(s == last + 1 for s in starts) and len(run[0].flat) <= 40 and not STOP.search(text):
                part.role, part.joins = "표 제목", False
            elif not same and len(run[0].flat) <= 24 and not STOP.search(text):
                part.role = "그림 설명"
        whole.append(part)
    return kind, columns, whole


def letters(text):
    """What stays the same through the spelling and punctuation rules of the document."""
    return sum(char.isalnum() for char in text)


def _rewrite(record, texts, kind, columns, groups, tables=()):
    regions = record["merged"]["regions"]
    indices = {i for i, _ in texts}
    order, notes, marks, where = [], [], [], {}
    vertical = record.get("mode") == "vertical"
    for k, group in enumerate(groups, 1):
        used = [texts[line.index] for line in group.lines]
        boxes = [line.page_box for line in group.lines if line.page_box]
        box = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else [0, 0, 1000, 1000]
        name = f"page-group-{k}"
        first = dict(regions[used[0][0]])
        first.update(id=name, kind="머리말" if group.role == "쪽머리" else "본문", bbox=box, title_text="", title_level=0, table_rows=[],
                     reading_direction="세로" if vertical else "가로",
                     paragraphs=[{**regions[used[0][0]]["paragraphs"][0], "continues_from_previous": False,
                                  "columns": [{**regions[used[0][0]]["paragraphs"][0]["columns"][0], "text": group.text}]}])
        order.append((used[0][0], first))
        spots = _spots("".join(text for _i, text in used), group.text)
        at = 0
        for i, text in used:                             # a line cut in two goes to both paragraphs, in the order of its text
            parts = where.setdefault(regions[i]["id"], [])
            parts.append((name, spots[at:at + len(text)] if spots else None, len(text)))
            at += len(text)
        if group.role != "쪽머리":
            notes.append([group.role, group.columns, group.joins, letters(group.text)])
            marks.append(used[0][0])
    grids = record["_page_tables"] = {}
    for k, (first, last, table) in enumerate(tables, 1):
        name, at = f"page-table-{k}", texts[first][0]
        rows = [[""] * len(table["widths"]) for _ in table["heights"]]
        table = grids[name] = {**table, "marks": []}
        for cell in table["cells"]:
            rows[cell["row"]][cell["column"]] = cell["text"]
            pieces = [texts[i][1][a:b] for i, a, b in cell["pieces"]]
            spots = _spots("".join(pieces), cell["text"])
            for grade in [g for key in ("local_grades",) for g in record.get(key) or ()]:
                before = 0
                for (i, a, b), piece in zip(cell["pieces"], pieces):
                    if grade.get("region_id") == regions[texts[i][0]]["id"] and grade["start"] < b and grade["end"] > a:
                        found = [p for p in (spots or ())[before + max(0, grade["start"] - a):before + min(b, grade["end"]) - a] if p is not None]
                        if found:
                            table["marks"].append([cell["row"], cell["column"], found[0], found[-1] + 1, grade["grade"]])
                    before += len(piece)
        for i in range(first, last):
            where[regions[texts[i][0]]["id"]] = [(name, None, 0)]
        base = regions[at]
        spot = next((j for j, (start, _region) in enumerate(order) if start > at), len(order))
        order.insert(spot, (at, dict(base, id=name, kind="단순표", bbox=[0, 0, 1000, 1000], title_text="", title_level=0, reading_direction="가로",
                               paragraphs=[], table_rows=[{"cells": row} for row in rows])))
        place = next((j for j, mark in enumerate(marks) if mark > at), len(marks))
        notes.insert(place, ["표", 1, False, 0])
        marks.insert(place, at)
    if not tables and record.get("_lines_of_paragraphs"):
        kept = [i for i, region in enumerate(regions) if i not in indices and region.get("kind") == "단순표" and region.get("table_rows")]
        for at in kept:                                      # the text before and after it is set on its own (runs_of)
            place = next((j for j, mark in enumerate(marks) if mark > at), len(marks))
            notes.insert(place, ["표", 1, False, 0])
            marks.insert(place, at)
        record["_tables_between"] = bool(kept)
    # The paragraphs stand in the order of the plan, as their notes do (columns read across are put one below the
    # other); pictures keep the place they had among the lines.
    merged, k = [], 0
    for i, region in enumerate(regions):
        if i in indices:
            continue
        while k < len(order) and order[k][0] < i:
            merged.append(order[k][1])
            k += 1
        merged.append(region)
    merged.extend(region for _i, region in order[k:])
    record["merged"] = {**record["merged"], "regions": merged}
    for name in ("local_grades", "_local_grades"):
        if record.get(name):
            record[name] = [moved for grade in record[name] if (moved := _moved(grade, where))]
    for item in record["merged"].get("uncertain") or ():
        if item.get("region_id") in where:
            item["region_id"] = where[item["region_id"]][0][0]
    record["_page_structure"] = {"kind": kind, "columns": columns, "groups": notes}


def _moved(grade, where):
    if grade.get("region_id") not in where:
        return grade
    first = 0
    for name, spots, length in where[grade["region_id"]]:
        found = [p for p in (spots or ())[max(0, grade["start"] - first):max(0, grade["end"] - first)] if p is not None]
        if found:
            return {**grade, "region_id": name, "start": found[0], "end": found[-1] + 1}
        first += length
    return None


def _spots(before, after):
    """For each character of the printed lines its place in the paragraph made of them (None: a leader's dots, a space)."""
    out, at = [], 0
    for char in before:
        if char.isalnum():
            while at < len(after) and not after[at].isalnum():
                at += 1
            if at == len(after) or after[at] != char:
                return None
        elif at == len(after) or after[at] != char:
            k = at + 1 if at < len(after) and after[at].isspace() else at
            if char.isspace() or k >= len(after) or after[k] != char:
                out.append(None)
                continue
            at = k
        out.append(at)
        at += 1
    return out
