"""Every fault once found in the bookmarks, held against every way of making them.

Each book of bookmark_books goes through each choice of bookmarks (자동, 새로 만들기, 원본 그대로), as a PDF alone and as the PDF of a
HWPX made before it, and has to be right by the same rules. A fix seen to work in one way only does not pass."""
import re

import pymupdf
import pytest

from bookmark_books import BOOKS
from test_hwpx_outline import names as marks_of, paragraphs
from test_pdf_outline import Formed
from yeone_ocr import hwpx_outline, outline_fill, pdf_outline as rules

WAYS = [(book, policy, document) for book in BOOKS for policy in ("auto", "new", "original") for document in (False, True)]
said = lambda title: (re.match(r"\d*", title)[0], rules._sound(rules._in_full(outline_fill.bare(title))))      # 3. 甲花 and 6. 甲火 sound the same
number = lambda title: (n[2] if (n := rules.named(title)) and n[1] == rules.VOLUME else None)


def write_document(book, folder):
    """The headings a HWPX of the book gets; its list is kept for the PDF. Returns the names of its bookmarks."""
    form = rules.document_form(Formed)
    ranked = rules.ranked(book.heads, book.total, book.pages, form)
    rows, at = [], []
    for page in rules._formed(book.pages, form):
        left = [(level, form(title)) for level, title in book.heads.get(page["pdf_page"], ())]
        for text in (t for region in rules._lines(page) for t in region):
            head = next((h for h in left if rules._flat(text).startswith(rules._flat(h[1])[:10])), None)
            if head:
                left.remove(head)
            role = "본문" if not head else "색인 제목" if re.search("索引|찾아보기", text) else {2: "권제목", 3: "장제목", 4: "분류"}.get(head[0], "약재명")
            rows.append((role, head[1] if head else text))
            at.append(page["pdf_page"])
    nodes, role = paragraphs(*rows)
    kept = []
    hwpx_outline.arrange(nodes, role, False, dict(zip(nodes, at)).get, ranked, kept)
    rules.keep_document(folder, rules.fingerprints(book.pages), kept)
    return marks_of(nodes)


def bookmarks(book, policy, document, folder, monkeypatch):
    """The bookmarks as the finished PDF has them: [depth, title, page, details]."""
    monkeypatch.setattr(rules, "_found", lambda *_a: {n: [list(h) for h in rows] for n, rows in book.heads.items()})
    source = pymupdf.open()
    for _ in range(book.total):
        source.new_page()
    source.set_toc([[*row[:3], {**row[3], "page": row[2] - 1}] for row in book.own])
    if document:
        write_document(book, folder)
    rows, _from = rules.make(book.pages, source, folder, None, policy=policy)
    source.set_toc(rules.dress(rows), collapse=1)
    with pymupdf.open("pdf", source.tobytes()) as made:
        return made.get_toc(simple=False)


def faults(book, policy, rows):
    """What is wrong with these bookmarks, by rules that hold for any book."""
    wrong = []
    own = [(r[1], r[2]) for r in book.own]
    if policy == "original" and own:
        return [] if [(r[1], r[2]) for r in rows if (r[1], r[2]) in own] == own else ["원본 책갈피가 달라짐"]
    table = [r for r in own if number(r[0]) and book.volumes and r[1] < min(book.volumes.values())]
    if policy == "auto" and own:
        kept = [r for r in own if r not in table]
        if [(r[1], r[2]) for r in rows if (r[1], r[2]) in kept] != kept:
            wrong.append("원본 책갈피의 이름이나 순서가 달라짐")
    volumes = [(number(r[1]), r[2]) for r in rows if number(r[1]) is not None]
    if volumes != list(book.volumes.items()):
        wrong.append(f"권: {volumes}")
    volume, found = 0, {}
    for depth, title, page, *_ in rows:
        volume = number(title) or volume
        found.setdefault(said(title), []).append((page, volume))
    for title, (page, home) in book.entries.items():
        if found.get(said(title)) != [(page, home)]:
            wrong.append(f"항목 {title}: {found.get(said(title))}, 맞는 자리 {(page, home)}")
    for title, page in book.chapters.items():
        if [(r[1], r[2]) for r in rows].count((title, page)) != 1:
            wrong.append(f"장·절 {title}")
    if book.contents and [r[2] for r in rows if rules._is_contents(r[1])] != [book.contents]:
        wrong.append(f"목차: {[r[1:3] for r in rows if rules._is_contents(r[1])]}")
    if stray := [r[1:3] for r in rows if r[2] in book.listed and not rules._is_contents(r[1])]:
        wrong.append(f"목차 쪽의 줄: {stray[:5]}")
    if book.index:
        at = [k for k, r in enumerate(rows) if rules._INDEX.fullmatch(rules._tidy(r[1])) or r[1] == "약명색인"]
        if [rows[k][2] for k in at] != [book.index]:
            wrong.append(f"색인: {[rows[k][1:3] for k in at]}")
        elif book.strokes and [rules.number(re.sub(r"[畫획画]", "", r[1])) for r in rows[at[0] + 1:] if r[0] == rows[at[0]][0] + 1] != list(book.strokes):
            wrong.append(f"획수: {[r[:2] for r in rows[at[0]:]]}")
    if scraps := [r[1] for r in rows if any(text in r[1] for text in book.never)]:
        wrong.append(f"제목이 아닌 줄: {scraps[:5]}")
    if twice := {(r[1], r[2]) for r in rows if [q[1:3] for q in rows].count(r[1:3]) > 1} - {r for r in own if own.count(r) > 1}:
        wrong.append(f"두 번: {sorted(twice)[:5]}")
    if not any((r[3].get("color") or (0, 0, 0)) != (0, 0, 0) for r in book.own):             # an original with colours keeps them
        for kind in (rules.VOLUME, rules.CHAPTER, rules.SECTION):
            colour = rules.LOOKS[kind][0]
            if bad := [r[1] for r in rows if (n := rules.named(r[1])) and n[1] == kind and not (
                    r[3].get("bold") and max(abs(a - b) for a, b in zip(r[3].get("color") or (0, 0, 0), colour)) < .02)]:
                wrong.append(f"{kind}의 색: {bad[:3]}")
    return wrong


@pytest.mark.parametrize("book,policy,document", WAYS, ids=[f"{b.name}-{p}-{'HWPX와함께' if d else 'PDF만'}" for b, p, d in WAYS])
def test_no_fault_comes_back(book, policy, document, tmp_path, monkeypatch):
    rows = bookmarks(book, policy, document, tmp_path, monkeypatch)
    assert not faults(book, policy, rows), book.wrong


@pytest.mark.parametrize("book", BOOKS, ids=[b.name for b in BOOKS])
def test_the_hwpx_names_the_same_volumes(book, tmp_path):
    names = [re.sub(r"^[■●○·◆]\s*", "", name) for name in write_document(book, tmp_path)]
    assert [n for name in names if (n := number(name))] == list(book.volumes), book.wrong
    assert not [name for name in names if any(text in name for text in book.never)]
