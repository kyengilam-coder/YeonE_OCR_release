"""The cover and the new contents of an AI-edited book. All text here is made up."""
from types import SimpleNamespace

import pytest
from lxml import etree

from yeone_ocr import book_front as front
from yeone_ocr.ai_document_edit import Document, HH, HP
from yeone_ocr.publication_design import Design
from yeone_ocr.publication_styles import Styles


def book(tmp_path, rows, wanted=None):
    from hwpx import HwpxDocument
    path = tmp_path / "책.hwpx"
    with HwpxDocument.new() as new:
        new.save_to_path(path)
    doc = Document(path)
    args = SimpleNamespace(hwpx_document_format=wanted, _aside_dir=tmp_path)
    styles = Styles(doc, args, Design())
    root = next(r for n, r in doc.archive.roots.items() if n != doc.header_name)
    ids = set()
    for role, text, *more in rows:
        node = front._paragraph(styles, role, text, ids, bool(more and more[0]))
        if role in front.LEVELS:
            run = etree.Element(HP + "run", charPrIDRef="0")
            etree.SubElement(etree.SubElement(run, HP + "ctrl"), HP + "bookmark", name=text)
            node.insert(0, run)
        root.append(node)
    return doc, styles, args, root


def shown(doc, root):
    names = {s.get("id"): n.removeprefix("출판 ") for n, s in doc.styles.items()}
    return [(names[p.get("styleIDRef")], front._text(p), p.get("pageBreak")) for p in root if p.tag == HP + "p"][1:]


LONG = "가나다라 마바사 아자차카 타파하 " * 60
TEXT = [("권제목", "제1권 산", True), ("장제목", "제1장 골짜기"), ("본문", LONG), ("분류", "제1절 돌."), ("본문", LONG),
        ("장제목", "제2장 냇물", True), ("본문", LONG)]


def test_a_cover_and_contents_open_the_book(tmp_path):
    doc, styles, args, root = book(tmp_path, [("발행지", "가람서원 펴냄"), ("장제목", "머리말", True), ("본문", LONG), *TEXT])
    before = len(root.findall(HP + "p"))
    delta, report = front.add(styles, args, "산과 물", lambda _t: None)
    rows = shown(doc, root)
    assert rows[:3] == [("표지 제목", "산과 물", "0"), ("표지 발행처", "가람서원 펴냄", "0"), ("차례 제목", "차례", "1")]
    entries = [r for r in rows if r[0].startswith("새 차례")]
    assert [(r, t.rstrip("0123456789")) for r, t, _b in entries] == [
        ("새 차례 장", "머리말"), ("새 차례 권", "제1권 산"), ("새 차례 장", "제1장 골짜기"), ("새 차례 절", "제1절 돌"), ("새 차례 장", "제2장 냇물")]
    assert rows[3 + len(entries)] == ("장제목", "머리말", "1")
    assert delta == len(root.findall(HP + "p")) - before == 7 and report == {"cover": "산과 물", "contents": 5, "replaced": 0}
    fields = [f for f in root.iter(HP + "fieldBegin")]
    marks = {b.get("name") for b in root.iter(HP + "bookmark")}
    assert len(fields) == 5 and {f.find(HP + "parameters")[3].text.strip("?;") for f in fields} == marks
    assert [f.get("id") for f in fields] == [f.get("beginIDRef") for f in root.iter(HP + "fieldEnd")]
    numbers = [int(p.findall(HP + "run/" + HP + "t")[-1].text) for p in root if p.find(".//" + HP + "fieldBegin") is not None]
    assert numbers == sorted(numbers) and numbers[0] == 3 and numbers[1] == numbers[2] > 3 and numbers[-1] > numbers[1]


def test_the_printed_contents_are_replaced_where_they_stood_and_kept_in_a_file(tmp_path):
    old = [("차례 제목", "目次", True), ("차례 한 단", "제1장 골짜기 三"), ("차례 한 단", "제2장 냇물 九"), ("본문", "一 二 三四")]
    doc, styles, args, root = book(tmp_path, [("장제목", "머리말", True), ("본문", LONG), *old, *TEXT])
    _delta, report = front.add(styles, args, "", lambda _t: None)
    rows = shown(doc, root)
    assert report == {"contents": 5, "replaced": 3} and not any(r[0] == "차례 한 단" for r in rows)
    at = rows.index(("차례 제목", "目次", "1"))
    assert rows[at - 1][0] == "본문" and rows[at + 1][1].startswith("머리말") and rows[at + 6] == ("권제목", "제1권 산", "1")
    kept = (tmp_path / front.SET_ASIDE).read_text(encoding="utf-8")
    assert all(text in kept for _r, text, *_ in old[1:])


@pytest.mark.parametrize("rows", [
    [("차례 제목", "目次", True), *[("차례 한 단", f"제{k}장 {k}") for k in range(30)], *TEXT],       # part of a book: its list says more
    [("장제목", "제1장 산", True), ("본문", LONG)],
])
def test_contents_are_left_alone_when_the_headings_do_not_carry_them(tmp_path, rows):
    doc, styles, args, root = book(tmp_path, rows)
    before = shown(doc, root)
    assert front.add(styles, args, "", lambda _t: None) == (0, {}) and shown(doc, root) == before


def test_a_title_page_of_its_own_and_the_choices_are_respected(tmp_path):
    doc, styles, args, root = book(tmp_path, [("책 제목", "산과 물"), ("저자", "아무개"), *TEXT])
    _delta, report = front.add(styles, args, "산과 물", lambda _t: None)
    assert "cover" not in report and shown(doc, root)[2] == ("차례 제목", "차례", "1")
    doc, styles, args, root = book(tmp_path, TEXT, {"cover": False, "contents": False})
    assert front.add(styles, args, "산과 물", lambda _t: None) == (0, {})


def test_a_bookmark_with_signs_of_a_command_gives_a_plain_number(tmp_path):
    rows = [("장제목", "산; 물", True), ("본문", LONG), *TEXT]
    _doc, styles, args, root = book(tmp_path, rows)
    _delta, report = front.add(styles, args, "", lambda _t: None)
    assert report["contents"] == 5 and len(list(root.iter(HP + "fieldBegin"))) == 4


def test_the_title_in_chinese_characters_stands_under_the_one_in_hangul():
    assert front._same_title("산수 지리", "山水地理") and not front._same_title("산수 지리", "本草綱目")


def test_pages_fill_and_headings_go_with_their_text(tmp_path):
    doc, styles, _args, root = book(tmp_path, [("본문", LONG)] * 40)
    nodes = [p for p in root if p.tag == HP + "p"]
    pages = front.paginate(nodes, doc.header, 40000, 50000)
    numbers = [pages[n] for n in nodes]
    assert numbers == sorted(numbers) and 20 < numbers[-1] < 60
    letters = sum(len(LONG) for _ in range(40)) * 1150 * .8 / 40000 * 1150 * 1.65 / 50000
    assert abs(numbers[-1] - letters) < .25 * letters


def test_the_choices_are_kept_with_a_book():
    from yeone_ocr.document_format import DEFAULTS, clean
    assert DEFAULTS["cover"] is DEFAULTS["contents"] is True
    assert clean({"cover": False, "contents": True, "paper": "B5"}) == {"cover": False, "contents": True, "paper": "B5"}


def test_text_among_the_printed_entries_stays_in_the_book(tmp_path):
    kept = [("본문", "차례 사이에 낀 본문입니다."), ("원문", "山高水長"), ("번역문", "산은 높고 물은 길다.")]
    rows = [("차례 제목", "目次", True), ("차례 한 단", "제1장 골짜기 三"), *kept, ("차례 한 단", "제2장 냇물 九"), *TEXT]
    doc, styles, args, root = book(tmp_path, rows)
    _delta, report = front.add(styles, args, "", lambda _t: None)
    texts = [t for _r, t, _b in shown(doc, root)]
    assert report["replaced"] == 2 and all(t in texts for _r, t in kept)


@pytest.mark.parametrize("title,listed", [("차례 지내는 법", False), ("제2장 차례", False), ("目 次", True), ("차 례", True), ("총목차", True)])
def test_only_the_word_itself_is_the_title_of_the_contents(title, listed):
    assert bool(front.CONTENTS.fullmatch("".join(title.split()))) is listed


def test_a_contents_title_without_entries_is_not_one(tmp_path):
    doc, styles, args, root = book(tmp_path, [("차례 제목", "차례", True), ("본문", LONG), *TEXT])
    front.add(styles, args, "", lambda _t: None)
    rows = shown(doc, root)
    assert rows[0] == ("차례 제목", "차례", "1") and rows[1][0].startswith("새 차례") and ("본문", LONG, "0") in rows


def test_the_printed_contents_stay_when_their_text_cannot_be_kept(tmp_path):
    rows = [("차례 제목", "目次", True), ("차례 한 단", "제1장 골짜기 三"), *TEXT]
    doc, styles, args, root = book(tmp_path, rows)
    before = shown(doc, root)
    for folder in (tmp_path / "없는 폴더", None):
        args._aside_dir, said = folder, []
        assert front.add(styles, args, "", said.append) == (0, {}) and shown(doc, root) == before
        assert "그대로 둡니다" in said[0] and not any("남겼" in t for t in said)


def test_a_part_of_the_book_keeps_its_contents(tmp_path):
    doc, styles, args, root = book(tmp_path, [("차례 제목", "目次", True), ("차례 한 단", "제1장 골짜기 三"), *TEXT])
    before = shown(doc, root)
    assert front.add(styles, args, "", lambda _t: None, whole=False) == (0, {}) and shown(doc, root) == before


def test_a_list_with_its_title_again_and_chapters_among_its_lines(tmp_path):
    rows = [("차례 제목", "目次", True), ("권제목", "제1권 산"), ("차례 한 단", "제1장 골짜기 三"), ("차례 제목", "目次"),
            ("차례 한 단", "제2장 냇물 九"), *TEXT]
    doc, styles, args, root = book(tmp_path, rows)
    _delta, report = front.add(styles, args, "", lambda _t: None)
    rows = shown(doc, root)
    assert report == {"contents": 4, "replaced": 4}
    assert [t for r, t, _b in rows if r in ("차례 제목", "권제목")] == ["目次", "제1권 산"]


def test_the_columns_of_the_printed_list_end_with_it(tmp_path):
    from yeone_ocr.source_lists import _columns
    rows = [("차례 제목", "目次", True), ("차례 한 단", "제1장 골짜기 三"), *TEXT]
    _doc, styles, args, root = book(tmp_path, rows)
    nodes = [p for p in root if p.tag == HP + "p"]
    _columns(nodes[1], 2, 1800)
    _columns(nodes[3], 1, 1800)
    front.add(styles, args, "", lambda _t: None)
    now = [p for p in root if p.tag == HP + "p"]
    assert {front._columns_at(now, p) for p in now} == {1}


def test_a_long_title_gets_smaller_letters(tmp_path):
    _doc, styles, args, root = book(tmp_path, TEXT)
    front.add(styles, args, "산과 물과 바람과 돌의 오래된 이야기를 모아 엮은 아주 긴 이름의 책", lambda _t: None)
    first = [p for p in root if p.tag == HP + "p"][1]
    assert len(front._Looks(styles.doc.header).measure(first, styles.width)[1]) <= 2


@pytest.mark.parametrize("role,align,breaks", [("본문", "JUSTIFY", "KEEP_WORD"), ("번역문", "JUSTIFY", "KEEP_WORD"),
                                               ("원문", "LEFT", "KEEP_WORD"), ("장제목", "CENTER", "KEEP_WORD")])
def test_justified_lines_are_filled_letter_by_letter(tmp_path, role, align, breaks):
    """Hancom moves whole words for BREAK_WORD: wide gaps in justified text, ragged lines elsewhere. The user asked for letters."""
    doc, _styles, _args, root = book(tmp_path, [(role, "글")])
    look = doc.properties[root[-1].get("paraPrIDRef")]
    assert (look.find(HH + "align").get("horizontal"), look.find(HH + "breakSetting").get("breakNonLatinWord")) == (align, breaks)


def test_an_original_the_user_wants_justified_is_filled_too(tmp_path):
    doc, _styles, _args, root = book(tmp_path, [("원문", "글")], {"align": "JUSTIFY"})
    look = doc.properties[root[-1].get("paraPrIDRef")]
    assert (look.find(HH + "align").get("horizontal"), look.find(HH + "breakSetting").get("breakNonLatinWord")) == ("JUSTIFY", "KEEP_WORD")
