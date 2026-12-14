"""Native HWPX appearance, shared preview and local re-typesetting on resume."""
from types import SimpleNamespace
from unittest.mock import patch

from test_publication import Mock, draft, source
from test_publication_progress import export, result
from yeone_ocr.ai_document_edit import Document, HH, HC, HP
from yeone_ocr.automatic_output import layout_report
from yeone_ocr.document_format import SCRIPTS, clean
from yeone_ocr.hwpx_writer import HWPUNIT_PER_MM
from yeone_ocr.publication import _row_plan
from yeone_ocr.publication_design import Design
from yeone_ocr.publication_styles import Appearance, Styles
from yeone_ocr.state import Work
from yeone_ocr.verify import check_hwpx_file


def _character(doc, ref):
    return doc.header.find(f".//{HH}charPr[@id='{ref}']")


def _faces(doc, char):
    result = {}
    for table in doc.header.iter(HH+"fontface"):
        script = table.get("lang").lower()
        ref = char.find(HH+"fontRef").get(script)
        assert int(table.get("fontCnt")) == len(table.findall(HH+"font"))
        font = table.find(f"{HH}font[@id='{ref}']")
        assert font.get("isEmbedded") == "0"
        result[script] = font.get("face")
    return result


def _paragraph(doc, role):
    p = next(p for p in doc.paragraphs if p.style == "출판 "+role)
    node = doc.archive.locations[p.id-1][1]
    style = doc.styles[p.style]
    assert style.get("paraPrIDRef") == node.get("paraPrIDRef")
    runs = [run for run in node.findall(HP+"run") if run.find(HP+"t") is not None]
    assert runs and all(run.get("charPrIDRef") == style.get("charPrIDRef") for run in runs)
    return doc.properties[node.get("paraPrIDRef")], _character(doc, style.get("charPrIDRef"))


def _margin(prop, key, value):
    margins = list(prop.iter(HC+key))
    assert margins
    for m in margins:
        factor = 2 if any(a.tag == HP+"default" for a in m.iterancestors()) else 1
        assert int(m.get("value")) == factor*value


def test_export_and_resume_apply_new_fonts_without_new_ai_request(tmp_path):
    records, args = source(tmp_path)
    work = Work(args.pdf, str(tmp_path/"작업자료"))
    args.hwpx_layout_ai, args.hwpx_layout_pages = "chatgpt", "2"
    args.hwpx_body_pt, args.hwpx_line_percent = 12.5, 170
    fonts = dict(hangul="KoPubWorld바탕체 Medium", hanja="Source Han Serif TC Medium",
                 latin="Times New Roman", other="Times New Roman", japanese="일본어 글꼴",
                 symbol="기호 <A&B>", user="사용자 글꼴")
    client = Mock()
    with patch("yeone_ocr.subscriptions.client", return_value=client):
        assert export(work, records, args)
        args.hwpx_resume = True
        args.hwpx_document_format = clean(dict(**fonts, tracking=-2, ratio=98, align="JUSTIFY",
            indent=1.5, before=1.2, after=0, chapter_bold=False, chapter_align="RIGHT",
            heading_hangul="함초롬돋움", heading_hanja="제목용 한자", chapter_pt=21.5,
            paper="B5", margin_left=20.5, margin_bottom=13))
        assert export(work, records, args)
    assert len(client.calls)==1
    report = result(work)
    assert report["resumed"]==2 and report["design_source"]=="cached"
    assert report["publication"]["fonts"]==fonts
    guide = layout_report("결과", report)
    assert "KoPubWorld바탕체 Medium" in guide and "기호 &lt;A&amp;B&gt;" in guide
    assert "첫 줄 1.5자" in guide and "장 제목 21.5pt" in guide
    path = work.out_dir/"결과.hwpx"
    assert not check_hwpx_file(str(path))
    doc = Document(path)
    prop, char = _paragraph(doc, "본문")
    assert _faces(doc,char)==fonts
    assert char.get("height")=="1250"
    assert set(char.find(HH+"spacing").attrib.values())=={"-2"}
    assert set(char.find(HH+"ratio").attrib.values())=={"98"}
    assert prop.find(HH+"align").get("horizontal")=="JUSTIFY"
    assert prop.find(".//"+HH+"lineSpacing").get("value")=="170"
    _margin(prop,"intent",1875)
    _margin(prop,"prev",120)
    _margin(prop,"next",0)
    prop, char = _paragraph(doc, "장제목")
    assert prop.find(HH+"align").get("horizontal")=="RIGHT"
    assert char.get("height")=="2150" and char.find(HH+"bold") is None
    assert _faces(doc,char)==dict(fonts,hangul="함초롬돋움",hanja="제목용 한자")
    section = doc.archive.roots[doc.paragraphs[0].section]
    paper = section.find(".//"+HP+"pagePr")
    assert [int(paper.get(k)) for k in ("width","height")]==[round(mm*HWPUNIT_PER_MM) for mm in (176,250)]
    margins = paper.find(HP+"margin")
    for side, mm in dict(left=20.5,right=25,top=22,bottom=13,header=15,footer=15).items():
        assert int(margins.get(side))==round(mm*HWPUNIT_PER_MM)


def test_each_group_writes_the_preview_to_kept_text_and_title_styles(tmp_path):
    path, _, _, _ = draft(tmp_path)
    doc = Document(path)
    mapping = {"title":["책 제목"], "chapter":["권제목","장제목","차례 제목","부록 제목"],
               "section":["분류","부록 소제목"], "item":["항목","약재명"], "note":["소문","주석"],
               "summary":["중앙 개요","약성 개요"], "toc":["차례 항목","서목 항목","색인 항목"],
               "caption":["그림 설명"], "quote":["인용"]}
    overrides = dict(paper="A5", tracking=0, indent=0)
    groups = []
    for i,(group,roles) in enumerate(mapping.items()):
        settings = dict(pt=9+i, line=130+i, before=i+.5, after=i, align="RIGHT", bold=bool(i%2))
        overrides.update({group+"_"+k:v for k,v in settings.items()})
        groups.extend((role, "李曰：注解" if role=="인용" else role+" 예시") for role in roles)
    preview = Appearance(11.5,165,overrides)
    styles = Styles(doc, SimpleNamespace(hwpx_document_format=clean(overrides)), Design())
    plan = _row_plan(styles,doc.paragraphs[1:],groups,True,True,False)
    output = tmp_path/"스타일.hwpx"
    doc.apply([plan],output)
    assert not check_hwpx_file(str(output))
    doc = Document(output)
    for i,roles in enumerate(mapping.values()):
        for role in roles:
            prop, char = _paragraph(doc, role)
            assert preview.metrics(role)==((9+i)*100,130+i,50+i*100,i*100)
            assert int(char.get("height"))==(9+i)*100
            assert (char.find(HH+"bold") is not None)==bool(i%2)==preview.bold(role)
            assert prop.find(HH+"align").get("horizontal")==preview.align(role)=="RIGHT"
            assert prop.find(".//"+HH+"lineSpacing").get("value")==str(130+i)
            _margin(prop,"prev",50+100*i)
            _margin(prop,"next",100*i)
            assert all(char.find(HH+"spacing").get(lang)=="0" for lang in SCRIPTS)
    prop, _ = _paragraph(doc,"차례 항목")
    tab = doc.header.find(f".//{HH}tabPr[@id='{prop.get('tabPrIDRef')}']")
    width = round(148*HWPUNIT_PER_MM)-2*round(25*HWPUNIT_PER_MM)
    assert int(tab.find(".//"+HH+"tabItem").get("pos"))==(width-1800)//2-350
    assert styles.metrics("발행처")[2] < 23300
    assert styles.metrics("발행처")==preview.metrics("발행처")


def test_inline_author_emphasis_and_review_marks_keep_script_fonts(tmp_path):
    from test_reading_marks import _runs, _save, _source

    text = "本草曰：香草甘平."
    doc = _source(tmp_path,text,[(1,2,"blue"),(4,5,"green")])
    styles = Styles(doc, SimpleNamespace(hwpx_document_format={"hanja":"서체 甲", "tracking":-3}), Design())
    plan = _row_plan(styles,doc.paragraphs[-2:-1],[("본문",text)],False,True,False)
    out = _save(tmp_path,doc,plan)
    runs = _runs(out, out.paragraphs[-2])
    assert [c for c, _, mark in runs if mark]==[text[1], text[4]]
    assert runs[0][1].find(HH+"bold") is not None
    for _, char, _ in runs:
        assert _faces(out,char)["hanja"]=="서체 甲"
        assert char.find(HH+"spacing").get("hanja")=="-3"


def test_specialized_three_columns_preserve_stops_and_apply_toc_overrides(tmp_path):
    from yeone_ocr.pdf_sheets import plan

    path, _, _, _ = draft(tmp_path)
    doc = Document(path)
    options = dict(toc_pt=9, toc_after=1, toc_line=125, toc_bold=False, hanja="한자 글꼴")
    styles = Styles(doc, SimpleNamespace(hwpx_document_format=options), Design())
    rows = [("차례 항목","1. 人蔘 本經\t1"), ("가운데 차례 항목","2. 天麻 本經\t2"),
            ("오른쪽 차례 항목","3. 山藥 本經\t3")]
    edit = plan(doc,doc.paragraphs[-1:],"contents",rows)
    styles.apply_specialized(edit["edits"][0]["rows"],rows)
    output = tmp_path/"세 단.hwpx"
    doc.apply([edit],output)
    doc = Document(output)
    assert not check_hwpx_file(str(output))
    nodes = [node for _,node in doc.archive.locations[-3:]]
    assert next(nodes[0].iter(HP+"colPr")).get("colCount")=="3"
    for node in nodes:
        prop = doc.properties[node.get("paraPrIDRef")]
        assert prop.find(".//"+HH+"lineSpacing").get("value")=="125"
        assert int(prop.get("tabPrIDRef")) > 0
        _margin(prop, "next", 100)
        for run in node.iter(HP+"run"):
            if run.find(HP+"t") is not None:
                char = _character(doc, run.get("charPrIDRef"))
                assert _faces(doc,char)["hanja"]=="한자 글꼴"
                assert char.get("height")=="900" and char.find(HH+"bold") is None


def test_small_page_is_set_before_measuring_cover_figure_and_table(tmp_path):
    from test_publication_art import _book, _text
    from yeone_ocr.blocks import Block
    from yeone_ocr.hwpx_builder import build_hwpx
    from yeone_ocr.publication_art import cover_blocks

    args, source_pages = _book(tmp_path)
    blocks, _ = cover_blocks([_text(1)],args,source_pages,tmp_path)
    blocks.extend([Block("image",path=blocks[0].path,ratio=1.4,frac_w=1),
                   Block("table",rows=[["甲","乙"]])])
    path = tmp_path/"소형.hwpx"
    build_hwpx(blocks,str(path),preset="basic",edited=True,document_format={"paper":"A5"})
    doc = Document(path)
    section = doc.archive.roots[doc.paragraphs[0].section]
    assert len(list(section.iter(HP+"pic")))==2
    assert not check_hwpx_file(str(path))
    for kind in ("pic","tbl"):
        for obj in section.iter(HP+kind):
            size = obj.find(HP+"sz")
            assert 0<int(size.get("width"))<=round(98*HWPUNIT_PER_MM)
            assert 0<int(size.get("height"))<=round(138*HWPUNIT_PER_MM)
