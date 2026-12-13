"""Offline integration of publication design, verified text and native style output."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
import pytest
from _hwpx_fixtures import rec, text_region
from yeone_ocr import automatic_output, cli, publication_design
from yeone_ocr.ai_document_edit import Document, HP, HH, HC
from yeone_ocr.blocks import Block
from yeone_ocr.document_editing import exclude_marginalia
from yeone_ocr.hwpx_builder import build_hwpx
from yeone_ocr.state import Work
from yeone_ocr.verify import check_hwpx_file


def source(tmp_path):
    path = tmp_path/"원본.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(path)
    records = []
    for n,title in enumerate(("머리말","제1장 본문의 구성"),1):
        records.append(rec(n,[
            text_region("a",[title],box=(.31,.15,.69,.2)),
            text_region("b",["여기서 시작하는 문단은 처음부터 다시 살펴보아야"],box=(.18,.28,.86,.3)),
            text_region("c",["합니다."],box=(.13,.31,.4,.33)),
            text_region("d",["매번 새로운 내용으로 이어집니다."],box=(.19,.34,.84,.36)),
        ]))
    args = cli.build_parser().parse_args(["build",str(path),"--layout","flow","--hwpx-publication",
                "--hwpx-bookmarks","headings","--no-context-model","--no-highlight","--out","결과"])
    return records,args


def test_cli_single_export_chapters_followed_by_editable_body(tmp_path):
    records,args = source(tmp_path)
    work = Work(args.pdf,str(tmp_path/"작업자료"))
    with patch("yeone_ocr.subscriptions.client") as provider, pymupdf.open(args.pdf) as pdf:
        assert cli.build_outputs(work,pdf,records,args)
    provider.assert_not_called()
    path = work.out_dir/"결과.hwpx"
    assert not check_hwpx_file(str(path))
    report = json.loads((work.out_dir/"결과_quality.json").read_text(encoding="utf8"))["editing_layout"]
    assert not report["held"]
    assert report["roles"]["장제목"]==2
    doc = Document(path)
    title = next(p for p in doc.paragraphs if p.text.startswith("제1장"))
    assert title.alignment=="CENTER"
    assert doc.archive.locations[title.id-1][1].get("pageBreak")=="1"
    assert doc.paragraphs[title.id].text.endswith("보아야 합니다.")
    body = doc.styles["출판 본문"]
    assert doc.styles[title.style].get("nextStyleIDRef")==body.get("id")
    assert doc.paragraphs[title.id].style=="출판 본문"
    assert doc.paragraphs[title.id].editable
    assert report["bookmarks"]==2


class Mock:
    def __init__(self,wrong=False):
        self.wrong=wrong
        self.calls=[]
    def request(self,**kw):
        self.calls.append(kw)
        return json.dumps(dict(pages=[dict(page=1 if self.wrong else 2,kind="권장",
              starts=[dict(id=1,role="장제목"),dict(id=2,role="쪽머리")],reason="<test>")],
              chapter_tenths=195,item_tenths=135,small_tenths=95,indent_chars=2,heading_face="고딕")),True


def draft(tmp_path):
    records,args=source(tmp_path)
    path=tmp_path/"검증.hwpx"
    trace=[]
    blocks=[]
    for page in records:
        for i,row in enumerate(page["merged"]["regions"]):
            blocks.append(Block("heading" if i==0 else "para",level=1,page=page["pdf_page"],
                         kind="제목" if i==0 else "본문",text=automatic_output._text(row)))
    build_hwpx(blocks,str(path),preset="basic",edited=True,bookmark_policy="headings",page_trace=trace)
    args.hwpx_layout_ai="chatgpt"
    args.hwpx_layout_pages="2"
    args.hwpx_design_instruction="제목은 고딕체로"
    return path,records,trace,args


@pytest.mark.parametrize("wrong",[True,False])
def test_ai_only_selected_page_inherits_design_without_deleting_text(tmp_path, wrong):
    bundle=draft(tmp_path)
    client=Mock(wrong)
    result=automatic_output.format_staged(*bundle,lambda p:None,stop=lambda:False,log=lambda m:None,client=client)
    assert not result["held"]
    assert len(client.calls)==1 and len(client.calls[0]["images"])==1
    msg=json.loads(client.calls[0]["prompt"])
    assert msg["instruction"]=="제목은 고딕체로"
    assert [p["page"] for p in msg["pages"]]==[2] and "머리말" not in client.calls[0]["prompt"]
    assert all(set(v)=={"id","text"} for v in msg["pages"][0]["regions"])
    doc=Document(bundle[0])
    assert sum(p.text.startswith("여기서") for p in doc.paragraphs)==2
    prop=doc.properties[doc.styles["출판 본문"].get("paraPrIDRef")]
    assert prop.find(".//"+HC+"intent").get("value")==("1150" if wrong else "2300")
    char=doc.styles["출판 장제목"].get("charPrIDRef")
    head=doc.header.find(".//"+HH+"charPr[@id='"+char+"']")
    assert head.find(HH+"bold") is not None
    assert head.get("height")==("1850" if wrong else "1950")
    assert head.find(HH+"fontRef").get("hanja")==("1" if wrong else "0")
    if wrong:
        assert not result["ai_pages"] and "ai_notice" in result
    else:
        assert result["ai_pages"]==[2]
        assert "&lt;test&gt;" in automatic_output.layout_report("a",result)


def test_verification_failure_retains_draft_and_no_claimed_design(tmp_path):
    bundle=draft(tmp_path)
    before=bundle[0].read_bytes()
    def reject(p):
        raise ValueError("bad")
    report=automatic_output.format_staged(*bundle,reject,stop=lambda:False,log=lambda m:None,client=Mock())
    assert bundle[0].read_bytes()==before
    assert report["fallback"] and not report["pages"] and "publication" not in report


def test_decline_unknown_page_or_unbounded_typography(tmp_path):
    records,args=source(tmp_path)
    with pymupdf.open(args.pdf) as pdf,pytest.raises(ValueError):
        publication_design.request(pdf,{1:records[0]},SimpleNamespace(hwpx_layout_pages="2"),lambda:False,Mock())
    with pytest.raises(ValueError):
        publication_design.validate(dict(pages=[],chapter_tenths=9000),[])


def test_empty_signatures_do_not_drop_numbered_sections():
    rows=[rec(n,[text_region("a",[f"{n}."],box=(.18,.14,.23,.16)),
                 text_region("b",["설명입니다."],box=(.18,.2,.85,.22))]) for n in range(1,5)]
    assert all(len(r["merged"]["regions"])==2 for r in exclude_marginalia(rows))


def test_split_long_commentaries_only_at_new_attribution():
    from yeone_ocr.publication import _passages
    paragraph = "發明曰: " + "正文"*70 + ". 本草又云: " + "本文"*90 + "."
    rows = list(_passages([("본문",paragraph)]))
    assert len(rows)==2 and rows[1][1].startswith("本草又云")
    assert " ".join(t for _,t in rows)==paragraph
    protected = "“"+paragraph+"”"
    assert list(_passages([("본문",protected)]))==[("본문",protected)]


def test_distinct_article_and_overview_after_bookmarked_heading(tmp_path):
    lines=[("甘微苦. 歸脾肺經. 大補元氣.",160,865),("君子論曰此爲山谷所生之物",160,865),
           ("其色白而有光澤.",100,360),("『山中物記』",680,830),
           ("學者又曰此物初生於春日",160,865),("枝葉茂盛夏初可見.",100,550),
           ("『本草拾遺』",680,830)]
    records,args=source(tmp_path)
    records=[rec(1,[text_region(str(i),[t],box=(x/1000,.12+i*.035,r/1000,.144+i*.035))
                    for i,(t,x,r) in enumerate(lines)])]
    path=tmp_path/"문단.hwpx"
    trace=[]
    blocks=[Block("heading",level=1,page=1,kind="제목",text="◎山果"),
            Block("para",page=1,kind="본문",text="".join(x[0] for x in lines))]
    build_hwpx(blocks,str(path),preset="basic",edited=True,bookmark_policy="headings",page_trace=trace)
    result=automatic_output.format_staged(path,records,trace,args,lambda p:None,stop=lambda:False,log=lambda m:None)
    assert result["pages"]["1"]["kind"]=="commentary"
    doc=Document(path)
    assert doc.paragraphs[1].style=="출판 약재명" and doc.paragraphs[2].alignment=="CENTER"
    assert doc.paragraphs[3].text.endswith("   『山中物記』")
    assert doc.paragraphs[4].text.endswith("   『本草拾遺』")


def test_credit_names_require_support_from_imprint():
    from yeone_ocr.publication_front import _credit_spacing
    groups=[("저자","劉春月向 山 校注")]
    _credit_spacing(groups,"劉春月 向山著")
    assert groups[0][1]=="劉春月向 山 校注"
    _credit_spacing(groups,"劉春月,向山校注")
    assert groups[0][1]=="劉春月  向山  校注"
