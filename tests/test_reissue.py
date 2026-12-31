"""Documents made again from the readings of earlier versions: moved folders, old forms of a reading, one list of bookmarks."""
import json
import shutil
from pathlib import Path

import pymupdf
import pytest

from tests._hwpx_fixtures import rec, text_region
from yeone_ocr import gui_reissue, hwpx_outline, old_readings, pdf_outline as outline
from yeone_ocr.page_structure import eligible, engine_places
from yeone_ocr.state import Work


def _line(k, text, box=(100, 100, 900, 130), kind="본문"):
    region = text_region(f"local-line-{k}", [text], kind)
    region["bbox"] = list(box)
    return region


def test_a_moved_folder_finds_its_comparison_project(tmp_path):
    here = tmp_path / "w"; (here / "comparison").mkdir(parents=True)
    (here / "comparison" / "local.yeone-compare.json").write_text("{}")
    for gone in (r"C:\old place\책\작업자료\comparison\local.yeone-compare.json", "/old/place/comparison/local.yeone-compare.json"):
        record = {"pdf_page": 1, "local_first": {"project_path": gone}}
        assert old_readings.at_home(record, here)["local_first"]["project_path"] == str(here / "comparison" / "local.yeone-compare.json")
        assert record["local_first"]["project_path"] == gone                     # the reading itself is left alone
    elsewhere = tmp_path / "other.json"; elsewhere.write_text("{}")
    record = {"local_first": {"project_path": str(elsewhere)}}
    assert old_readings.at_home(record, here) is record
    for odd in ({}, {"local_first": None}, {"local_first": {"project_path": ""}}, {"local_first": {"project_path": "/gone/none.json"}}):
        assert old_readings.at_home(odd, here) is odd


def test_a_reading_without_its_project_is_used_as_read(tmp_path, monkeypatch):
    from yeone_ocr import state
    from yeone_ocr.local_reading import corrected_output_records
    said = []
    monkeypatch.setattr(state, "WARN", said.append)
    record = rec(3, [_line(1, "읽은 글")])
    record["local_first"] = {"project_path": str(tmp_path / "gone.json"), "project_page": 1}
    assert corrected_output_records([record], str(tmp_path / "책.pdf")) == [record]
    assert len(said) == 1 and "3쪽" in said[0]


def test_paragraphs_of_an_old_ai_reading_become_printed_lines():
    record = rec(1, [text_region("r1", ["제1장 총론"], "제목"), text_region("r2", ["첫째 줄의 글", "둘째 줄의 글", "셋째", "넷째", "다섯째"])])
    before = json.loads(json.dumps(record["merged"]))
    assert not eligible(record)
    assert old_readings.as_lines(record) and eligible(record)
    assert [r["id"] for r in record["merged"]["regions"]] == [f"local-line-{k}" for k in range(1, 7)]
    assert "".join(r["paragraphs"][0]["columns"][0]["text"] for r in record["merged"]["regions"]) == "제1장 총론첫째 줄의 글둘째 줄의 글셋째넷째다섯째"
    assert record["_line_titles"].keys() == {"local-line-1"}
    assert not old_readings.as_lines(record)                                     # once
    old_readings.as_read(record)
    assert record["merged"] == before and not [k for k in record if k in ("_line_titles", "_as_read", "_lines_of_paragraphs")]


def test_a_page_with_a_table_or_commentary_keeps_its_old_form():
    table = text_region("r2", ["가"]); table["table_rows"] = [{"cells": ["가", "나"]}]
    for odd in (table, text_region("r2", ["작은 글"], "소주")):
        record = rec(1, [text_region("r1", ["첫 줄", "둘째 줄", "셋째", "넷째", "다섯째", "여섯째"]), odd])
        record["mode"] = "vertical"                      # small notes between the columns; under level lines they are told apart
        before = json.loads(json.dumps(record))
        assert not old_readings.as_lines(record) and record == before
    assert not old_readings.as_lines(rec(1, [_line(k, "이미 한 줄") for k in range(9)]))
    assert not old_readings.as_lines(rec(1, [text_region(f"r{k}", ["한 줄"]) for k in range(4)]))     # too few
    record = rec(1, [_line(1, "가"), _line(2, "나")]); record["local_first"] = {"project_path": "x"}
    assert not old_readings.as_lines(record)


def test_lines_of_a_local_engine_have_places_unless_they_were_lost():
    record = rec(1, [_line(k, "가나다", (100 + 50 * k, 100, 130 + 50 * k, 900)) for k in range(1, 8)]); record["mode"] = "horizontal"; record["local_first"] = {"project_path": "x"}
    assert engine_places(record) and eligible(record)
    record["merged"]["regions"][1]["bbox"] = [0, 0, 1000, 1000]
    assert not engine_places(record) and eligible(record)                         # the ink tells their places


@pytest.mark.parametrize("title,good", [("제1장 총론", True), ("1. 약리활성", True), ("2. 시호(柴胡) Bupleuri Radix", True), ("Introduction", True),
                                        ("산이란 무엇인가", True), ("Q&A", True), ("FAQ", True), ("비타민 A, B, C의 작용", True), ("はじめに", True),
                                        ("해설(『동의보감』을 중심으로)", True), ("『동의보감(東醫寶鑑)』 해제", True), ("山 9 水本 9 風火", False), ("HO c EE", False), ("eeeeeee", False), ("ErE", False), ("天 (地』 人二本坊", False), ("- E ~ 山 | 7 水 x", False)])
def test_scraps_of_a_drawing_are_no_headings(title, good):
    assert outline.legible(title) is good


@pytest.mark.parametrize("title,sentence", [("바람이란 대체로 공기의 움직임으로 이해할 수 있어", True), ("전통 건축에 대한 이해와 실제", False), ("강 등의 여러 지형에 널리 나타나는 모래를 다룬다", True),
                                            ("한국인의 식생활과 건강에 대한 연구 보고서", False), ("동의보감에 나타난 약재의 종류와 그 효과", False), ("푸른 하늘과 넓은 들판과 깊은 바다", False), ("제1장 몸과 마음을 함께 보는 관점에 대하여 생각하며", False)])
def test_a_line_of_a_paragraph_is_no_heading(title, sentence):
    assert outline.running_text(title) is sentence


def _records(pages):
    return [rec(n, [text_region("body", [text])]) for n, text in pages.items()]


def _heads():
    return {1: [[2, "제1장 총론"]], 2: [[2, "제2장 각론"]], 3: [[2, "제3장 응용"]], 4: [[2, "제4장 결론"]]}


def _pdf(path, pages=4, marks=()):
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page(width=200, height=300)
        doc.set_toc([list(m) for m in marks])
        doc.save(path)
    return path


def _make(tmp_path, marks, policy="auto"):
    records = _records({n: f"제{n}장의 글" for n in range(1, 5)})
    for r in records:
        r["_page_structure"] = {"groups": []}
    prints = outline.fingerprints(records)
    (tmp_path / outline.NAME).write_text(json.dumps({"version": outline.VERSION, "pages": {str(n): {"text": prints[n], "heads": h} for n, h in _heads().items()}}))
    with pymupdf.open(_pdf(tmp_path / "b.pdf", marks=marks)) as doc:
        return outline.make(records, doc, tmp_path, lambda _n: None, policy=policy)


def test_poor_bookmarks_of_the_original_give_way(tmp_path):
    own = [(1, "총론", 1), (1, "각론", 2), (1, "응용", 3), (1, "결론", 4)]
    rows, source = _make(tmp_path, own)
    assert source == "원본" and [r[1] for r in rows] == [r[1] for r in own]
    rows, source = _make(tmp_path, [(1, f"{n}쪽", n) for n in range(1, 5)])
    assert source == "새로" and [r[1] for r in rows if r[1].startswith("제")] == [h[0][1] for h in _heads().values()]
    assert not any(r[1].endswith("쪽") for r in rows)
    rows, source = _make(tmp_path, [(1, "001", 1), (1, "002", 2)], "original")
    assert source == "원본" and [r[1] for r in rows] == ["001", "002"]
    rows, source = _make(tmp_path, own, "new")
    assert source == "새로" and rows[0][1] == "제1장 총론" and all(r[4]["own"] for r in rows)


def test_new_bookmarks_follow_the_original(tmp_path):
    """Its names, places, colours and way of writing are kept; what it lacks is added in the same form."""
    red, blue = {"color": (1, 0, 0), "bold": True}, {"color": (0, 0, 1), "italic": True}
    own = [[1, "1장. 산의 모양", 2, red], [2, "작은 표제", 2, blue], [1, "지어낸 말", 3, red], [1, "3", 4, {}]]
    rows = [[1, "제1장 산의 모양새", 1, outline.CHAPTER], [2, "제1절 봉우리", 2, outline.SECTION], [1, "第二章 水", 4, outline.CHAPTER], [1, "색인", 5, outline.LIST]]
    records = _records({1: "산의 모양", 2: "작은 표제가 있는 글", 3: "다른 글", 4: "물"})
    made = outline.dress(outline.like_original(own, rows, records, sure=True), hangul=True)
    assert [r[:3] for r in made] == [[1, "1장. 산의 모양", 2], [2, "제1절 봉우리".replace("제1절 ", "1절. "), 2], [2, "작은 표제", 2], [1, "2장. 수", 4], [1, "색인", 5]]
    assert made[0][3]["color"] == (1, 0, 0) and made[3][3]["color"] == (1, 0, 0) and made[3][3]["bold"]
    assert made[1][3]["color"] == outline.LOOKS[outline.SECTION][0]          # a kind it does not show keeps ours
    assert any(r[1] == "지어낸 말" for r in outline.like_original(own, rows, records))
    plain = outline.dress(outline.like_original([[1, "산의 모양새", 1, {}]], rows, records), hangul=True)
    assert plain[0][1] == "제1장 산의 모양새" and plain[0][3]["color"] == outline.LOOKS[outline.CHAPTER][0]


@pytest.mark.parametrize("own", [("introduction", "methods", "results", "discussion"), ("はじめに", "からだ", "くすり", "あとがき"),
                                 ("한국인의 식생활과 건강에 대한 연구 보고서", "Q&A", "후기", "DNA")])
def test_good_bookmarks_of_any_language_stay(tmp_path, own):
    rows, source = _make(tmp_path, [(1, t, n) for n, t in enumerate(own, 1)])
    assert source == "원본" and [r[1] for r in rows] == list(own)


def test_page_numbers_stay_where_nothing_better_is_known(tmp_path):
    records = _records({1: "글", 2: "글"})
    with pymupdf.open(_pdf(tmp_path / "b.pdf", 2, [(1, "1", 1), (1, "2", 2)])) as doc:
        assert outline.make(records, doc, tmp_path, lambda _n: None)[1] == "원본"


def test_a_title_kept_apart_from_its_paragraphs_is_not_lost():
    title = text_region("t", ["특별한"], "제목"); title["title_text"] = "특별한 제목"
    note = text_region("n", ["첫째", "둘째 줄", "셋째", "넷째"], "설명문"); note["title_text"] = "주의 사항"
    record = rec(1, [title, note, text_region("b", ["끝 줄"])])
    record["merged"]["uncertain"] = [{"region_id": "n", "col_from_right": 2, "context": "「둘째」 줄"}]
    record["adjudications"] = [{"region_id": "n", "col_index": 2, "choice": "셋"}]
    assert old_readings.as_lines(record)
    lines = {r["id"]: r["paragraphs"][0]["columns"][0]["text"] for r in record["merged"]["regions"]}
    assert list(lines.values()) == ["특별한 제목", "주의 사항", "첫째", "둘째 줄", "셋째", "넷째", "끝 줄"]
    assert lines[record["merged"]["uncertain"][0]["region_id"]] == "둘째 줄"
    assert (lines[record["adjudications"][0]["region_id"]], record["adjudications"][0]["col_index"]) == ("셋째", 0)
    old_readings.as_read(record)
    assert record["adjudications"][0] == {"region_id": "n", "col_index": 2, "choice": "셋"}


def test_a_shorter_name_of_the_original_is_not_put_in_twice():
    rows = [[1, "제1장 약재", 1, outline.CHAPTER], [2, "2. 감초(甘草) Glycyrrhizae Radix", 2, outline.ITEM]]
    own = [[1, "제1장 약재", 1, {}], [2, "감초", 2, {"color": (0, .4, 0), "bold": True}]]
    made = outline.dress(outline.like_original(own, rows))
    assert [r[1] for r in made] == ["제1장 약재", "2. 감초(甘草) Glycyrrhizae Radix"] and made[1][3]["color"] == (0, .4, 0)


def test_wrong_or_ugly_bookmarks_of_the_original_are_ignored():
    rows = [[1, "제1장 산", 1, outline.CHAPTER], [2, "제1절 봉우리", 2, outline.SECTION], [1, "제2장 물", 3, outline.CHAPTER]]
    records = _records({1: "제1장 산", 2: "제1절 봉우리", 3: "제2장 물"})
    wrong = [[1, f"딴 책의 이름 {t}", n, {"color": (0, 1, 0)}] for n, t in enumerate(("하나", "둘째", "세번"), 1)]
    assert outline.like_original(wrong, rows, records) == rows
    for one, two in (((1, 1, .6), (0, 0, 1)), ((0, .5, 0), (0, .5, 0))):          # too pale; no difference between the levels
        own = [[1, "산", 1, {}], [1, "제1장 산", 1, {"color": one}], [2, "제1절 봉우리", 2, {"color": two}]]
        made = outline.dress(outline.like_original(own, rows, records), hangul=True)
        assert next(r for r in made if r[1] == "제1장 산")[3]["color"] == outline.LOOKS[outline.CHAPTER][0]


def test_the_pdf_takes_the_bookmarks_of_the_document(tmp_path):
    tail = text_region("tail", ["그대로 남은 줄", "또 다른 줄"])
    records = [rec(n, [text_region("body", [t]), tail]) for n, t in ((1, "총론의 글"), (2, "각론의 글"))]
    prints, marks = outline.fingerprints(records), outline.line_marks(records)
    outline.keep_document(tmp_path, prints, [[1, "총론", 1, outline.CHAPTER], [2, "각론", 2, outline.SECTION], [1, "없는 쪽", 9, outline.CHAPTER]], marks)
    outline.keep(tmp_path, prints, [])                                            # another run keeps it
    assert [r[1] for r in outline._of_document(tmp_path, prints, records)] == ["총론", "각론"]
    outline.keep_document(tmp_path, {1: prints[1]}, [[1, "일부", 1, outline.CHAPTER]])     # a document of some pages is not the book's
    corrected = [rec(1, [text_region("body", ["총론의 바른 글"]), tail]), records[1]]
    assert outline._of_document(tmp_path, outline.fingerprints(corrected), corrected)          # its title still stands
    gone = [rec(1, [text_region("body", ["총론을 새로 읽어 줄이 모두 달라진 쪽"])]), records[1]]
    assert outline._of_document(tmp_path, outline.fingerprints(gone), gone) is None
    more = [*records, rec(3, [text_region("body", ["새로 읽은 쪽"])])]
    assert outline._of_document(tmp_path, outline.fingerprints(more), more) is None
    (tmp_path / outline.NAME).write_text("{")
    assert outline._of_document(tmp_path, prints, records) is None


def test_what_a_saved_reading_holds(tmp_path):
    source = _pdf(tmp_path / "책.pdf")
    folder = tmp_path / "w"
    assert "판독 기록이 없습니다" in gui_reissue.look(source, folder)["error"]
    work = Work(str(source), folder)
    for n in (1, 2, 3):
        work.save_record(n, {**rec(n, [text_region("body", ["읽은 글"])]), "version": "1.2.9" if n == 1 else "1.2.70"})
    found = gui_reissue.look(source, folder, "2-4")
    assert (found["read"], found["total"], found["inside"], found["version"], found["same"], found["error"]) == (3, 4, 2, "1.2.9", True, "")
    other = _pdf(tmp_path / "다른.pdf", pages=5)
    assert not gui_reissue.look(other, folder)["same"]


def test_a_moved_book_is_built_again(tmp_path):
    """The whole command, on a folder that names its project by a path that is gone."""
    from yeone_ocr import cli
    source = _pdf(tmp_path / "책.pdf", pages=2)
    work = Work(str(source), tmp_path / "old" / "w")
    for n in (1, 2):
        record = rec(n, [text_region("body", [f"{n}쪽에서 읽은 글입니다."])])
        record["local_first"] = {"project_path": str(tmp_path / "old" / "w" / "comparison" / "gone.yeone-compare.json"), "project_page": n}
        work.save_record(n, record)
    shutil.move(tmp_path / "old", tmp_path / "new")
    args = cli.build_parser().parse_args(["build", str(source), "--work", str(tmp_path / "new" / "w"), "--reuse-records", "--layout", "flow", "--preset", "basic",
                                          "--hwpx-auto-layout", "--hwpx-publication", "--no-context-model", "--textlayer-pdf"])
    assert args.fn(args) in (0, None)
    made = {p.suffix for p in (tmp_path / "new").rglob("*") if p.parent.name == "out"}
    assert {".hwpx", ".pdf"} <= made
