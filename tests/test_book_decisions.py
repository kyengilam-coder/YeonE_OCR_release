"""Printed forms of a book, kept places, and the check of a book against itself."""
from pathlib import Path

import pytest

from yeone_ocr import glyph_rules, quick_review
from yeone_ocr.normalization import NormalizationOptions, normalize_text


def record(*lines, page=1, grades=()):
    from yeone_ocr.local_reading import reading_from_run
    raw = {"text": "\n".join(lines), "words": [], "image_width": 1000, "image_height": 1000}
    return {"pdf_page": page, "merged": reading_from_run(raw, page, "horizontal").model_dump(), "local_grades": list(grades)}


def red(line, start, end):
    return {"region_id": f"local-line-{line}", "para": 0, "start": start, "end": end, "grade": "red"}


def test_rules_are_read_written_and_checked(tmp_path):
    change, mixed = glyph_rules.parse("清>淸 飲>飮 尚=尙")
    assert change == {"清": "淸", "飲": "飮"} and mixed == {frozenset("尚尙")}
    glyph_rules.save(tmp_path, change, mixed)
    assert glyph_rules.load(tmp_path) == (change, mixed)
    for wrong in ("清", "清>", "a>b", "清>淸 淸>清", "清>淸 清=淸", "清>淸 清>靑"):
        with pytest.raises(glyph_rules.GlyphRuleError):
            glyph_rules.parse(wrong)
    assert glyph_rules.load(tmp_path / "none") == ({}, set())


def test_a_rule_changes_the_output_text_only_and_is_the_last_word():
    one = record("清熱飲子", "黃芩湯")
    assert glyph_rules.apply_record(one, {"清": "淸"}) == 1
    assert [line for _id, line in quick_review.page_lines(one)] == ["淸熱飲子", "黃芩湯"]
    # The general Korean forms would write 淸 and 飮; this book prints 清, and 飲 beside 飮.
    options = NormalizationOptions(glyph_rules={"淸": "清"}, glyph_keep=frozenset("飲飮"))
    assert normalize_text("淸熱飲子飮", converter=str, options=options).text == "清熱飲子飮"
    assert normalize_text("清熱飲子", converter=str).text == "淸熱飮子"


def test_forms_read_both_ways_come_first_and_simplified_print_is_left_out():
    found = glyph_rules.survey(["清熱淸熱清", "尚 国家"])
    assert found[0]["standard"] == "淸" and found[0]["forms"] == {"清": 2, "淸": 1} and found[0]["both"]
    assert {"尙"} == {f["standard"] for f in found[1:]}


def test_a_kept_place_loses_its_mark_wherever_the_line_breaks(tmp_path):
    first = record("天地玄黃宇宙洪荒", "日月盈昃", grades=[red(1, 4, 5), red(2, 1, 2)])
    text, marks = quick_review._marks(first)
    assert [text[a:b] for a, b, _g in marks] == ["宇", "月"]
    quick_review.save_kept(tmp_path, {"1": [quick_review._key(text, *marks[0][:2])]})
    again = record("天地玄黃", "宇宙洪荒日月盈昃", grades=[red(2, 0, 1), red(2, 5, 6)])
    assert quick_review.drop_kept([again], tmp_path) == 1
    assert again["local_grades"] == [red(2, 5, 6)]
    (tmp_path / quick_review.FILE).write_text("깨짐", encoding="utf-8")
    assert quick_review.load_kept(tmp_path) == {}


def test_a_spelling_the_book_uses_once_is_pointed_out():
    pages = {n: "治以本草彙言曰其性溫" for n in range(1, 7)}
    pages[7] = "治以本葷彙言曰其性溫"
    found = quick_review.term_oddities(pages)
    assert [(o["page"], o["start"], o["usual"], o["times"]) for o in found] == [(7, 3, "草", 6)]
    pages[8] = pages[7]                                          # twice: the book may well write it so
    assert quick_review.term_oddities(pages) == []


def make_book(tmp_path, text, grades):
    import pymupdf
    from yeone_ocr.comparison import ComparisonProject
    from yeone_ocr.state import Work
    source = tmp_path / "책.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(source)
    work = Work(source, tmp_path / "work")
    project = ComparisonProject.open(source)
    project.add_result({"kind": "recognition", "schema_version": 1, "engine": "tesseract", "text": text, "words": [],
                        "coordinate_system": "rendered-image pixels, xyxy", "source_path": str(source),
                        "source_sha256": project.source_sha256, "page_number": 1, "image_width": 1000, "image_height": 1000,
                        "engine_version": "synthetic", "languages": "chi_tra", "psm": 6, "duration_seconds": 0,
                        "preprocessing": {}, "engine_metadata": {}},
                       request={"profile": "traditional", "direction": "horizontal", "dpi": 300, "engine_root": None,
                                "policy": "local-three-engine-v1"})
    project.compare_page(1, baseline="tesseract")
    path = work.dir / "p.yeone-compare.json"
    project.save(path)
    one = {**record(*text.split("\n"), grades=grades), "mode": "horizontal_zh",
           "local_first": {"project_path": str(path), "source_sha256": project.source_sha256}}
    work.save_record(1, one)
    return source, work


@pytest.fixture
def book(tmp_path):
    return make_book(tmp_path, "天地玄黃宇宙洪荒\n日月盈昃", [red(1, 4, 5), red(2, 0, 2)])


def test_quick_review_changes_keeps_and_undoes(book):
    from yeone_ocr.local_reading import corrected_output_records
    source, work = book
    review = quick_review.QuickReview(source, work.dir)
    first, second = review.items
    assert [review.value(i) for i in review.items] == ["宇", "日月"]
    review.change(first, "字宇")                                  # longer: the next place moves along
    assert review.value(second) == "日月" and first["state"] == "changed"
    review.undo(first)
    assert review.value(first) == "宇" and review.value(second) == "日月"
    review.change(first, "字")
    review.keep(second)
    with pytest.raises(ValueError):
        review.change(second, " ")
    output = corrected_output_records(work.records(), source)
    assert [line for _id, line in quick_review.page_lines(output[0])] == ["天地玄黃字宙洪荒", "日月盈昃"]
    quick_review.drop_kept(output, work.dir)
    assert output[0]["local_grades"] == []
    assert quick_review.QuickReview(source, work.dir).items == []     # nothing left to look at next time
    assert Path(work.dir / quick_review.FILE).is_file()


def output(source, work):
    from yeone_ocr.local_reading import corrected_output_records
    records = corrected_output_records(work.records(), source)
    quick_review.drop_kept(records, work.dir)
    text, marks = quick_review._marks(records[0])
    return text, [text[a:b] for a, b, _g in marks]


def test_the_same_words_are_confirmed_one_by_one(tmp_path):
    source, work = make_book(tmp_path, "每服三錢水煎每服三錢水煎每服三錢水煎", [red(1, a, a + 1) for a in (2, 8, 14)])
    review = quick_review.QuickReview(source, work.dir)
    review.keep(review.items[1])
    again = quick_review.QuickReview(source, work.dir)
    assert [i["start"] for i in again.items] == [2, 14] and len(output(source, work)[1]) == 2


def test_a_confirmed_place_stays_confirmed_when_its_neighbour_is_corrected(book):
    source, work = book
    review = quick_review.QuickReview(source, work.dir)
    first, second = review.items
    review.keep(second)
    review.change(first, "字宇字")
    assert output(source, work)[1] == []
    review.undo(second)                                          # and can still be taken back
    assert output(source, work)[1] == ["日月"]
    review.keep(second)
    later = quick_review.QuickReview(source, work.dir)
    assert later.items == [] and later.other_keys["1"] == []


def test_a_corrected_word_keeps_no_mark_on_its_other_characters(tmp_path):
    source, work = make_book(tmp_path, "方出李梴曰寒熱", [red(1, 2, 5)])
    review = quick_review.QuickReview(source, work.dir)
    review.change(review.items[0], "李梃曰")
    assert output(source, work) == ("方出李梃曰寒熱", []) and quick_review.QuickReview(source, work.dir).items == []
    review.undo(review.items[0])
    assert output(source, work) == ("方出李梴曰寒熱", ["李梴曰"])


def test_undoing_everything_leaves_no_correction_behind(book):
    from yeone_ocr.local_first import _human_edited
    source, work = book
    review = quick_review.QuickReview(source, work.dir)
    first, second = review.items
    review.change(first, "字")
    review.change(second, "明")
    review.undo(first)
    assert _human_edited(review.project.page(1))
    review.undo(second)
    assert not _human_edited(review.project.page(1)) and review.project.text(1) == "天地玄黃宇宙洪荒\n日月盈昃"


def test_a_correction_that_could_not_be_saved_is_forgotten(book, monkeypatch):
    source, work = book
    review = quick_review.QuickReview(source, work.dir)
    first, second = review.items
    monkeypatch.setattr(type(review.project), "save", lambda self, *a, **k: (_ for _ in ()).throw(OSError("가득 참")))
    with pytest.raises(OSError):
        review.change(first, "字")
    monkeypatch.undo()
    assert first["state"] == "" and review.value(first) == "宇"
    review.change(second, "明")
    assert output(source, work)[0] == "天地玄黃宇宙洪荒\n明盈昃"


def test_an_unreadable_record_of_confirmed_places_is_not_replaced(book):
    source, work = book
    (work.dir / quick_review.FILE).write_text("깨짐", encoding="utf-8")
    with pytest.raises(ValueError, match="다시 여십시오"):
        quick_review.QuickReview(source, work.dir)
    assert (work.dir / quick_review.FILE).read_text(encoding="utf-8") == "깨짐"


def test_a_variation_selector_goes_with_its_character(tmp_path):
    source, work = make_book(tmp_path, "天地葛\U000e0100玄黃", [red(1, 2, 3)])
    review = quick_review.QuickReview(source, work.dir)
    review.change(review.items[0], "蔿")
    assert output(source, work)[0] == "天地蔿玄黃"


def test_the_engine_reading_of_a_place_needs_agreement_on_both_sides():
    there = quick_review._read_there
    assert there("每服五錢水煎服", 2, 3, "每服三錢水煎服") == "三"
    assert there("每服三錢可多服", 3, 5, "每服三錢不可多服") == "錢不可"
    assert there("每服五錢水煎服", 2, 3, "天地玄黃宇宙洪荒") == ""


def test_forms_come_after_output_repairs(tmp_path, monkeypatch):
    from yeone_ocr import cli, output_recovery
    source, work = make_book(tmp_path, "清熱天地", [])
    glyph_rules.save(work.dir, {"清": "淸"}, set())
    (work.dir / "output_repairs.json").write_text("{}", encoding="utf-8")
    seen = []
    monkeypatch.setattr(output_recovery, "apply_repairs", lambda records, *_a: seen.append(quick_review._marks(records[0])[0]) or records)
    records = cli._output_records(work, work.records(), source)
    assert seen == ["清熱天地"] and quick_review._marks(records[0])[0] == "淸熱天地"


@pytest.fixture
def window(book):
    import gc
    import time
    import tkinter as tk
    from types import SimpleNamespace
    from yeone_ocr import gui_quick_review
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("화면 없음")
    root.withdraw()
    gc.collect()                                                 # Tk objects of earlier tests: on this thread
    source, work = book
    opened = gui_quick_review.QuickReviewWindow.__new__(gui_quick_review.QuickReviewWindow)
    opened.transient = lambda *_a: None
    gui_quick_review.QuickReviewWindow.__init__(opened, root, source, work.dir)

    def until(condition):
        end = time.monotonic() + 20
        while not condition() and time.monotonic() < end:
            root.update()
            time.sleep(.01)
        assert condition()
    until(lambda: opened.session)
    yield SimpleNamespace(it=opened, until=until)
    opened.close()
    opened.executor.shutdown(wait=True)
    root.destroy()
    del opened
    gc.collect()


def test_typing_survives_the_arrival_of_the_picture(window):
    it = window.it
    it.pictures.clear()
    it.asking.clear()
    it.entry.delete(0, "end")
    it.entry.insert(0, "改")
    it._load(it.at)
    window.until(lambda: it.at in it.pictures)
    assert it.entry.get() == "改"
    it._typed(None)
    window.until(lambda: not it.saving)
    assert it.session.items[0]["state"] == "changed"


def test_undo_takes_back_the_last_decision_not_the_place_before(window):
    it = window.it
    first, second = it.session.items
    it.move(1)
    it.change("明")
    window.until(lambda: not it.saving)
    it.move(0)
    assert it.item is first
    it.undo()
    window.until(lambda: not it.saving)
    assert second["state"] == "" and first["state"] == "" and it.item is second


def test_an_emptied_field_is_not_a_confirmation(window, monkeypatch):
    it, told = window.it, []
    monkeypatch.setattr(it, "fail", told.append)
    it.entry.delete(0, "end")
    it._typed(None)
    window.until(lambda: not it.saving)
    assert told and it.session.items[0]["state"] == ""
