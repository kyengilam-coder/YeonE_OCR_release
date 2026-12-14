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
