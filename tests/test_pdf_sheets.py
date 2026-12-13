"""Round-trip native sheet formatting through the actual HWPX writer."""
from collections import Counter
import json
from types import SimpleNamespace

from hwpx import HwpxDocument
import pytest

from yeone_ocr.ai_document_edit import Document, HC, HH, HP
from yeone_ocr.pdf_sheets import GAP, plan, resolve
from yeone_ocr.source_lists import _columns


def _source(tmp_path, *texts):
    source = tmp_path / "source.hwpx"
    with HwpxDocument.new() as f:
        for text in ("앞 문단", *texts, "뒤 문단"):
            f.add_paragraph(text)
        f.save_to_path(source)
    doc = Document(source)
    return doc, doc.paragraphs[-len(texts)-1:-1]


def _reopen(tmp_path, doc, selected, kind, groups, **options):
    output = tmp_path / "result.hwpx"
    doc.apply([plan(doc, selected, kind, groups, **options)], output)
    fresh = Document(output)
    start = selected[0].id - 1
    assert fresh.paragraphs[start-1].text == "앞 문단"
    assert fresh.paragraphs[-1].text == "뒤 문단"
    ps = fresh.paragraphs[start:-1]
    nodes = [node for _,node in fresh.archive.locations[start:]]
    assert len(ps) == len(groups)
    return fresh, ps, nodes


def _size(doc, p):
    ref = doc.styles[p.style].get("charPrIDRef")
    return int(next(c for c in doc.header.iter(HH+"charPr") if c.get("id") == ref).get("height"))


def _cols(node):
    return [c.get("colCount") for c in node.iter(HP+"colPr")]


def _tab(doc, node):
    prop = doc.properties[node.get("paraPrIDRef")]
    ref = prop.get("tabPrIDRef")
    stop = next(t for t in doc.header.iter(HH+"tabPr") if t.get("id") == ref)
    items = list(stop.iter(HH+"tabItem"))
    assert all(item.get("leader") == "DOT" and item.get("type") == "RIGHT" for item in items)
    assert int(items[1].get("pos")) == 2*int(items[0].get("pos"))
    tabs = list(node.iter(HP+"tab"))
    assert len(tabs) == 1 and (tabs[0].get("type"), tabs[0].get("leader")) == ("2", "3")
    return int(items[0].get("pos"))


def test_contents_native_columns_read_down_then_across_and_restore_summary(tmp_path):
    words = [(x, 60+17*i, x+155, 71+17*i, t) for i, pair in enumerate([
        ("297.茅香花今附，白茅香花", "310.干苔新补(223)"),
        ("续注……(220)", "311.船底苔新补(223)"),
        ("298.零陵香今附(220)", "312.地笋新补(223)"),
    ]) for x, t in zip((34,211), pair)]
    page = SimpleNamespace(rect=SimpleNamespace(width=420), get_text=lambda kind: words)
    doc, selected = _source(tmp_path, "『本草』草部卷第九",
                            "297.茅香花今附, 白茅香花 310.干苔新補 (223)",
                            "續注……(220) 311.船底苔新補 (223)",
                            "298.零陵香今附(220) 312.地筍新補(223)",
                            "右草部合七十种.")
    groups = resolve("contents", page, selected, False)
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"contents",groups)
    assert [p.text for p in ps] == [
        "『本草』草部卷第九", "297. 茅香花 今附,\n白茅香花續注\t(220)", "298. 零陵香 今附\t(220)",
        "310. 干苔 新補\t(223)", "311. 船底苔 新補\t(223)", "312. 地筍 新補\t(223)", "右草部合七十种.",
    ]
    assert [i for i,p in enumerate(nodes) if p.get("columnBreak") == "1"] == [3]
    assert [_cols(p) for p in nodes] == [[], ["2"], [], [], [], [], ["1"], []]
    assert int(next(nodes[1].iter(HP+"colPr")).get("sameGap")) == GAP
    assert ps[0].alignment == "CENTER"
    assert [_size(fresh, ps[i]) for i in (0,1,-1)] == [1400,1150,1000]
    assert len({_tab(fresh,node) for node in nodes[1:6]}) == 1
    style = fresh.properties[nodes[1].get("paraPrIDRef")]
    assert {m.get("value") for m in style.iter(HC+"intent")} == {"-1150"}


def test_index_geometry_repeated_folios_and_restored_prior_columns(tmp_path):
    doc, selected = _source(tmp_path, "藥名索引", "一畫 二畫", "甲…205 乙…207", "丙…207 丁…301")
    _columns(doc.archive.locations[selected[0].id-2][1], 3, 750)
    readings = tmp_path / "book_YeonE_OCR" / "작업자료" / "readings"
    readings.mkdir(parents=True)
    regions = []
    for row, pair in enumerate([("一畫", "二畫"), ("205", "207"), ("207", "301")]):
        for x, text in zip((400,800),pair):
            y = 100+row*30
            regions.append({"bbox":[y,x,y+20,x+40],"paragraphs":[{"columns":[{"text":text}]}]})
    data = {"file":"book.pdf","pdf_page":1,"merged":{"regions":regions}}
    (readings / "p001.json").write_text(json.dumps(data), encoding="utf8")
    page = SimpleNamespace(parent=SimpleNamespace(name=str(tmp_path / "book.pdf")), number=0)
    groups = resolve("index",page,selected,False)
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"index",groups)
    assert [p.text for p in ps] == ["藥名索引","一畫","甲\t205","丙\t207","二畫","乙\t207","丁\t301"]
    assert [_size(fresh,p) for p in ps] == [1500,1500,1200,1200,1500,1200,1200]
    assert [_cols(p) for p in nodes] == [[], ["2"], [], [], [], [], [], ["3"]]
    assert next(nodes[-1].iter(HP+"colPr")).get("sameGap") == "750"
    assert nodes[4].get("columnBreak") == "1"
    assert _tab(fresh,nodes[2]) == _tab(fresh,nodes[6])
    assert Counter("".join("".join(p.text.split()) for p in selected).replace("…","")) == Counter(
        "".join("".join(p.text.split()) for p in ps))


def test_multiline_herb_stays_one_editable_paragraph_with_hanging_indent(tmp_path):
    long_note = "山茱萸平,治風氣. " + "繁字長注" * 12
    doc, selected = _source(tmp_path,"頭面風"+long_note,"人蔘微溫")
    profile = SimpleNamespace(body_tenths=109, small_tenths=95, heading_tenths=132,
                              line_percent=153, bold_names=True)
    groups = [("분류 표제","頭面風"), ("약재 항목",long_note), ("오른쪽 약재 항목","人蔘微溫")]
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"columns",groups,profile=profile)
    assert [p.text for p in ps] == ["頭面風", "山茱萸 平, 治風氣. " + "繁字長注"*12, "人蔘 微溫"]
    assert ps[1].editable and ps[1].alignment == "LEFT"
    assert not list(nodes[1].iter(HP+"lineBreak"))
    assert nodes[0].get("pageBreak") == nodes[2].get("columnBreak") == "1"
    assert [_cols(p) for p in nodes] == [["2"], [], [], ["1"]]
    prop = fresh.properties[nodes[1].get("paraPrIDRef")]
    assert {m.get("value") for m in prop.iter(HC+"intent")} == {"-2180"}
    assert {m.get("value") for m in prop.iter(HH+"lineSpacing")} == {"153"}
    assert [_size(fresh,p) for p in ps] == [1320,1090,1090]
    assert next(nodes[1].iter(HP+"t")).text == "山茱萸"
    assert prop.find(HH+"breakSetting").get("keepLines") == "1"


def test_two_independent_blocks_preserve_full_width_rows_and_tab_width(tmp_path):
    groups = [
        ("차례 항목","1. 甲\t(1)"), ("오른쪽 차례 항목","2. 乙\t(2)"),
        ("차례 한 단","前言\t(3)"), ("차례 제목","卷第二"),
        ("차례 항목","3. 丙\t(4)"), ("오른쪽 차례 항목","4. 丁\t(5)"),
    ]
    doc, selected = _source(tmp_path, *(text for _, text in groups))
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"contents",groups)
    assert [_cols(p) for p in nodes] == [["2"], [], ["1"], [], ["2"], [], ["1"]]
    assert [i for i,p in enumerate(nodes) if p.get("columnBreak") == "1"] == [1,5]
    assert [p.text for p in ps] == [text for _,text in groups]
    assert _tab(fresh,nodes[2]) > _tab(fresh,nodes[0]) == _tab(fresh,nodes[4])


def test_reject_right_column_without_left(tmp_path):
    doc, selected = _source(tmp_path,"藥名")
    with pytest.raises(ValueError, match="첫 단"):
        plan(doc,selected,"columns",[("오른쪽 약재 항목","藥名")])


def test_conservative_mode_keeps_original_punctuation_and_disables_name_splitting(tmp_path):
    groups = [("약재 항목","玉泉平,治風.方見205"), ("오른쪽 약재 항목","人蔘微溫,方見208")]
    doc, selected = _source(tmp_path, *(text for _, text in groups))
    profile = SimpleNamespace(body_tenths=95, small_tenths=85, heading_tenths=115,
                              line_percent=130, bold_names=True)
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"columns",groups,
                              profile=profile,original_text=True,source_typography=False)
    assert [p.text for p in ps] == [text for _,text in groups]
    assert [_size(fresh,p) for p in ps] == [1150,1150]
    assert all(len(list(node.iter(HP+"t"))) == 1 for node in nodes[:2])
    assert nodes[1].get("columnBreak") == "1"


def test_folio_on_wrapped_row_keeps_a_real_dotted_tab_in_either_column(tmp_path):
    pairs = [
        ("132.黑芝本经(132)", "152.独活本经，羌活续注"),
        ("133.紫芝本经(132)", "(146)"),
        ("134.赤箭本经，别名续注", "153.升麻本经(147)"),
        ("(133)", "154.柴胡本经(148)"),
    ]
    words = [(x,60+17*i,x+155,71+17*i,t) for i,pair in enumerate(pairs)
             for x,t in zip((34,211),pair)]
    page = SimpleNamespace(rect=SimpleNamespace(width=420), get_text=lambda kind: words)
    doc, selected = _source(tmp_path, "132.黑芝本經(132) 152.獨活本經, 羌活續注",
                            "133.紫芝本經(132) (146)",
                            "134.赤箭本經, 別名續注 153.升麻本經(147)",
                            "(133) 154.柴胡本經(148)")
    groups = resolve("contents",page,selected,False)
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"contents",groups)
    assert len(ps) == 6
    assert ps[2].text == "134. 赤箭 本經, 別名續注\t(133)"
    assert ps[3].text == "152. 獨活 本經, 羌活續注\t(146)"
    assert nodes[3].get("columnBreak") == "1"
    assert _tab(fresh,nodes[2]) == _tab(fresh,nodes[3])


def test_keep_long_folio_with_phrase_and_separate_next_sheet(tmp_path):
    text = "327. 烏頭 本經, 烏喙·射罔·土附子續注\t(231)"
    groups = [("차례 항목", "314. 大黃 本經\t(225)"), ("오른쪽 차례 항목", text)]
    doc, selected = _source(tmp_path, *(t for _, t in groups))
    fresh, ps, nodes = _reopen(tmp_path,doc,selected,"contents",groups)
    assert len(list(nodes[1].iter(HP+"lineBreak"))) == 1
    assert "土附子續注\t(231)" in ps[1].text
    assert next(nodes[0].iter(HP+"colLine")).get("type") == "SOLID"
    doc, selected = _source(tmp_path, "露蜂房…689蠡實…242")
    groups = [("색인 항목","露蜂房\t689"),("오른쪽 색인 항목","蠡實\t242")]
    _, _, nodes = _reopen(tmp_path,doc,selected,"index",groups)
    assert nodes[2].get("pageBreak") == "1"


def test_appendix_single_column_uses_one_folio_tab():
    from yeone_ocr.pdf_sheets import _contents_blocks
    assert _contents_blocks([("차례 한 단", "1. 研究資料\t\t\t(535)")]) == [
        ("차례 한 단", "1. 研究資料\t(535)")]
