"""Bookmarks of the searchable PDF: the book's own, else its headings as read, else its pages.

The headings are those the last HWPX was built with, where the page still reads the same (an AI may have
told them apart); of other pages they are found here, on this computer alone."""
from __future__ import annotations

import hashlib
import json
import re

NAME = "pdf-outline.json"
VERSION = 1
LEVELS = {"책 제목": 1, "권제목": 2, "장제목": 3, "부록 제목": 3, "서목 제목": 3, "색인 제목": 3, "명단 제목": 3, "판권 제목": 3, "차례 제목": 3,
          "분류": 4, "부록 소제목": 4, "소제목": 5, "약재명": 5, "항목": 5, "작은 제목": 6, "세부 제목": 7}
LISTS = {"목차": "차례", "차례": "차례", "색인": "색인"}
LONGEST = 60
SPAN = 10                                  # pages under one bookmark where the book gives no headings
_WORD = re.compile(r"[가-힣㐀-鿿豈-﫿]|[A-Za-z]{2}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\ufeff]|[\ud800-\udfff]")


def _name(text):
    return " ".join(_CONTROL.sub(" ", text or "").split())


def _tidy(title):
    """序 說, set wide, is 序說."""
    title = _EDGE.sub("", _name(title))
    words = title.split()
    return "".join(words) if len(words) > 1 and not _NAMED.match(title) and all(len(w) == 1 for w in words) else title


def _title(text):
    """A heading fit for a bookmark, or ""."""
    from .garbled import _STRAY
    name = _name(text).lstrip("■□●○◆◇▶▷◎★☆※•·* ")
    if not _WORD.search(name) or len(re.findall(r"[\\<>~^@|_{}=#$]", name)) > 1 or len(_STRAY.findall(name)) > max(2, len(name) / 8):
        return ""
    return name if len(name) <= LONGEST else name[:LONGEST - 1].rstrip() + "…"


def _region_text(region):
    return "".join(c.get("text") or "" for p in region.get("paragraphs") or () for c in p.get("columns") or ()) or region.get("title_text") or ""


def fingerprints(records):
    """{page: digest of its text as read}"""
    return {r["pdf_page"]: hashlib.sha256("".join(c for region in (r.get("merged") or {}).get("regions") or ()
            for c in _region_text(region) if c.isalnum()).encode("utf-8", "replace")).hexdigest()[:24] for r in records}


def headings(record):
    """[[level, title]] of a page as the document sets it."""
    out = []
    structure = record.get("_page_structure")
    regions = (record.get("merged") or {}).get("regions") or ()
    if structure:
        groups = [r for r in regions if str(r.get("id", "")).startswith(("page-group-", "page-table-")) and r.get("kind") != "머리말"]
        for region, (role, *_rest) in zip(groups, structure["groups"]):
            if role in LEVELS and (title := _title(_region_text(region))):
                out.append([LEVELS[role], title])
        if structure.get("kind") in LISTS:                   # the list, not its entries
            out = [h for h in out if h[0] == 3][:1] or [[3, LISTS[structure["kind"]]]]
        return out
    for region in regions:
        if region.get("kind") == "제목" and (title := _title(region.get("title_text") or _region_text(region))):
            out.append([{1: 3, 2: 4, 3: 5}.get(region.get("title_level") or 2, 5), title])
    return out


def keep(folder, prints, records):
    """Remember the headings of the pages of a document."""
    from .state import write_atomic
    pages = _saved(folder)
    pages.update({str(r["pdf_page"]): {"text": prints.get(r["pdf_page"]), "heads": headings(r)} for r in records})
    try:
        write_atomic(folder / NAME, json.dumps({"version": VERSION, "pages": pages}, ensure_ascii=False))
    except OSError:
        pass


def _saved(folder):
    try:
        saved = json.loads((folder / NAME).read_text(encoding="utf-8"))
        return dict(saved["pages"]) if saved["version"] == VERSION else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _found(records, doc, load_image, cache, title, stop):
    """{page: headings} of pages no document was built from."""
    from copy import deepcopy
    from .page_structure import eligible, structure_records
    from .schema import PageReading
    copies = deepcopy(records)
    known = [r for r in copies if eligible(r)]
    if known:
        try:
            structure_records(known, load_image, cache=cache, title=title, stop=stop)
        except InterruptedError:
            raise
        except Exception:                                    # the PDF never fails for want of a heading
            known = []
    others = [r for r in copies if not r.get("_page_structure")]
    if others and not stop():
        from .adaptive_layout import analyze_records
        try:
            for record in others:
                record["merged"] = PageReading.model_validate(record["merged"]).model_dump()
            analyze_records(others, doc, stop=stop)
        except Exception:
            pass
    return {r["pdf_page"]: headings(r) for r in copies}


def spans(total, size=SPAN):
    size = 1 if total <= 2 * size else size
    return [(f"{a}쪽" if size == 1 or a == total else f"{a}–{min(total, a + size - 1)}쪽", a) for a in range(1, total + 1, size)]


# ---- what a heading is, by its name ---------------------------------------------------------------------------------------

BOOK, LIST, FRONT, VOLUME, CHAPTER, SECTION, GROUP, ITEM, PAGE = "책", "목차·색인", "앞뒤", "권", "장", "절", "분류", "항목", "쪽"
# colour and weight: a glance tells the volumes from the chapters and the sections
LOOKS = {BOOK: ((0, 0, 0), True), LIST: ((0, 0, 0), True), FRONT: ((0, 0, 0), True), VOLUME: ((.93, .45, 0), True),
         CHAPTER: ((.85, 0, 0), True), SECTION: ((0, 0, .9), True), GROUP: ((.25, .25, .25), False), ITEM: ((.25, .25, .25), False), PAGE: ((.25, .25, .25), False)}
_DIGITS = "0-9〇○零一二三四五六七八九十百廿卅壹貳參肆伍陸柒捌玖拾"
_UNITS = {"部": (0, VOLUME), "부": (0, VOLUME), "卷": (1, VOLUME), "권": (1, VOLUME), "編": (2, VOLUME), "编": (2, VOLUME), "편": (2, VOLUME), "篇": (2, VOLUME),
          "章": (3, CHAPTER), "장": (3, CHAPTER), "節": (4, SECTION), "节": (4, SECTION), "절": (4, SECTION)}
_KOREAN_DIGITS = dict(zip("일이삼사오육칠팔구", range(1, 10)))
_NAMED = re.compile(rf"[第제]\s*([{_DIGITS}]{{1,5}}|[일이삼사오육칠팔구십]{{1,3}})\s*(?:([부권편장절])(?=$|[\s.:·,(（「『\-–—])|([{''.join(u for u in _UNITS if not '가' <= u <= '힣')}])(?![{''.join(_UNITS)}](?:$|[\s.,。、]|[가-힣])))")
_BARE = re.compile(r"(\d{1,3})\s*([부편장절])(?=[\s.:])\s*[.:]?\s*(?=\S)")       # 1장 산의 모양
_LATIN = re.compile(r"(volume|part|book|chapter|section)\s+(\d{1,3}|[IVXLC]{1,6})\b[\s.:]*", re.I)
_LATINS = {"volume": (1, VOLUME), "part": (0, VOLUME), "book": (1, VOLUME), "chapter": (3, CHAPTER), "section": (4, SECTION)}
_VOLUME = re.compile(rf"[卷권]\s*(?:[之지]\s*)?([{_DIGITS}]{{1,4}}|[上中下])(?=$|[\s.:·,(（「『])|([上中下])[卷편篇](?=$|[\s.:·,(（])|([상중하])\s*[권편]$")
_PARTICLE = re.compile(r"(?:에서|에게|으로|이라|이란|에|의|은|는|이|가|을|를|과|와|도|로|만|부터|까지|처럼)(?:는|도|만|의|부터|고)?(?=$|[\s,.)])")
_MENTION = re.compile(rf"(?:참조|참고|參照|參考|이하|이상|앞|뒤|제\s*[{_DIGITS}]+\s*[호조항쪽]|제\s*[{_DIGITS}]+\s*[장절편권부](?:에|의|은|는|을|를|과|와|이)|중에서?|끝)(?=$|[\s,.)]|[가-힣])")
_NUMBERED = re.compile(rf"[(（〔]?(?:第|제)?\s*(?:[{_DIGITS}]{{1,3}}|[①-⑳❶-❿㉠-㉻]|[가-하])\s*(?:[.,、·・)）〕:]|(?<=[①-⑳❶-❿㉠-㉻])|\s)\s*(?=\S)")
_SENTENCE = re.compile(r"[가-힣][,，]$|(?:다|고|며|면|서|요|니|라|를|을|는|은|에|의|로)\s*[.。]$|.{16,}(?:다|고|며|면서|니|를|을|는|은|에|의)$|[。?!]$|.[.。]\s*\S.*[.。]")
_LEADER = re.compile(r"\s*[.·・…․‥:;,\-_―—–\s]{3,}|\s*…+")
_BACK = re.compile(r"(?:부록|附錄|附录|참고\s*문헌|參考文獻|参考文献|발문|跋文?|후기|後記|맺음말|맺는\s*말|판권|版權|간기|정오표|正誤表|編後記|편집\s*후기|圖書案內|도서\s*안내)")
_FRONT = re.compile(r"(?:서문|序文|自序|序言|序說|서설|序|머리말|머리글|책머리에|들어가는\s*말|凡例|범례|일러두기|추천사|推薦辭|발간사|간행사|前言|解題|해제|차례)")
_FRONT_WORDS = re.compile(r"(?:펴내면서|펴내며|내면서|책을\s*내며)$")
_INDEX = re.compile(r"(?:.{0,12}(?:색\s*인|索\s*引|찾아\s*보기|인덱스)|(?:[a-z]+\s+){0,3}index(?:\s+of\s+.{2,30})?)(?:\s*[(（\[].{1,14}[)）\]])?", re.I)
_FIGURES = r"(?:표|그림|도표|사진|삽화|도판|지도|圖版|圖|表|삽도)"
_LIST_NAME = re.compile(rf"(?:(?:내용|세부|상세|전체|본문|주요|간략|총|각|{_FIGURES}\s*(?:및|·|,)?\s*)*\s*(?:차\s*례|목\s*[차록]|目\s*[次錄録录])|table\s+of\s+contents|list\s+of\s+(?:tables|figures))(?:\s*[(（\[].{{1,10}}[)）\]])?", re.I)
_CONTENTS_LINE = re.compile(r"\W*(?:目\s*[次錄録录]|목\s*차|차\s*례)")
_WIDE = {0xFF10 + k: str(k) for k in range(10)}
_EDGE = re.compile(r"^[\s\-–—―~·・.…]+|[\s\-–—―~·・.…:;]+$")
_CHINESE = "㐀-鿿豈-﫿"


def number(text):
    """第十二 → 12, 一〇六 → 106; None when it is no number."""
    text = re.sub(r"\s", "", text or "").replace("廿", "二十").replace("卅", "三十")
    if re.fullmatch("[IVXLC]+", text):
        values = [dict(I=1, V=5, X=10, L=50, C=100)[c] for c in text]
        return sum(-v if v < max(values[k:]) else v for k, v in enumerate(values))
    if text.isdigit():
        return int(text)
    values = {**dict(zip("〇一二三四五六七八九", range(10))), "○": 0, "零": 0, **dict(zip("壹貳參肆伍陸柒捌玖", range(1, 10))), **_KOREAN_DIGITS}
    if not text or any(c not in values and c not in "十拾십百" for c in text):
        return {"上": 1, "中": 2, "下": 3, "상": 1, "중": 2, "하": 3}.get(text)
    if not re.search("[十拾십百]", text):
        return int("".join(str(values[c]) for c in text))
    total = here = 0
    for c in text:
        if c in "十拾십百":
            total, here = total + (here or 1) * (100 if c == "百" else 10), 0
        else:
            here = values[c]
    return total + here


def named(title):
    """(rank, kind, number, unit, the rest of the title) of 第三章 …, 제2절 …, 卷之一 …; None of another title."""
    text = _EDGE.sub("", title)
    match = _NAMED.match(text)
    if match:
        rest, unit = text[match.end():], match[2] or match[3]
        if _PARTICLE.match(rest) or _MENTION.match(rest.lstrip()) or (value := number(match[1])) is None:
            return None
        return *_UNITS[unit], value, unit, rest.strip(" .:·,-–—―")
    match = _BARE.match(text)
    if match and not _MENTION.match(text[match.end():]):
        return *_UNITS[match[2]], int(match[1]), match[2], text[match.end():].strip(" .:·,-–—―")
    match = _LATIN.match(text)
    if match and (value := number(match[2].upper())) is not None and (not text[match.end():] or text[match.end()].isupper() or not text[match.end()].isascii()):
        return *_LATINS[match[1].lower()], value, "", text[match.end():].strip(" .:·,-–—―")
    match = _VOLUME.match(text)
    if match and (value := number(match[1] or match[2] or match[3])) is not None:
        return 1, VOLUME, value, "권", text[match.end():].strip(" .:·,-–—―")
    return None


def _split(line, anywhere=False):
    """第三卷 …第一章 … on one line are two headings."""
    starts = [m.start() for m in _NAMED.finditer(line)]
    starts = [k for k in starts if k == 0 or not _PARTICLE.match(line[_NAMED.match(line, k).end():])]
    if not starts or starts[0] > 3 and not anywhere:
        return [line]
    if starts[0] <= 3:
        starts[0] = 0
    else:
        starts.insert(0, 0)
    return [line[a:b].strip() for a, b in zip(starts, [*starts[1:], len(line)])]


def _lines(record):
    """The lines of a page as read, each region apart."""
    return [[_name(c.get("text")).translate(_WIDE) for p in region.get("paragraphs") or () for c in p.get("columns") or ()]
            for region in (record.get("merged") or {}).get("regions") or () if region.get("kind") != "머리말"]


def _flat(text):
    return re.sub(r"[\W_]", "", text or "")


def _cut(title, names):
    """The title without the text that ran on behind it; the contents tell where it ends."""
    name = named(title)
    if not name or not names:
        return title
    listed = max((n[4] for n in names if n[1:3] == name[1:3] and len(_flat(n[4])) >= 2 and _flat(name[4]).startswith(_flat(n[4]))
                  and len(_flat(name[4])) > len(_flat(n[4])) + 10), key=len, default="")
    if not listed:
        return title
    rest, left = title.index(name[4]), len(_flat(listed))
    for k in range(rest, len(title)):
        left -= bool(_flat(title[k]))
        if not left:
            return title[:k + 1]
    return title


def scan(record, names=()):
    """[(title, how far down the text)] of the lines with the name of a volume, a chapter or a section.

    ``names``: named() of the entries in the contents of the book."""
    regions = _lines(record)
    lengths = sorted(len(_flat(t)) for r in regions for t in r)
    full = lengths[int(len(lengths) * .8)] if lengths else 0
    every = [(line, k, len(lines)) for lines in regions for k, line in enumerate(lines)]
    out, before = [], 0
    for at, (line, k, many) in enumerate(every):
        size = len(_flat(line))
        parts = _split(line)
        for part in parts:
            whole, part = part, _cut(part, names)
            found = named(part)
            if found and (whole != part or len(part) <= 45 and not _SENTENCE.search(part) and not _LEADER.search(part) and (
                    many == 1 or size < .8 * full or len(lengths) < 4) and (found[4] or many == 1 or k == 0)):
                title = _EDGE.sub("", part)
                after = every[at + 1][0] if at + 1 < len(every) and part is parts[-1] or whole == parts[-1] and at + 1 < len(every) else ""
                if whole == part and (not found[4] or re.search(r"[가-힣](?:과|와|의)$|\s및$", title)) and _WORD.search(after) and (
                        1 < len(_flat(after)) <= min(24, max(12, .8 * full)) and not named(after) and not _SENTENCE.search(after) and not _NUMBERED.match(after)):
                    title = f"{title} {_EDGE.sub('', after)}"
                out.append((title, before))
        before += size
    return out


# ---- the contents and the index of the book -------------------------------------------------------------------------------

def _entry(line):
    """[(title, printed page or None)] of a line of the contents."""
    out = []
    for part in _split(line, True):
        tail = re.search(rf"[\s.·…:]*([{_DIGITS}]+(?:\s*[{_DIGITS}])*)\s*(?:[-–—―~～]\s*[{_DIGITS}\s]+)?\s*[쪽面]?\s*$", part)
        first = _LEADER.search(part)
        title = part[:first.start()] if first else part[:tail.start()] if tail else part
        out.append((_EDGE.sub("", title), number(tail[1]) if tail else None))
    return out


def _is_contents(title):
    from .book_front import CONTENTS
    return bool(CONTENTS.fullmatch(re.sub(r"\s", "", title)) or _LIST_NAME.fullmatch(title.strip()))


def lists(records, heads):
    """({page: [name of the contents or index that begins there]}, the pages the contents fill, [(title, printed page)] of them)."""
    starts, filled, rows = {}, set(), []
    pages = {r["pdf_page"]: r for r in records}
    last, with_numbers, indexes = max(pages, default=0), False, []
    marks = {n: sum(1 for region in _lines(r) for t in region for part in _split(t, True) if named(part)) for n, r in pages.items()}
    for page in sorted(pages):
        lines = [t for region in _lines(pages[page]) for t in region if t]
        texts = [_tidy(title) for _level, title in heads.get(page) or ()] + lines
        plain = [_EDGE.sub("", t) for t in texts if len(_flat(t)) <= 24]
        count = marks[page]
        dotted = sum(1 for t in lines if re.search(rf"(?:[.·…․‥]\s*){{3,}}[\s{_DIGITS}–—―-]*$", t))
        ended = sum(1 for t in lines if re.search(rf"[^\d\s.,]\s*(?:[.·…․‥]\s*)*\s*(?:\d{{1,4}}|(?<=[\s.·…])[{_DIGITS}]{{1,5}})\s*[쪽面]?$", t) and _WORD.search(t))
        listed = max(dotted, ended)
        prose = sum(1 for t in lines if len(_flat(t)) >= 16 and not _LEADER.search(t) and not re.search(rf"[{_DIGITS}]{{2,}}|[{_DIGITS}]\s*$", t)
                    and not any(named(part) for part in _split(t, True)))
        early = page <= max(30, last * .15)
        contents = next((t for t in plain if _is_contents(t)), None)
        goes_on = page - 1 in filled
        if contents and not goes_on and count + listed < 2 and prose > 8 and not any(_is_contents(t) for _l, t in heads.get(page) or ()):
            contents = None                                  # the word alone, in a page of text
        if contents and not goes_on and count + listed < 2 and prose > 3 and not any(_is_contents(_EDGE.sub("", t)) for t in lines):
            contents = None                                  # an edit called it the contents; its text says otherwise
        if not contents and max(count, marks.get(page + 1, 0)) >= 4 and early:
            contents = next((t for t in lines if _CONTENTS_LINE.match(t)), None)       # the first entry ran on behind the title
            contents = contents and "목차"
        more = goes_on and (listed >= 2 and listed > prose or count >= 2 and not prose and not with_numbers or count >= 5 and prose <= 2)
        if contents or more or count >= 5 and early and listed >= 3 and prose <= 2:
            other = contents and re.match(rf"\s*{_FIGURES}", contents)
            if not goes_on or other:
                starts.setdefault(page, []).append(contents if other else "목차")
            filled.add(page)
            with_numbers = with_numbers and goes_on or listed >= 2
            begun = goes_on or not any(_CONTENTS_LINE.match(t) for t in lines)
            for t in lines:
                begun = begun or bool(_CONTENTS_LINE.match(t))
                if begun:
                    rows.extend(e for e in _entry(t) if e[0])
            continue
        if page > last / 3 or len(pages) < 12:
            for index in dict.fromkeys(t for t in plain if _INDEX.fullmatch(t)):
                if not _same_index(index, indexes):          # its name stands again at the head of every page
                    starts.setdefault(page, []).append(index)
                    indexes.append(index)
    return starts, filled, rows


def _same_index(name, others):
    """Is this index one of the others, or only the word for it where one has begun?"""
    word = lambda t: "찾아" if "찾아" in t else "색인"
    of = lambda t: re.sub(r"\d|\W|색인|索引|찾아보기|인덱스|index", "", re.sub(r"\s", "", t), flags=re.I)
    return bool(others) and (not of(name) and word(name) in map(word, others) or bool(of(name)) and any(_alike(of(name), of(o)) >= .7 for o in others))


def _alike(a, b):
    from difflib import SequenceMatcher
    a, b = _flat(a), _flat(b)
    return SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0


def _from_contents(rows, found, total, texts):
    """[(title, page)] of the volumes, chapters and sections in the contents that no page gave.

    The printed number of a page says where; only where enough of the others agree on it, and the text there does not differ."""
    from statistics import median
    known = [(named(t), p) for t, p in found]
    known = [(n, p) for n, p in known if n]
    entries_ = [(title, printed, name) for title, printed in rows if printed and (name := named(title)) and name[4]]
    alike = lambda name: [p for n, p in known if n[1] == name[1] and _alike(n[4], name[4]) >= .75]
    offsets = [min((p - printed for p in same), key=abs) for _t, printed, name in entries_ if (same := alike(name))]
    if len(offsets) < 3:
        return []
    shift = round(median(offsets))
    if sum(abs(o - shift) <= 1 for o in offsets) < .7 * len(offsets):
        return []
    out = []
    for title, printed, name in entries_:
        due = printed + shift
        if not 1 <= due <= total or any(abs(p - due) <= 2 for p in alike(name)):
            continue
        lead = _flat(title)[:len(_flat(title)) - len(_flat(name[4]))]
        near = [p for p in (due, due + 1, due - 1) if _flat(name[4]) in texts.get(p, "") or lead in texts.get(p, "")]
        if near and not any(n[1] == name[1] and p == near[0] for n, p in known):
            out.append((title, near[0]))
    return out


# ---- the tree -------------------------------------------------------------------------------------------------------------

def _worth(title, level):
    """Is this heading below the sections one to jump to, not a sentence or a scrap of a picture?"""
    letters = _flat(title)
    if level >= 6 or not 2 <= len(letters) or len(title) > 40 or _SENTENCE.search(title) or re.match(r"[「『〈《\"'(]", title):
        return False
    if re.match(r"\W*\d{3,}", title) or re.search(r"[^\d.,\s]\s*\d{2,}\W*$", title) and level != 4:      # a running head with its page
        return False
    if re.fullmatch(r"[\W_ivxlcIVXLC\d]+", title) or re.fullmatch(r"\W*(?:끝|終|完)\W*", title):
        return False
    return not re.search(r"(?:\S\s){3,}\S(?:\s|$)", title)        # single letters set apart: the labels of a picture


def rows_of(heads, total, records=()):
    """[[depth, title, page, kind]]. ``heads``: {page: [[level, title]]} as the document sets them."""
    pages = {r["pdf_page"]: r for r in records}
    starts, filled, contents = lists(records, heads) if pages else ({}, set(), [])
    names = [n for t, _p in contents if (n := named(t))]
    texts = {n: _flat("".join(t for region in _lines(r) for t in region)) for n, r in pages.items()}
    found = {}
    for page in sorted(set(heads) | set(pages)):
        if page in filled:
            continue
        text, here = texts.get(page, ""), []
        for level, title in heads.get(page) or ():
            parts = _split(title)
            for part in (_cut(p, names) for p in parts):
                at = text.find(_flat(part)[:12])
                here.append((at if at >= 0 else 1e9 if here else -1, level, part))
        listed = [_flat(t) for _a, _l, t in here]
        for title, at in scan(pages[page], names) if page in pages else ():
            flat = _flat(title)
            if not any(flat.startswith(x) or x.startswith(flat) for x in listed if named(title) and len(x) > 2):
                here.append((at, 3, title))
        order, reached = [], -1
        for at, level, title in here:                        # one not found in the text stays behind the one before it
            reached = at if at not in (1e9, -1) else reached
            order.append((reached, level, title))
        ordered = [[level, title] for _at, level, title in sorted(order, key=lambda h: h[0])]
        for k in range(len(ordered) - 1, 0, -1):             # 제1장 and its name, read as two headings
            (level, title), (under, rest) = ordered[k - 1], ordered[k]
            name = named(title)
            if name and not name[4] and under <= 4 and not named(rest) and not _NUMBERED.match(rest) and len(title) + len(rest) < LONGEST:
                ordered[k - 1:k + 1] = [[level, f"{title} {rest}"]]
        for k in range(len(ordered) - 1, 0, -1):             # and found once more on its line
            if _flat(ordered[k][1]) and _flat(ordered[k][1]) in _flat(ordered[k - 1][1]) and named(ordered[k - 1][1]) and not named(ordered[k][1]):
                del ordered[k]
        found[page] = ordered
    first = min((p for p in found if any(named(t) for _l, t in found[p])), default=0)       # 0: a book without numbers has no front part to tell
    for title, page in _from_contents(contents, [(t, p) for p in found for _l, t in found[p]], total, texts):
        found.setdefault(page, []).insert(0, [3, title])
    flat_rows, last = [], {}
    for page in sorted(set(found) | set(starts)):
        flat_rows.extend((-1, LIST, name, page) for name in starts.get(page, ()))
        for level, title in found.get(page) or ():
            title = _tidy(title)
            if len(title) > 40 and (short := re.match(r"(.{2,24}?)\s*[(（]", title)):      # a title with a long remark
                title = short[1]
            name = named(title)
            if _is_contents(title):
                if not pages:                                # no text to look at: the headings are all there is
                    if last.get("list", (-9,))[0] < page - 1:
                        flat_rows.append((-1, LIST, title, page))
                    last["list"] = page,
                elif page not in starts and not any(p in filled for p in (page - 1, page)) and _flat(title) in texts.get(page, ""):
                    flat_rows.append((-1, LIST, title, page))
                continue
            if _INDEX.fullmatch(title):
                if not _same_index(title, [r[2] for r in flat_rows if r[1] == LIST and _INDEX.fullmatch(r[2])]):
                    flat_rows.append((-1, LIST, title, page))
                continue
            if name:
                rank, kind = name[:2]
                title = _cut(title, names)
            elif _BACK.search(title) and len(_flat(title)) <= 14 and level <= 5:
                rank, kind = -1, FRONT
            elif level == 1:
                rank, kind = -1, BOOK
            elif level == 2:
                rank, kind = 1, VOLUME
            elif level == 3:
                rank, kind = (1, FRONT) if page < first or _FRONT.fullmatch(title) or _FRONT_WORDS.search(title) else (3, CHAPTER)
            elif _worth(title, level):
                rank, kind = (5, GROUP) if level == 4 else (6, ITEM)
            else:
                continue
            if kind in (GROUP, ITEM) and page < first and level > 4:
                continue
            key = kind, _flat(title)
            if name and flat_rows:                           # the name at the head of every page of a chapter is one chapter
                before = next((r for r in reversed(flat_rows) if r[0] <= rank), None)
                if before and before[0] == rank and named(before[2]) and named(before[2])[2:4] == name[2:4] and (
                        _alike(before[2], title) >= .7 or not name[4]):
                    continue
            before, since = last.get(key, (-9, 0))
            last[key] = page, len(flat_rows)
            if page - before <= 2 and not any(r[0] < rank for r in flat_rows[since + 1:]):      # printed again at the head of the next page
                last[key] = page, since
                continue
            flat_rows.append((rank, kind, title, page))
    books = [k for k, r in enumerate(flat_rows) if r[1] == BOOK]
    if books:                                                # the book opens where its first volume does, not on the title page
        main = max((k for k in books if flat_rows[k][3] <= first), default=books[0]) if first else books[0]
        kept = [r for k, r in enumerate(flat_rows) if k == main or r[1] != BOOK or _alike(r[2], flat_rows[main][2]) < .7]
        flat_rows = [(1, FRONT, *r[2:]) if r[1] == BOOK and r is not flat_rows[main] else r for r in kept]
    plain = [k for k, r in enumerate(flat_rows) if r[1] == ITEM and not _NUMBERED.match(r[2])]
    count = sum(r[1] in (VOLUME, CHAPTER, SECTION) and named(r[2]) is not None for r in flat_rows)
    if count >= 3 and len(plain) < max(20, 2 * count):       # a book of chapters; one of many entries (drugs, recipes) keeps them
        flat_rows = [r for k, r in enumerate(flat_rows) if k not in set(plain)]
    out, stack = [], []
    for k, (rank, kind, title, page) in enumerate(flat_rows):
        while stack and stack[-1] >= rank:
            stack.pop()
        out.append([len(stack) + 1, title, page, kind])
        after = next((r[1] for r in flat_rows[k + 1:] if r[1] != FRONT), None)
        if kind not in (LIST, FRONT) and not (kind == BOOK and after == LIST):      # a preface has nothing below it
            stack.append(rank)
    return out


def entries(heads, total, records=()):
    """[[depth, title, page, kind]] for the PDF; the pages themselves where the book gives too few headings."""
    out = rows_of(heads, total, records)
    if len([r for r in out if r[3] != LIST]) >= max(2, total / 30) or total == 1 and out:
        return out
    pages = [[1, name, page, PAGE] for name, page in spans(total)]     # a book without headings still opens at any place
    return [*out, [1, "쪽 바로 가기", 1, PAGE], *([2, *row[1:]] for row in pages)] if out else pages


# ---- names and looks ------------------------------------------------------------------------------------------------------

def korean(records):
    """Is the book written in Korean (with or without Chinese characters)?"""
    text = "".join(t for r in records for region in _lines(r) for t in region)
    return len(re.findall("[가-힣]", text)) > .08 * max(1, len(_WORD.findall(text)))


def in_hangul(title):
    """第二卷 靑山經 → 제2권 청산경, for a Korean reader."""
    try:
        import hanja
    except ImportError:
        return title
    name = named(title)
    text = _EDGE.sub("", title)
    match = _NAMED.match(text) if name else None
    if match:
        unit = hanja.translate(match[2] or match[3], "substitution").replace("节", "절").replace("编", "편")
        text = f"제{name[2]}{unit} {name[4]}".strip()
    elif name and (volume := _VOLUME.match(text)) and volume[1] and volume[1] not in "上中下":
        text = f"제{name[2]}권 {name[4]}".strip()
    elif not name:
        text = re.sub(rf"^(?:第|제)\s*([{_DIGITS}]{{1,3}})(?=[{_CHINESE}])(?![{_DIGITS}])", lambda m: f"제{number(m[1])}" if number(m[1]) else m[0], text)
        lead = re.match(rf"([(（]?)(第|제)?\s*([{_DIGITS}]{{1,3}})(?=\s*[.,、·・)）]|\s)\s*[,、·・]?", text)
        if lead and (value := number(lead[3])) is not None and re.search("[一二三四五六七八九十]", lead[3]):
            text = f"{lead[1]}{'제' if lead[2] else ''}{value}" + ("" if lead[2] or text[lead.end():lead.end() + 1] in ".)）" else ".") + " " * (
                text[lead.end():lead.end() + 1] not in " .)）") + text[lead.end():]
    text = re.sub(f"(?<=[{_CHINESE}])六(?=[{_CHINESE}])(?<![一二三四五七八九十百第]六)", "육", text).replace("略說", "약설")
    text = re.sub(rf"([가-힣]+)\s*[(（]?([{_CHINESE}]+)[)）]?(?![가-힣{_CHINESE}])",     # 황기(黃芪): once is enough
                  lambda m: m[1] if hanja.translate(m[2], "substitution") == m[1] else m[0], text)
    text = hanja.translate(text, "substitution")
    return " ".join(re.sub(r"(?<=[가-힣)])(및)(?=\s)", r" \1", text).split())


def dress(rows, hangul=False):
    """The rows as the PDF takes them, with colour and weight."""
    out = []
    for depth, title, page, *rest in rows:
        if isinstance(rest[0] if rest else None, dict):      # the original's own keeps its looks
            out.append([depth, title, page, *rest])
            continue
        title = _name(title) or f"{page}쪽"
        colour, bold = LOOKS[rest[0] if rest else ITEM]
        out.append([depth, in_hangul(title) if hangul else title, page, {"kind": 1, "page": page - 1, "color": colour, "bold": bold}])
    return settled(out)


def settled(rows):
    """Levels as a PDF takes them: the first is 1, and none is more than one below the row before."""
    depth, out = 0, []
    for level, *rest in rows:
        depth = min(max(1, level), depth + 1)
        out.append([depth, *rest])
    return out


def shown_depth(rows, most=45):
    """How many levels stand open: as many as fit on a screen."""
    depth = 1
    for level in range(1, max((r[0] for r in rows), default=1) + 1):
        if sum(r[0] <= level for r in rows) > most:
            break
        depth = level
    return depth


def summary(rows):
    kinds = [r[3] for r in rows if len(r) > 3 and isinstance(r[3], str)]
    return " · ".join(f"{kind} {kinds.count(kind)}" for kind in (LIST, VOLUME, CHAPTER, SECTION) if kinds.count(kind))


def _put(rows, row):
    """The row at the place of its page, beside the one it stands before."""
    at = next((k for k, other in enumerate(rows) if other[2] >= row[2]), len(rows))
    rows.insert(at, [rows[at][0] if at < len(rows) else 1, *row[1:]])


def make(records, doc, folder, load_image, title="", stop=lambda: False):
    """(rows, where from): "원본", "제목" or "쪽". The original's own bookmarks stay; a contents or an index they lack is added."""
    try:
        own = doc.get_toc(simple=False)
    except Exception:
        own = []
    total = len(doc)
    good = sum(1 <= row[2] <= total for row in own)
    prints, saved = fingerprints(records), _saved(folder)
    heads, rest = {}, []
    for record in records:
        page = saved.get(str(record["pdf_page"]))
        if isinstance(page, dict) and page.get("text") == prints[record["pdf_page"]] and isinstance(page.get("heads"), list):
            heads[record["pdf_page"]] = [h for h in page["heads"] if isinstance(h, list) and len(h) == 2 and isinstance(h[0], int) and isinstance(h[1], str)]
        else:
            rest.append(record)
    if good > 1 and good >= len(own) / 2:
        for page, names in lists(records, heads)[0].items():
            for name in names:
                same = _is_contents if _is_contents(name) else _INDEX.fullmatch
                if not any(same(_tidy(row[1])) for row in own if name == "목차" or abs(row[2] - page) <= 1):
                    _put(own, [1, name, page, LIST])
        return own, "원본"
    if rest:
        heads.update(_found(rest, doc, load_image, folder / "page-structure", title, stop))
    rows = entries({n: h for n, h in heads.items() if n <= total}, total, [r for r in records if r["pdf_page"] <= total])
    for row in own:                                          # one or two of the original's own stand among ours
        if 1 <= row[2] <= total and _name(row[1]) and not any(_flat(row[1]) == _flat(r[1]) and abs(r[2] - row[2]) <= 1 for r in rows):
            _put(rows, row)
    return rows, "쪽" if all(row[3] in (PAGE, LIST) for row in rows if isinstance(row[3], str)) else "제목"
