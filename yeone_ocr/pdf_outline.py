"""Bookmarks of the searchable PDF: the book's own, else its headings as read, else its pages.

The headings are those the last HWPX was built with, where the page still reads the same (an AI may have
told them apart); of other pages they are found here, on this computer alone."""
from __future__ import annotations

from collections import Counter
import itertools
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
_WORD = re.compile(r"[가-힣㐀-鿿豈-﫿]|[A-Za-z]{2}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\ufeff]|[\ud800-\udfff]")


def _name(text):
    return " ".join(_CONTROL.sub(" ", text or "").split())


def _tidy(title):
    """序 說, set wide, is 序說."""
    title = _once(_EDGE.sub("", _name(title)))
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
        if (kind := structure.get("kind")) in LISTS:         # the list, not its entries
            first = [h for h in out if h[0] == 3][:1] or [[3, LISTS[kind]]]
            # An AI calls a page a contents for its many short entries; if it is none (lists), its headings are wanted.
            out = first if LISTS[kind] == "색인" else first + [h for h in out if h not in first]
        return out
    for region in regions:
        if region.get("kind") == "제목" and (title := _title(region.get("title_text") or _region_text(region))):
            out.append([{1: 3, 2: 4, 3: 5}.get(region.get("title_level") or 2, 5), title])
    return out


def keep(folder, prints, records):
    """Remember the headings of the pages of a document."""
    pages, document = _saved(folder), _saved(folder, "document")
    pages.update({str(r["pdf_page"]): {"text": prints.get(r["pdf_page"]), "heads": headings(r)} for r in records})
    _keep(folder, pages, document)


def line_marks(records):
    """{page: a short mark of each line}, to tell a corrected page from one that was read anew."""
    import zlib
    return {str(r["pdf_page"]): [zlib.crc32(_flat(t).encode("utf-8", "replace")) & 0xffffff for region in _lines(r) for t in region if _flat(t)] for r in records}


def keep_document(folder, prints, rows, marks=None, ai=False):
    """Remember the bookmarks a document got, [[depth, title, page, kind]]: the PDF of the same reading takes the same.
    A document of some pages does not take the place of the whole book's."""
    pages = {str(n): digest for n, digest in prints.items()}
    old = _saved(folder, "document").get("text")
    if isinstance(old, dict) and set(pages) < set(old):
        return
    _keep(folder, _saved(folder), {"made": DOCUMENT, "ai": bool(ai), "text": pages, "lines": marks or {}, "rows": [list(r) for r in rows]})


DOCUMENT = 5                               # of the rows of a document; those of an earlier version are not taken for its PDF


def _keep(folder, pages, document):
    from .state import write_atomic
    try:
        write_atomic(folder / NAME, json.dumps({"version": VERSION, "pages": pages, "document": document}, ensure_ascii=False))
    except OSError:
        pass


def _saved(folder, part="pages"):
    try:
        saved = json.loads((folder / NAME).read_text(encoding="utf-8"))
        return dict(saved.get(part) or {}) if saved["version"] == VERSION else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _heads(page, digest):
    """The headings saved for a page that still reads the same, or None."""
    if isinstance(page, dict) and page.get("text") == digest and isinstance(page.get("heads"), list):
        return [h for h in page["heads"] if isinstance(h, list) and len(h) == 2 and isinstance(h[0], int) and isinstance(h[1], str)]
    return None


def known(folder, prints, records):
    """{page: headings}: as the pages are told apart now, or, for one that was not, as an earlier run (with an AI) found them."""
    saved = _saved(folder)
    return {n: headings(r) if r.get("_page_structure") else _heads(saved.get(str(n)), prints.get(n)) or headings(r) for r in records for n in (r["pdf_page"],)}


def _of_document(folder, prints, records):
    """The bookmarks of the last document, where these pages still read as they did then: of a page corrected since, its titles."""
    saved = _saved(folder, "document")
    texts, rows = saved.get("text"), saved.get("rows")
    if saved.get("made") != DOCUMENT or not isinstance(texts, dict) or not isinstance(rows, list) or not prints or not all(str(n) in texts for n in prints):
        return None
    good = [[r[0], r[1], r[2], r[3]] for r in rows if isinstance(r, list) and len(r) == 4 and isinstance(r[0], int) and isinstance(r[1], str)
            and r[2] in prints and r[3] in LOOKS]
    changed = [r for r in records if texts.get(str(r["pdf_page"])) != prints[r["pdf_page"]]]
    if len(changed) > 1 + len(prints) / 10:
        return None
    before, now = saved.get("lines") or {}, line_marks(changed)
    for record in changed:                                   # some letters corrected: most lines are as they were
        page, text = record["pdf_page"], _flat("".join(t for region in _lines(record) for t in region))
        old, new = set(before.get(str(page)) or ()), set(now[str(page)])
        if not old or len(old & new) < max(len(old), len(new)) / 2 or any(r[2] == page and r[3] != LIST and _flat(r[1])[:20] not in text for r in good):
            return None
    return good or None


def _found(records, doc, load_image, cache, title, stop):
    """{page: headings} of pages no document was built from."""
    from copy import deepcopy
    from .page_structure import eligible, structure_records
    from .schema import PageReading
    from .old_readings import as_lines
    copies = deepcopy(records)
    for record in copies:
        as_lines(record)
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
_VOLUME = re.compile(rf"[卷권]\s*(?:[之지第제]\s*)?([{_DIGITS}]{{1,4}}|[上中下])(?=$|[\s.:·,(（「『])|([上中下])[卷편篇](?=$|[\s.:·,(（])|([상중하])\s*[권편]$")
_OF_BOOK = re.compile(rf"([㐀-鿿豈-﫿]{{2,8}})\s*卷\s*[之第]?\s*([{_DIGITS}]{{1,4}}|[上中下])")      # the title of the book, and 卷五
_TITLED = r"[『《「〈【][^』》」〉】]{1,16}[』》」〉】]"
_PARTED = re.compile(rf"({_TITLED})?\s*([㐀-鿿豈-﫿]{{0,12}}?)\s*卷\s*[第之]?\s*([{_DIGITS}]{{1,5}})")      # 『book』穀部卷第十五
_PART_ENDS = tuple("部例品上中下編篇類")
_NO_NUMBER = re.compile(rf"({_TITLED})?\s*([㐀-鿿豈-﫿]{{1,12}}?)\s*卷\s*第\s*(?![{_DIGITS}])(.{{0,14}})")
_IN_BRACKETS = re.compile(rf"\s*[(（\[〔]\s*([{_DIGITS}]{{1,5}})\s*[쪽면頁]?\s*[)）\]〕]\s*[.。]?\s*$")      # a contents that gives its pages as (215)
_STROKES = re.compile(r"\s*[\[(（〔【]?\s*([\d一二三四五六七八九十廿卅]{1,3})\s*([畫画劃划획])\s*(?:[\])）〕】]|[\[(（〔【|丨].*)?\s*")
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
_CHINESE = "\u3400-\u9fff\uf900-\ufaff"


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
    match = _OF_BOOK.fullmatch(text)
    if match and (value := number(match[2])) is not None:
        return 1, VOLUME, value, "권", match[1]
    match = _PARTED.fullmatch(text)
    if match and (match[1] or match[2].endswith(_PART_ENDS)) and (value := number(match[3])) is not None:
        return 1, VOLUME, value, "권", match[2] or match[1][1:-1]
    return None


def _once(title):
    """『book』草部卷第二, for one that says its part again behind the number: 『book』草部卷第二 草部."""
    match = _PARTED.match(title)
    rest = title[match.end():] if match else ""
    return match[0] if rest[:1].isspace() and _flat(rest) and _flat(rest) in _flat(match[2]) else title


def _parted(title):
    return not _OF_BOOK.fullmatch(title) and not _NAMED.match(title) and bool(_PARTED.fullmatch(title))


def below_volume(rows):
    """Does a heading without a number stand right under a volume, or beside others that do? Then it is a chapter of it."""
    last = next((r for r in reversed(rows) if r[1] not in (ITEM, GROUP, FRONT)), None)
    return bool(last) and (last[1] == VOLUME and named(last[2]) is not None or last[1] == CHAPTER and named(last[2]) is None and any(r[1] == VOLUME for r in rows))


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


def _opens_volume(lines):
    """The title of a volume at the head of a page that lists its entries, 『book』玉部上品卷第三 over 1. 甲石 2. 乙石 …; "" of another page.

    It is no contents, though it looks like one: no line gives a page, and none calls it a contents."""
    lines = [t for t in lines if t]
    title = next((t for t in (_EDGE.sub("", t) for t in lines[:3]) if (name := named(t)) and name[1] == VOLUME), "")
    if not title or sum(len(_LISTED.findall(t)) for t in lines) < 5 or any(_is_contents(_EDGE.sub("", t)) or _CONTENTS_LINE.match(t) for t in lines):
        return ""
    return title if len({named(part)[:3] for t in lines for part in _split(t, True) if named(part)}) == 1 else ""


def scan(record, names=()):
    """[(title, how far down the text)] of the lines with the name of a volume, a chapter or a section.

    ``names``: named() of the entries in the contents of the book."""
    regions = _lines(record)
    lengths = sorted(len(_flat(t)) for r in regions for t in r)
    full = lengths[int(len(lengths) * .8)] if lengths else 0
    every = [(line, k, len(lines)) for lines in regions for k, line in enumerate(lines)]
    out, before = [], 0
    opening = _opens_volume([line for line, _k, _many in every])     # its title is longer than the lines of the list under it
    for at, (line, k, many) in enumerate(every):
        size = len(_flat(line))
        parts = _split(line)
        for part in parts:
            whole, part = part, _cut(part, names)
            found = named(part)
            opens = at < 3 and _EDGE.sub("", part) == opening
            if found and (whole != part or len(part) <= 45 and not _SENTENCE.search(part) and not _LEADER.search(part) and (
                    opens or many == 1 or size < .8 * full or len(lengths) < 4) and (opens or found[4] and not _parted(part) or many == 1 or k == 0)):
                title = _EDGE.sub("", part)
                after = every[at + 1][0] if at + 1 < len(every) and part is parts[-1] or whole == parts[-1] and at + 1 < len(every) else ""
                if whole == part and (not found[4] or re.search(r"[가-힣](?:과|와|의)$|\s및$", title)) and _WORD.search(after) and (
                        1 < len(_flat(after)) <= min(24, max(12, .8 * full)) and not named(after) and not _SENTENCE.search(after) and not _NUMBERED.match(after)):
                    title = f"{title} {_EDGE.sub('', after)}"
                out.append((title, before))
        before += size
    return out


# ---- the contents and the index of the book -------------------------------------------------------------------------------

_PAGE_IN_BRACKETS = re.compile(r"[(（\[〔]+\s*(\d(?:\s?\d){0,3})\s*[)）\]〕]")


_LED = re.compile(r"[.·・…․‥]{2,}\s*[(（\[〔]+\s*\d|\d\s*[)）\]〕]\s*\d+\s*[.．、]")      # a page behind its leader, or before the next entry

_LEADING = re.compile(r"\s*(?:[\[〔][^\]〕]{1,8}[\]〕]\s*)?\d(?:\s?\d){0,3}\s*[.．、]\s*\D")


def _told_pages(lines):
    """The pages in brackets on the lines of a contents of one or two columns: 甲草…( 3 51）乙草…(352)."""
    return [int(re.sub(r"\s", "", n)) for t in lines for n in _PAGE_IN_BRACKETS.findall(t)]


def _paged(line):
    """甲草(215) of a contents, as 甲草 … 215."""
    return _IN_BRACKETS.sub(r" …… \1", line) if len(line) <= 60 else line


def _entry(line):
    """[(title, printed page or None)] of a line of the contents."""
    out = []
    line = _paged(line)
    for part in _split(line, True):
        tail = re.search(rf"[\s.·…:]*([{_DIGITS}]+(?:\s*[{_DIGITS}])*)\s*(?:[-–—―~～]\s*[{_DIGITS}\s]+)?\s*[쪽面]?\s*$", part)
        first = _LEADER.search(part)
        apart = re.fullmatch(r"(.*卷\s*[第之]?\s*[一二三四五六七八九十百〇]+)[\s/／|·.]+(\d{1,4})\W*", part)      # 穀部卷第十五 215
        if not first and apart and named(_EDGE.sub("", apart[1])):
            out.append((_EDGE.sub("", apart[1]), int(apart[2])))
            continue
        if not first and _parted(_EDGE.sub("", part)):       # 穀部卷第十五: its number is no page
            tail = None
        title = part[:first.start()] if first else part[:tail.start()] if tail else part
        out.append((_EDGE.sub("", title), number(tail[1]) if tail else None))
    return out


def _is_contents(title):
    from .book_front import CONTENTS
    return bool(CONTENTS.fullmatch(re.sub(r"\s", "", title)) or _LIST_NAME.fullmatch(title.strip()))


def _prints(lines, test):
    """Does a line of the page, or two that follow each other, say this name by itself? A word within the text does not count."""
    lines = [_EDGE.sub("", t) for t in lines]
    return any(map(test, lines)) or any(len(a) + len(b) <= 12 and test(a + b) for a, b in zip(lines, lines[1:]))


_TOLD = re.compile(r"(?:^|[^\d\s:：;；~～,，\-–/])[\s.·・…․‥]*[(（\[〔]?\s*(\d{1,4})\s*[)）\]〕]?\s*[쪽면頁]?\s*$")
_BRACKETED = re.compile(r"\s*[\[【〔(（][^\]】〕)）]*[\]】〕)）]\s*")
_INDEXED = re.compile(r"[^\d]{1,24}?[\s.·・…․‥]*[(（]?\d{1,4}(?:\s*[,，、.\s]\s*\d{1,4})*[)）]?\s*")


def _echoes(lines, later, page):
    """How many lines of the page stand again by themselves on later pages, as the entries of a contents do over their text?"""
    names = {_flat(re.sub(r"[\d\s.·・…․‥()（）\[\]〔〕]+$", "", _LEADER.split(t, maxsplit=1)[0])) for t in lines}
    return sum(1 for name in names if 2 <= len(name) <= 24 and not name.isdigit() and later.get(name, 0) > page + 1)


def _lists_entries(lines, page, later, count, prose):
    """Does the text itself show entries of a contents: pages that rise, names of chapters, or titles that come again behind it?"""
    lines = [t for t in lines if _flat(t)]
    if prose > max(2, .25 * len(lines)):
        return False
    told = [int(m[1]) for t in lines if (m := _TOLD.search(t))]
    rising = sum(a <= b for a, b in zip(told, told[1:]))
    if (len(told) >= 3 and len(told) >= .25 * len(lines) or len(told) == 2 and len(lines) <= 3) and rising >= .6 * (len(told) - 1) or count >= 3:
        return True
    return (again := _echoes(lines, later, page)) >= 4 and again >= .35 * len(lines)


def _indexes_entries(lines):
    """Does the text itself show entries of an index: its strokes, or short names with their pages?"""
    lines = [t for t in lines if _flat(t)]
    entries_ = sum(bool(_INDEXED.fullmatch(t)) for t in lines)
    return any(strokes_in(t) for t in lines) and entries_ >= 3 or entries_ >= max(12, .6 * len(lines))


def lists(records, heads):
    """({page: [name of the contents or index that begins there]}, the pages the contents fill, [(title, printed page)] of them)."""
    starts, filled, rows = {}, set(), []
    pages = {r["pdf_page"]: r for r in records}
    last, with_numbers, indexes, bracketed = max(pages, default=0), False, [], None
    opening = set()                                          # the pages of a list at the head of a volume
    alone = {n: [t for region in _lines(r) for t in region if t] for n, r in pages.items()}
    titled = any(_prints(t, _is_contents) and n <= max(30, last * .15) for n, t in alone.items())       # the book prints the title of its contents
    indexed = any(n > last / 3 and _prints(t, _INDEX.fullmatch) for n, t in alone.items())
    later = {}                                               # the last page on which a short line stands by itself
    for n in sorted(pages):
        later.update((_flat(t), n) for t in alone[n] if 2 <= len(_flat(t)) <= 24)
    marks = {n: sum(1 for region in _lines(r) for t in region for part in _split(t, True) if named(part)) for n, r in pages.items()}
    for page in sorted(pages):
        lines = [t for region in _lines(pages[page]) for t in region if t]
        begins = any(_is_contents(_EDGE.sub("", t)) for t in lines)
        in_brackets = False
        if begins or bracketed is not None and page - 1 in filled:      # a contents with its pages in brackets: they rise from page to page
            told = sorted(_told_pages(lines))
            text = sum((bool(_SENTENCE.search(t)) or len(_flat(t)) >= 24) and not _PAGE_IN_BRACKETS.search(t) and not _LEADING.match(t) for t in lines)
            filling = sum(bool(_PAGE_IN_BRACKETS.search(t)) for t in lines) >= .3 * len(lines) and text <= .1 * len(lines) and (
                sum(bool(_LED.search(t) or _LEADING.match(t)) for t in lines) >= max(2, .15 * len(lines)))
            if len(told) >= 2 and (begins or filling and told[len(told) // 2] >= bracketed):
                lines, bracketed, in_brackets = [_paged(t) for t in lines], told[len(told) // 2], not begins
            elif begins:
                bracketed = None
        texts = [_tidy(title) for _level, title in heads.get(page) or ()] + lines
        plain = [_EDGE.sub("", t) for t in texts if len(_flat(t)) <= 24]
        count = marks[page]
        dotted = sum(1 for t in lines if re.search(rf"(?:[.·…․‥]\s*){{3,}}[\s{_DIGITS}–—―-]*$", t))
        ended = sum(1 for t in lines if re.search(rf"[^\d\s.,]\s*(?:[.·…․‥]\s*)*\s*(?:\d{{1,4}}|(?<=[\s.·…])[{_DIGITS}]{{1,5}})\s*[쪽面]?$", t) and _WORD.search(t))
        listed = max(dotted, ended)
        prose = sum(1 for t in lines if len(_flat(t)) >= 16 and not _LEADER.search(t) and not re.search(rf"[{_DIGITS}]{{2,}}|[{_DIGITS}]\s*$", t)
                    and not any(named(part) for part in _split(t, True)))
        early = page <= max(30, last * .15)
        contents = next((t for t in plain if _is_contents(t)), None) or ("목차" if early and _prints(lines, _is_contents) else None)
        goes_on = page - 1 in filled
        close = any(n in filled for n in range(page - 3, page))
        if (not goes_on or with_numbers) and listed < 2 and not any(_is_contents(_EDGE.sub("", t)) for t in lines) and (
                _opens_volume(lines) or page - 1 in opening and not count and sum(len(_LISTED.findall(t)) for t in lines) >= 2):
            opening.add(page)                                # an edit called it a contents for its many entries
            continue
        if contents and not goes_on and count + listed < 2 and prose > 8 and not any(_is_contents(t) for _l, t in heads.get(page) or ()):
            contents = None                                  # the word alone, in a page of text
        if contents and not goes_on and count + listed < 2 and prose > 3 and not any(_is_contents(_EDGE.sub("", t)) for t in lines):
            contents = None                                  # an edit called it the contents; its text says otherwise
        if not contents and max(count, marks.get(page + 1, 0)) >= 4 and early:
            contents = next((t for t in lines if _CONTENTS_LINE.match(t)), None)       # the first entry ran on behind the title
            contents = contents and "목차"
        elif contents:                                       # a name is no proof, whether an edit gave it or the page prints it
            shown = _lists_entries(lines, page, later, count, prose)
            if not _prints(lines, _is_contents):             # only an edit called it so: a list of works, of names, an index, a preface
                contents = contents if shown and early and not indexes and (close or not titled and not filled) else None
            elif not goes_on and not shown and (prose > 3 or page > last / 2):
                after = [t for region in _lines(pages[page + 1]) for t in region if t] if page + 1 in pages else []
                if not _lists_entries(after, page + 1, later, marks.get(page + 1, 0), sum(len(_flat(t)) >= 16 and not _LEADER.search(t) for t in after)):
                    contents = None
        more = goes_on and not any(_INDEX.fullmatch(_EDGE.sub("", t)) for t in lines[:2]) and (in_brackets or listed >= 2 and listed > prose or count >= 2 and not prose and not with_numbers or count >= 5 and prose <= 2)
        if contents or more or count >= 5 and early and listed >= 3 and prose <= 2:
            other = contents and re.match(rf"\s*{_FIGURES}", contents)
            untitled = not other and not _prints(lines, _is_contents)
            near = [n for n in range(page - 3, page) if n in filled]
            if untitled and near and not goes_on:            # a page between was read badly: still the same contents
                filled.update(n for n in range(near[-1] + 1, page) if not marks.get(n, 0) and n not in starts)
            elif not goes_on or other:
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
                if not _prints(lines, lambda t: _flat(t) == _flat(index)) and (
                        indexed and _flat(index) == "색인" or page < last * .6 or not _indexes_entries(lines)):
                    continue                                 # only an edit called it an index
                if not _same_index(index, indexes):          # its name stands again at the head of every page
                    starts.setdefault(page, []).append(index)
                    indexes.append(index)
    for page in sorted(starts):                              # its first page was found before the one that bears the title
        if starts[page] == ["목차"] and not _prints([t for region in _lines(pages[page]) for t in region], _is_contents) and any(
                starts.get(n, [""])[0] == "목차" for n in range(page + 1, page + 5)):
            del starts[page]
    return starts, filled, rows


def _same_index(name, others):
    """Is this index one of the others, or only the word for it where one has begun?"""
    word = lambda t: "찾아" if "찾아" in t else "색인"
    of = lambda t: _in_full(re.sub(r"\d|\W|색인|索引|찾아보기|인덱스|index", "", re.sub(r"\s", "", t), flags=re.I))
    return bool(others) and (not of(name) and word(name) in map(word, others) or bool(of(name)) and any(_alike(of(name), of(o)) >= .7 for o in others))


def _in_full(text):
    """藥名 of 药名: a heading may stand in either."""
    from .collate.zh import _cc
    return _cc("s2t").convert(text)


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
    entries_ = []
    for k, (title, printed) in enumerate(rows):
        if (name := named(title)) and name[4]:
            if not printed and name[1] == VOLUME:            # a volume without a page begins where its first entry does
                printed = next((p for _t, p in itertools.takewhile(lambda r: not named(r[0]), rows[k + 1:]) if p), None)
            if printed:
                entries_.append((title, printed, name))
    alike = lambda name: [p for n, p in known if n[1] == name[1] and _alike(n[4], name[4]) >= .75 and (name[1] != VOLUME or n[2] == name[2])]
    offsets = [min((p - printed for p in same), key=abs) for _t, printed, name in entries_ if (same := alike(name))]
    if len(offsets) < 3:
        return []
    shift = round(median(offsets))
    if sum(abs(o - shift) <= 1 for o in offsets) < .7 * len(offsets):
        return []
    out = []
    for title, printed, name in entries_:
        due = printed + shift
        if not 1 <= due <= total or any(abs(p - due) <= 2 for p in alike(name)) or any(
                n[1] == name[1] and _flat(n[4]) == _flat(name[4]) and abs(p - due) <= 2 for n, p in known):
            continue
        lead = _flat(title)[:len(_flat(title)) - len(_flat(name[4]))] if _flat(title).endswith(_flat(name[4])) else _flat(name[4]) + "卷"
        near = [p for p in (due, due + 1, due - 1) if _flat(name[4]) in texts.get(p, "") or lead in texts.get(p, "")]
        if not near and name[1] == VOLUME and len(offsets) >= 5:     # its title was not read; the volumes around it leave the place open
            before = [p for n, p in known if n[1] == VOLUME and n[2] < name[2]]
            after = [p for n, p in known if n[1] == VOLUME and n[2] > name[2]]
            if before and after and max(before) < due < min(after) and due in texts:
                near = [due]
        if near and not any(n[1] == name[1] and p == near[0] for n, p in known):
            out.append((title, near[0]))
    return out


def _sisters(found, contents, pages, entries_):
    """Put in the heading 5. …, where the contents lists 4. 5. 6. and only the two beside it were found: its line stands between them.

    ``found``: {page: [[level, title]]}, changed in place; ``entries_``: {page: [(number, title)]} of the entries that run through the book."""
    known = {}
    for rows in entries_.values():
        for value, title in rows:
            known.setdefault(value, []).append(title)
    told = [(*r, t) for t, _page in contents if (r := _running(t)) and len(_flat(r[1])) >= 4]
    heads = [(page, level, *r) for page in sorted(found) for level, t in found[page] if (r := _running(t))]
    for (low, before, _a), (value, name, _b), (high, after, _c) in zip(told, told[1:], told[2:]):
        if not low + 1 == value == high - 1 or any(_alike(re.sub(r"^\W*\d+", "", t), name) >= .7 for t in known.get(value, ())):
            continue
        like = lambda number_, text: [h for h in heads if h[2] == number_ and _alike(h[3], text) >= .7]
        first, last = like(low, before), like(high, after)
        if len(first) != 1 or len(last) != 1 or first[0][0] > last[0][0] or any(first[0][0] <= h[0] <= last[0][0] for h in like(value, name)):
            continue
        place = next(((page, t) for page in range(first[0][0], last[0][0] + 1) if page in pages for region in _lines(pages[page]) for t in region
                      if (r := _running(t)) and r[0] == value and _alike(r[1], name) >= .7), None)
        if place:
            page, line = place
            text = _flat("".join(t for region in _lines(pages[page]) for t in region))
            here, at = found.setdefault(page, []), text.find(_flat(line))
            here.insert(next((k for k, h in enumerate(here) if text.find(_flat(h[1])[:12]) > at), len(here)), [first[0][1], _tidy(line)])


def _of_table(title):
    """卷13 木部中 16 2 11 1: a row of a table with its figures, no title of a volume."""
    name = named(title)
    return bool(name) and name[1] == VOLUME and bool(re.search(r"(?<![\d.])\d{1,4}(?:[\s()（）]+\d{1,4}){2,}\W*$", name[4]))


def _before_contents(found, filled, names, listed=()):
    """{(page, title)} of volumes told of before the contents (a table of how much each holds) that stand again behind it."""
    if not filled or len({n[2] for n in names if n[1] == VOLUME}) < 3:
        return set()
    volumes = [(page, title, n[2]) for page, heads in found.items() for _l, title in heads if (n := named(title)) and n[1] == VOLUME]
    behind = {v for page, _t, v in volumes if page > max(filled)}
    out = {(page, _flat(title)) for page, title, v in volumes if page < min(filled) and v in behind} if len(behind) >= 3 else set()
    many = Counter(page for page, _t, _v in volumes)
    tables = {page for page, n in many.items() if n >= 3 and page < min(filled)}               # no page begins three volumes
    again = {v for page, _t, v in volumes if page not in tables} | {n[2] for t in listed if (n := named(t)) and n[1] == VOLUME}
    return out | {(page, _flat(title)) for page, title, v in volumes if page in tables and v in again or page < min(filled) and _of_table(title)}


def without_text(rows):
    """The rows [(rank, kind, title, …)] with a title cut where the text of the page ran into it: 甲毒, 酒服 among 甲毒, 乙毒, 丙毒 …"""
    from statistics import median
    out, start = list(rows), 0
    while start < len(out):
        end = start
        while end < len(out) and out[end][1] == ITEM and out[end][0] == out[start][0] and not _running(out[end][2]):
            end += 1
        titles = [row[2] for row in out[start:end]]
        plain = [t for t in titles if not re.search("[,，.。]", t)]
        if len(titles) >= 8 and len(plain) >= .8 * len(titles) and median(map(len, plain)) <= 6 and not any(re.search("[가-힣A-Za-z]", t) for t in titles):
            for k in range(start, end):
                head = re.split("[,，.。『《「〈]", out[k][2], maxsplit=1)[0].strip()
                rest = out[k][2][len(head):]                 # 中風, 半身不遂 is one title
                if out[k][2] not in plain and len(head) >= 2 and (rest[:1] not in ",，" or len(_flat(rest)) >= 5 or len(out[k][2]) >= 12) and not re.search(r"[(（\[〔][^)）\]〕]*$", head):
                    out[k] = (*out[k][:2], head, *out[k][3:])
        start = max(end, start + 1)
    return out


def _within(part, whole):
    """Are these letters all in the other, in their order? 木部 of 花木部."""
    rest = iter(whole)
    return bool(part) and all(c in rest for c in part)


def _mended(found, contents):
    """The titles of the volumes, put right where a letter or the number was not read, by the contents and by the volumes around them.

    ``found``: {page: [[level, title]]}, changed in place."""
    listed = {}
    for title, _page in contents:
        name = named(title)
        if name and name[1] == VOLUME and name[4]:
            listed.setdefault(name[2], (title, _flat(name[4])))
    for heads in found.values():                             # the title of the book on one line, the volume on the next
        for k in range(len(heads) - 1, 0, -1):
            (level, title), (_under, rest) = heads[k - 1], heads[k]
            match = level != 1 and re.fullmatch(_TITLED, title) and (_PARTED.fullmatch(rest) or _NO_NUMBER.fullmatch(rest))
            if match and not match[1] and match[2] and (match[2].endswith(_PART_ENDS) or any(_flat(match[2]) == part for _t, part in listed.values())):
                heads[k - 1:k + 1] = [[level, title + rest]]
    volumes = [(page, k, n) for page in sorted(found) for k, (_l, t) in enumerate(found[page]) if (n := named(t)) and n[1] == VOLUME]
    sure = [(page, n[2]) for page, _k, n in volumes if n[2] in listed and _flat(n[4]) == listed[n[2]][1]]
    if len(listed) < 3 or len(sure) < 2:
        listed = {}
        sure = [(page, n[2]) for page, _k, n in volumes]
    if [v for _p, v in sure] != sorted(v for _p, v in sure):
        return                                               # numbers that begin anew: nothing to go by
    for page in sorted(found):
        for head in found[page]:
            title, name = head[1], named(head[1])
            bare = None if name else _NO_NUMBER.fullmatch(title)
            if not bare and (not name or name[1] != VOLUME or not listed or not (_PARTED.fullmatch(title) or _OF_BOOK.fullmatch(title))
                             or name[2] in listed and _flat(name[4]) == listed[name[2]][1]):
                continue
            part = _flat(bare[2] if bare else name[4])
            low = max((v for p, v in sure if p < page), default=0)
            high = min((v for p, v in sure if p > page), default=max(listed, default=0) + 1)
            fits = [v for v in range(low + 1, high) if v in listed and _within(part, listed[v][1])]
            if name and name[2] in fits:
                fits = [name[2]]
            elif name and low < name[2] < high and name[2] not in listed:      # its number was read; the contents lost theirs
                continue
            if len(fits) == 1:
                head[1] = listed[fits[0]][0]
            elif bare and not listed and high - low == 2 and low < 99:
                digits = "〇一二三四五六七八九"
                value = low + 1
                head[1] = f"{bare[1] or ''}{bare[2]}卷第" + (("" if value < 20 else digits[value // 10]) + "十" if value > 9 else "") + (digits[value % 10] if value % 10 else "")


def strokes(title):
    """二畫 over a part of an index, without what ran on behind it; "" of another title."""
    match = _STROKES.fullmatch(title)
    return match[1] + match[2] if match and number(match[1]) else ""


_STROKES_IN = re.compile(r"(?:^|(?<=[\s.…·\]］)）]))[\[(（〔【]?\s*(\d{1,2}|[一二三四五六七八九十廿卅]{1,3})\s*([畫画劃划획])(?=[\s\[(（〔【\])）〕】.…·|丨之]|$)")


def strokes_in(line):
    """The same anywhere on a line of an index of one or two columns: 甲草 …… 46 三畫 乙草 …… 7."""
    return [m[1] + m[2] for m in _STROKES_IN.finditer(line) if number(m[1])]


# ---- entries numbered through the book --------------------------------------------------------------------------------------

_RUNNING = re.compile(r"\W*(\d(?:\s?\d){0,3})\s*[.．、,]\s*([^\d\s].*)")
_LISTED = re.compile(r"(?<![\d(（.])(\d(?:\s?\d){0,3})\s*[.．、]\s*([가-힣㐀-鿿豈-﫿][가-힣㐀-鿿豈-﫿·\s]{0,24})")
_PROPERTY = re.compile(r"(?<=.)(?:[味主]|[平寒溫温熱热]\s*[,，.。·、]|[大小微無无有][寒溫温熱热毒]|[是為는은이가]\s)")
_KIN_OF_NAME = 12


def _running(line):
    match = _RUNNING.fullmatch(line)
    return (int(re.sub(r"\s", "", match[1])), match[2]) if match else None


def _own_name(text, listed=(), guess=True):
    """The name at the head of an entry whose text runs on behind it: 甲草 味辛，平 … A list of the book tells where it ends."""
    letters = [c for c in text if not c.isspace()][:_KIN_OF_NAME]
    best = ""
    for name in listed:
        name, at, k = "".join(name.split()), 0, 0
        while k < len(letters) and at < len(name):
            if letters[k] == name[at]:
                at, k = at + 1, k + 1
            elif at + 1 < len(name) and letters[k] == name[at + 1]:           # a letter the page lost
                at, k = at + 2, k + 1
            elif k + 1 < len(letters) and at + 1 < len(name) and letters[k + 1] == name[at + 1]:      # one misread
                at, k = at + 2, k + 2
            else:
                break
        best = max(best, name[:at], key=len)
    if best:
        return best.strip("·")
    if not guess:
        return ""
    head = re.split(r"[\s,，.。:：;；(（\[]", text.strip(), maxsplit=1)[0]
    match = _PROPERTY.search(text[:_KIN_OF_NAME + 4])
    if match:
        head = min(head, "".join(text[:match.start()].split()), key=len)
    return head if 1 <= len(head) <= _KIN_OF_NAME and _WORD.search(head) else ""


def running_entries(pages, filled, last):
    """({page: [(number, title)]} of the entries numbered through the whole book and the pages that only list them).

    Their names stand in the text, as large as it is, so no look at the page finds them. That a list of the book, its contents or one at
    the head of a volume, gives the same name to the same number does: problems, notes and works cited are numbered through as well."""
    from bisect import bisect_left
    seen, listed, dense = [], {}, {}
    for page in sorted(pages):
        lines = [t for region in _lines(pages[page]) for t in region]
        found = [(int(re.sub(r"\s", "", n)), name) for t in lines for n, name in _LISTED.findall(t)] if page < last else []
        for value, name in found:
            listed.setdefault(value, []).append((page, name))
        if page in filled or page >= last:
            continue
        dense[page] = {value for value, _name_ in found}
        seen += [(r[0], page, r[1]) for t in lines if (r := _running(t)) and r[0]]

    later, called, with_text = {}, {}, Counter()
    for value, page, text in seen:
        later.setdefault(value, []).append((page, text))
        own = re.split(r"\d+\s*[.．、]", text, maxsplit=1)[0]                                   # without the second column
        with_text[page] += bool(_PROPERTY.search(own)) or len(_flat(own)) >= 16
    for value, rows in listed.items():
        for page, name in rows:
            called.setdefault((value, page), []).append(name)
    only = set()                                             # the list at the head of a volume, not the entries themselves
    for page, there in dense.items():
        if len(there) < 5 or with_text[page] >= .5 * len(there):
            continue
        again = 0
        for v in there:
            rows = later.get(v, ())
            k = bisect_left(rows, (page + 1,))
            again += any(len(_own_name(text, called[v, page], guess=False)) >= 2 for _at, text in rows[k:k + 3])
        if again >= max(3, .4 * len(there)):
            only.add(page)
    seen = [entry for entry in seen if entry[1] not in only]

    def told(entry):
        value, page, text = entry
        for at, name in listed.get(value, ()):
            own = _own_name(text, [name], guess=False) if at < page else ""
            if len(own) >= 2 or own and own == _own_name(text):
                return True
        return False
    sure = [entry for entry in seen if told(entry)]
    # The longest chain of rising numbers; of two places for a number the later: a list stands before its text.
    tails, length = [], [0] * len(sure)
    for k in range(len(sure) - 1, -1, -1):
        value = -sure[k][0]
        at = bisect_left(tails, value)
        tails[at:at + 1] = [value]
        length[k] = at + 1
    most = max(length, default=0)
    if most < 20:
        return {}, set()
    by_length = {}
    for k, n in enumerate(length):
        by_length.setdefault(n, []).append(k)
    chain, k, value = [], -1, 0
    for n in range(most, 0, -1):
        after = [i for i in by_length[n] if i > k and sure[i][0] > value]
        if not after:
            break
        k = after[-1]
        value = sure[k][0]
        chain.append(sure[k])
    if len(chain) < .5 * (chain[-1][0] - chain[0][0] + 1) or len(chain) < .6 * len({v for v, _p, _t in sure}):
        return {}, set()                                     # numbers that begin anew in every chapter
    whole = []
    for low, high in zip(chain, chain[1:]):                  # between two of them, those whose name was read otherwise in the list
        whole.append(low)
        for entry in seen if high[0] - low[0] > 1 else ():
            if whole[-1][0] < entry[0] < high[0] and whole[-1][1] <= entry[1] <= high[1] and entry[0] in listed:
                whole.append(entry)
    whole.append(chain[-1])
    out, place = {}, {}
    certain = set(map(id, chain))
    for entry in whole:
        value, page, text = entry
        name = _own_name(text, [n for at, n in listed.get(value, ()) if at != page], guess=id(entry) in certain or bool(_PROPERTY.search(text[:_KIN_OF_NAME + 4])))
        if name and not running_text(name):
            out.setdefault(page, []).append((value, f"{value}. {name}"))
            place[value] = page
    whole = [entry for entry in whole if place.get(entry[0]) == entry[1]]
    for (low, start, _a), (high, end, _b) in zip(whole, whole[1:]):           # its number was not read: the list has its name
        for value in range(low + 1, high) if high - low <= 6 and end - start <= 12 else ():
            for page in range(start, end + 1):
                lines = [t for region in _lines(pages[page]) for t in region] if page in pages else ()
                name = next((own for at, name in listed.get(value, ()) if at != page for t in lines
                             if len(own := _own_name(re.sub(r"^[\W\d]+", "", t), [name], guess=False)) >= 2), "")
                if name:
                    out.setdefault(page, []).append((value, f"{value}. {name}"))
                    place[value], start = page, page
                    break
            else:                                            # not read at all: beside the one before it
                name = next((n for _at, n in listed.get(value, ()) if _flat(n)), "")
                if name := _own_name(name, [n for _at, n in listed.get(value, ())]):
                    out.setdefault(start, []).append((value, f"{value}. {name}"))
                    place[value] = start
    for rows in out.values():
        rows.sort()
    lists_ = {page for page, there in dense.items() if len([v for v in there if place.get(v, 0) > page]) >= max(3, .5 * len(there))}
    return out, lists_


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


# Who made the book, set apart like a heading: 홍길동 지음, 한국○○학회 편.
_WRITER = re.compile(r"^(?:\S+\s+){1,3}(?:편저|공저|편역|지음|엮음|옮김|저|역|著|編|編著|譯)$|(?:회|연구소|연구실|편집부|편찬실)\s+편$")
_NO_VERB = re.compile(r"(?:마을|가을|노을|고을|개울|거울|서울|겨울|하늘은|바늘|비늘)$")
_SCRAP_SIGNS = re.compile(r"[\\<>^@|_{}=#$~]|(?<!\S)[;:,.\-*'/]+(?!\S)")
_SCRAP_CHARS = re.compile(r"(?<!\S)\d(?!\S)|(?<![A-Za-z])[A-Z]{1,3}(?![A-Za-z])")
_PAIRS = {"(": ")）", "（": ")）", "「": "」", "『": "』", "[": "]］", "［": "]］", "〔": "〕", "《": "》", "〈": "〉"}


def _crossed(title):
    """天 (地』: a bracket shut by one of another kind. Brackets within brackets are right."""
    open_ = []
    for c in title:
        if c in _PAIRS:
            open_.append(c)
        elif c in ")）」』]］〕》〉" and open_:
            if c not in _PAIRS[open_.pop()]:
                return True
    return False


def legible(title):
    """Could these signs be a heading at all? An engine makes 'eeeeee', '山 9 水 7 火' or 'ErE' out of a drawing."""
    flat = _flat(title)
    if not re.search(r"[^\W\d]", flat):
        return False
    if named(title):
        return True
    if len(flat) >= 4 and len(set(flat)) <= 1 + len(flat) // 8 or re.search(r"([^\W\d])\1{4,}", flat) or _crossed(title):
        return False
    if all(c.isascii() for c in flat):
        if not re.search("[A-Za-z]{2}|[A-Z]&[A-Z]", title) or title[0].islower() and title[1:2].islower():
            return False
        if " " in title and not re.search("[A-Za-z]{3}|[0-9&]", title):      # HO c EE
            return False
        return len(flat) > 3 or not re.search("[a-z][A-Z]|[A-Z][a-z][A-Z]", flat)
    body = title if re.match(r"[가-힣]\s", title) or re.search(rf"[{_CHINESE}]\s+\d", title[:4]) else _NUMBERED.sub("", title, count=1)
    marks = len(_SCRAP_SIGNS.findall(body)) + (0 if re.search("[가-힣]{2}", body) else len(_SCRAP_CHARS.findall(body)))
    return marks <= 1


def _ends_as_verb(title):
    if re.search(r"(?:을|를|은|는)$", title):
        return not _NO_VERB.search(title)
    if re.search(r"(?:면서|지만|므로|니까|하여|되어|있어|없어|않아|이며|하며|되며|으며|하고|되고|있고|없고|않고|에서|에게)$", title):
        return True
    if not re.search(r"[가-힣]다$", title):
        return False
    if re.search(r"[을를]\s+\S+다$", title):
        return True
    return title[-2] in "하있없이되같" or (ord(title[-2]) - 0xAC00) % 28 in (4, 17, 20)         # 한다, 합니다, 했다: not 바다


def running_text(title):
    """A line out of a paragraph, set apart on the page or not: 바람이란 … 이해할 수 있어."""
    title = _name(title)
    numbered = _NUMBERED.match(title) and not re.match(r"[가-힣]\s", title)      # 강 등의 … is no number
    return not named(title) and not numbered and len(title.split()) >= 5 and len(_flat(title)) >= 14 and bool(
        _ends_as_verb(title) or re.search(r"[가-힣][.。]$", title))


def rows_of(heads, total, records=()):
    """[[depth, title, page, kind]]. ``heads``: {page: [[level, title]]} as the document sets them."""
    return nested(ranked(heads, total, records))


IN_INDEX = 99                              # rank of a part of the index: right under it, whatever stands around


def nested(flat_rows):
    """[(rank, kind, title, page)] as [[depth, title, page, kind]]."""
    out, stack = [], []
    for k, (rank, kind, title, page) in enumerate(flat_rows):
        if rank == IN_INDEX:
            out.append([2 if any(r[3] == LIST for r in out) else 1, title, page, kind])
            continue
        while stack and stack[-1] >= rank:
            stack.pop()
        out.append([len(stack) + 1, title, page, kind])
        after = next((r[1] for r in flat_rows[k + 1:] if r[1] != FRONT), None)
        if holds(rank, kind, after):
            stack.append(rank)
    return out


ARRANGED = 10                              # times its level: rank of a heading an AI gave its place (arranged)


def holds(rank, kind, after):
    """May anything stand below this row? A preface has nothing below it, unless an AI that saw the whole book says so."""
    return kind != LIST and (rank >= ARRANGED or kind != FRONT and not (kind == BOOK and after == LIST))


def arranged(rows, others, organize, contents=(), heads=None):
    """The rows [(rank, kind, title, place, …)] with the levels an AI gives them in view of the whole book (ai_outline), or as they are.

    ``others``: headings that were left out, in the same form, which it may take in; ``organize`` takes [(level, kind, title, place)] and
    the printed contents, and gives the levels, or None. ``heads``: {page: [[level, title]]} in the order of each page."""
    rows = list(rows)
    if not organize or len(rows) < 3:
        return rows
    depth = [r[0] for r in nested([r[:4] for r in rows])]
    names, used = {n: [_flat(_tidy(t)) for _l, t in found] for n, found in (heads or {}).items()}, Counter()

    def spot(row):
        """Which heading of its page the row is; the same name may stand there twice."""
        key = row[3], _flat(row[2])
        at = [k for k, name in enumerate(names.get(row[3], ())) if name == key[1]]
        used[key] += 1
        return at[min(used[key], len(at)) - 1] if at else -1
    spots = [spot(r) for r in rows]
    every = [(r, d, s) for r, d, s in zip(rows, depth, spots)]
    for row in others:                                       # before the first row that stands behind it
        here = spot(row)
        at = next((k for k, (r, _d, s) in enumerate(every) if r[3] > row[3] or r[3] == row[3] and s > here >= 0), len(every))
        every.insert(at, (row, 0, here))
    levels = organize([(d, r[1], r[2], r[3]) for r, d, _s in every], [t for t in contents if _flat(t)])
    if levels is None:
        return rows
    return [r if r[1] == LIST or r[0] == IN_INDEX else (ARRANGED * level, *r[1:]) for (r, _d, _s), level in zip(every, levels) if level or r[1] == LIST or r[0] == IN_INDEX]


def left_out(heads, rows, filled=()):
    """[(rank, kind, title, page)] of the headings of the pages that are not among the rows."""
    have = {(r[3], _flat(r[2])) for r in rows}
    there = Counter((r[3], _flat(r[2])) for r in rows)
    out, seen = [], Counter(_flat(t) for rows_ in heads.values() for _l, t in rows_)
    for page in sorted(heads):
        for level, title in heads[page] if page not in filled else ():
            title = _tidy(title)
            flat = _flat(title)
            if there[page, flat]:
                there[page, flat] -= 1
                continue
            if len(flat) < 2 or seen[flat] > 3 or _is_contents(title) or _INDEX.fullmatch(title) or strokes(title) or not legible(title) or running_text(title) or (
                    any(p == page and other != flat and (flat in other or other in flat) for p, other in have if other)):
                continue
            out.append((level, CHAPTER if level <= 3 else GROUP if level == 4 else ITEM, title, page))
    return out


ENTRY = 9                                  # level of an entry found by its number


def _grouped(title):
    """[草上], of a group whose first line ran on behind it in a list."""
    match = re.match(r"\s*([\[〔][^\]〕]{1,8}[\]〕])", title)
    return _flat(match[1] if match else title)


def _repeats(title, volume):
    """Is this only the name of the volume right above it, printed or read again?"""
    name = named(volume)
    return bool(name) and name[1] == VOLUME and len(_flat(title)) >= 2 and not named(title) and _flat(title) in _flat(volume)


def _book_title(found):
    """『book』, where its volumes are named with it."""
    names = [m[1] for rows in found.values() for _l, t in rows if (m := _PARTED.fullmatch(t)) and m[1]]
    return _most(names) if len(names) >= 3 else ""


class Ranked(list):
    """The rows, with the pages its contents fill."""
    checked = False                                          # were the lists held against the text of the pages?
    told = ()                                                # the titles in its printed contents
    contents = running = lists = early = frozenset()             # lists: pages that list the entries of a volume before their text


def document_form(options):
    """What the document makes of a line of the reading (說 of 说), for names that are to be found in it."""
    from functools import lru_cache
    from .collate.zh import _cc
    from .korean_forms import korean_forms
    traditional, korean_, marks = (getattr(options, name, False) for name in ("traditional", "korean_forms", "punctuation"))
    table = str.maketrans("《》〈〉", "『』「」") if marks else {}

    @lru_cache(maxsize=None)
    def form(text):
        text = _cc("s2t").convert(text) if traditional else text
        return (korean_forms(text) if korean_ else text).translate(table)
    return form


def _formed(records, form):
    return [{"pdf_page": r["pdf_page"], "merged": {"regions": [{"kind": region.get("kind"), "paragraphs": [{"columns": [
        {"text": form(_name(c.get("text")))} for p in region.get("paragraphs") or () for c in p.get("columns") or ()]}]}
        for region in (r.get("merged") or {}).get("regions") or ()]}} for r in records]


def ranked(heads, total, records=(), form=None):
    """[(rank, kind, title, page)] in the order of the book."""
    if form:
        records = _formed(records, form)
        heads = {n: [[level, form(title)] for level, title in rows] for n, rows in heads.items()}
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
            parts = _split(_once(title))
            for part in (_cut(p, names) for p in parts):
                at = text.find(_flat(part)[:12])
                here.append((at if at >= 0 else 1e9 if here else -1, level, part))
        listed = [_flat(t) for _a, _l, t in here]
        for title, at in scan(pages[page], names) if page in pages else ():
            flat = _flat(title)
            if _parted(title):                               # 『another book』卷三 under a passage tells where it is from
                value, part = named(title)[2], _flat(named(title)[4])
                if not any(n[1] == VOLUME and n[2] == value and _within(part, _flat(n[4])) for n in names) and not (at <= 10 and "第" in title):
                    continue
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
    early = _before_contents(found, filled, names, [t for t, _p in contents])
    for page, ordered in found.items():
        found[page] = [h for h in ordered if (page, _flat(h[1])) not in early]
    _mended(found, contents)
    for ordered in found.values():
        for k in range(len(ordered) - 1, 0, -1):             # 『book』總說下卷第二 總說下: the name of the volume, said again
            if _repeats(ordered[k][1], ordered[k - 1][1]):
                del ordered[k]
    index_at = min((n for n, names_ in starts.items() if any(_INDEX.fullmatch(t) for t in names_)), default=total + 1)
    running, only_lists = running_entries(pages, filled, index_at)
    where = {v: page for page, rows in running.items() for v, _t in rows}
    ours = [(level, page, r[0]) for page, rows in found.items() for level, t in rows if (r := _running(t)) and where.get(r[0]) == page]
    if sum(level < 4 for level, _p, _v in ours) > .3 * len(where):            # the document has them as its chapters
        running, only_lists, where = {}, set(), {}
    _sisters(found, contents, pages, running)
    again = {_grouped(t) for page, rows in found.items() if page not in only_lists for _l, t in rows}
    for page in only_lists:                                  # the groups of the list stand again over the entries themselves
        found[page] = [h for h in found.get(page, ()) if named(h[1]) or not ((r := _running(h[1])) and r[0] in where or _grouped(h[1]) in again)]
    for page, rows in running.items():
        given = {r[0]: t for _l, t in found.get(page, ()) if (r := _running(t))}
        rows[:] = [(v, given.get(v, t)) for v, t in rows]    # a title of the document is no guess
        there = {v for v, _t in rows}
        kept = [h for h in found.get(page, ()) if not ((r := _running(h[1])) and r[0] in there)]
        text = texts.get(page, "")
        at = lambda title: (lambda k: k if k >= 0 else 0)(text.find(_flat(title)[:8]))
        placed, reached = [], 0
        for _v, t in rows:                                   # by their numbers, wherever a letter differs from the text
            reached = max(reached, at(t))
            placed.append((reached, ENTRY, t))
        found[page] = [h[1:] for h in sorted([*((at(t), level, t) for level, t in kept), *placed], key=lambda h: h[0])]
    book = _book_title(found)
    first = min((p for p in found if any(named(t) for _l, t in found[p])), default=0)       # 0: a book without numbers has no front part to tell
    for title, page in _from_contents(contents, [(t, p) for p in found for _l, t in found[p]], total, texts):
        found.setdefault(page, []).insert(0, [3, title])
    flat_rows, last, reached = [], {}, None                  # reached: the strokes of the index we are in
    order = sorted(pages)

    def ahead(page):
        """The strokes on the pages behind this one, of the same index."""
        for p in order[order.index(page) + 1:] if page in pages else ():
            if any(_INDEX.fullmatch(name) for name in starts.get(p, ())):
                return
            for region in _lines(pages[p]):
                for line in region:
                    yield from (number(s[:-1]) for s in strokes_in(_EDGE.sub("", line)))

    for page in sorted(set(found) | set(starts)):
        here, names_here = found.get(page) or (), list(starts.get(page, ()))
        lines = [t for region in _lines(pages[page]) for t in region] if page in pages else []
        inside = [_EDGE.sub("", t) for t in lines]
        flat_rows.extend((-1, LIST, name, page) for name in names_here if name not in inside or not _INDEX.fullmatch(name))
        if any(name not in inside and _INDEX.fullmatch(name) for name in names_here):
            reached = 0
        waiting = []

        def settle():
            nonlocal reached
            for count, part in sorted(waiting):              # two columns read across: 十九 before 十八
                if reached < count and not any(reached < n < count for n in ahead(page)):      # 二十 read for 十二: smaller ones follow
                    flat_rows.append((IN_INDEX, ITEM, part, page))
                    reached = count
            waiting.clear()
        for line in inside if reached is not None or names_here else ():
            if line in names_here and _INDEX.fullmatch(line):
                settle()
                names_here.remove(line)
                flat_rows.append((-1, LIST, line, page))
                reached = 0
            elif reached is not None:
                waiting += [(number(s[:-1]), s) for s in strokes_in(line)]
        settle()
        if reached is not None and lines:
            here = [h for h in here if not strokes(h[1])]
        for level, title in here:
            title = _tidy(title)
            if (part := strokes(title)) and reached is not None:
                if (count := number(_STROKES.fullmatch(part)[1])) > reached:
                    flat_rows.append((IN_INDEX, ITEM, part, page))
                    reached = count
                continue
            if len(title) > 40 and (short := re.match(r"(.{2,24}?)\s*[(（]", title)):      # a title with a long remark
                title = short[1]
            name = named(title)
            if _is_contents(title):
                if not pages:                                # no text to look at: the headings are all there is
                    if last.get("list", (-9,))[0] < page - 1:
                        flat_rows.append((-1, LIST, title, page))
                    last["list"] = page,
                elif page not in starts and not any(p in filled for p in (page - 1, page)) and re.match(rf"\s*{_FIGURES}", title) and _prints(lines, lambda t: _flat(t) == _flat(title)):
                    flat_rows.append((-1, LIST, title, page))
                continue
            if _INDEX.fullmatch(title):
                if pages and title not in starts.get(page, ()) and not _prints(lines, lambda t: _flat(t) == _flat(title)):
                    continue
                reached = 0 if reached is None else reached
                if not _same_index(title, [r[2] for r in flat_rows if r[1] == LIST and _INDEX.fullmatch(r[2])]):
                    flat_rows.append((-1, LIST, title, page))
                continue
            if level == ENTRY:
                flat_rows.append((6, ITEM, title, page))
                continue
            if name:
                rank, kind = name[:2]
                title = _cut(title, names)
            elif book and level <= 4 and page >= first and title.startswith(book) and re.match(r"\s*[㐀-鿿豈-﫿]", title[len(book):]):      # a part beside the volumes
                rank, kind = 1, VOLUME
            elif _BACK.search(title) and len(_flat(title)) <= 14 and level <= 5:
                rank, kind = -1, FRONT
            elif level == 1:
                rank, kind = -1, BOOK
            elif level == 2:
                rank, kind = 1, VOLUME
            elif level == 3:
                rank, kind = (1, FRONT) if page < first or _FRONT.fullmatch(title) or _FRONT_WORDS.search(title) else (3, CHAPTER)
            elif _worth(title, level):
                rank, kind = (3, CHAPTER) if level == 4 and below_volume(flat_rows) else (5, GROUP) if level == 4 else (6, ITEM)
            else:
                continue
            if kind in (GROUP, ITEM) and page < first and level > 4:
                continue
            if level <= 3 and not re.search(r"\d\s*$", title):
                reached = None                               # a chapter or an appendix behind the index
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
    group = lambda k: running and re.fullmatch(r"\[[^\]]+\]", flat_rows[k][2]) and k + 1 < len(flat_rows) and _running(flat_rows[k + 1][2])
    plain = [k for k, r in enumerate(flat_rows) if r[1] == ITEM and r[0] != IN_INDEX and not _NUMBERED.match(r[2]) and not group(k)]
    count = sum(r[1] in (VOLUME, CHAPTER, SECTION) and named(r[2]) is not None for r in flat_rows)
    if count >= 3 and len(plain) < max(20, 2 * count):       # a book of chapters; one of many entries (drugs, recipes) keeps them
        flat_rows = [r for k, r in enumerate(flat_rows) if k not in set(plain)]
    often = {}                                               # 校注 or [校注] under every entry is a label, no place to jump to
    for title, page in [(r[2], r[3]) for r in flat_rows if len(_flat(r[2])) <= 4] + [(t, p) for p, rows in found.items() for _l, t in rows if _BRACKETED.fullmatch(t)]:
        often.setdefault(_flat(title), set()).add(page)
    flat_rows = [r for r in flat_rows if r[1] not in (ITEM, GROUP) or r[0] == IN_INDEX or named(r[2]) or _running(r[2]) or len(often.get(_flat(r[2]), ())) < 5]
    out = Ranked(r for r in without_text(flat_rows) if r[1] == LIST or r[0] == IN_INDEX or legible(r[2]) and not running_text(r[2]))
    out.contents, out.lists = frozenset(filled), frozenset(only_lists)
    out.early = early
    out.told = [t for t, _p in contents]
    out.checked = bool(pages)
    out.running = frozenset((page, title) for page, rows in running.items() for _v, title in rows)
    return out


def entries(heads, total, records=()):
    """[[depth, title, page, kind]] for the PDF; the pages themselves where the book gives too few headings."""
    return filled_up(rows_of(heads, total, records), total)


def filled_up(out, total):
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
    elif name and (volume := _OF_BOOK.fullmatch(text)) and volume[2] not in "上中下":
        text = f"{volume[1]} 제{name[2]}권"
    elif name and (volume := _PARTED.fullmatch(text)):
        text = " ".join(filter(None, (volume[1], volume[2], f"제{name[2]}권")))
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
        extra = rest[1] if len(rest) > 1 else {}             # after the original's own (like_original)
        colour, bold, italic = extra.get("look") or (colour, bold, False)
        if hangul and not extra.get("title") and not extra.get("hanja"):
            title = in_hangul(title)
        if extra.get("form") and (match := re.match(r"제(\d+)([부권편장절])\s+(?=\S)", title)):
            lead, gap, after = extra["form"]
            title = f"{lead}{match[1]}{gap}{match[2]}{after or ' '}{title[match.end():]}"
        out.append([depth, title, page, {"kind": 1, "page": page - 1, "color": colour, "bold": bold, **({"italic": True} if italic else {})}])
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


POLICIES = {"auto": "자동 (기존 책갈피를 살리고 빠진 곳 채우기)", "original": "원본 책갈피 그대로", "new": "새로 만들기 (기존 책갈피의 이름·색 참고)"}
_PAGE_NAME = re.compile(r"\W*(?:p\.?|pp\.?|page|쪽|페이지)?\s*\d+\s*(?:쪽|페이지|p)?\W*", re.I)


def _useless(title):
    """A page number, a file name, a sentence or no letter at all: no name of a part of the book."""
    title = _name(title)
    return (not _flat(title) or bool(_PAGE_NAME.fullmatch(title)) or "\ufffd" in title or running_text(title) or len(title) > LONGEST
            or bool(re.fullmatch(r".*\.(?:jpe?g|png|tiff?|bmp|pdf)", title, re.I)))


def poor(own, ours):
    """Do the original's own bookmarks tell less of the book than its headings do? Never without headings to put in their place."""
    real = [r for r in ours if len(r) > 3 and r[3] not in (LIST, PAGE)]
    if len(real) >= 2 and sum(_useless(row[1]) for row in own) >= len(own) / 2:
        return True
    main = [r for r in real if r[3] in (VOLUME, CHAPTER, SECTION)]
    return len(main) >= 6 and len(own) < len(main) / 3


def _sound(text):
    """The letters by their Korean sound: 山水論 and 산수론 are one name."""
    from .outline_fill import read
    return _flat(read(text or "")).lower()


def _told_on(row, by_page, text):
    """Is this bookmark's name on the page it points at, or beside it? 권제3 is there as 卷第三 too."""
    from .outline_fill import _names
    near = (row[2] - 1, row[2], row[2] + 1)
    if any(name[:16] in text.get(n, "") for name in _names(row[1]) for n in near):
        return True
    name = named(row[1])
    return bool(name) and any(re.search(rf"[{_CHINESE}가-힣]", t) and any(
        number(m[1]) == name[2] and _UNITS[m[2] or name[3]][1] == name[1]
        for m in re.finditer(rf"[第제]\s*([{_DIGITS}]{{1,5}})\s*([部부卷권編编편篇章장節节절])?", t)
        if m[2] or re.search(r"[卷권]\s*$", t[:m.start()]) and name[3] == "권")
        for n in near if n in by_page for region in _lines(by_page[n]) for t in region)


def _look(row):
    details = row[3] if len(row) > 3 and isinstance(row[3], dict) else {}
    colour = tuple(round(float(c), 3) for c in details.get("color") or (0, 0, 0))
    return colour, bool(details.get("bold")), bool(details.get("italic"))


_FORM = re.compile(r"((?:제|第)?\s*)\d+(\s*)([부권편장절])([\s.:·,)\-]*)(?=\S)")
_PLAIN_LOOK = ((0.0, 0.0, 0.0), False, False)


def _most(values):
    from collections import Counter
    return Counter(values).most_common(1)[0][0] if values else None


def _begins(ours, theirs):
    """Is 시호 the start of 2. 시호 Bupleuri Radix, which says more?"""
    plain = lambda text: re.sub(r"[(（\[〔][^)）\]〕]*[)）\]〕]", " ", re.sub(r"^\s*[\d.()（）]+\s*", "", text))      # 시호(柴胡)
    words = lambda text: [_sound(w) for w in plain(text).split() if _sound(w)]
    if len(_flat(theirs)) >= len(_flat(ours)):
        return False
    ours, theirs = words(ours), words(theirs)
    return bool(theirs) and len("".join(theirs)) >= 2 and ours[:len(theirs)] == theirs


def _good_looks(looks):
    """Can the headings be read, and their levels told apart, in the original's colours?"""
    kinds = {kind: _most(found) for kind, found in looks.items() if kind != LIST}
    pale = lambda c: .299 * c[0] + .587 * c[1] + .114 * c[2] > .75
    if any(pale(look[0]) for look in kinds.values()):
        return False
    if any(len(found) >= 4 and found.count(_most(found)) < len(found) / 2 for found in looks.values()):      # every one in another colour
        return False
    return len(kinds) < 2 or len(set(kinds.values())) > 1


def like_original(own, rows, records=(), sure=False):
    """Our rows made after the original's own bookmarks: the names it already has, where they point, their colours and weight,
    and the way it writes 제1장. One of its own that we did not find is put in at its level; with ``sure`` only if its page has it.

    Bookmarks that mostly name nothing on their pages are left out of account, and so are looks nobody can read or tell apart.
    A row may get a fifth item: {"title": as the original writes it, "look": (colour, bold, italic), "form": ..., "hanja": True}."""
    usable = [r for r in own if not _useless(r[1])]
    if not usable:
        return rows
    rows = [[*r, {}] if len(r) == 4 else list(r) for r in rows]
    text = {r["pdf_page"]: _sound("".join(t for region in _lines(r) for t in region)) for r in records}
    sounds = [_sound(r[1]) for r in rows]
    from difflib import SequenceMatcher
    likely = []
    for m, mine in enumerate(usable):
        name, sound = named(mine[1]), _sound(mine[1])
        for k, row in enumerate(rows):
            if row[3] == PAGE or abs(row[2] - mine[2]) > 1:
                continue
            theirs = named(row[1])
            like = SequenceMatcher(None, sound, sounds[k], autojunk=False).ratio() if sound and sounds[k] else 0
            if name and theirs:
                like = max(like, .75) if name[:3] == theirs[:3] else 0
            elif row[3] == LIST and (_is_contents(row[1]) and _is_contents(mine[1]) or _INDEX.fullmatch(row[1]) and _INDEX.fullmatch(_tidy(mine[1]))):
                like = max(like, .9)
            elif theirs and theirs[4] and _sound(theirs[4]) == sound:         # 총론 for 제1장 총론
                like = .95
            elif _begins(row[1], mine[1]):
                like = .9
            elif len(sound) >= 4 and (sounds[k].startswith(sound) or sounds[k].endswith(sound)):
                like = max(like, .8)
            if like - .01 * abs(row[2] - mine[2]) >= .69:
                likely.append((like - .01 * abs(row[2] - mine[2]), m, k))
    taken, matched = {}, set()                               # the surest pairs first
    for _like, m, k in sorted(likely, key=lambda v: (-v[0], v[1], v[2])):
        if m not in matched and k not in taken:
            matched.add(m)
            taken[k] = m
    pairs = [(usable[m], rows[k]) for k, m in sorted(taken.items())]
    twice = {m for _like, m, _k in likely} - matched         # names a heading another of them already names
    alone = [mine for m, mine in enumerate(usable) if m not in matched and m not in twice]
    by_page = {r["pdf_page"]: r for r in records}
    seen = {id(r): _told_on(r, by_page, text) for r in alone}
    if text and len(usable) >= 3 and len(pairs) + sum(seen.values()) < len(usable) * .4:
        return [r[:4] for r in rows]                         # another book's, or all wrong
    looks = {}                                               # how the original shows a kind of heading
    levels = {}                                              # its level → our level and kind
    for mine, row in pairs:
        looks.setdefault(row[3], []).append(_look(mine))
        levels.setdefault(mine[0], []).append((row[0], row[3]))
        row[2], row[4] = mine[2], {"own": True}
        if not (named(row[1]) and not named(mine[1]) or _begins(row[1], mine[1])):       # its number is worth more than the bare name
            row[1], row[4] = _name(mine[1]), {"title": True, "own": True}
    depth_of = {}
    for row in rows:
        depth_of.setdefault(row[3], []).append(row[0])
    for mine in alone:
        name = named(mine[1])
        if sure and text and not seen[id(mine)]:
            continue
        if _is_contents(mine[1]) or _INDEX.fullmatch(_tidy(mine[1])):
            kind = LIST
        elif name:
            kind = name[1]
        else:
            kind = _most([kind for _d, kind in levels.get(mine[0], ()) if kind != LIST]) or (CHAPTER if mine[0] == 1 else GROUP)
        depth = 1 if kind == LIST else _most(depth_of.get(kind)) or _most([d for d, _k in levels.get(mine[0], ())]) or mine[0]
        looks.setdefault(kind, []).append(_look(mine))
        at = next((k for k, r in enumerate(rows) if r[2] > mine[2] or r[2] == mine[2] and r[0] > depth), len(rows))
        rows.insert(at, [depth, _name(mine[1]), mine[2], kind, {"title": True, "own": True}])
    styled = any(_look(r)[0] != (0, 0, 0) for r in usable) and _good_looks(looks)        # all black tells no level apart
    forms = [(m[1], m[2], m[4]) for r in usable if (m := _FORM.match(_name(r[1])))]
    chinese = [bool(re.search(f"[{_CHINESE}]", r[1])) for r in usable]
    source = {id(row): mine for mine, row in pairs}
    for row in rows:
        extra = row[4]
        if styled and row[3] in looks:
            extra["look"] = _look(source[id(row)]) if id(row) in source else _most(looks[row[3]])
        if not extra.get("title"):
            if forms:
                extra["form"] = _most(forms)
            if sum(chinese) > len(chinese) / 2:
                extra["hanja"] = True
    return rows


def _in_order(rows):
    """The page of each row by its place in the list, for the trees that follow the book; None in one beside it, like a list
    of the figures after the text. A parent without a page stands where its first child does."""
    trees = []
    for k, row in enumerate(rows):
        if row[0] == 1 or not trees:
            trees.append([])
        trees[-1].append(k)
    pages = [row[2] if row[2] >= 1 else None for row in rows]
    for tree in trees:
        for k in reversed(tree):
            if pages[k] is None:
                pages[k] = next((pages[n] for n in tree if n > k and rows[n][0] > rows[k][0] and pages[n]), None)
    ends, best = [], []                                      # the heaviest run of trees, each beginning where the one before ends
    for tree in trees:
        own = [pages[k] for k in tree if pages[k]]
        ends.append((own[0], max(own)) if own else None)
    for k, tree in enumerate(trees):
        weight, before = 0, None
        if ends[k]:
            for n in range(k):
                if ends[n] and ends[n][1] - 1 <= ends[k][0] and ends[n][0] <= ends[k][0] and best[n][0] > weight:
                    weight, before = best[n][0], n
        best.append((weight + len(tree) if ends[k] else 0, before))
    keep, k = set(), max(range(len(trees)), key=lambda n: best[n][0], default=None)
    while k is not None:
        keep.update(trees[k])
        k = best[k][1]
    return [page if k in keep else None for k, page in enumerate(pages)]


def _in_its_form(title, like):
    """卷第四 as the original writes its volumes, 권제4; its own way of counting is taken from the first of ``like``."""
    from . import outline_fill
    form = next((m for t in like if (m := re.match(r"(\s*(?:[권卷]\s*)?(?:[제第]\s*)?)(\d{1,3})(\s*[부권편장절卷章節节])?(\s*)", t))), None)
    name = named(title)
    if not form or not name:
        return title
    rest = _name(name[4])
    return (form[1] + str(name[2]) + (form[3] or "") + (" " + outline_fill._written(rest, like) if rest else "")).strip()


def _before(own, contents):
    """The volumes of the original that point at a page before the contents."""
    return [r for r in own if 1 <= r[2] < min(contents, default=0) and (n := named(r[1])) and n[1] == VOLUME]


def _without_tables(own, ours, contents):
    """The original's rows without the volumes that point at a table before the contents (an earlier version put them there)."""
    first = min(contents, default=0)
    behind = {n[:3] for r in ours if r[2] > first and (n := named(r[1])) and n[1] == VOLUME}
    if sum(1 <= r[2] < first and (n := named(r[1])) is not None and n[:3] in behind for r in own) < 3:
        return own
    out = []
    for k, row in enumerate(own):
        alone = k + 1 == len(own) or own[k + 1][0] <= row[0]
        name = named(row[1])
        if alone and name and name[1] == VOLUME and 1 <= row[2] < first and name[:3] in behind:
            continue
        out.append(row)
    return out


def stocked(rows, own, ours):
    """What we found below the volumes of a list that named hardly any: where most of the volumes are ours, their entries are
    put in too, and the volumes, chapters and entries are told apart by colour if the original has none."""
    from . import outline_fill
    volume = lambda row: (n := named(row[1])) and n[1] == VOLUME and n[:3]
    added = [r for r in rows if isinstance(r[3], dict) and r[3].get("added") and volume(r)]
    if len(added) < 3 or len(added) < sum(bool(volume(r)) for r in own):
        return rows
    names = [r[1] for r in own if not _useless(r[1])]
    plain_ = all(_look(r)[0] == (0, 0, 0) for r in own)
    dressed = lambda kind, page, look: {"kind": 1, "page": page - 1, "color": LOOKS[kind][0] if plain_ else look[0], "bold": LOOKS[kind][1] if plain_ else look[1], "added": True}
    below = {}
    for k, row in enumerate(ours):
        if key := volume(row):
            below.setdefault(key, []).append((row, list(itertools.takewhile(lambda r: r[0] > row[0] and not volume(r), ours[k + 1:]))))
    said = lambda title: _sound(outline_fill.bare(title))
    have = {(said(r[1]), r[2]) for r in rows}
    out = []
    for k, row in enumerate(rows):
        key = volume(row)
        if key and plain_ and isinstance(row[3], dict):
            row = [*row[:3], {**row[3], "color": LOOKS[VOLUME][0], "bold": True}]
        out.append(row)
        if not key or k + 1 < len(rows) and rows[k + 1][0] > row[0]:
            continue
        fresh = []
        head, entries_ = next((v for v in below.get(key, ()) if abs(v[0][2] - row[2]) <= 2), (None, ()))
        for depth, title, page, kind in (r[:4] for r in entries_):
            if any((said(title), n) in have for n in (page - 1, page, page + 1)):
                continue                                     # the original has it, at whatever level
            fresh.append((said(title), page))
            if len(_flat(title)) <= 20:                      # the number of an entry is its place in the book
                lead = re.match(r"\s*\d+\s*[.．]\s*", title)
                bare = outline_fill._written(title[lead.end():] if lead else title, [outline_fill.bare(t) for t in names])
                title = f"{lead[0].strip()} {bare}" if lead else bare
            out.append([row[0] + depth - head[0], title, page, dressed(kind if kind in LOOKS else ITEM, page, _look(row) if kind in (CHAPTER, SECTION) else _PLAIN_LOOK)])
        have.update(fresh)                                   # the original may name a volume twice
    return settled(out)


def _unfilled(own):
    """Does the list itself show that something is not there: a number passed over, a volume without the entries others have?"""
    numbers, children = {}, {}
    for k, row in enumerate(own):
        if name := named(row[1]):
            before = numbers.get((name[1], row[0]))
            if before and name[2] > before + 1:
                return True
            numbers[name[1], row[0]] = name[2]
            children.setdefault(row[0], set()).add(k + 1 < len(own) and own[k + 1][0] > row[0])
    return any(len(kinds) == 2 for kinds in children.values())


def filled_in(own, records, ours=(), skip=()):
    """The original's own rows with what they lack (outline_fill): the names of the book like its own at each level, headings
    of a kind it has, and, below a volume or chapter it leaves empty, what we found there. Its own rows are not touched.

    A row added has details of the kind the original's have as its fourth item, with "added" among them."""
    from . import outline_fill
    own = [row if row[0] == level[0] else level for row, level in zip(own, settled(own))]
    rows, places = list(own), {}
    order = {id(row): page for row, page in zip(rows, _in_order(rows))}
    usable = [row for row in own if not _useless(row[1]) and order[id(row)]]
    if sum(row[2] >= 1 for row in usable) < 2:
        return rows
    looks = {}
    for row in usable:
        looks.setdefault(row[0], []).append(_look(row))
    titles = {depth: [r[1] for r in usable if r[0] == depth] for depth in looks}
    numbered = {depth for depth, names in titles.items() if sum(bool(outline_fill._LEAD.match(t)) for t in names) > len(names) / 2}

    def details(depth, page):
        colour, bold, italic = _most(looks[depth])
        return {"kind": 1, "page": page - 1, "color": colour, "bold": bold, **({"italic": True} if italic else {}), "added": True}

    def key(title):
        return _sound(outline_fill.bare(title))
    by_page, read = {r["pdf_page"]: r for r in records}, {}

    def line_of(title, page):
        """Which line of the page the heading is; before them all if it is not found."""
        if page not in read:
            read[page] = [(line.text, key(line.text)) for line in outline_fill.lines_of(by_page[page])] if page in by_page else []
        name, sound = named(title), key(title)
        return next((k for k, (text, said) in enumerate(read[page]) if said and (said == sound or len(sound) >= 3 and said.startswith(sound)
                     or name and (other := named(text)) and other[:3] == name[:3])), -1)
    fresh = []                                               # (page, line of the page, row)
    for depth, title, page, at, _example in outline_fill.missing(usable, records, skip, places):
        fresh.append((page, at, [depth, title, page, details(depth, page)]))
    taken = usable + [row for _page, _at, row in fresh]
    have = {(key(row[1]), row[2]) for row in taken}
    kinds = {}                                               # the kind of heading → the level the original gives it
    for row in usable:
        if name := named(row[1]):
            kinds.setdefault(name[1], []).append(row[0])
    tops = sorted((order[id(row)], row[0]) for row in usable if named(row[1]))
    below = {}
    for top, depth in tops:
        after = next((page for page, other in tops if page > top and other <= depth), 10 ** 9)
        below[top, depth, after] = any(row[0] > depth and top <= row[2] < after for row in taken)
    for row in ours:
        depth, title, page, kind = row[:4]
        if kind in (LIST, PAGE, BOOK, FRONT) or page in skip or any((key(title), n) in have for n in (page - 1, page, page + 1)):
            continue
        name = named(title)
        if name:
            if name[1] not in kinds:
                continue
            level = _most(kinds[name[1]])
            title = _in_its_form(title, [r[1] for r in usable if r[0] == level and (n := named(r[1])) and n[1] == name[1]])
        else:
            home = next(((top, d) for (top, d, after), full in below.items() if top <= page < after and not full), None)
            if not legible(title):
                continue
            if home is not None and home[1] + 1 in looks:
                level = home[1] + 1
            elif numbered and outline_fill._LEAD.match(title):
                level = min(numbered)
            else:
                continue
            title = outline_fill._written(title, titles[level]) if len(_flat(title)) <= 20 else title
        have.add((key(title), page))
        fresh.append((page, line_of(row[1], page), [level, title, page, details(level, page)]))
    for (top, depth, after), full in below.items():          # a volume without entries like the others': its small headings
        if full or depth + 1 not in looks:
            continue
        part = [r for r in records if top <= r["pdf_page"] < after]
        for title, page, at in outline_fill.apart(part, skip):
            if not any((key(title), n) in have for n in (page - 1, page, page + 1)):
                fresh.append((page, at, [depth + 1, outline_fill._written(title, titles[depth + 1]), page, details(depth + 1, page)]))
    meant = {id(row): row[0] for row in rows}                # the level a row is of, wherever it had to be put
    for page, at, row in sorted(fresh, key=lambda v: (*v[:2], v[2][0])):
        level = row[0]
        before = [k for k, other in enumerate(rows) if (there := order[id(other)]) and (
            there < page or there == page and places.get(id(other), (page, -1))[1] <= at)]
        spot = before[-1] + 1 if before else next((k for k, other in enumerate(rows) if order[id(other)]), 0)
        parent = next((k for k in range(spot - 1, -1, -1) if meant[id(rows[k])] < level), None)
        if level > 1 and parent is None:
            continue
        after = next((other for other in rows[spot:] if id(other) in order and not (isinstance(other[3], dict) and other[3].get("added"))), None) if spot < len(rows) else None
        if after is not None and after[0] > level:           # it would take the original's own entries from where they are
            continue
        if name := named(row[1]):
            end = next((k for k in range(spot, len(rows)) if parent is not None and rows[k][0] <= rows[parent][0]), len(rows))
            if any((n := named(other[1])) and n[:3] == name[:3] for other in rows[0 if parent is None else parent + 1:end]):
                continue
        row[0] = 1 if parent is None else min(level, rows[parent][0] + 1)
        places[id(row)], order[id(row)], meant[id(row)] = (page, at), page, level
        rows.insert(spot, row)
    return rows


def with_lists(own, starts):
    """The contents and the indexes among the original's rows, where it has none."""
    own = list(own)
    for page, names in starts.items():
        for name in names:
            same = _is_contents if _is_contents(name) else _INDEX.fullmatch
            if not any(same(_tidy(row[1])) for row in own if name == "목차" or abs(row[2] - page) <= 1):
                _put(own, [1, name, page, LIST])
    return own


def make(records, doc, folder, load_image, title="", stop=lambda: False, policy="auto", organize=None):
    """(rows, where from): "원본", "제목", "쪽" or, in place of poor ones of the original, "새로".

    The original's own bookmarks stay where they are any good; a contents or an index they lack is added.
    ``organize``: an AI that arranges those made here (arranged)."""
    try:
        own = doc.get_toc(simple=False)
    except Exception:
        own = []
    total = len(doc)
    good = sum(1 <= row[2] <= total for row in own)
    prints, saved = fingerprints(records), _saved(folder)
    heads, rest = {}, []
    for record in records:
        found = _heads(saved.get(str(record["pdf_page"])), prints[record["pdf_page"]])
        # A page an earlier version only kept as "contents", though it does not call itself one, may have headings.
        if found is not None and not (found == [[3, "차례"]] and not any(_is_contents(_EDGE.sub("", t)) for region in _lines(record) for t in region)):
            heads[record["pdf_page"]] = found
        else:
            rest.append(record)

    def ours():
        rows = _of_document(folder, prints, records)
        if rows is None:
            if rest:
                heads.update(_found(rest, doc, load_image, folder / "page-structure", title, stop))
            rows = rows_of({n: h for n, h in heads.items() if n <= total}, total, [r for r in records if r["pdf_page"] <= total])
        return [r for r in rows if r[2] <= total]
    whole = good > 1 and good >= len(own) / 2 or policy == "original" and good
    rows = None
    if whole and policy != "original":                       # a full list of names needs no second look at the pages
        if policy == "new" or len(own) < max(8, total / 8) or sum(_useless(row[1]) for row in own) >= len(own) / 2:
            rows = ours()
            whole = policy != "new" and not poor(own, rows)
    if whole and policy == "auto" and good > 1:
        starts, listed, _rows = lists(records, heads)
        if rows is None:                                     # the pages are looked at again only for what the list shows to lack
            rows = ours() if not rest or _of_document(folder, prints, records) is not None or _unfilled(own) or len(_before(own, listed)) >= 3 else []
        own = _without_tables(own, rows, listed)
        own = stocked(filled_in(own, records, rows, listed | set(starts)), own, rows)
    if whole:
        return with_lists(own, lists(records, heads)[0]), "원본"
    rows = ours() if rows is None else rows
    if organize and not (_saved(folder, "document").get("ai") and _of_document(folder, prints, records) is not None):
        _starts, filled, told = lists(records, heads)
        flat_rows = [(IN_INDEX if r[3] == ITEM and strokes(r[1]) else ARRANGED * r[0] if r[3] != LIST else -1, r[3], r[1], r[2]) for r in rows]
        rows = nested(arranged(flat_rows, left_out({n: h for n, h in heads.items() if n <= total}, flat_rows, filled), organize, [t for t, _p in told], heads))
    rows = filled_up(rows, total)
    own = [row for row in _without_tables(own, rows, lists(records, heads)[1]) if 1 <= row[2] <= total]
    if any(not _useless(row[1]) for row in own):
        found = [r for r in rows if r[3] != PAGE]
        rows = filled_up(like_original(own, found, records, sure=policy == "new"), total)
        by_page = {r["pdf_page"]: r for r in records}
        text = {n: _sound("".join(t for region in _lines(r) for t in region)) for n, r in by_page.items()}
        real = [r for r in own if not _useless(r[1])]
        told = [r for r in real if r[2] not in by_page or _told_on(r, by_page, text)]
        if policy == "new" and len(told) >= max(3, .6 * len(real)):       # a good list: ours are put into it, not it into ours
            starts, listed, _rows = lists(records, heads)
            base = [r for k, r in enumerate(real) if any(r is t for t in told) or _is_contents(r[1]) or re.search("[목록錄录目]$", _name(r[1]))
                    or any(c is t for c in itertools.takewhile(lambda c: c[0] > r[0], real[k + 1:]) for t in told)]      # 묶음 over its entries
            better = filled_in(base, records, found, listed | set(starts))
            if len(better) >= len(rows):
                rows = with_lists(better, starts)
    elif good == 1 and _name(own[0][1]):
        _put(rows, own[0])
    named_ = any(isinstance(row[3], dict) or row[3] not in (PAGE, LIST) for row in rows)
    return rows, "쪽" if not named_ else "새로" if good > 1 else "제목"
