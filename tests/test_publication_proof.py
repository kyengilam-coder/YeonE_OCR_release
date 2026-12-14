"""A checked title cannot carry across source PDFs, into body text or into references."""
import json

import pytest

from yeone_ocr.publication_proof import apply_proof, load_proof

_SOURCE = "1a" * 32


def _write(tmp_path, pages):
    path = tmp_path / "toc_proof.json"
    path.write_text(json.dumps({"source_sha256": _SOURCE, "pages": pages}), encoding="utf-8-sig")
    return path


def test_optional_file_must_match_source(tmp_path):
    log = []
    assert not load_proof(tmp_path / "toc_proof.json", _SOURCE, log.append)
    assert not log
    pages = {"3": {"1": "序言", "2": "문헌·자료 䕡"}}
    path = _write(tmp_path, pages)
    assert load_proof(path, _SOURCE.upper(), log.append) == pages
    assert not log
    assert not load_proof(path, "3b" * 32, log.append)
    assert len(log) == 1 and "PDF" in log[0]


@pytest.mark.parametrize("bad", ["", "  ", "◌!!", " 자료", "資料 ", "주\t석", "주\n석", "y" * 56,
                                "甲\u2028乙", "a\u202eb", "a\x00b", "a\udfffb", False, 8, ["章"]])
def test_invalid_title_rejects_all_pages(tmp_path, bad):
    path = _write(tmp_path, {"3": {"2": "前言"}, "4": {"7": bad}})
    log = []
    assert load_proof(path, _SOURCE, log.append) == {}
    assert len(log) == 1


@pytest.mark.parametrize("bad", ["", "0", "01", "1 ", "+3", "-1", "３", "1.0", "100000"])
def test_numbers_are_positive_canonical_bounded_ids(tmp_path, bad):
    for pages in ({bad: {"2": "書"}}, {"1": {bad: "書"}}):
        log = []
        assert load_proof(_write(tmp_path, pages), _SOURCE, log.append) == {}
        assert len(log) == 1


def test_corruption_schema_and_duplicate_numbers_are_not_silent(tmp_path):
    path = tmp_path / "toc_proof.json"
    for raw in [b"{}", b"\xff", b"[]", b"{", b"x" * (2 * 1024 * 1024 + 1),
                json.dumps({"source_sha256": _SOURCE, "pages": {"2": []}}).encode(),
                ('{"source_sha256":"' + _SOURCE + '","pages":{"1":{"4":"a","4":"b"}}}').encode()]:
        path.write_bytes(raw)
        log = []
        assert not load_proof(path, _SOURCE, log.append)
        assert len(log) == 1


def test_only_the_numbered_title_changes_and_unrelated_warnings_survive():
    decision = dict(kind="contents", groups=[
        ("차례 제목", "1. 目錄"), ("차례 항목", "1.\t(12)"),
        ("오른쪽 차례 항목", "2.  舊\t(15)"), ("차례 항목", "3. 文章"),
        ("차례 한 단", "2. 附錄\t(49)"), ("차례 항목", "4. 校記\t(51)")],
        warnings=["1번 목차 항목명 대조 필요", "11번 목차 항목명 대조 필요", "1번 목차 참조 쪽수 대조 필요"])
    proof = {"1": "序言", "2": "論", "3": "文", "4": "校記", "5": "索引"}
    apply_proof(decision, proof)
    assert decision["proofed"] == [1, 2, 3]
    assert decision["groups"] == [
        ("차례 제목", "1. 目錄"), ("차례 항목", "1. 序言\t(12)"),
        ("오른쪽 차례 항목", "2.  論\t(15)"), ("차례 항목", "3. 文"),
        ("차례 한 단", "2. 附錄\t(49)"), ("차례 항목", "4. 校記\t(51)")]
    assert decision["warnings"] == ["11번 목차 항목명 대조 필요", "1번 목차 참조 쪽수 대조 필요"]
    apply_proof(decision, proof)
    assert decision["proofed"] == [1, 2, 3]


def test_legacy_non_contents_and_ambiguous_numbers_stay_unchanged():
    row = ("차례 항목", "1. 甲\t(5)")
    for decision in [dict(kind="contents", legacy=True, groups=[row]),
                     dict(kind="prose", groups=[row]), dict(kind="contents", groups=[row, row])]:
        before = json.dumps(decision)
        apply_proof(decision, {"1": "乙"})
        assert json.dumps(decision) == before
