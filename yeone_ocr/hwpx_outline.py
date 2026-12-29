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


def arrange(nodes, role_of, hangul):
    """Name the headings of the document as a tree. Returns the kinds of the bookmarks set."""
    items = [(node, role, text) for node in nodes if (text := _text(node)) and (role := role_of(node)) is not None]
    rows = _rows(items)
    if not rows:
        return []
    for node, role, text in items:
        if role in _LEVELS or role == "작은 제목":
            _clear(node, text)
    taken = {mark.get("name") for node in nodes for mark in node.iter(HP + "bookmark")}
    stack, marks = [], []
    for k, (rank, kind, title, place, _role) in enumerate(rows):
        while stack and stack[-1] >= rank:
            stack.pop()
        marks.append((place, label(len(stack) + 1, rules.in_hangul(title) if hangul else title, kind)))
        after = next((r[1] for r in rows[k + 1:] if r[1] != FRONT), None)
        if kind not in (LIST, FRONT) and not (kind == BOOK and after == LIST):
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
