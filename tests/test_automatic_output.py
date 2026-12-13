"""Test the final publish path, including real HWPX serialization. Offline."""
from __future__ import annotations
from collections import Counter
import json
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
import pytest
from ab_ocr.ocr import OCRCancelled
from yeone_ocr import automatic_output as output, cli
from yeone_ocr.ai_document_edit import Document
from yeone_ocr.blocks import Block
from yeone_ocr.hwpx_builder import build_hwpx
from yeone_ocr.state import Work
from yeone_ocr.verify import check_hwpx_file
from yeone_ocr.reading_prose import repair_fragments
from _hwpx_fixtures import rec, text_region


LINES = ["春日東門外山中同行者數人步至溪邊", "小舟初到岸邊遠山明淨天氣淸和。",
         "秋日登樓眺望長河有風徐來飛鳥入林", "日暮始歸所見甚多乃作此記。"]


def _book(tmp_path, n=2):
    pdf = tmp_path/"책.pdf"
    records = []
    with pymupdf.open() as document:
        for ordinal in range(1,n+1):
            document.new_page(width=340, height=490)
            regs = []
            for i,t in enumerate(LINES):
                top = .15+i*.055
                regs.append(text_region(str(i),[t if ordinal==1 else "별도"+t],
                    box=(.18 if i%2==0 else .1,top,.72 if i%2 else .9,top+.035)))
            records.append(rec(ordinal,regs))
        document.save(pdf)
    args = cli.build_parser().parse_args(["build", str(pdf),"--layout","flow","--preset","basic",
        "--hwpx-bookmarks","headings","--hwpx-auto-layout","--no-context-model","--out","edited"])
    return records,args


def _draft(tmp_path, headed=False):
    records,args = _book(tmp_path)
    staged = tmp_path/"draft.hwpx"
    trace = []
    blocks = []
    if headed:
        blocks.append(Block("heading",text="第一章",level=1,page=1,kind="제목"))
    for i in (1,2):
        blocks.append(Block("para",text="".join(("" if i==1 else "별도")+s for s in LINES),
                            page=i,kind="본문"))
    build_hwpx(blocks,str(staged),preset="basic",edited=True,bookmark_policy="headings",
               page_trace=trace)
    assert len(trace)==len(Document(staged).paragraphs)
    return staged,records,trace,args


def _run(args, verify=lambda p:None, client=None, stop=lambda:False):
    return output.format_staged(*args,verify,stop=stop,log=lambda msg:None,client=client)


def test_real_cli_build_from_current_records_does_not_call_provider(tmp_path):
    records,args = _book(tmp_path)
    work = Work(args.pdf,str(tmp_path/"새 작업"/"작업자료"))
    with patch("yeone_ocr.subscriptions.client") as client, pymupdf.open(args.pdf) as pdf:
        assert cli.build_outputs(work,pdf,records,args)
        client.assert_not_called()
    result = work.out_dir/"edited.hwpx"
    assert list(work.out_dir.glob("*.hwpx"))==[result]
    assert not check_hwpx_file(str(result))
    report = json.loads(result.with_name("edited_quality.json").read_text(encoding="utf8"))
    assert report["editing_layout"]["pages"]["1"]["kind"]=="prose"
    assert "자동 정리 2쪽" in (work.out_dir/"edited_quality.html").read_text(encoding="utf8")
    assert any(p.text.startswith("秋日") for p in Document(result).paragraphs)


def test_preserve_bookmarks_page_ownership_and_real_paragraphs(tmp_path):
    draft = _draft(tmp_path,headed=True)
    before = Document(draft[0])
    report = _run(draft)
    after = Document(draft[0])
    assert not report["held"]
    assert "第一章" in [p.text for p in after.paragraphs if not p.editable]
    assert report["pages"]["2"]["first"] == report["pages"]["1"]["last"]+1
    assert report["paragraph_delta"] == len(after.paragraphs)-len(before.paragraphs)>0
    assert "".join(p.text for p in before.paragraphs)=="".join(p.text for p in after.paragraphs)
    assert not check_hwpx_file(str(draft[0]))


def test_bad_candidate_never_replaces_a_verified_draft(tmp_path):
    draft = _draft(tmp_path)
    old = draft[0].read_bytes()
    def bad(path):
        assert path!=draft[0]
        raise ValueError("bad candidate")
    report = _run(draft,bad)
    assert not report["pages"] and report["fallback"]=="ValueError"
    assert old==draft[0].read_bytes()


def test_trace_mismatch_cancel_and_repaired_geometry(tmp_path):
    draft = _draft(tmp_path)
    old = draft[0].read_bytes()
    with pytest.raises(OCRCancelled):
        _run(draft,stop=lambda:True)
    assert old==draft[0].read_bytes()
    draft[1][0]["_output_repairs"] = {"test":True}
    draft[1][1]["source_row_layout"] = "measured"
    assert set(_run(draft)["held"])=={"1","2"}
    draft[2].pop()
    assert _run(draft)["fallback"]=="ValueError"
    assert old==draft[0].read_bytes()


class Designer:
    def __init__(self,kind="prose"):
        self.calls = []
        self.kind = kind

    def request(self,**kw):
        self.calls.append(kw)
        profile = dict(page=1,kind=self.kind,body_tenths=110,small_tenths=95,
                       heading_tenths=150,line_percent=160,indent_chars=1,bold_names=True,
                       true_headings=[],rationale="",check="")
        return json.dumps(dict(profiles=[profile])), True


def test_one_design_call_uses_only_requested_page_and_reuses_the_style(tmp_path):
    draft = _draft(tmp_path)
    args = draft[-1]
    args.hwpx_layout_ai, args.hwpx_layout_pages = "chatgpt","1"
    assert not cli._check_document(args)
    client = Designer()
    report = _run(draft,client=client)
    assert report["ai_pages"]==[1] and len(client.calls)==1
    kw = client.calls[0]
    assert len(kw["images"])==1 and kw["images"][0][:4]==b"\x89PNG"
    assert "별도" not in kw["prompt"] and args.pdf not in kw["prompt"]
    assert [p["page"] for p in json.loads(kw["prompt"])["pages"]]==[1]
    assert report["pages"]["2"]["ai_sample"]==1
    assert any("11·160" in p.style for p in Document(draft[0]).paragraphs)


def test_unmatched_sample_or_ai_disagreement_retains_safe_layout(tmp_path):
    draft = _draft(tmp_path)
    args = draft[-1]
    args.hwpx_layout_ai, args.hwpx_layout_pages = "claude","1"
    client = Designer("hold")
    draft[1][0]["merged"]["pdf_page"]=2
    assert "ai_notice" in _run(draft,client=client)
    assert not client.calls
    separate = tmp_path/"again"
    separate.mkdir()
    draft = _draft(separate)
    draft[-1].hwpx_layout_ai, draft[-1].hwpx_layout_pages = "claude","1"
    report = _run(draft,client=client)
    assert "1" in report["held"] and report["pages"]["2"]["ai_sample"] is None


@pytest.mark.parametrize("field,value",[("preset","custom"),("layout","source"),
    ("split",1),("hwpx_layout_pages",""),("hwpx_layout_pages","1-7"),
    ("pages","2"),("mode","vertical"),("hwpx_original_text",True),("hwpx_auto_layout",False)])
def test_preflight_rejects_incompatible_or_unscoped_ai(tmp_path,field,value):
    _,args = _book(tmp_path,8)
    args.hwpx_layout_ai, args.hwpx_layout_pages = "claude","1"
    setattr(args,field,value)
    assert cli._check_document(args)


def test_fragmented_sentence_never_becomes_a_large_heading():
    assert repair_fragments([("본문","近年此書已刊"),("소제목","行."),("제목","第二章")]) == [
        ("본문","近年此書已刊行."),("제목","第二章")]


def test_citations_and_vertical_margin_remain_editable_without_new_words(tmp_path):
    lines = [("甘微苦. 歸脾肺經. 大補元氣.",160,865), ("君子論曰此爲山谷所生之物",160,865),
             ("其色白而有光澤.",100,360), ("『山中物記』",680,830),
             ("學者又曰此物初生於春日",160,865),("枝葉茂盛夏初可見.",100,550),
             ("『本草拾遺』",680,830)]
    cells = [([120+i*35,x,144+i*35,r],t) for i,(t,x,r) in enumerate(lines)]
    cells.insert(2,([160,895,388,922],"原書邊注留存"))
    text = "".join(t for _,t in cells)
    draft = _draft(tmp_path)
    selected = [SimpleNamespace(text=text)]
    from yeone_ocr.reading_citations import commentaries
    with pymupdf.open(draft[-1].pdf) as pdf:
        groups = commentaries(pdf[0],selected,cells)
    assert [role for role,t in groups]==["약성 개요","본문","본문","난외주"]
    assert groups[1][1].endswith("   『山中物記』")
    assert groups[-1][1]=="原書邊注留存"
    assert Counter("".join(text.split()))==Counter("".join("".join(t.split()) for _,t in groups))
