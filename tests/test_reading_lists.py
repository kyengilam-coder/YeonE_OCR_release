"""Fresh OCR list pages must retain the HWPX names and printed references."""
from types import SimpleNamespace

import pytest
from hwpx import HwpxDocument

from yeone_ocr.ai_document_edit import Document, HP, HH
from yeone_ocr.pdf_sheets import plan
from yeone_ocr.reading_lists import reading_list_groups


def _region(text, box=(0,0,1000,1000)):
    return {"kind":"본문", "bbox":list(box), "paragraphs":[{"columns":[{"text":text}]}]}


def _selected(*lines):
    return [SimpleNamespace(text=t,editable=True,section="s") for t in lines]


def _read(lines, *, kind=None):
    return reading_list_groups([_region(t) for t in lines],_selected(*lines), kind=kind)


@pytest.mark.parametrize("title, chapter, labels", [
    ("목 차", "제 1 장", ["1.1 기초 이론", "제2절 분류", "부록 가"]),
    ("目 錄", "卷之三", ["一、總論", "第二章 本草", "別錄"]),
    ("Table of Contents", "Chapter 1", ["1.1 Foundations", "Part II. Usage", "Appendix"]),
])
def test_single_column_titles_and_numbered_sections(title,chapter,labels):
    lines = [title,chapter,labels[0]+" ..... 3", labels[1]+" …… (12)", labels[2]+" · · · 27"]
    assert _read(lines) == [("차례 제목",title),("차례 제목",chapter),
                            ("차례 한 단",labels[0]+"\t3"),("차례 한 단",labels[1]+"\t(12)"),
                            ("차례 한 단",labels[2]+"\t27")]


def test_ocr_is_evidence_and_not_replacement_text():
    regions = [_region("目录"),_region("青黛……(147)"),_region("生地黄……(161)"),_region("鱼腥草……(149)")]
    paragraphs = _selected("目錄","靑黛\t(147)","生地黃\t(161)","魚腥草\t(149)")
    groups = reading_list_groups(regions, paragraphs)
    assert [t for _,t in groups] == [p.text for p in paragraphs]
    unrelated = [_region("目錄"),_region("甲···147"),_region("乙···161"),_region("丙···149")]
    assert reading_list_groups(unrelated, paragraphs) is None
    paragraphs[1].editable = False
    assert reading_list_groups(regions, paragraphs) is None


def test_two_columns_use_printed_coordinates_even_when_ocr_is_interleaved():
    values = ["가 … 1","다 … 3","나 … 2","라 … 4"]
    regions = [_region(v, [y,x,y+20,x+260]) for v,(x,y) in zip(values,
               [(100,100),(550,100),(100,140),(550,140)])]
    assert reading_list_groups(regions,_selected(*values)) == [
        ("차례 항목","가\t1"),("차례 항목","나\t2"),
        ("오른쪽 차례 항목","다\t3"),("차례 항목","라\t4")]


def test_two_complete_entries_per_row_without_reliable_coordinates():
    groups = _read(["青黛 ····· (147) 生地黄 ····· (161)",
                    "鱼腥草 ····· (149) 玄参 ····· (164)"])
    assert groups == [("차례 항목","青黛\t(147)"),("차례 항목","鱼腥草\t(149)"),
                      ("오른쪽 차례 항목","生地黄\t(161)"),("차례 항목","玄参\t(164)")]


def test_index_respects_hangul_stroke_headers_and_multiple_references():
    assert _read(["찾아보기","ㄱ","감초 12, 18–20","갈근 5","ㄴ","녹용 27"]) == [
        ("색인 제목","찾아보기"),("색인 획수","ㄱ"),("색인 한 단","감초\t12, 18–20"),
        ("색인 한 단","갈근\t5"),("색인 획수","ㄴ"),("색인 한 단","녹용\t27")]
    assert _read(["藥名索引","三畫","人蔘（3）","山藥（27）"])[1:] == [
        ("색인 획수","三畫"),("색인 한 단","人蔘\t（3）"),("색인 한 단","山藥\t（27）")]


def test_separate_folios_are_joined_only_on_the_same_printed_row():
    regs = [_region("INDEX")]
    for i,t in enumerate(["Anise","Ginseng","Tea"]):
        y = 100+i*50
        regs.extend([_region(t,(y,120,y+20,270)),_region(str(i+1),(y,800,y+20,860))])
    selected = _selected("INDEX","Anise","1","Ginseng","2","Tea","3")
    assert reading_list_groups(regs,selected) == [
        ("색인 제목","INDEX"),("색인 한 단","Anise\t1"),
        ("색인 한 단","Ginseng\t2"),("색인 한 단","Tea\t3")]
    for r in regs[2::2]:
        r["bbox"][0] += 23
        r["bbox"][2] += 23
    assert reading_list_groups(regs,selected) is None


def test_explicit_kind_handles_untitled_continuation_without_leaders():
    assert _read(["Tilia 35","Urtica 14","Viola 17"],kind="index") == [
        ("색인 한 단","Tilia\t35"),("색인 한 단","Urtica\t14"),("색인 한 단","Viola\t17")]


@pytest.mark.parametrize("lines",[
    ["소계 1,200","합계 2,100","세액 120","총계 2,220"],
    ["제 1 장","제 2 장","제 3 장"],
    ["Author A (1990)","Author B (1995)","Author C (2004)","Author D (2012)","Author E (2023)"],
    ["첫째, 초본은 다년초이다. 일반적인 사례를 제시한다.","기호 … 5","별표 … 7"],
    ["1. 인삼", "2. 당귀", "3. 부자", "4. 백출"],
])
def test_do_not_guess_prose_bibliographies_tables_or_lists_without_folios(lines):
    assert _read(lines) is None


def test_single_column_index_roundtrip_has_one_real_right_tab_per_entry(tmp_path):
    path = tmp_path / "fresh.hwpx"
    lines = ["Subject Index", "Anise ... 12, 19", "Ginseng .... 8", "Tea ... 17"]
    with HwpxDocument.new() as f:
        for t in lines:
            f.add_paragraph(t)
        f.save_to_path(path)
    doc = Document(path)
    selected = doc.paragraphs[-len(lines):]
    groups = reading_list_groups([_region(t) for t in lines],selected)
    out = tmp_path / "edited.hwpx"
    doc.apply([plan(doc,selected,"index",groups)],out)
    result = Document(out)
    assert [p.text for p in result.paragraphs[-3:]] == ["Anise\t12, 19","Ginseng\t8","Tea\t17"]
    for _,node in result.archive.locations[-3:]:
        assert len(list(node.iter(HP+"tab"))) == 1
        prop = result.properties[node.get("paraPrIDRef")]
        tab = next(t for t in result.header.iter(HH+"tabPr") if t.get("id") == prop.get("tabPrIDRef"))
        stop = next(tab.iter(HH+"tabItem"))
        assert stop.get("type") == "RIGHT" and stop.get("leader") == "DOT"
        assert not list(node.iter(HP+"colPr"))


def test_collapsed_index_is_split_at_individually_confirmed_source_entries():
    regs = [_region(t) for t in ("防己（233）","防风（91）","红花（338）","7画",
                                 "麦冬（59）","麦芽（281）","远志（401）")]
    selected = _selected("防己(233)防風(91)紅花(338)","7畫麥冬(59)麥芽(281)遠志(401)")
    groups = reading_list_groups(regs, selected)
    assert groups == [
        ("색인 한 단","防己\t(233)"), ("색인 한 단","防風\t(91)"), ("색인 한 단","紅花\t(338)"),
        ("색인 획수","7畫"), ("색인 한 단","麥冬\t(59)"), ("색인 한 단","麥芽\t(281)"),
        ("색인 한 단","遠志\t(401)"),
    ]
    assert "".join(t.replace("\t","") for _,t in groups) == "".join(p.text for p in selected)
    assert reading_list_groups(regs[:-2],selected) is None


def test_use_ocr_leaders_when_hwpx_contains_only_spaces_but_skip_tables():
    regs = [_region(t) for t in ("서문·····1","본문·····3","부록·····14")]
    selected = _selected("서문 1","본문 3","부록 14")
    assert reading_list_groups(regs,selected) == [
        ("차례 한 단","서문\t1"),("차례 한 단","본문\t3"),("차례 한 단","부록\t14")]
    regs[0]["kind"] = "단순표"
    assert reading_list_groups(regs, selected) is None


def _dense_inputs(edges=(330,580,830)):
    """Each fresh HWPX row holds three names from the same baseline."""
    regions = [_region("Subject Index", (90,380,110,620))]
    paragraphs = ["Subject Index"]
    for row in range(5):
        line = []
        for col,edge in enumerate(edges):
            y = 150+row*23
            label = (f"{'ABC'[col]}lpha {row}" if (row,col)!=(2,1)
                     else "A rather long botanical name with a reference")
            page = str(10*col+row+1)
            if (row,col)==(1,2):
                # The number sits in a separate OCR box, slightly above the name.
                regions.extend([_region(label,(y,edge-200,y+15,edge-80)),
                                _region("…"+page,(y-2,edge-70,y+13,edge))])
            else:
                regions.append(_region(label+"…"+page,(y,edge-200,y+15,edge)))
            line.append(label+"…"+page)
        paragraphs.append(" ".join(line))
    return regions, paragraphs


def _stop(document, node):
    paragraph = document.properties[node.get("paraPrIDRef")]
    ref = paragraph.get("tabPrIDRef")
    tab = next(t for t in document.header.iter(HH+"tabPr") if t.get("id")==ref)
    item = next(tab.iter(HH+"tabItem"))
    assert item.get("type") == "RIGHT" and item.get("leader") == "DOT"
    return int(item.get("pos"))


def test_native_three_column_index_reopens_in_source_order_with_fitted_tabs(tmp_path):
    from yeone_ocr.pdf_reflow import _text_width
    from yeone_ocr.pdf_sheets import THREE_GAP
    regions, lines = _dense_inputs()
    path = tmp_path / "fresh.hwpx"
    with HwpxDocument.new() as f:
        for t in [*lines,"본문"]:
            f.add_paragraph(t)
        f.save_to_path(path)
    doc = Document(path)
    selected = doc.paragraphs[-len(lines)-1:-1]
    groups = reading_list_groups(regions,selected)
    assert len(groups)==16 and groups[0] == ("색인 제목","Subject Index")
    assert groups[1] == ("색인 항목","Alpha 0\t1")
    assert groups[6] == ("가운데 색인 항목","Blpha 0\t11")
    assert groups[11] == ("오른쪽 색인 항목","Clpha 0\t21")
    expected = (_text_width(doc,selected)-2*THREE_GAP)//3 - 350
    out = tmp_path / "out.hwpx"
    doc.apply([plan(doc,selected,"index",groups)],out)
    saved = Document(out)
    nodes = [node for _,node in saved.archive.locations[-17:]]
    assert not list(nodes[0].iter(HP+"colPr"))
    control = next(nodes[1].iter(HP+"colPr"))
    assert control.get("colCount") == "3" and int(control.get("sameGap")) == THREE_GAP
    assert [i for i,p in enumerate(nodes) if p.get("columnBreak")=="1"] == [6,11]
    assert next(nodes[-1].iter(HP+"colPr")).get("colCount") == "1"
    assert {_stop(saved,n) for n in nodes[1:-1]} == {expected}
    assert all(len(list(n.iter(HP+"tab")))==1 for n in nodes[1:-1])
    text = [p.text for p in saved.paragraphs[-16:-1]]
    assert [t.split("\t")[1] for t in text] == [str(col*10+i) for col in range(3) for i in range(1,6)]
    assert "\n" in text[7] and text[7].replace("\n"," ") == groups[8][1]
    char_ref = saved.styles[saved.paragraphs[-2].style].get("charPrIDRef")
    style = next(p for p in saved.header.iter(HH+"charPr") if p.get("id")==char_ref)
    assert int(style.get("height")) <= 950
    assert saved.paragraphs[-1].text == "본문"


def test_adjacent_two_three_two_blocks_keep_distinct_stops_and_restore_original(tmp_path):
    from yeone_ocr.source_lists import _columns
    path = tmp_path / "mixed.hwpx"
    with HwpxDocument.new() as f:
        for text in ["앞","A","B","C","뒤"]:
            f.add_paragraph(text)
        f.save_to_path(path)
    doc = Document(path)
    _columns(doc.archive.locations[-5][1],2,777)
    profile = SimpleNamespace(body_tenths=95,small_tenths=90,heading_tenths=110,
                              line_percent=130,bold_names=False)
    plans = []
    for p, count in zip(doc.paragraphs[-4:-1], (2,3,2)):
        labels = [("색인 항목","甲\t1")]
        if count==3:
            labels.append(("가운데 색인 항목","乙\t2"))
        labels.append(("오른쪽 색인 항목","丙\t3"))
        plans.append(plan(doc,(p,),"index",labels,profile=profile))
    out = tmp_path / "edited.hwpx"
    doc.apply(plans,out)
    fresh = Document(out)
    nodes = [n for _,n in fresh.archive.locations[-8:]]
    assert [(i,c.get("colCount")) for i,p in enumerate(nodes) for c in p.iter(HP+"colPr")] == [
        (0,"2"),(2,"3"),(5,"2"),(7,"2")]
    assert next(nodes[7].iter(HP+"colPr")).get("sameGap") == "777"
    assert _stop(fresh,nodes[0]) == _stop(fresh,nodes[5]) > _stop(fresh,nodes[2])
    assert [i for i,p in enumerate(nodes) if p.get("columnBreak")=="1"] == [1,3,4,6]


def test_unequal_printed_columns_keep_single_column_reading_order():
    regions, lines = _dense_inputs(edges=(280,470,865))
    groups = reading_list_groups(regions,_selected(*lines))
    assert [role for role,_ in groups] == ["색인 제목"]+["색인 한 단"]*15
    assert groups[6][1] == "Blpha 0\t11"


def test_narrow_output_page_keeps_editable_full_width_entries(tmp_path, monkeypatch):
    import yeone_ocr.pdf_sheets as sheets
    path = tmp_path / "narrow.hwpx"
    with HwpxDocument.new() as f:
        f.add_paragraph("목록")
        f.save_to_path(path)
    doc = Document(path)
    monkeypatch.setattr(sheets,"_text_width",lambda *_:29000)
    regions, lines = _dense_inputs()
    groups = reading_list_groups(regions,_selected(*lines))
    edit = sheets.plan(doc,doc.paragraphs[-1:],"index",groups)
    assert all("_columns" not in r and "_three_columns" not in r for r in edit["edits"][0]["rows"])
    out = tmp_path / "single.hwpx"
    doc.apply([edit],out)
    fresh = Document(out)
    assert all("색인 한 단" in p.style for p in fresh.paragraphs[-15:])
    assert _stop(fresh,fresh.archive.locations[-1][1]) == 29000-350


def test_explicit_three_column_contents_title_is_not_an_index():
    regions, lines = _dense_inputs()
    lines[0] = "Table of Contents"
    regions[0] = _region(lines[0],(90,380,110,620))
    groups = reading_list_groups(regions,_selected(*lines))
    assert groups[0] == ("차례 제목", lines[0])
    assert groups[6][0] == "가운데 차례 항목"
    assert groups[11][0] == "오른쪽 차례 항목"
