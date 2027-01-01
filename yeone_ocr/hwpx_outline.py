"""Bookmarks of the HWPX, named so that their levels show.

A bookmark of Hangul is a name and nothing else: it takes no level, colour or weight. A sign tells its kind and the space
behind the sign its level. No name begins with a space, for the cross references of the contents call them by name. Names
are compared without spaces and signs everywhere in this app.

The document knows its headings by their styles, so none is taken for a repeated page head and none is left out for its
size, as those of a PDF may be."""
from __future__ import annotations

import re

from lxml import etree

from . import pdf_outline as rules
from .pdf_outline import BOOK, CHAPTER, FRONT, GROUP, ITEM, LIST, SECTION, VOLUME

HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
SIGNS = {BOOK: "◆", LIST: "◆", FRONT: "◆", VOLUME: "■", CHAPTER: "●", SECTION: "○", GROUP: "·", ITEM: "·"}
INDENT = "    "
LONGEST = 60
_LISTS = {"차례 제목", "서목 제목", "색인 제목"}
_LEVELS = {**rules.LEVELS, "왼 제목": 5, **dict.fromkeys(_LISTS, 3)}
_ENTRIES = {"약재명", "항목"}               # what a book of drugs is looked up by
_READ = re.compile(r"[가-힣㐀-鿿豈-﫿]|^[A-Za-z][\w\s.,:;&'()\-]*$")      # not a row of signs
IN_CONTENTS = {"권제목", "장제목", "부록 제목", "명단 제목", "판권 제목", "분류"}


def _text(node):
    """The text of the paragraph, without that of a table or a note in it."""
    out = []
    for run in node.findall(HP + "run"):
        for part in run.findall(HP + "t"):
            out.append(part.text or "")
            for child in part:
                out.append((" " if etree.QName(child).localname in ("lineBreak", "tab", "nbSpace", "fwSpace") else "".join(child.itertext())) + (child.tail or ""))
    return " ".join("".join(out).split())


def _clear(node, text):
    """Take away the bookmarks that name this very paragraph; those of a page or of the user stay."""
    same = re.sub(r"\s", "", text)
    for run in node.findall(HP + "run"):
        for ctrl in run.findall(HP + "ctrl"):
            for mark in ctrl.findall(HP + "bookmark"):
                if re.sub(r"\s", "", re.sub(r" \(\d+\)$", "", mark.get("name", ""))) == same:
                    ctrl.remove(mark)
            if not len(ctrl):
                run.remove(ctrl)
        if not len(run) and len(node.findall(HP + "run")) > 1:
            node.remove(run)


def _named_by_mark(node, text):
    same = re.sub(r"\s", "", text)
    return any(re.sub(r"\s", "", re.sub(r" \(\d+\)$", "", mark.get("name", ""))) == same for mark in node.iter(HP + "bookmark"))


def label(depth, title, kind):
    title = title if len(title) <= LONGEST else title[:LONGEST - 1].rstrip() + "…"
    return SIGNS[kind] + (INDENT * (depth - 1) or " ") + title


def put(node, name, taken=()):
    """A bookmark at the head of the paragraph, behind the settings of the section. Returns the name it got."""
    stem, count = name, 1
    while name in taken:
        count += 1
        name = f"{stem} ({count})"
    run = etree.Element(HP + "run", charPrIDRef=node[0].get("charPrIDRef", "0") if len(node) else "0")
    etree.SubElement(etree.SubElement(run, HP + "ctrl"), HP + "bookmark", name=name)
    at = max((k + 1 for k, r in enumerate(node) if r.tag == HP + "run" and r.find(HP + "secPr") is not None), default=0)
    node.insert(at, run)
    return name


def page_names(outline, pages):
    """[[bookmark]] for each of the pages, from the bookmarks [level, title, page] of the PDF."""
    taken, out = set(), {number: [] for number in pages}
    for row in outline:
        depth, title, page = row[0], " ".join(str(row[1]).split()), row[2]
        if page not in out or not title or re.fullmatch(r"\d+쪽", title):      # a book whose headings were not found
            continue
        name = rules.named(title)
        stem = label(depth, title, name[1] if name else LIST if depth == 1 else ITEM)
        text, count = stem, 1
        while text in taken:
            count += 1
            text = f"{stem} ({count})"
        taken.add(text)
        out[page].append(text)
    return [out[number] for number in pages]


def put_plain(xml, node, names):
    """Bookmarks at the head of a paragraph made with this XML library."""
    at = max((k + 1 for k, r in enumerate(node) if r.tag == HP + "run" and r.find(HP + "secPr") is not None), default=0)
    for name in reversed(names):
        run = xml.Element(HP + "run", charPrIDRef=node[0].get("charPrIDRef", "0") if len(node) else "0")
        xml.SubElement(xml.SubElement(run, HP + "ctrl"), HP + "bookmark", name=name)
        node.insert(at, run)


def _set_as_text(items):
    """Chapters that were set as plain text: only where the numbers of the headings around them leave the place open."""
    heads = [(k, rules.named(text)) for k, (_n, role, text) in enumerate(items) if role in _LEVELS and text]
    out = set()
    for k, (_node, role, text) in enumerate(items):
        if role != "본문" or len(text) > 45 or not re.match("[第제]", text) or rules._SENTENCE.search(text) or rules._LEADER.search(text):
            continue
        name = rules.named(text)
        if not name:
            continue
        rank, _kind, value = name[:3]
        before = next((n for i, n in reversed(heads) if i < k and n and n[0] <= rank), None)
        after = next((n for i, n in heads if i > k and n and n[0] <= rank), None)
        follows = before and (before[2] == value - 1 if before[0] == rank else value == 1)
        if follows and (not after or after[0] < rank or after[2] > value):
            out.add(k)
            heads = sorted([*heads, (k, name)], key=lambda h: h[0])
    return out


def _rows(items):
    """[(rank, kind, title, place in items, role)] of the headings."""
    plain, rows, joined = _set_as_text(items), [], set()
    named = [k for k, (_n, role, text) in enumerate(items) if role in _LEVELS and rules.named(text)]
    first = named[0] if named else 0
    count = len(named)
    loose = sum(1 for _n, role, text in items if role in ("소제목", "왼 제목") and not rules._NUMBERED.match(text) and not rules.named(text))
    untitled = {}                                            # a contents or index whose title was not read begins at its first line
    for word, name in (("차례", "목차"), ("색인", "색인")):
        if not any(role == f"{word} 제목" for _n, role, _t in items):
            k = next((k for k, (_n, role, _t) in enumerate(items) if role.startswith(word + " ")), None)
            if k is not None:
                untitled[k] = name
    for k, (_node, role, text) in enumerate(items):
        if k in untitled:
            rows.append((-1, LIST, untitled[k], k, role))
            continue
        level = 3 if k in plain else _LEVELS.get(role)
        if not level or not text or k in joined or not _READ.search(text):
            continue
        if role in _LISTS:
            figures = role != "차례 제목" or re.match(rf"\s*{rules._FIGURES}", text)
            rows.append((-1, LIST, rules._tidy(text) if figures else "목차", k, role))
            continue
        name = rules.named(text)
        if name and not name[4] and k + 1 < len(items) and items[k + 1][1] == role and not rules.named(items[k + 1][2]) and (
                not rules._NUMBERED.match(items[k + 1][2]) and not rules._FRONT.fullmatch(items[k + 1][2]) and not rules._BACK.search(items[k + 1][2])):
            text = f"{text} {items[k + 1][2]}"             # 제1장, and its name in the paragraph right behind it
            joined.add(k + 1)
        parts = rules._split(text) if name else [text]
        for part in parts:
            title = rules._tidy(part)
            if len(title) > 40 and (short := re.match(r"(.{2,24}?)\s*[(（]", title)):
                title = short[1]
            name = rules.named(title)
            if not name and role not in _ENTRIES and (not rules.legible(title) or rules.running_text(title) or rules._WRITER.search(title)):
                continue
            if name:
                rank, kind = name[:2]
            elif rules._BACK.search(title) and len(title) <= 14 and level <= 4 or role in ("명단 제목", "판권 제목"):
                rank, kind = -1, FRONT
            elif level == 1:
                rank, kind = -1, BOOK
            elif level == 2:
                rank, kind = 1, VOLUME
            elif level == 3:
                rank, kind = (1, FRONT) if k < first or rules._FRONT.fullmatch(title) or rules._FRONT_WORDS.search(title) else (3, CHAPTER)
            elif role == "분류" and len(title) <= 20 and rules.below_volume(rows):
                rank, kind = 3, CHAPTER
            elif role in IN_CONTENTS:
                rank, kind = 5, GROUP
            elif role in _ENTRIES:
                rank, kind = 6, ITEM
            elif rules._worth(title, level) and k >= first and (
                    rules._NUMBERED.match(title) or count < 3 or loose >= max(20, 2 * count)):
                rank, kind = 6, ITEM
            else:
                continue
            rows.append((rank, kind, title, k, role))
    books = [r for r in rows if r[1] == BOOK]
    if books:                                                # the book opens where its first volume does, not on the title page
        main = max((r for r in books if r[3] <= first), key=lambda r: r[3], default=books[0]) if named else books[0]
        rows = [r if r is main or r[1] != BOOK else (1, FRONT, *r[2:]) for r in rows
                if r is main or r[1] != BOOK or rules._alike(r[2], main[2]) < .7]
    return rows


def _agreed(rows, items, places, others):
    """The headings without the lines of the contents, and with the names of the volumes and the parts of the index as the pages give them."""
    filled = getattr(others, "contents", ())
    begun, ended = {}, {}                                    # where the contents begins and ends on its page: a preface may stand
    for k, (_node, role, text) in enumerate(items):          # before it, the first chapter behind it
        if places[k] in filled:
            if role == "차례 제목" or rules._is_contents(rules._EDGE.sub("", text)):
                begun.setdefault(places[k], k)
            if role.startswith("차례") or rules._entry(rules._paged(text))[0:1] and rules._entry(rules._paged(text))[0][1]:
                ended[places[k]] = k
    told_later = {rules._flat(title) for _r, _k, title, page in others if page not in filled}

    def listed(row):
        page, k = places[row[3]], row[3]
        if page not in filled or row[1] in (LIST, BOOK) or k < begun.get(page, -1):
            return False
        return k <= ended.get(page, k) or rules._flat(row[2]) in told_later
    rows = [r for r in rows if not listed(r)]
    if getattr(others, "checked", False):                    # a contents or an index the text of its page does not bear out is none
        lists_ = [(page, bool(rules._is_contents(title))) for _r, kind, title, page in others if kind == LIST]

        def borne_out(row):
            page, contents = places[row[3]], bool(rules._is_contents(row[2]))
            return page is None or contents and page in filled or any(c == contents and abs(p - page) <= 1 for p, c in lists_) or (
                not contents and row[4] in _LISTS and not re.fullmatch("색인", row[2]))
        rows = [r for r in rows if r[1] != LIST or borne_out(r)]
    early = getattr(others, "early", ())
    rows = [r for r in rows if r[1] != VOLUME or (places[r[3]], rules._flat(r[2])) not in early]
    parts = [page for rank, _kind, _title, page in others if rank == rules.IN_INDEX]
    if parts:
        rows = [r for r in rows if r[1] == LIST or not rules.strokes(r[2]) or places[r[3]] is None or not min(parts) <= places[r[3]] <= max(parts)]
    given = {(page, rules._running(title)[0]) for page, title in getattr(others, "running", ())}
    lists = getattr(others, "lists", ())
    where = {value for _page, value in given}
    again = {rules._grouped(r[2]) for r in rows if places[r[3]] not in lists}
    rows = [r for r in rows if not ((n := rules._running(r[2])) and (places[r[3]], n[0]) in given and r[1] not in (LIST, BOOK))
            and (places[r[3]] not in lists or r[1] in (LIST, BOOK) or rules.named(r[2]) or not (n and n[0] in where or rules._grouped(r[2]) in again))]
    volumes = {}
    for _rank, kind, title, page in others:
        if kind == VOLUME and rules._parted(rules._tidy(title)):
            volumes.setdefault(page, []).append(title)
    out, done = [], set()
    for row in rows:
        page, title = places[row[3]], row[2]
        told = volumes.get(page, ())
        if len(told) == 1 and row[1] not in (LIST, BOOK):
            whole, name = rules.named(rules._tidy(told[0])), rules.named(title)
            broken = re.fullmatch(rules._TITLED, title) and told[0].startswith(title) or not name and rules._NO_NUMBER.fullmatch(title)
            short = name and name[1] == VOLUME and rules._flat(title) != rules._flat(told[0]) and rules._within(rules._flat(name[4]), rules._flat(whole[4]))
            if broken or short:
                if page in done:
                    continue
                row = (1, VOLUME, told[0], *row[3:])
            if row[1] == VOLUME:
                done.add(page)
        out.append(row)
    for k in range(len(out) - 1, 0, -1):
        if places[out[k][3]] == places[out[k - 1][3]] and rules._repeats(out[k][2], out[k - 1][2]):
            del out[k]
    beside = {(page, rules._flat(title)) for rank, kind, title, page in others if kind == VOLUME and not rules.named(title)}
    return [(1, VOLUME, *r[2:]) if (places[r[3]], rules._flat(r[2])) in beside else r for r in out]


def _with_missing(rows, items, places, others):
    """The headings with those the reading of the pages gives besides: a contents, an index, a volume, a chapter, a section or a numbered entry
    [(rank, kind, title, page)] that no paragraph of the document was set as."""
    if not others:
        return rows
    page_at = lambda row: places[row[3]]
    out = _agreed(rows, items, places, others)
    used = set()
    for rank, kind, title, page in others:
        if rank == rules.IN_INDEX:
            place = next((k for k, at in enumerate(places) if at == page and (k, title) not in used and title in rules.strokes_in(items[k][2])), None)
            if place is not None:
                used.add((place, title))
                out.append((rank, kind, title, place, "본문"))
            continue
        running = (page, title) in getattr(others, "running", ()) and rules._running(title)
        name = rules.named(title)
        numbered = kind == ITEM and bool(rules._NUMBERED.match(title))        # 1. 계피: only where the text itself has it
        if not running and kind not in (LIST, BOOK) and not (name and kind in (VOLUME, CHAPTER, SECTION)) and not numbered or (
                kind == BOOK and any(r[1] == BOOK for r in out)):
            continue
        if n := running:      # 131. 甲草: at the paragraph that begins with it
            place = next((k for k, at in enumerate(places) if at == page and (m := rules._running(items[k][2])) and m[0] == n[0]), None)
            if place is None:
                name = rules._flat(n[1])
                place = next((k for k, at in enumerate(places) if at == page and len(name) >= 2 and rules._flat(items[k][2]).lstrip("0123456789").startswith(name)), None)
            if place is not None and not any(r[3] == place and r[1] == ITEM for r in out):
                out.append((rank, kind, title, place, "본문"))
            continue
        near = [r for r in out if page_at(r) is not None and abs(page_at(r) - page) <= 1]
        if kind == LIST:
            contents = rules._is_contents(title)
            if any(r[1] == LIST and bool(rules._is_contents(r[2])) == bool(contents) and (contents or page_at(r) == page or rules._flat(r[2]) == rules._flat(title))
                   for r in (out if contents and title == "목차" else near)):
                continue
        elif any(name and (n := rules.named(r[2])) and n[2:3] == name[2:3] and n[0] == name[0] or rules._alike(r[2], title) >= .7 for r in near):
            continue
        here = [k for k, at in enumerate(places) if at == page]
        if not here:
            continue
        flat = rules._flat(title)[:12]
        place = next((k for k in here if flat and rules._flat(items[k][2]).startswith(flat)), None)
        if place is None:
            place = next((k for k in here if flat and flat in rules._flat(items[k][2])), None)
        if place is None and (numbered or kind == BOOK or any(r[3] == here[0] for r in out) and kind != LIST):
            continue
        place = here[0] if place is None else place
        out.append((rank, kind, title, place, "본문"))
    contents = {(page_at(r), rules._tidy(r[2])) for r in out if r[1] == LIST and rules._is_contents(r[2])} if places else set()
    out = [r for r in out if r[1] == LIST or page_at(r) is None or (page_at(r), rules._tidy(r[2])) not in contents]        # its title, found as a heading too
    out.sort(key=lambda r: r[3])
    for page in {page_at(r) for r in out if r[0] == rules.IN_INDEX}:         # two columns read across: 三畫 stands before 二畫
        at = [k for k, r in enumerate(out) if r[0] == rules.IN_INDEX and page_at(r) == page]
        for k, row in zip(at, sorted((out[k] for k in at), key=lambda r: rules.number(r[2][:-1]))):
            out[k] = row
    return out


def arrange(nodes, role_of, hangul, page_of=lambda _node: None, others=(), kept=None, organize=None):
    """Name the headings of the document as a tree. Returns the kinds of the bookmarks set.

    ``page_of``: the page of the original a paragraph came from; ``others``: the headings found on the pages themselves
    (pdf_outline.ranked); ``kept`` takes the finished list, for the PDF of the same book; ``organize``: an AI that arranges it."""
    items = [(node, role, text) for node in nodes if (text := _text(node)) and (role := role_of(node)) is not None]
    # A heading of a page that kept its first look has a bookmark that names it, and no style of ours.
    if any(role in _LEVELS for _node, role, _text_ in items):
        items = [(node, "소제목" if not role and _named_by_mark(node, text) else role, text) for node, role, text in items]
    places = [page_of(node) for node, _role, _text_ in items]
    rows = rules.without_text(_with_missing(_rows(items), items, places, others))
    if not rows:
        return []
    if organize:
        filled, used = getattr(others, "contents", ()), {r[3] for r in rows}
        spare = {k: [[_LEVELS[role], text]] for k, (_node, role, text) in enumerate(items)
                 if role in _LEVELS and role not in _LISTS and k not in used and places[k] not in filled and len(text) <= LONGEST}
        spare = [(*r, items[r[3]][1]) for r in rules.left_out(spare, [r[:4] for r in rows])]
        on_page = lambda entries: [(d, kind, title, places[k] or 0) for d, kind, title, k in entries]
        rows = rules.arranged(rows, spare, lambda entries, contents: organize(on_page(entries), contents), getattr(others, "told", ()))
    if kept is not None and all(places[r[3]] is not None for r in rows):
        kept.extend(rules.nested([(rank, kind, title, places[place]) for rank, kind, title, place, _role in rows]))
    for node, role, text in items:
        if role in _LEVELS or role == "작은 제목":
            _clear(node, text)
    marked = {r[3] for r in rows}
    for k in marked:
        if items[k][1] == "본문":
            _clear(items[k][0], items[k][2])
    taken = {mark.get("name") for node in nodes for mark in node.iter(HP + "bookmark")}
    stack, marks = [], []
    for k, (rank, kind, title, place, _role) in enumerate(rows):
        if rank == rules.IN_INDEX:
            marks.append((place, label(2, title, kind)))
            continue
        while stack and stack[-1] >= rank:
            stack.pop()
        marks.append((place, label(len(stack) + 1, rules.in_hangul(title) if hangul else title, kind)))
        after = next((r[1] for r in rows[k + 1:] if r[1] != FRONT), None)
        if rules.holds(rank, kind, after):
            stack.append(rank)
    unique = []
    for place, name in marks:
        stem, count = name, 1
        while name in taken:
            count += 1
            name = f"{stem} ({count})"
        taken.add(name)
        unique.append((place, name))
    for place, name in reversed(unique):                      # the first of two in one paragraph stands first
        put(items[place][0], name)
    return [r[1] for r in rows]
