"""Paragraphs, headings and list entries measured on a drawn page (no model, no engine)."""
import copy

from PIL import Image, ImageDraw
import pytest

from yeone_ocr import page_structure as ps
from yeone_ocr.publication_structure import _cut, groups_of

EM = 24


def page(rows, *, width=1000, height=1400, left=100, pitch=48):
    """rows: (indent in glyphs, printed text, gap before in lines); a glyph is a filled square."""
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    y = 100
    for indent, text, gap in rows:
        y += round(pitch * gap)
        for k, char in enumerate(text):
            if char == " ":
                continue
            x = left + round((indent + k) * EM)
            if char in ".…":
                draw.rectangle((x + 9, y + 18, x + 12, y + 21), fill=0)
            else:
                draw.rectangle((x + 2, y + 1, x + EM - 3, y + EM - 2), outline=0, width=3)
                draw.line((x + 4, y + 12, x + EM - 5, y + 12), fill=0, width=3)
    return image


def record(texts, number=1, mode="horizontal_zh"):
    return {"pdf_page": number, "mode": mode, "merged": {"regions": [
        {"id": f"r{i}", "kind": "본문", "bbox": [0, 0, 1000, 1000], "title_text": "", "title_level": 0, "table_rows": [],
         "paragraphs": [{"columns": [{"text": t}], "continues_from_previous": False}]} for i, t in enumerate(texts)], "uncertain": []}}


LINE = "人參味甘微寒主補五臟安精神定魂魄止驚悸除邪氣明目"


def test_indented_lines_open_paragraphs_and_wrapped_lines_join():
    rows = [(2, LINE[:-2], 1), (0, LINE, 1), (0, LINE[:9] + ".", 1), (2, LINE[:-2], 1), (0, LINE, 1), (0, LINE[:7] + ".", 1)]
    texts = [r[1] for r in rows]
    lines = ps.measure(page(rows), texts, "horizontal")
    kind, columns, groups = ps.plan({1: lines})[1]
    assert kind == "본문" and columns == 1
    assert [g.text for g in groups] == ["".join(texts[:3]), "".join(texts[3:])]


def read(rows, **kw):
    source = record([r[1] for r in rows], **kw)
    source["local_first"] = {"ai_page": {"used": True}}
    for k, region in enumerate(source["merged"]["regions"]):
        region["id"] = f"local-line-{k}"
    return source


def text_of(source, name=None):
    return "".join(c["text"] for r in source["merged"]["regions"] if name in (None, r["id"])
                   for p in r["paragraphs"] for c in p["columns"])


def test_no_letter_is_lost_and_marks_stay_on_their_letters():
    rows = [(2, LINE[:-2], 1), (0, LINE, 1), (0, LINE[:9] + ".", 1), (2, LINE[:-2], 1), (0, LINE[:7] + ".", 1)]
    source = read(rows)
    source["local_grades"] = [{"region_id": "local-line-1", "para": 0, "start": 3, "end": 5, "grade": "red"}]
    before = "".join(r[1] for r in rows)
    assert ps.structure_records([source], lambda _n: page(rows)) == {1: "본문"}
    assert text_of(source) == before
    assert sum(n[3] for n in source["_page_structure"]["groups"]) == ps.letters(before)
    mark = source["local_grades"][0]
    assert text_of(source, mark["region_id"])[mark["start"]:mark["end"]] == LINE[3:5]


def test_marks_of_a_contents_page_stay_on_label_and_page_number():
    label = "人參黃芪"
    rows = [(0, f"{label} .................. ({n})", 1) for n in range(11, 19)]
    source = read(rows)
    text = rows[2][1]
    source["local_grades"] = [{"region_id": "local-line-2", "para": 0, "start": 1, "end": 2, "grade": "red"},
                              {"region_id": "local-line-2", "para": 0, "start": text.index("13"), "end": text.index("13") + 2, "grade": "red"}]
    kind = next(iter(ps.structure_records([source], lambda _n: page(rows)).values()))
    assert kind != "본문"
    assert [text_of(source, g["region_id"])[g["start"]:g["end"]] for g in source["local_grades"]] == ["參", "13"]


def _lines(texts):
    return [ps.Line(t, i, x0=0, x1=len(t), y0=1.6 * i, y1=1.6 * i + 1, placed=True) for i, t in enumerate(texts)]


def test_only_a_page_number_at_the_edge_is_a_running_head():
    body = [LINE] * 4
    pages = {n: _lines([f"本草綱目 {n + 30}", *body, f"處方 {n}", *body]) for n in (1, 2, 3)}
    for _kind, _columns, groups in ps.plan(pages).values():
        assert [g.text for g in groups if g.role == "쪽머리"] == [groups[0].text] and "本草綱目" in groups[0].text
        assert "處方" in "".join(g.text for g in groups if g.role != "쪽머리")


def test_drugs_set_apart_by_spaces_stay_apart_at_the_end_of_a_line():
    words = {"薄荷": 2, "川芎": 3, "五味": 1}
    assert ps.join_lines(["連翹 麻黃 薄荷", "川芎 當歸 白芍"], words) == "連翹 麻黃 薄荷 川芎 當歸 白芍"
    assert ps.join_lines(["連翹 麻黃 五味", "子 當歸"], words) == "連翹 麻黃 五味子 當歸"


def test_a_page_that_only_goes_on_joins_the_paragraph_before():
    from types import SimpleNamespace as NS
    from yeone_ocr.publication_structure import join_pages
    row = lambda text, joins=False: dict(pieces=[dict(id=0, text=text)], page_break="flow", _role="계속" if joins else "본문", _flow=1, _joins=joins)
    plans = [(4, dict(edits=[dict(start=1, end=2, rows=[row("制爲袞冕")])]))]
    doc = NS(paragraphs=[NS(section="s0")] * 3)
    rows = [row("舟車晝野", True)]
    assert join_pages(doc, plans, [NS(id=3, section="s0")], rows) and not rows
    assert plans[0][1]["edits"][0]["end"] == 3 and plans[0][1]["edits"][0]["rows"][0]["pieces"][0]["text"] == "制爲袞冕舟車晝野"


def test_unreadable_picture_leaves_the_record_alone():
    source = read([(0, LINE, 1)] * 5)
    kept = copy.deepcopy(source)
    def broken(_n):
        raise OSError("쪽 그림 없음")
    assert ps.structure_records([source], broken) == {} and source == kept


def test_contents_entries_split_label_and_page():
    assert ps._entry("人參 ........ (12)") == ("人參", "(12)")
    assert ps.is_entry("黃芪(黃芪) …… (34)") and not ps.is_entry(LINE)


@pytest.mark.parametrize("texts,joined", [
    (["味甘,", "微寒"], "味甘, 微寒"), (["五味", "子湯"], "五味子湯"), (["Panax", "ginseng"], "Panax ginseng"),
    (["사용하는", "것이다."], "사용하는 것이다."), (["채취하여 말린", "다."], "채취하여 말린다."),
    (["기울여야 한", "다."], "기울여야 한다.")])
def test_lines_join_with_the_space_the_language_wants(texts, joined):
    assert ps.join_lines(texts) == joined


def test_document_spelling_is_cut_at_the_measured_paragraphs():
    assert _cut(["甲乙丙.丁戊"], [3, 2]) == ["甲乙丙.", "丁戊"]
    with pytest.raises(ValueError):
        _cut(["甲乙"], [3])


def test_groups_follow_a_record_whose_paragraphs_were_merged():
    class P:
        def __init__(self, text): self.text = text
    source = {"_page_structure": {"groups": [["소제목", 1, False, 2], ["본문", 1, False, 3]]}}
    assert [g[3] for g in groups_of(source, [P("人參『甘微寒』")])] == ["人參", "『甘微寒』"]


def test_page_true_layout_uses_the_standard_forms_and_marks():
    from yeone_ocr import cli
    args = cli.build_parser().parse_args(["build", "x.pdf", "--layout", "source"])
    assert cli._source_spelling(args)(["甘；寒", "眞僞；為"]) == ["甘; 寒", "眞僞; 爲"]
    args.no_normalize = True
    assert cli._source_spelling(args) is None


@pytest.mark.parametrize("first, second, whole", [
    ('이시진(李時珍)이 말하기를', '"귀주성에서 난다."', '이시진(李時珍)이 말하기를 "귀주성에서 난다."'),
    ("소추춘(小皺蝽)이", "섞여 있는데", "소추춘(小皺蝽)이 섞여 있는데"),
    ("구향충(九香蟲)이", "라고 한다.", "구향충(九香蟲)이라고 한다."),
    ("산지(産地)에", "서 난다.", "산지(産地)에서 난다."),
    ("인삼(人蔘)과", "정을 거쳐", "인삼(人蔘)과정을 거쳐"),
    ("허(虛)를 위", "하여 쓴다", "허(虛)를 위하여 쓴다"),
    ("잎의 가장", "자리에", "잎의 가장자리에"),
])
def test_korean_lines_keep_the_space_after_a_particle(first, second, whole):
    assert ps.join_lines([first, second], {"있는데", "위", "하여", "과정을"}) == whole
