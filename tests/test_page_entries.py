"""Entries of a book of drugs, the notes at the foot of a page and lines filled letter by letter (made-up text)."""
import copy
import json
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


def edited(marks, *pages):
    """The groups of made-up pages as the AI's answer divides them."""
    from yeone_ocr import ai_editor

    class Client:
        def request(self, **_):
            return json.dumps({"marks": marks}), True, "end_turn", {}, "m"

    return ai_editor.edit(dict(enumerate(pages, 1)), Client(), "m")[0]


BOOK = (["金部", "甲草[屬]金[體]輕[色]白", "甲草主治①諸病, 又能", "① 諸: 別本作衆."],
        ["去風濕.", "乙木[屬]木[體]重[色]靑", "乙木主治諸風.", "(炒用.)", "丙石[屬]土[體]重"],
        ["[色]黃[味]甘 入脾經", "丙石主治諸瘡."])


def test_the_ai_divided_page_is_split_into_entries_too():
    """1.2.100 stopped here: the pieces the AI's editing makes are no measured lines."""
    from yeone_ocr.page_structure import Group as Real
    lines, _kind, _columns, groups = edited("1 S\n2 B\n3 B\n4 N", BOOK[0])[1]
    texts, out = entries.split(lines, groups, Real, True)
    assert [g.role for g in out][:4] == ["분류", "약재명", "약성 개요", "본문"]
    assert "".join(t for _r, t in texts) == "".join(BOOK[0])
    assert [l.index for g in out for l in g.lines] == list(range(len(texts)))


def test_the_ai_edited_book_is_set_as_the_others():
    found = edited("1 C\n2 S\n2 O @[屬]金\n3 O\n4 N\n5 J\n6 S\n6 O @[屬]木\n7 O\n8 N\n9 S\n9 O @[屬]土\n10 O\n11 O", *BOOK)
    pages = {n: f[3] for n, f in found.items()}
    entries.agree(pages, True)
    assert [g.role for g in pages[1]] == ["분류", "약재명", "본문", "본문", "주석"]
    assert pages[2][0].joins and pages[2][0].role == "본문"        # the note between them parts no sentence
    assert [g.role for g in pages[2]][1:] == ["약재명", "본문", "본문", "작은 본문", "약재명", "약성 개요"]
    assert pages[3][0].joins and pages[3][0].role == "약성 개요"


def test_an_original_beside_its_translation_stays_an_original():
    found = edited("1 O\n2 R", ["甲草主治諸病.", "갑초는 여러 병을 다스린다."])
    entries.agree({1: found[1][3]})
    assert [g.role for g in found[1][3]] == ["원문", "번역문"]


def test_a_page_that_cannot_be_split_keeps_its_groups(monkeypatch):
    from PIL import Image
    from yeone_ocr import page_structure
    monkeypatch.setattr(entries, "split", lambda *_a: 1 / 0)
    regions = [dict(id=f"local-line-{k}", kind="본문", paragraphs=[dict(columns=[dict(text=t)])]) for k, t in enumerate(BOOK[1] * 2)]
    record = dict(pdf_page=1, mode="horizontal_zh", local_first=dict(ai_page=dict(used=True)), merged=dict(regions=regions))
    page_structure.structure_records([record], lambda _n: Image.new("L", (800, 1100), 255), editor=lambda pages, _w: edited("1 B\n2 B", *pages.values()))
    assert record["_page_structure"]["edited"]


def test_only_the_ai_says_that_a_sentence_goes_on_over_the_notes():
    page = ["이 책은 널리 읽혔다.①", "① 초판 서문을 볼 것."]
    assert not edited("1 B\n2 N\n3 B", page, ["둘째 문단이 새로 시작한다."])[2][3][0].joins
    assert edited("1 B\n2 N\n3 J", page, ["이어지는 글이다."])[2][3][0].joins


def test_originals_among_a_commentary_stay_originals():
    page = [Group("원문", [], "太陽之爲病脈浮頭項强痛而惡寒凡此皆是也"), Group("본문", [], "此言太陽病之提綱也")]
    entries.agree({1: page})
    assert [g.role for g in page] == ["원문", "본문"]


def test_a_numbered_note_is_no_remark():
    assert entries._bracketed("(炒用(酒洗).)") and not entries._bracketed("(1) 見本草 (卷三)")


def test_a_picture_keeps_its_place_on_a_page_cut_into_entries():
    from PIL import Image
    from yeone_ocr import page_structure
    regions = [dict(id=f"local-line-{k}", kind="본문", bbox=[0, 0, 1000, 1000], paragraphs=[dict(columns=[dict(text=t)])]) for k, t in enumerate(BOOK[1] + ["丙石主治諸瘡."])]
    pages = [dict(pdf_page=n, mode="horizontal_zh", local_first=dict(ai_page=dict(used=True)), merged=dict(pdf_page=n, regions=copy.deepcopy(regions)),
                  _page_figures=[dict(box=[.6, .6, .9, .9], file="x")]) for n in (1, 2)]
    marks = "\n".join(f"{k} B" for k in range(1, 13))
    page_structure.structure_records(pages, lambda _n: Image.new("L", (800, 1100), 255), editor=lambda p, _w: edited(marks, *p.values()))
    total = sum(page_structure.letters(t) for t in BOOK[1] + ["丙石主治諸瘡."])
    assert all(p["_page_structure"]["edited"] and 0 <= p["_page_figures"][0]["letters"] <= total for p in pages)
    lines = [(0, "甲草[屬]金"), (1, ""), (2, "乙")]
    assert page_structure._came_from(lines, [(0, "甲草"), (0, "[屬]金"), (1, ""), (2, "乙")]) == [0, 0, 1, 2]


def test_qualities_broken_off_by_a_page_go_on_with_any_word():
    first = [Group("본문", [Line(0, "a")], "木草 [屬]陽 [體]重 [氣]香"), Group("주석", [], "① 諸: 別本")]
    for head in ([Group("본문", [Line(0, "b")], "苦 [味]辛 [性]溫")], [Group("소제목", [Line(0, "b")], "苦"), Group("본문", [Line(1, "c")], "[味]辛 [性]溫")]):
        pages = {1: copy.deepcopy(first), 2: head}
        entries._runs_on(pages)
        assert len(head) == 1 and head[0].joins and head[0].role == "약성 개요" and head[0].text == "苦 [味]辛 [性]溫"
    another = [Group("본문", [Line(0, "b")], "金草 [屬]陰 [體]輕")]
    entries._runs_on({1: copy.deepcopy(first), 2: another})
    assert not another[0].joins and another[0].role == "본문"


def test_a_doubt_in_the_text_hides_neither_a_name_nor_a_note():
    from yeone_ocr.old_readings import settle_doubts
    cells = ["木〔草/早〕[屬]陽", "甲〔疑: ①〕乙", "그대로"]
    record = {"merged": {"regions": [{"id": "r", "title_text": "〔疑: 上〕卷", "paragraphs": [{"columns": [{"text": t} for t in cells]}],
                                      "table_rows": [{"cells": ["〔甲/乙〕", "丙"]}]}]},
              "local_grades": [{"region_id": "r", "para": 0, "start": 7, "end": 10}, {"region_id": "r", "para": 2, "start": 1, "end": 2}]}
    assert settle_doubts(record)
    region = record["merged"]["regions"][0]
    assert [c["text"] for c in region["paragraphs"][0]["columns"]] == ["木草[屬]陽", "甲①乙", "그대로"]
    assert region["title_text"] == "上卷" and region["table_rows"][0]["cells"] == ["〔甲/乙〕", "丙"]
    assert [(g["start"], g["end"]) for g in record["local_grades"]] == [(3, 6), (1, 2)]
    assert not settle_doubts(record)


def test_a_letter_changed_by_a_rule_does_not_cost_the_page_its_typesetting():
    from types import SimpleNamespace as P
    from yeone_ocr.publication_structure import groups_of
    record = {"_page_structure": {"groups": [["약재명", 1, False, 3], ["본문", 1, False, 9]]}, "merged": {"regions": []}}
    assert [g[0] for g in groups_of(record, [P(text="木草"), P(text="主治諸病又能去風濕")])] == ["약재명", "본문"]
    with pytest.raises(ValueError):
        groups_of(record, [P(text="木草"), P(text="主治")])


def test_the_text_around_a_table_read_as_one_is_typeset():
    from PIL import Image
    from yeone_ocr import old_readings, page_structure
    text = lambda k, t: dict(id=f"r{k}", kind="본문", bbox=[0, 0, 1000, 1000], paragraphs=[dict(columns=[dict(col_from_right=i, text=x) for i, x in enumerate(t)], continues_from_previous=False)])
    table = dict(id="t", kind="단순표", bbox=[0, 0, 1000, 1000], paragraphs=[], table_rows=[dict(cells=["가", "나"])])
    record = dict(pdf_page=1, mode="horizontal_zh", merged=dict(pdf_page=1, regions=[text(1, BOOK[1]), table, text(2, BOOK[2] + ["끝."])]))
    assert old_readings.as_lines(record)
    page_structure.structure_records([record], lambda _n: Image.new("L", (800, 1100), 255))
    kinds = [r["kind"] for r in record["merged"]["regions"]]
    notes = [g[0] for g in record["_page_structure"]["groups"]]
    assert kinds.count("단순표") == 1 and notes.index("표") == kinds.index("단순표") and record["_tables_between"]
    assert "약재명" in notes[notes.index("표") - 5:] and "약재명" in notes


@pytest.mark.parametrize("foot,head,below", [("丙草 [味]甘 [性]溫 無毒", "丁草 [屬]水 [體]潤 [氣]腥", ""), ("丙草 [屬]土 [體]輕", "丁草 [氣]香 [味]辛", "丁草主治諸風")])
def test_an_entry_at_the_head_of_a_page_is_not_joined_to_the_one_before(foot, head, below):
    assert not entries.go_on(foot, head, below)
    pages = {1: [Group("본문", [Line(0, "a")], foot)], 2: [Group("본문", [Line(0, "b")], head), Group("본문", [Line(1, "c")], below or "丁水")]}
    entries._runs_on(pages)
    assert not pages[2][0].joins and entries.opens(pages[2][0].text) == "丁草"
