"""Bookmarks the original's own list lacks, found after its example.

A person who set bookmarks by hand shows with them what they want: a colour and a weight for each level, a way of writing the
names, and, on the pages the bookmarks point at, what such a name looks like in the book. The lines the names stand in are
looked up in the reading, what they have in common is learnt (the same word comes after the name; the line is set in; or the
name has a line of its own, larger or apart from the text), and every other line of the book like them gets its bookmark."""
from collections import Counter
from functools import lru_cache
import re
from statistics import median

ENOUGH = 3                  # examples before anything is learnt from them
SHARE = .6                  # of the examples have to agree
LONGEST = 12                # letters of a name inside a line
_HAN = "\u3400-\u9fff\uf900-\ufaff"
_LETTER = re.compile(rf"[A-Za-z가-힣{_HAN}]")
_AFTER = re.compile(r"[\s\"'“”‘’`.,·:;。，、：；—\-_|]*")
_BRACKET = re.compile(r"[(（\[〔]([^)）\]〕]*)[)）\]〕]")
_LEAD = re.compile(r"^\s*[(（\[〔]?(?:\d{1,3}|[①-⑳])\s*(?:[.,、·・)）\]〕:]\s*|\s+|(?<=[①-⑳]))(?=\S)")       # 1. (2) ③
_CAPTION = re.compile(r"\s*(?:그림|표|도표|사진|도|圖|图|表|fig(?:ure)?|table|plate|photo)\s*[.\s]*[\d<〈\[(]|.*[=≠≤≥]", re.I)
_EITHER = "丑于台吃唇征淀苧适郁洒丰腊几术干"        # simplified characters that are old ones in their own right too
_NOT_A_NAME = re.compile(r"^(?:[云有一若以亦或故凡而則则為为曰是名氣气味]|[其此又].*|(?:今[注按附]|唐附|陶隱|陶隐|唐本).*|.*[其之而曰者也])$")


# Signs of two sounds in names of drugs and complaints, where the common sound is the wrong one.
_READ_OTHERWISE = [("(?<=[人沙丹玄苦黨太洋海])[參蔘]", "삼"), ("菟(?=絲)", "토"), ("[蓯蓰](?=蓉)", "종"), ("(?<=秦)艽", "교"), ("(?<=紫)菀", "완"),
                   ("牡(?=丹)", "목"), ("龜裂", "균열"), ("龜", "귀"), ("(?<=[大小二])便", "변"), ("便(?=[血祕秘閉膿])", "변"), ("溺(?=[血赤白])", "요")]


@lru_cache(maxsize=1)
def _converter():
    try:
        import opencc
        return opencc.OpenCC("s2t")
    except Exception:
        return None


@lru_cache(maxsize=None)
def _full_form(char):
    converter = _converter()
    return converter.convert(char) if converter and char not in "台苹朮乾征于" else char


@lru_cache(maxsize=65536)
def read(text):
    """Chinese by its Korean sound, simplified characters as the ones they stand for: 阿胶 아교, 白术 백출, 干姜 건강."""
    try:
        import hanja
    except ImportError:
        return text
    if re.search(f"[{_HAN}]", text):
        text = re.sub("干(?=[姜薑地漆葛])", "乾", text)
        text = re.sub("(?<=[白苍蒼莪])[术術]", "朮", text).replace("郁金", "울금").replace("鬱金", "울금")
        simplified = any(c not in _EITHER and _full_form(c) != c for c in text)
        text = "".join(_full_form(c) if simplified or c not in _EITHER else c for c in text)
        for pattern, sound in _READ_OTHERWISE:
            text = re.sub(pattern, sound, text)
        text = re.sub("不(?=(.))", lambda m: "부" if "다" <= hanja.translate(m[1], "substitution")[:1] < "라"
                      or "자" <= hanja.translate(m[1], "substitution")[:1] < "차" else m[0], text)
    return hanja.translate(text, "substitution")


def _flat(text):
    return re.sub(r"[\W_]", "", text or "")


def _sound(text):
    return _flat(read(text or "")).lower()


def bare(title):
    """The name without the number before it: 1. 감초 → 감초."""
    return _LEAD.sub("", title or "", count=1)


def _long(title):
    """Letters of a name; an English one is measured in words."""
    flat = _flat(title)
    return len(flat) if not flat.isascii() else 2 * len(title.split())


def _names(title):
    """A bookmark's name by sound, with what it has in brackets as another: 연호색(현호색)."""
    title = bare(title)
    whole = [_sound(_BRACKET.sub("", title)), *(_sound(t) for t in _BRACKET.findall(title))]
    return [n for n in dict.fromkeys(whole) if n]


class Line:
    __slots__ = ("page", "text", "box", "kind", "inset", "size", "above")

    def __init__(self, page, text, box, kind):
        self.page, self.text, self.box, self.kind = page, text, box, kind
        self.inset = self.above = self.size = None           # not measured; above: also of the first line of a page


def _numbers(box):
    try:
        out = [float(v) for v in box]
        return out if len(out) == 4 and out[2] > out[0] and out[3] > out[1] else None
    except (TypeError, ValueError):
        return None


def lines_of(record):
    """The lines of a page with how far each is set in, how large it is beside the text, and how far it stands from the line before."""
    out = []
    for region in (record.get("merged") or {}).get("regions") or ():
        if region.get("kind") in ("머리말", "쪽번호") or region.get("table_rows"):
            continue
        texts = [c.get("text") or "" for p in region.get("paragraphs") or () for c in p.get("columns") or ()]
        box = _numbers(region.get("bbox") or ()) if len(texts) == 1 else None
        if box and str(region.get("reading_direction") or "").startswith("세로"):      # from the right; along the line is down
            top, left, bottom, right = box
            box = [1000 - right, top, 1000 - left, bottom]
        for text in texts:
            if _LETTER.search(text):
                out.append(Line(record["pdf_page"], " ".join(text.split()), box, region.get("kind")))
    placed = [line for line in out if line.box]
    if len(placed) >= 4:
        thick = [line.box[2] - line.box[0] for line in placed]
        usual = median(thick)
        edge = sorted(line.box[1] for line in placed)[min(1, len(placed) - 1)]     # one line may be read too wide
        for k, line in enumerate(placed):
            line.size = thick[k] / usual
            after = [other for other in placed[k + 1:k + 3] if other.box[0] > line.box[0]]
            beside = min((other.box[1] for other in after), default=edge)
            line.inset = line.box[1] - (beside if after else edge)
            line.above = (line.box[0] - placed[k - 1].box[2]) / usual if k else None
    return out


def _start(line, names):
    """Where the name at the head of the line ends, or None. The line may be read with a blank between any two letters."""
    letters, k = "", 0
    longest = max(map(len, names))
    for k, char in enumerate(line.text):
        if not _LETTER.match(char):
            if char in "(（[〔" and not letters:
                return None
            continue
        letters += char
        if _sound(letters) in names:
            return k + 1
        if len(letters) > longest + 1:
            return None
    return None


class Look:
    """What the examples of one level have in common."""

    def __init__(self, found):
        self.ok = False
        within = [(line, end) for line, end in found if _LETTER.search(line.text[end:])]
        whole = [line for line, end in found if not _LETTER.search(line.text[end:])]
        self.inside = len(within) >= len(whole)
        lines = [line for line, _end in within] if self.inside else whole
        if len(lines) < ENOUGH or len(lines) < SHARE * len(found):
            return
        self.numbered = sum(bool(_LEAD.match(line.text)) for line in lines) >= .8 * len(lines)
        self.long = min(LONGEST, max(3, max(_long(bare(line.text[:end])) for line, end in found) + 2))
        if all(_flat(line.text[:end]).isascii() for line, end in found):
            self.long = max(self.long, 2 * 8)
        placed = [line for line in lines if line.size is not None]
        self.inset = median(line.inset for line in placed) if len(placed) >= ENOUGH else None
        if self.inside:
            cues = Counter(_LETTER.search(line.text, end)[0] for line, end in within)
            self.cue, many = cues.most_common(1)[0]
            self.gap = sum(line.text[end:end + 1].isspace() for line, end in within) >= .8 * len(within)
            self.ok = many >= ENOUGH and many >= SHARE * len(within) and not (
                re.match("[가-힣A-Za-z]", self.cue) and not self.gap)       # 감초는 …: a particle comes after every word
        elif placed and len(placed) >= ENOUGH:
            self.long = 20                                   # larger or apart, a line says itself that it is a heading
            self.size, self.above = median(line.size for line in placed), median([line.above for line in placed if line.above is not None] or [0])
            self.ok = self.size >= 1.12 or self.above >= .8 or self.inset >= 60     # else like any short line of the text

    def _set_in(self, line):
        """Is the line set in as the examples are? Not asked where the reading does not say."""
        if self.inset is None or line.inset is None or self.inset < 15:
            return True
        return line.inset >= .4 * self.inset

    def name(self, line):
        """The name in this line, or None."""
        if not self._set_in(line) or self.numbered and not _LEAD.match(line.text):
            return None
        if not self.inside:
            flat = _flat(bare(line.text))
            if line.size is None or not flat or re.search("[가-힣]다$", flat) or _long(bare(line.text)) > self.long or _CAPTION.match(line.text) or re.search(r"[。.,，;；!?]$", line.text) or _NOT_A_NAME.match(flat):
                return None
            if abs(line.size - self.size) > .15 * self.size or self.above >= .8 and line.above is not None and line.above < .6 * self.above:
                return None
            return line.text if abs(line.inset - self.inset) <= max(40, .4 * abs(self.inset)) else None
        lead = _LEAD.match(line.text)
        lead = lead[0] if lead else ""
        text = line.text[len(lead):]
        for match in re.finditer(re.escape(self.cue), text):
            head = text[:match.start()]
            title = _AFTER.sub("", head[::-1], count=1)[::-1]
            flat = _flat(title)
            if not flat:
                return None
            if _long(title) > self.long:
                return None
            if re.search(r"[。，、；：,;:!?.]", title) or re.match(r"[\[［(（〔《「『]", title) or _NOT_A_NAME.match(flat):
                return None
            if self.gap and len(head) == len(title) and " " in text[:24]:       # these readings keep the blank after the name
                return None
            return lead + title
        return None


def _written(title, own):
    """The name as the original writes its own: 옥천, 玉泉 or 옥천(玉泉)."""
    lead = _LEAD.match(title)
    lead = lead[0].strip() + " " if lead else ""
    title = bare(title).strip()
    if not re.search("[A-Za-z가-힣]", title) or all(len(word) == 1 for word in title.split()):
        title = _flat(title)
    if sum(bool(_LEAD.match(t)) for t in own) > len(own) / 2:
        return lead + _written(title, [bare(t) for t in own])
    if not re.search(f"[{_HAN}]", title):
        return title
    both = sum(bool(re.search(rf"[가-힣]\s*[(（][{_HAN}]", t)) for t in own)
    hangul = sum(bool(re.search("[가-힣]", t)) and not re.search(f"[{_HAN}]", t) for t in own)
    if re.search(rf"[가-힣]\s*[(（][{_HAN}]", title):        # written both ways in the book itself
        return title if both > len(own) / 2 or not hangul > len(own) / 2 else re.sub(rf"\s*[(（][{_HAN}\s]+[)）]", "", title)
    if both > len(own) / 2:
        return f"{read(title)}({title})"
    return read(title) if hangul > len(own) / 2 else title


def missing(own, records, skip=(), places=None):
    """[[depth, title, page, line of the page, example row]] for the names of the book like those of ``own`` ([depth, title, page, …])
    that it does not have. ``skip``: pages of contents and indexes. ``places`` gets {id(row of own): (page, line)} where it is found."""
    pages = {r["pdf_page"]: None for r in records}
    by_page = {r["pdf_page"]: r for r in records}

    def lines(page):
        if pages.get(page) is None:
            pages[page] = lines_of(by_page[page]) if page in by_page else []
        return pages[page]
    out = []
    reached = {}                                             # a parent without a page stands where its first child does
    for k, row in enumerate(own):
        reached[id(row)] = next((r[2] for r in own[k:] if r[2] >= 1), 0) if row[2] < 1 else row[2]
    for depth in sorted({row[0] for row in own}):
        rows = [row for row in own if row[0] == depth]
        found = []
        for row in rows:
            names = _names(row[1])
            if row[2] not in by_page or row[2] in skip or not names:
                continue
            hit = next(((line, end) for near in (row[2], row[2] + 1, row[2] - 1) for line in lines(near) if (end := _start(line, names))), None)
            if hit:
                found.append((hit, row))
                if places is not None:
                    places[id(row)] = hit[0].page, lines(hit[0].page).index(hit[0])
        look = Look([hit for hit, _row in found]) if len(found) >= ENOUGH else None
        if not look or not look.ok:
            continue
        at_home = {line.page for (line, _end), _row in found}
        near_by = [bool(look.name(line)) for page in at_home for line in lines(page)]
        if sum(near_by) > max(6 * len(found), .6 * len(near_by)):
            continue                                         # any line would do: nothing was learnt
        example = [row for _hit, row in found]
        titles = [row[1] for row in example]
        have = {}
        for row in own:
            for name in _names(row[1]):
                have.setdefault(name, []).append(row[2])
        above = [reached[id(row)] for row in own if row[0] < depth and reached[id(row)]]
        often = Counter()
        if not look.inside:
            for page in by_page.keys() - set(skip):
                often.update({_sound(bare(t)) for t in map(look.name, lines(page)) if t})
        for page in sorted(by_page):
            if page in skip or depth > 1 and (not above or page < min(above)):
                continue
            for at, line in enumerate(lines(page)):
                title = look.name(line)
                if not title:
                    continue
                if often[_sound(bare(title))] >= 3:           # the head of every page
                    continue
                near = have.setdefault(_sound(bare(title)), [])
                if any(abs(page - other) <= 1 for other in near):
                    continue
                near.append(page)
                out.append([depth, _written(title, titles), page, at, example[0]])
    return out


def apart(records, skip=()):
    """[(title, page, line of the page)] of the short lines set apart from the entries below them: 大便不通 over its herbs.

    Only where they come again and again: one such line may be the end of a paragraph."""
    out = []
    for record in records:
        if record["pdf_page"] in skip:
            continue
        lines, first = lines_of(record), None
        for at, line in enumerate(lines[:-1]):
            flat, below = _flat(line.text), lines[at + 1]
            if (line.box and below.box and 2 <= len(flat) <= 10 and below.above is not None and (line.above is None or line.above >= 1 and line.above >= 1.5 * max(.2, below.above))
                    and below.box[1] - line.box[1] >= 15 and not re.search(r"[。.,，、；;:：!?》」』]", line.text)
                    and not re.search(r"\d", flat) and not _NOT_A_NAME.match(flat)):
                if line.above is None:                       # nothing above it on the page: only beside another such line
                    first = (line.text, record["pdf_page"], at)
                    continue
                if first:
                    out.append(first)
                    first = None
                out.append((line.text, record["pdf_page"], at))
    return out if len(out) >= 2 * ENOUGH else []
