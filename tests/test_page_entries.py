"""Entries of a book of drugs, the notes at the foot of a page and lines filled letter by letter (made-up text)."""
from dataclasses import dataclass, field

import pytest
from lxml import etree

from yeone_ocr import native_notes, page_entries as entries
from yeone_ocr.ai_document_edit import HH


@dataclass
class Line:
    index: int
    text: str
    size: float = 1.0
    small: bool = False
    placed: bool = True


@dataclass
class Group:
    role: str
    lines: list
    text: str
    joins: bool = False
    right: bool = False
    columns: int = 1
    extra: list = field(default_factory=list)


def rows(*texts):
    return [dict(_role=role, pieces=[dict(id=0, text=text)]) for role, text in texts]


def test_dots_counted_differently_are_no_doubt_about_the_text():
    assert entries.plain_leaders("甲草〔疑: ……/………〕12") == "甲草……12"
    assert entries.plain_leaders("甲〔疑: 草/早〕乙") == "甲〔疑: 草/早〕乙"


@pytest.mark.parametrize("text,name", [("甲草 [屬]金 [體]輕 [色]白", "甲草"), ("甲草①［屬］金［體］輕", "甲草"), ("炒香 [注]見前", ""), ("甲草는 쓴맛이다", "")])
def test_the_line_that_opens_an_entry(text, name):
    assert entries.opens(text) == name


def test_an_entry_becomes_a_heading_and_its_qualities_without_losing_a_letter():
    texts = [(0, "金部"), (1, "甲草[屬]金[體]輕"), (2, "[色]白"), (3, "甲草主治諸病")]
    lines = [Line(k, t) for k, (_r, t) in enumerate(texts)]
    groups = [Group("소제목", lines[:1], "金部"), Group("본문", lines[1:3], "甲草[屬]金[體]輕[色]白"), Group("본문", lines[3:], texts[3][1])]
    whole, out = entries.split(texts, groups, Group, True)
    assert [g.role for g in out] == ["분류", "약재명", "약성 개요", "본문"]
    assert out[1].text == "甲草" and out[2].text == "[屬]金 [體]輕 [色]白"
    assert "".join(t for _r, t in whole) == "".join(t for _r, t in texts)
    assert [l.index for g in out for l in g.lines] == list(range(len(whole)))


def test_notes_are_told_from_a_numbered_list():
    note = [Line(0, "甲①乙②"), Line(1, "① 하나", 0.8), Line(2, "이어짐", 0.8), Line(3, "② 둘", 0.8)]
    body, notes = entries.footnotes(note)
    assert len(body) == 1 and [len(n) for n in notes] == [2, 1]
    listed = [Line(0, "다음과 같다"), Line(1, "① 하나", 0.8), Line(2, "② 둘", 0.8)]
    assert entries.footnotes(listed) == (listed, [])


def test_a_note_leaves_the_page_only_when_its_call_is_there_once():
    notes, page = [], rows(("본문", "甲①乙②"), ("주석", "① 하나"), ("주석", "② 둘"))
    assert native_notes.take(page, notes) and [n for n in notes] == [(1, "하나"), (2, "둘")]
    assert len(page) == 1 and native_notes.plain(page[0]["pieces"][0]["text"]) == "甲乙"
    for odd in (("甲乙②", 2), ("甲①乙①②", 2), ("②甲①乙", 2)):
        page, notes = rows(("본문", odd[0]), ("주석", "① 하나"), ("주석", "② 둘")), []
        before = [dict(r) for r in page]
        assert not native_notes.take(page, notes) and page == before and not notes


def test_a_note_called_beside_a_tab_stays_in_the_book():
    page, notes = rows(("본문", "甲①\t乙"), ("주석", "① 하나")), []
    assert not native_notes.take(page, notes) and len(page) == 2 and not notes


def test_every_style_fills_its_lines_by_letters():
    header = etree.fromstring(f'<h xmlns:hh="{HH[1:-1]}"><hh:breakSetting breakNonLatinWord="BREAK_WORD"/><hh:breakSetting breakNonLatinWord="KEEP_WORD"/></h>')
    assert native_notes.by_letters(header) and not native_notes.by_letters(header)
    assert {n.get("breakNonLatinWord") for n in header} == {"KEEP_WORD"}


def test_a_note_is_a_real_footnote_of_the_document(tmp_path):
    import zipfile
    from pathlib import Path
    from tests.test_book_front import book
    from yeone_ocr.ai_document_edit import HP
    doc, styles, _args, root = book(tmp_path, [("본문", "甲" + chr(native_notes._FIRST) + "乙")])
    nodes = [p for p in root if p.tag == HP + "p"]
    assert native_notes.place(styles, nodes, [(1, "하나")]) == 1
    note = next(root.iter(HP + "footNote"))
    assert note.get("number") == "1" and "".join(note.itertext()).strip() == "하나"
    assert not native_notes.CALL.search("".join(root.itertext()))
    order = [e.tag.rsplit("}")[-1] for e in note.getparent().getparent()]
    assert order == ["t", "ctrl", "t"]


def test_old_hangul_of_the_book_is_no_call_of_a_note(tmp_path):
    from tests.test_book_front import book
    from yeone_ocr.ai_document_edit import HP
    old = chr(0xE2F0) + chr(0xF7FF)
    doc, styles, _args, root = book(tmp_path, [("본문", old + "甲" + chr(native_notes._FIRST) + "乙")])
    assert native_notes.place(styles, [p for p in root if p.tag == HP + "p"], [(1, "하나")]) == 1
    assert old in "".join(root.itertext())
