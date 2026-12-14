"""The native HWPX picture and the OCR text survive independently."""
from types import SimpleNamespace
from zipfile import ZipFile

import pymupdf
import pytest
from lxml import etree

from yeone_ocr.ai_document_edit import Document, HP
from yeone_ocr.blocks import Block
from yeone_ocr.hwpx_builder import build_hwpx
from yeone_ocr.publication import _row_plan
from yeone_ocr.publication_design import Design
from yeone_ocr.publication_figures import caption_only, caption_groups, embed_figures
from yeone_ocr.publication_styles import Styles
from yeone_ocr.verify import check_hwpx_file


def _record(*rows):
    return {"pdf_page":1, "merged":{"pdf_page":1, "regions":[
        dict(bbox=b, kind="본문", paragraphs=[dict(columns=[dict(text=t)])]) for b,t in rows
    ]}}


def test_disentangle_captions_across_ocr_segments():
    record = _record(
        ([110,120,136,500],"一篇。"),
        ([172,612,295,646],"花苞"),
        ([515,180,542,255],"图61"),
        ([518,257,546,372],"花苞[2]"),
        ([516,620,543,805],"图62 葉"))
    rows = [("본문","一篇. 花"),("본문","苞圖61花苞[2]圖62 葉["),("본문","1]注")]
    result = caption_groups(rows,record)
    assert result[0]==("본문","一篇.")
    assert result[1][0]=="그림 속 글자" and "".join(result[1][1].split())=="花苞"
    assert result[2:]==[("그림 설명","圖61花苞[2]　圖62 葉"),("본문","[1]注")]
    assert result==caption_groups(result,record)
    expected = "".join("".join(t.split()) for _,t in rows)
    assert expected=="".join("".join(t.split()) for _,t in result)


def test_adjacent_text_and_ambiguous_or_protected_records():
    captions = [("장제목","圖2海鹽")]
    info = _record(([507,400,535,606],"图2海盐"))
    assert caption_groups(captions,info)==[("그림 설명","圖2海鹽")]
    assert caption_groups(captions*2,info)==captions*2
    assert caption_only([SimpleNamespace(text="圖2海鹽",editable=False)],info) is None
    assert caption_groups(captions,dict(info,pdf_page=2))==captions
    assert caption_groups(captions,_record(([508,120,533,852],"图2海盐。參考。")))==captions
    assert caption_groups(captions,_record(([477,70,498,910],"正文"),([507,400,535,606],"图2海盐")))==captions
    marked = _record(([507,400,535,606],"图2海盐"))
    marked["merged"]["regions"][0]["table_rows"]=[["제목"]]
    assert caption_groups(captions,marked)==captions


def test_right_margin_illustrations_do_not_include_prose_or_preceding_plate():
    from yeone_ocr.publication_figures import _bands
    record = _record(
        *[([y,100,y+25,521],"본문 내용") for y in (310,340,370,400,430,650,680,710,740,770)],
        ([440,630,467,700],"图24"),([438,715,467,803],"甲子"),
        ([796,621,821,750],"图25 葉"))
    first,second = _bands(record)
    assert first.left>521 and second.left>521 and second.top>=467
    groups = [("본문","本文"),("본문","圖24"),("본문","甲子"),("본문","圖25 葉")]
    assert caption_groups(groups,record)==[("본문","本文"),("그림 설명","圖24甲子"),("그림 설명","圖25 葉")]


def test_stacked_marginal_figures_share_the_body_margin_with_short_paragraphs():
    from yeone_ocr.publication_figures import _bands
    record = _record(
        ([246,161,271,557],"故山"),([274,126,294,555],"一篇。"),
        ([455,634,476,859],"图7。叶"),
        ([574,177,615,352],"一篇"),([636,161,661,557],"正文。"),
        ([663,124,685,411],"正文。"),([688,161,712,417],"注。"),
        ([852,621,879,873],"图8花"))
    first,second=_bands(record)
    assert first.left>557 and second.left>557
    assert second.top==476
    assert caption_groups([("본문","圖7. 葉")],record)==[("그림 설명","圖7. 葉")]


def test_two_horizontal_names_inside_the_frames_do_not_truncate_the_pictures():
    from yeone_ocr.publication_figures import _bands
    record = _record(
        ([418,667,443,756],"乙州"),
        ([422,210,446,332],"甲州"),
        ([467,169,497,426],"图1 甲州[3]"),
        ([473,624,495,701],"图2"),([468,712,498,828],"乙州[4]"))
    band, = _bands(record)
    assert band.top<100 and len(band.inscriptions)==2
    assert band.labels==("图1 甲州[3]","图2乙州[4]")


@pytest.mark.parametrize("source, expected",[
    ([("본문","이전. 幷州[2]靑木圖7圖8")], [("본문","이전."),("그림 설명","幷州[2]靑木圖7圖8")]),
    ([("본문","이전. 幷州[2]"),("주석","圖7"),("본문","圖8 靑木")],
     [("본문","이전."),("그림 설명","幷州[2]圖7　圖8 靑木")]),
    ([("본문","圖7 幷州[2]靑木圖8")], [("그림 설명","圖7 幷州[2]　靑木圖8")]),
    ([("본문","새 이름圖7")], [("본문","새 이름圖7")]),
    ([("본문","靑木。圖8")], [("본문","靑木。圖8")]),
    ([("본문","靑木圖8 靑木圖8")], [("본문","靑木圖8 靑木圖8")]),
])
def test_names_before_numbers_keep_source_order_only_for_a_unique_match(source,expected):
    record = _record(([452,180,482,374],"图7并州[2]"),([451,625,482,801],"图8青木"))
    result = caption_groups(source,record)
    assert result == expected
    assert caption_groups(result,record) == expected
    assert "".join("".join(t.split()) for _,t in source) == "".join("".join(t.split()) for _,t in result)


def test_interleaved_margin_caption_only_extracts_the_confirmed_number():
    record = _record(
        ([220,110,242,520],"上文"),([246,110,265,520],"上文"),
        ([462,700,487,811],"青州[3]花"),([467,100,492,520],"此後，本文。"),
        ([470,612,493,690],"图9"))
    groups = [("본문","上文 靑州[3]花"),("주석","此後, 本文. 圖9")]
    result = caption_groups(groups,record)
    assert result == [groups[0],("주석","此後, 本文."),("그림 설명","圖9")]
    assert caption_groups(result,record)==result
    # The location and all intervening characters must agree. An isolated
    # number cannot be taken out of a reference inside a longer sentence.
    for text in ("靑州[3]花 此前, 本文. 圖9","靑州[3]花 此後, 本文. 圖9 顯示", "圖9"):
        assert caption_groups([("본문",text)],record)==[("본문",text)]
    record["merged"]["regions"][3]["bbox"]=[401,100,422,520]
    assert caption_groups(groups,record)==groups


def test_adjacent_ocr_box_does_not_change_the_number_or_drop_a_digit():
    record = _record(([452,200,480,299],"图60"),([451,290,478,487],"0 青州花"))
    assert caption_groups([("본문","圖60 0 靑州花下文")],record)==[
        ("그림 설명","圖60 0 靑州花"),("본문","下文")]


def _make(tmp_path, draw=True, label="圖13木"):
    pdf = tmp_path/"source.pdf"
    with pymupdf.open() as source:
        page = source.new_page(width=350,height=500)
        if draw:
            page.draw_rect((90,95,260,261),color=(0,0,0),width=2)
            page.draw_circle((170,180),43,color=(0,0,0),width=2)
        page.insert_text((130,290),"Figure 13",fontsize=12)
        source.save(pdf)
    source = tmp_path/"source.hwpx"
    build_hwpx([Block(type="para",page=1,text=t,kind="본문") for t in ("正文",label,"下文")],
               str(source),edited=True,preset="basic")
    doc = Document(source)
    styles = Styles(doc,SimpleNamespace(),Design())
    caption = next(p for p in doc.paragraphs if p.text==label)
    plan = _row_plan(styles,[caption],[("그림 설명",caption.text)],True,False,False)
    changes,parts,_ = doc.stage([plan])
    record = _record(([100,110,123,845],"正文"),([553,412,583,610],"图13木"))
    report={"pages":{"1":{"first":caption.id, "last":caption.id}}}
    return pdf,doc,changes,parts,{1:record},report


@pytest.mark.parametrize("label",["圖13木", "靑木圖13"])
def test_embedded_picture_keeps_caption_and_valid_references(tmp_path,label):
    pdf,doc,changes,parts,records,report = _make(tmp_path,label=label)
    if label=="靑木圖13":
        records[1]["merged"]["regions"][1]["paragraphs"][0]["columns"][0]["text"]="图13青木"
    embed_figures(doc,pdf,records,report,lambda:False,cache=tmp_path)
    assert len(report['figures']['1'])==1
    assert not report.get("figure_checks")
    candidate = tmp_path/"out.hwpx"
    doc.finish(changes,parts,candidate)
    assert not check_hwpx_file(str(candidate))
    with ZipFile(candidate) as z:
        section = etree.fromstring(z.read('Contents/section0.xml'))
        package = etree.fromstring(z.read('Contents/content.hpf'))
        paragraph = next(p for p in section.findall(HP+"p") if p.find(".//"+HP+"pic") is not None)
        picture = paragraph.find(".//"+HP+"pic")
        assert picture.find(HP+"pos").get('treatAsChar')=='1'
        assert len(list(paragraph.iter(HP+"lineBreak")))==1
        assert label in "".join(paragraph.itertext())
        assert paragraph.get("pageBreak","0")=="0"
        assert paragraph.find(".//"+HP+"bookmark") is None
        item = picture.find("{*}img").get("binaryItemIDRef")
        file = package.find(f".//{{*}}item[@id='{item}']").get("href")
        assert z.read(file).startswith(b"\xff\xd8")
    # A corrupt crop must be regenerated, not embedded as an invalid picture.
    cached = next(tmp_path.rglob("*.crop"))
    cached.write_bytes(b"damaged")
    from ab_ocr.ocr import stable_file_sha256
    from yeone_ocr.publication_figures import _art, _bands
    with pymupdf.open(pdf) as reopened:
        cache = (cached.parent,stable_file_sha256(pdf))
        assert _art(reopened[0],_bands(records[1])[0],cache)[1].startswith(b"\xff\xd8")
    assert cached.read_bytes()!=b"damaged"


def test_blank_area_is_not_an_illustration_and_cancel_is_observed(tmp_path):
    pdf,doc,changes,parts,records,report = _make(tmp_path,draw=False)
    with pytest.raises(InterruptedError):
        embed_figures(doc,pdf,records,report,lambda:True)
    embed_figures(doc,pdf,records,report,lambda:False)
    assert not report.get("figures") and report.get("figure_checks")
    doc.finish(changes,parts,tmp_path/"out.hwpx")
    assert "圖13木" in [p.text for p in Document(tmp_path/"out.hwpx").paragraphs]


def test_unmatched_and_held_pages_are_reported_except_protected_or_full_plates(tmp_path):
    pdf,doc,_,_,records,report = _make(tmp_path)
    # A second caption on page 1 has no output paragraph. Page 2 is held
    # due to uncertain alignment. The other pages are outside figure scope.
    for n in range(2,9):
        entry = _record(([553,412,583,610],"图13木"))
        entry["pdf_page"]=entry["merged"]["pdf_page"]=n
        records[n]=entry
    records[1]["merged"]["regions"] += _record(([805,408,832,597],"图14花"))["merged"]["regions"]
    report["held"]={"2":"쪽에 걸친 문단 유지","3":"기존 표·주석·책갈피 유지",
                    "4":"보류","5":"보류","6":"보류"}
    records[4]["mode"]="vertical"
    records[5]["source_row_layout"]="measured"
    records[6]["_output_repairs"]=["수동"]
    report["pages"]["7"]={"kind":"art"}
    embed_figures(doc,pdf,records,report,lambda:False)
    assert len(report["figures"]["1"])==1
    assert report["figure_checks"]=={"1":[],"2":[]}


def test_held_caption_is_reported_even_without_a_picture_style():
    report={"held":{"1":"제목·서명 구분 불확실"}}
    embed_figures(SimpleNamespace(styles={}),None,{1:_record(([453,410,480,580],"图9 花"))},
                  report,lambda:False)
    assert report["figure_checks"]=={"1":[]}
