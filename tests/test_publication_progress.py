"""Exercise publication checkpoints through the actual single-file writer."""
import json
import sqlite3
from unittest.mock import patch

import pymupdf
import pytest

from test_publication import source
from yeone_ocr import cli
from yeone_ocr.publication_progress import Progress, validate_options
from yeone_ocr.state import Work


def export(work, records, args):
    with pymupdf.open(args.pdf) as pdf:
        return cli.build_outputs(work, pdf, records, args)


def result(work):
    return json.loads((work.out_dir/"결과_quality.json").read_text(encoding="utf8"))["editing_layout"]


def test_interrupted_export_recovers_only_finished_work(tmp_path):
    records,args = source(tmp_path)
    work = Work(args.pdf,str(tmp_path/"작업자료"))
    write = Progress.write

    def stop_after_first(self,n,data):
        write(self,n,data)
        if n==1:
            cli.CANCEL.set()

    try:
        with patch.object(Progress,"write",stop_after_first):
            assert not export(work,records,args)
        assert not (work.out_dir/"결과.hwpx").exists()
    finally:
        cli.CANCEL.clear()
    with patch("yeone_ocr.subscriptions.client") as provider:
        assert export(work,records,args)
        assert result(work)["resumed"]==1
        args.hwpx_resume = True
        assert export(work,records,args)
        assert result(work)["resumed"]==2
        provider.assert_not_called()

    # A corrupted row is not used, but its neighbour remains available.
    with sqlite3.connect(work.dir/"publication-progress"/"pages.sqlite3") as conn:
        conn.execute("UPDATE decision SET payload='{}' WHERE page=1")
    conn.close()
    assert export(work,records,args)
    assert result(work)["resumed"]==1
    args.hwpx_body_pt=13
    assert export(work,records,args)
    assert result(work)["resumed"]==0
    records[0]["merged"]["regions"][0]["bbox"][1]+=1
    assert export(work,records,args)
    assert result(work)["resumed"]==0


def test_failed_final_verification_does_not_publish_plain_draft(tmp_path):
    records,args = source(tmp_path)
    work = Work(args.pdf,str(tmp_path/"작업자료"))
    assert export(work,records,args)
    target = work.out_dir/"결과.hwpx"
    saved = target.read_bytes()
    from yeone_ocr.publication import apply

    def fail_after_formatting(*a,**kw):
        apply(*a,**kw)
        raise ValueError("verification failed")

    with patch("yeone_ocr.publication.apply",fail_after_formatting):
        assert not export(work,records,args)
    assert list(work.out_dir.glob("*.hwpx"))==[target]
    assert target.read_bytes()==saved
    assert export(work,records,args)
    assert result(work)["resumed"]==2


def test_a_book_that_cannot_be_typeset_gets_the_look_of_its_pdf(tmp_path):
    records,args = source(tmp_path)
    work = Work(args.pdf,str(tmp_path/"작업자료"))
    with patch("yeone_ocr.publication.apply",side_effect=ValueError("verification failed")), \
            patch("yeone_ocr.cli._build_source_output",return_value=True) as look:
        assert export(work,records,args)
        assert look.call_args.args[4].endswith("_원본 모양")
    with patch("yeone_ocr.publication.apply",side_effect=InterruptedError), patch("yeone_ocr.cli._build_source_output") as look:
        assert not export(work,records,args)
        look.assert_not_called()


@pytest.mark.parametrize("scope", ["", " ", "3", "0", "1-4", "1,2"])
def test_repair_fails_closed_for_blank_or_unselected_pages(tmp_path,scope):
    _,args = source(tmp_path)
    args.pages="1"
    args.hwpx_repair_ai="chatgpt"
    args.hwpx_repair_pages=scope
    assert validate_options(args)
    args.hwpx_repair_pages="1"
    assert validate_options(args) is None


def test_cached_design_survives_local_retry_without_network(tmp_path):
    records,args = source(tmp_path)
    work = Work(args.pdf,str(tmp_path/"작업자료"))
    args.hwpx_layout_ai="chatgpt"
    args.hwpx_layout_pages="2"
    from test_publication import Mock
    with patch("yeone_ocr.subscriptions.client",return_value=Mock()):
        assert export(work,records,args)
    assert result(work)["ai_pages"]==[2]
    args.hwpx_layout_ai=None
    args.hwpx_layout_pages=""
    args.hwpx_resume=True
    with patch("yeone_ocr.subscriptions.client") as provider:
        assert export(work,records,args)
        provider.assert_not_called()
    assert result(work)["ai_pages"]==[2]
    assert result(work)["resumed"]==2
    assert result(work)["design_source"] == "cached"


@pytest.mark.parametrize("corrupt", ["missing_hash", "broken_file"])
def test_unreadable_checkpoints_leave_original_file_and_publish_verified_hwpx(tmp_path, corrupt):
    from yeone_ocr.verify import check_hwpx_file

    records, args = source(tmp_path)
    work = Work(args.pdf, str(tmp_path/"작업자료"))
    path = work.dir/"publication-progress"/"pages.sqlite3"
    path.parent.mkdir()
    if corrupt == "missing_hash":
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE decision(book TEXT, page INTEGER, payload TEXT)")
            conn.execute("INSERT INTO decision VALUES('original', 1, 'preserve')")
        conn.close()
    else:
        path.write_bytes(b"not a database")
    before = path.read_bytes()
    args.hwpx_resume = True
    with patch("yeone_ocr.subscriptions.client") as provider:
        assert export(work, records, args)
        provider.assert_not_called()
    report = result(work)
    assert report["design_source"] == "local" and report["resumed"] == 0
    assert "이어하기 기록 없이" in report["checkpoint_notice"]
    assert "기본 서식" in report["ai_notice"]
    assert path.read_bytes() == before
    assert not check_hwpx_file(str(work.out_dir/"결과.hwpx"))


def test_interrupted_ai_request_reuses_only_same_design_and_avoids_reclassification(tmp_path):
    from test_publication import Mock

    records, args = source(tmp_path)
    work = Work(args.pdf, str(tmp_path/"작업자료"))
    args.hwpx_layout_ai = "chatgpt"
    args.hwpx_layout_pages = "2"
    args.hwpx_design_instruction = "초안의 편집 지시문"
    client = Mock()
    original_write = Progress.write

    def stop_after_last(progress, n, data):
        original_write(progress, n, data)
        if n == 2:
            cli.CANCEL.set()

    with patch("yeone_ocr.subscriptions.client", return_value=client):
        try:
            with patch.object(Progress, "write", stop_after_last):
                assert not export(work, records, args)
        finally:
            cli.CANCEL.clear()
        with patch("yeone_ocr.publication._classify") as classify:
            assert export(work, records, args)
            classify.assert_not_called()
    assert len(client.calls) == 1
    assert result(work)["resumed"] == 2
    assert result(work)["design_source"] == "cached"
    assert "다시 전송하지 않았습니다" in result(work)["ai_notice"]
    with sqlite3.connect(work.dir/"publication-progress"/"pages.sqlite3") as conn:
        assert all(args.hwpx_design_instruction not in text for text, in conn.execute("SELECT payload FROM decision"))
    conn.close()


@pytest.mark.parametrize("failure", ["cancel", "invalid", "transaction"])
def test_previous_ai_design_survives_failed_replacement(tmp_path, failure):
    from test_publication import Mock

    records, args = source(tmp_path)
    work = Work(args.pdf, str(tmp_path/"작업자료"))
    args.hwpx_layout_ai = "chatgpt"
    args.hwpx_layout_pages = "2"
    with patch("yeone_ocr.subscriptions.client", return_value=Mock()):
        assert export(work, records, args)
    assert result(work)["design_source"] == "ai"
    args.hwpx_design_instruction = "새 요청"
    if failure == "cancel":
        with patch("yeone_ocr.publication.request", side_effect=InterruptedError):
            assert not export(work, records, args)
    elif failure == "transaction":
        with patch("yeone_ocr.subscriptions.client", return_value=Mock()), \
                patch.object(Progress, "_put", side_effect=sqlite3.OperationalError("full")):
            assert export(work, records, args)
        assert result(work)["checkpoint_notice"]
    else:
        with patch("yeone_ocr.subscriptions.client", return_value=Mock(wrong=True)):
            assert export(work, records, args)
        assert result(work)["design_source"] == "local"
        assert "이전 편집 기록을 보존" in result(work)["checkpoint_notice"]
    args.hwpx_layout_ai = None
    args.hwpx_layout_pages = args.hwpx_design_instruction = ""
    args.hwpx_resume = True
    with patch("yeone_ocr.subscriptions.client") as provider:
        assert export(work, records, args)
        provider.assert_not_called()
    assert result(work)["design_source"] == "cached"
    assert result(work)["resumed"] == 2


@pytest.mark.parametrize("previous,current", [
    ("1.2.82", "1.2.83"), ("1.2.82", "1.2.84"), ("1.2.83", "1.2.84"),
    ("1.2.82", "1.2.85"), ("1.2.83", "1.2.85"), ("1.2.84", "1.2.85"),
    ("1.2.82", "1.2.86"), ("1.2.83", "1.2.86"), ("1.2.84", "1.2.86"), ("1.2.85", "1.2.86"),
    ("1.2.82", "1.2.87"), ("1.2.83", "1.2.87"), ("1.2.84", "1.2.87"), ("1.2.85", "1.2.87"), ("1.2.86", "1.2.87"),
    ("1.2.82", "1.2.88"), ("1.2.83", "1.2.88"), ("1.2.84", "1.2.88"), ("1.2.85", "1.2.88"), ("1.2.86", "1.2.88"), ("1.2.87", "1.2.88"),
    ("1.2.82", "1.2.89"), ("1.2.83", "1.2.89"), ("1.2.84", "1.2.89"), ("1.2.85", "1.2.89"), ("1.2.86", "1.2.89"), ("1.2.87", "1.2.89"), ("1.2.88", "1.2.89"),
    ("1.2.82", "1.2.90"), ("1.2.83", "1.2.90"), ("1.2.84", "1.2.90"), ("1.2.85", "1.2.90"), ("1.2.86", "1.2.90"), ("1.2.87", "1.2.90"), ("1.2.88", "1.2.90"), ("1.2.89", "1.2.90"),
    ("1.2.82", "1.2.91"), ("1.2.83", "1.2.91"), ("1.2.84", "1.2.91"), ("1.2.85", "1.2.91"), ("1.2.86", "1.2.91"), ("1.2.87", "1.2.91"), ("1.2.88", "1.2.91"), ("1.2.89", "1.2.91"), ("1.2.90", "1.2.91"),
    ("1.2.82", "1.2.96"), ("1.2.83", "1.2.96"), ("1.2.84", "1.2.96"), ("1.2.85", "1.2.96"), ("1.2.86", "1.2.96"), ("1.2.87", "1.2.96"), ("1.2.88", "1.2.96"), ("1.2.89", "1.2.96"), ("1.2.90", "1.2.96"), ("1.2.91", "1.2.96"), ("1.2.92", "1.2.96"), ("1.2.93", "1.2.96"), ("1.2.94", "1.2.96"), ("1.2.95", "1.2.96"),
    ("1.2.82", "1.2.97"), ("1.2.83", "1.2.97"), ("1.2.84", "1.2.97"), ("1.2.85", "1.2.97"), ("1.2.86", "1.2.97"), ("1.2.87", "1.2.97"), ("1.2.88", "1.2.97"), ("1.2.89", "1.2.97"), ("1.2.90", "1.2.97"), ("1.2.91", "1.2.97"), ("1.2.92", "1.2.97"), ("1.2.93", "1.2.97"), ("1.2.94", "1.2.97"), ("1.2.95", "1.2.97"), ("1.2.96", "1.2.97"),
    ("1.2.82", "1.2.98"), ("1.2.83", "1.2.98"), ("1.2.84", "1.2.98"), ("1.2.85", "1.2.98"), ("1.2.86", "1.2.98"), ("1.2.87", "1.2.98"), ("1.2.88", "1.2.98"), ("1.2.89", "1.2.98"), ("1.2.90", "1.2.98"), ("1.2.91", "1.2.98"), ("1.2.92", "1.2.98"), ("1.2.93", "1.2.98"), ("1.2.94", "1.2.98"), ("1.2.95", "1.2.98"), ("1.2.96", "1.2.98"), ("1.2.97", "1.2.98"),
    ("1.2.82", "1.2.95"), ("1.2.83", "1.2.95"), ("1.2.84", "1.2.95"), ("1.2.85", "1.2.95"), ("1.2.86", "1.2.95"), ("1.2.87", "1.2.95"), ("1.2.88", "1.2.95"), ("1.2.89", "1.2.95"), ("1.2.90", "1.2.95"), ("1.2.91", "1.2.95"), ("1.2.92", "1.2.95"), ("1.2.93", "1.2.95"), ("1.2.94", "1.2.95"),
    ("1.2.82", "1.2.94"), ("1.2.83", "1.2.94"), ("1.2.84", "1.2.94"), ("1.2.85", "1.2.94"), ("1.2.86", "1.2.94"), ("1.2.87", "1.2.94"), ("1.2.88", "1.2.94"), ("1.2.89", "1.2.94"), ("1.2.90", "1.2.94"), ("1.2.91", "1.2.94"), ("1.2.92", "1.2.94"), ("1.2.93", "1.2.94"),
    ("1.2.82", "1.2.93"), ("1.2.83", "1.2.93"), ("1.2.84", "1.2.93"), ("1.2.85", "1.2.93"), ("1.2.86", "1.2.93"), ("1.2.87", "1.2.93"), ("1.2.88", "1.2.93"), ("1.2.89", "1.2.93"), ("1.2.90", "1.2.93"), ("1.2.91", "1.2.93"), ("1.2.92", "1.2.93"),
    ("1.2.82", "1.2.92"), ("1.2.83", "1.2.92"), ("1.2.84", "1.2.92"), ("1.2.85", "1.2.92"), ("1.2.86", "1.2.92"), ("1.2.87", "1.2.92"), ("1.2.88", "1.2.92"), ("1.2.89", "1.2.92"), ("1.2.90", "1.2.92"), ("1.2.91", "1.2.92"),
])
def test_upgrade_reuses_only_matching_legacy_rows_without_changing_them(tmp_path, previous, current):
    from test_publication import Mock
    from yeone_ocr.publication_progress import digest

    records, args = source(tmp_path)
    work = Work(args.pdf, str(tmp_path/"작업자료"))
    args.hwpx_layout_ai = "chatgpt"
    args.hwpx_layout_pages = "2"
    with patch("yeone_ocr.publication_progress.__version__", previous), \
            patch("yeone_ocr.subscriptions.client", return_value=Mock()):
        assert export(work, records, args)
    path = work.dir/"publication-progress"/"pages.sqlite3"
    with sqlite3.connect(path) as conn:
        key, raw = conn.execute("SELECT book,payload FROM decision WHERE page=-1").fetchone()
        # 1.2.82 saved no request fingerprint. Both versions must reject a damaged page.
        if previous == "1.2.82":
            raw = json.dumps({"design": json.loads(raw)["design"]}, ensure_ascii=False)
            conn.execute("UPDATE decision SET payload=?,hash=? WHERE page=-1", (raw, digest([key, -1, raw])))
        conn.execute("UPDATE decision SET payload='{}' WHERE page=1")
        before = conn.execute("SELECT * FROM decision WHERE book=? ORDER BY page", (key,)).fetchall()
    conn.close()

    args.hwpx_layout_ai = None
    args.hwpx_layout_pages = ""
    args.hwpx_resume = True
    original_size = args.hwpx_body_pt
    with patch("yeone_ocr.publication_progress.__version__", current), \
            patch("yeone_ocr.subscriptions.client") as provider:
        args.hwpx_body_pt = 13
        assert export(work, records, args)
        assert result(work)["design_source"] == "local" and not result(work)["resumed"]
        args.hwpx_body_pt = original_size
        assert export(work, records, args)
        assert result(work)["design_source"] == "cached" and result(work)["resumed"] == 1
        assert export(work, records, args)
        assert result(work)["resumed"] == 2
        provider.assert_not_called()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT * FROM decision WHERE book=? ORDER BY page", (key,)).fetchall() == before
    conn.close()
