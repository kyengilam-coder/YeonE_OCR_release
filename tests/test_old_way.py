"""Pages read in the earlier way are told of and read again; what cannot be read again comes back (made-up text)."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from yeone_ocr import gui, old_way
from yeone_ocr.local_first import command
from yeone_ocr.state import Work
from tests import test_local_first as runs


def reading(text):
    return {"pdf_page": 1, "regions": [{"id": "r1", "kind": "본문", "bbox": [0, 0, 1000, 1000],
                                        "paragraphs": [{"columns": [{"col_from_right": 1, "text": text}]}]}]}


def old_record(text="天地玄", merged=None, **more):
    return {"pdf_page": 1, "reader": "gemini", "version": "1.2.60", "mode": "horizontal_zh", "text_policy": "source-preserving-v1",
            "pass1": reading(text), "pass2": {}, "merged": reading(merged or text), **more}


def changed(**fields):
    record = old_record()
    record["merged"]["regions"][0].update(fields)
    return record


@pytest.fixture
def book():
    case = runs.LocalFirstTests("test_default_run_routes_local_first_and_clean_v6_uses_zero_api")
    case.setUp()
    first = Work(str(case.source), str(case.work))
    first.ensure_source(300)
    yield case, first
    case.doCleanups()


def run(case, read, *extra):
    """A run whose AI answers `read`: a text, None for no answer, or an exception."""
    def reader(*_args, **_kwargs):
        def page(*_a, **_k):
            if isinstance(read, BaseException):
                raise read
            return read and {"text": read, "mode": "prefer", "model": "fake", "cached": False, "verified": True, "uncertain": [], "open": [],
                             "checks": [], "usage": {}}
        return page
    with patch("yeone_ocr.local_first._ai_page_reader", side_effect=reader):
        return command(case.args("--local-ai-page", "prefer", "--no-local-ai-review", *extra))


def test_an_old_page_is_read_again_and_stored_in_the_new_way(book):
    case, work = book
    work.save_record(1, old_record())
    assert old_way.old_way_pages(work.dir) == [1]
    run(case, "天地玄黃", "--old-records", "reread")
    record = case.record()
    assert record["local_first"] and not old_way.is_old_way(record) and "天地玄黃" in json.dumps(record["merged"], ensure_ascii=False)
    assert old_way.old_way_pages(work.dir) == [] and not list((work.readings_dir / "old-way").glob("*.json"))
    assert any(json.loads(p.read_text(encoding="utf-8")) == old_record() for p in (work.readings_dir / "prev").glob("*.json"))


@pytest.mark.parametrize("answer", [None, OSError("끊김")])
def test_the_old_text_comes_back_when_no_ai_could_read(book, answer):
    case, work = book
    work.save_record(1, old_record())
    run(case, answer, "--old-records", "reread")
    assert case.record() == old_record() and not list((work.readings_dir / "old-way").glob("*.json"))


def test_a_run_cut_off_gives_the_old_text_back_next_time(book):
    case, work = book
    work.save_record(1, old_record())
    assert old_way.set_aside(work, [1]) == ({1}, [])
    work.save_record(1, {**old_record("엔진"), "local_first": {"review": {"status": "pending"}}})
    run(case, "天地玄黃")                                        # kept, for nobody asked for it this time
    assert case.record() == old_record()


@pytest.mark.parametrize("record", [old_record(merged="天地玄黃"), changed(kind="제목", title_level=2), changed(kind="소주"), {**old_record(), "merged": {**reading("天地玄"), "running_header": "고친 머리말"}}, old_record(human_edits=[{"text": "天"}]), {k: v for k, v in old_record().items() if k != "pass1"}])
def test_a_corrected_page_is_never_read_again(book, record):
    case, work = book
    work.save_record(1, record)
    run(case, "다른 글", "--old-records", "reread")
    assert case.record() == record


def test_a_page_checked_by_a_person_or_a_quick_run_is_left(book):
    case, work = book
    work.save_record(1, old_record())
    run(case, "다른 글", "--old-records", "reread", "--ocr-strategy", "local-fast")
    assert case.record() == old_record()
    work.ensure_pages([1], 1)
    work.set_status(1, "원본 대조 완료(사람)")
    run(case, "다른 글", "--old-records", "reread")
    assert case.record() == old_record()


def app(folder, pages="", strategy="local-first", **more):
    var = lambda value: SimpleNamespace(get=lambda: value)
    return SimpleNamespace(work=lambda: folder, v_pages=var(pages), v_ocr_strategy=var(gui.OCR_STRATEGY_LABELS[strategy]), v_reader=var("gemini"), cfg={}, **more)


def test_the_window_warns_before_a_run(book):
    _case, work = book
    work.save_record(1, old_record())
    for answer, go, options in ((True, True, ["--old-records", "reread"]), (False, True, []), (None, False, [])):
        window = app(work.dir)
        with patch.object(gui.messagebox, "askyesnocancel", return_value=answer) as ask:
            assert gui.App._ask_old_way(window) is go
        assert "1쪽은 예전 방식" in ask.call_args.args[1] and gui.App._old_record_opts(window) == options
    with patch.object(gui.messagebox, "askyesnocancel", side_effect=AssertionError):
        for given, options in (("reread", ["--old-records", "reread"]), (None, [])):
            window = app(work.dir, _unattended=True, _old_books=given)
            assert gui.App._ask_old_way(window) and gui.App._old_record_opts(window) == options
        for window in (app(work.dir, strategy="local-fast"), app(work.dir / "없음")):
            assert gui.App._ask_old_way(window) and gui.App._old_record_opts(window) == []


def test_the_output_window_tells_of_old_pages(book):
    from yeone_ocr import gui_reissue
    case, work = book
    work.save_record(1, old_record())
    assert gui_reissue.look(str(case.source), work.dir)["old_way"] == 1


def test_corrections_made_after_a_run_was_cut_off_are_not_written_over(book):
    case, work = book
    work.save_record(1, old_record())
    old_way.set_aside(work, [1])
    work.save_record(1, old_record(merged="사람이 고친 글"))
    assert old_way.settle(work) == ([], [1]) and work.load_record(1) == old_record(merged="사람이 고친 글")
    old_way.set_aside(work, [1])
    work.save_record(1, old_record())
    old_way.set_aside(work, [1])
    checked = {**old_record("엔진"), "local_first": {"review": {"status": "pending"}}}
    work.save_record(1, checked)
    work.ensure_pages([1], 1)
    work.set_status(1, "원본 대조 완료(사람)")
    assert old_way.settle(work) == ([1], []) and work.load_record(1) == checked


def test_documents_made_after_a_cut_off_run_have_the_old_text(book):
    from yeone_ocr import gui_reissue
    case, work = book
    work.save_record(1, old_record())
    old_way.set_aside(work, [1])
    engine = {**old_record("엔진"), "local_first": {"review": {"status": "pending"}}}
    work.save_record(1, engine)
    assert old_way.old_way_pages(work.dir) == [1] and gui_reissue.look(str(case.source), work.dir)["old_way"] == 1
    said = []
    old_way.settle_quietly(work, said.append)
    assert work.load_record(1) == old_record() and said
    assert [json.loads(p.read_text(encoding="utf-8")) for p in (work.readings_dir / "prev").glob("*.json")] == [engine]


def test_a_page_restored_against_the_original_is_left(book):
    case, work = book
    work.save_record(1, old_record())
    for text in (json.dumps({"schema": 1, "pages": [{"pdf_page": 1}]}), "깨진 파일"):
        (work.dir / "output_repairs.json").write_text(text, encoding="utf-8")
        assert old_way.set_aside(work, [1]) == (set(), [1])


def test_a_fault_while_settling_does_not_end_the_run(book):
    from yeone_ocr.comparison import ComparisonError
    said = []
    with patch.object(old_way, "settle", side_effect=ComparisonError("저장소")):
        old_way.settle_quietly(book[1], said.append)
    assert "저장소" in said[0]


def test_a_list_of_books_is_asked_about_once(book, tmp_path, monkeypatch):
    _case, work = book
    work.save_record(1, old_record())
    monkeypatch.setattr(gui, "work_dir_for", lambda path: work.dir if path == "a" else tmp_path / "없음")
    for answer, said in ((True, "reread"), (False, "keep"), (None, None)):
        with patch.object(gui.messagebox, "askyesnocancel", return_value=answer) as ask:
            assert gui.App._ask_old_books(app(work.dir), ["a", "b"]) == said
        assert ask.call_count == 1
    with patch.object(gui.messagebox, "askyesnocancel", side_effect=AssertionError):
        assert gui.App._ask_old_books(app(work.dir), ["b"]) == "keep"
        assert gui.App._ask_old_books(app(work.dir, strategy="local-fast"), ["a"]) == "keep"
