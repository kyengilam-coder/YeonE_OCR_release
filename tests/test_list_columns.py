"""Lists take the number of columns that reads best; a book that cannot be typeset anew gets the look of its PDF."""
from types import SimpleNamespace

import pytest

from yeone_ocr import cli
from yeone_ocr.list_columns import choose, runs
from yeone_ocr.publication_styles import Appearance


class Styles(Appearance):
    width = 47600


STYLES = Styles(11.5, 165, {})


def page(entries, role="차례 한 단", columns=1):
    return [("차례 제목", 1, False, "目次"), *((role, columns, False, f"{t} …… {k}") for k, t in enumerate(entries, 1))]


def letters(groups):
    return [g[3] for g in groups]


def test_short_entries_printed_in_one_column_run_in_two():
    groups = page([f"藥材{k}" for k in range(40)])
    out = choose(STYLES, [(3, None, groups)])[3]
    assert out[0][:2] == ("차례 제목", 1) and {g[:2] for g in out[1:]} == {("차례 항목", 2)}
    assert letters(out) == letters(groups)


@pytest.mark.parametrize("entries", [
    [f"藥材{k}" for k in range(10)],                                                # too few to fill a page
    ["論藥物不能直行治病與藥性作用原理之相反相制不可混淆" for _ in range(40)],     # too long for half a page
])
def test_other_lists_stay_in_one_column(entries):
    assert choose(STYLES, [(3, None, page(entries))]) == {}


def test_long_entries_printed_in_two_columns_run_in_one():
    entries = ["論藥物不能直行治病與藥性作用原理之相反相制不可混淆"] * 30
    out = choose(STYLES, [(3, None, page(entries, "차례 항목", 2))])[3]
    assert {g[:2] for g in out[1:]} == {("차례 한 단", 1)}


def test_a_list_that_already_mixes_both_is_left_alone():
    groups = page([f"藥材{k}" for k in range(40)]) + page([f"方劑{k}" for k in range(40)], "차례 항목", 2)[1:]
    assert choose(STYLES, [(3, None, groups)]) == {}


def test_a_list_is_judged_over_all_its_pages():
    assert runs({1: "본문", 2: "차례", 3: "차례", 4: "색인", 6: "색인"}) == [[2, 3], [4], [6]]


def test_when_the_new_typesetting_is_given_up():
    pages = {"1": {}, "2": {}}
    assert cli._hard_to_edit(dict(pages=pages, held={"3": "쪽 짜임과 본문 글자 수가 달라", "4": "확인 필요"}))
    assert not cli._hard_to_edit(dict(pages=pages, held={"3": "빈 쪽·그림·표 또는 앞 쪽에 연결한 문단", "4": "빈 쪽·그림"}))
    kept = "세로쓰기 또는 사용자가 지정한 배치 유지"
    assert not cli._hard_to_edit(dict(pages=pages, held={"3": kept, "4": kept}))
    assert not cli._hard_to_edit(dict(pages={str(n): {} for n in range(9)}, held={"20": "확인 필요", "21": "확인 필요"}))


def test_the_look_of_the_pdf_is_made_beside_it(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "_build_source_output", lambda work, doc, records, args, stem, companion, reviewed: calls.append(stem) or True)
    work = SimpleNamespace(out_dir=tmp_path)
    assert cli._source_look(work, None, [dict(mode="horizontal_zh")], None, "책", False) == tmp_path / "책_원본 모양.hwpx"
    assert calls == ["책_원본 모양"]
    assert cli._source_look(work, None, [dict(mode="vertical")], None, "책", False) is None and len(calls) == 1
