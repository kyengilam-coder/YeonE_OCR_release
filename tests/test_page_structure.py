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
    assert ps._entry("人參 ........ (12)") == ("人參", "12")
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


def test_a_chapter_set_like_the_text_stands_alone():
    from yeone_ocr.page_structure import Line, plan
    prose = "물은 낮은 곳으로 흐르고 바람은 골짜기를 지나며 나무를 흔든다 옛사람은"
    def page(*texts, wide=30.0):
        return [Line(t, k, 0.0, wide if len(t) > 20 else len(t) * 0.8, k * 1.6, k * 1.6 + 1, placed=True) for k, t in enumerate(texts)]
    for texts in (("卷之一 山水", "第一篇 東春短", prose, prose, prose, prose + "."), ("第一卷 산과 물", "第一章 바람", prose, "짧다.")):
        kind, _columns, groups = plan({1: page(*texts)})[1]
        assert kind == "본문" and [g.text for g in groups[:2]] == list(texts[:2]) and all(g.role == "장제목" for g in groups[:2])
    kind, _columns, groups = plan({1: page(prose, "第三章 산에", prose, prose, prose + ".")})[1]
    assert not any(g.role == "장제목" for g in groups)                      # in the middle of a sentence


def test_a_short_contents_page_is_contents():
    from yeone_ocr.page_structure import Line, plan
    texts = "차례", "제1장 산····1", "제2장 물  9"
    assert plan({1: [Line(t, k, 0.0, 9.0, k * 1.6, k * 1.6 + 1, placed=True) for k, t in enumerate(texts)]})[1][0] == "차례"
    for title in "목차", "목 차", "찾아보기", "人名索引":
        texts = title, "강활 12", "당귀 7", "마황 103", "백출 88", "산약 5"
        lines = [Line(t, k, 0.0, 9.0, k * 1.6, k * 1.6 + 1, placed=True) for k, t in enumerate(texts)]
        assert plan({1: lines})[1][0] == ("차례" if "목" in title else "색인")


def _printed(*texts):
    from yeone_ocr.page_structure import Line
    return [Line(t, k, 0.0, 30.0 if len(t) > 20 else len(t) * 0.8, k * 1.6, k * 1.6 + 1, placed=True) for k, t in enumerate(texts)]


def test_words_that_name_a_chapter_stay_in_the_text():
    from yeone_ocr.page_structure import plan
    prose = "물은 낮은 곳으로 흐르고 바람은 골짜기를 지나며 나무를 흔든다 옛사람은"
    for said in "3장 남짓한 종이를 접어", "제3장 에서 말한 바와 같이", "第三章所言甚明而後人不察", "卷上 所論與此同":
        groups = plan({1: _printed(prose, prose, prose + ".", said, prose, prose, prose + ".")})[1][2]
        assert not any(g.role == "장제목" for g in groups), said
    pages = plan({1: _printed(prose, prose, prose), 2: _printed("제3장 바람의 노래를 읽고 나서 그는 다시 산으로 들어갔고 물가에", prose, prose, prose + ".")})
    assert not any(g.role == "장제목" for g in pages[2][2])               # the sentence of the page before goes on
    text = "天地之間萬物之靈惟人爲貴故養生必順四時而適寒暑和喜怒而安居處"
    pages = plan({1: _printed(text, text, text, text), 2: _printed("第三章 養生", text, text, text, text)})
    assert pages[2][2][0].role == "장제목" and pages[2][2][0].text == "第三章 養生"          # a book without punctuation


def test_a_verse_without_a_clear_picture_is_left_line_by_line():
    from yeone_ocr.page_structure import Line, plan
    for texts in ("제1장 봄", "산에는 꽃이 피네", "꽃이 피네", "갈 봄 여름 없이", "꽃이 피네"), ("제1권 산과 물", "홍길동 지음", "서울출판사"):
        assert 1 not in plan({1: [Line(t, k) for k, t in enumerate(texts)]})


def test_an_index_goes_on_over_the_page_and_a_title_may_stand_below_the_book_name():
    from yeone_ocr.page_structure import plan
    names = "강활", "당귀", "마황", "백출", "산약", "생강", "석고"
    index = [f"{n} {k * 7 + 5}" for k, n in enumerate(names)]
    pages = plan({1: _printed("찾아보기", *index), 2: _printed(*index), 3: _printed("인구 120", "면적 300", "가구 45")})
    assert pages[1][0] == pages[2][0] == "색인" and (3 not in pages or pages[3][0] != "색인")
    assert plan({1: _printed("산과 물의 책", "차례", "제1장 산 1", "제2장 물 9", "제3장 바람 12")})[1][0] == "차례"


def columns_of(left, right, start):
    """A contents page in two columns whose lines were read one column after the other."""
    entry = lambda k, name: f"{start + k}. {name}…{10 + 2 * (start + k)}"
    names = [entry(k, n) for k, n in enumerate(left + right)]
    image = page([(0, t, 1) for t in names[:len(left)]], width=1400)
    beside = page([(0, t, 1) for t in names[len(left):]], width=700)
    image.paste(beside, (700, 0))
    return image, names


def test_a_contents_in_two_columns_keeps_each_entry_with_its_own_page():
    left, right = ["人參", "黃耆", "白朮", "甘草", "茯苓", "山藥"], ["當歸", "川芎", "芍藥", "地黃", "阿膠", "龍眼"]
    image, texts = columns_of(left, right, 1)
    source = read([(0, t, 1) for t in ["目次", *texts]])
    top = Image.new("L", (1400, 1500), 255)
    top.paste(page([(0, "目次", 1)], width=1400, height=190, left=640), (0, 0))
    top.paste(image, (0, 100))
    done = copy.deepcopy(source)
    ps.structure_records([done], lambda _n: top)
    rows = [text_of(done, r["id"]) for r in done["merged"]["regions"]]
    entries = [r for r in rows if "\t" in r]
    assert [e.split("\t")[-1].strip("()") for e in entries] == [str(10 + 2 * k) for k in range(1, 13)]
    assert all(name in entry for name, entry in zip(left + right, entries))


@pytest.mark.parametrize("first, second, whole", (
    ("지실을 배합하여", "지갈을 쓴다", "지실을 배합하여 지갈을 쓴다"),
    ("여러 처방에", "들어 있는 약", "여러 처방에 들어 있는 약"),
    ("약을 배합하여", "야 한다", "약을 배합하여야 한다"),
    ("앞의 말", "【약리】 뒤의 말", "앞의 말 【약리】 뒤의 말")))
def test_endings_that_surely_close_a_word_keep_their_space(first, second, whole):
    assert ps.join_lines([first, second]) == whole


def test_a_syllable_that_may_belong_to_the_ending_is_not_forced_apart():
    assert not ps._parted("이 처방에", "서는 뺀다") and not ps._parted("약을 배합하여", "야 한다") and not ps._parted("약이 있어", "서 좋다")


def test_page_numbers_that_go_back_are_counted():
    rows = lambda refs: [type("G", (), {"text": f"이름\t({n})"})() for n in refs]
    assert ps._falls(rows([3, 5, 8, 12])) == 0 and ps._falls(rows([3, 8, 5, 12, 9])) == 2


def test_an_index_with_slashes_and_letters_over_its_groups_is_an_index():
    names = ["Angelica", "Astragalus", "Atractylodes", "Bupleurum", "Cinnamomum", "Citrus", "Coptis", "Glycyrrhiza"]
    texts, k = ["찾아보기"], 0
    for head, count in (("〔 A 〕", 3), ("〔 B 〕", 1), ("〔 C 〕", 3), ("〔 G 〕", 1)):
        texts += [head] + [f"{n} / {20 + k + i}" for i, n in enumerate(names[k:k + count])]
        k += count
    source = read([(0, t, 1) for t in texts])
    ps.structure_records([source], lambda _n: page([(0, t, 1) for t in texts]))
    rows = [text_of(source, r["id"]) for r in source["merged"]["regions"]]
    assert [r.split("\t")[0].strip() for r in rows if "\t" in r] == names


def test_a_chapter_over_a_numbered_large_line_stands_alone():
    lines = [ps.Line(t, k) for k, t in enumerate(["第三篇 補氣論", "一, 人參", "① 味甘微寒", *[LINE] * 6])]
    for line in lines[:2]:
        line.size = 1.4
    assert ps.titled(lines, True) == {id(lines[0]): "장제목"}
    image = page([(0, "第三篇 補氣生血論", 1), (0, "① " + LINE[:-2], 1), *[(0, LINE, 1)] * 6])
    done = ps.plan({1: ps.measure(image, ["第三篇 補氣生血論", "① " + LINE[:-2], *[LINE] * 6], "horizontal")})[1][2]
    assert done[0].role == "장제목" and done[0].text == "第三篇 補氣生血論"


def test_a_sentence_over_the_page_does_not_hide_a_chapter_before_a_new_item():
    texts = ["제3장 補氣生血安神明目", "① 味甘微寒主補五臟安精神", "定魂魄止驚悸除邪氣明目開心", "益智久服輕身延年生於山谷中"]
    lines = [ps.Line(t, k) for k, t in enumerate(texts)]
    assert id(lines[0]) in ps.titled(lines, True)
    assert id(lines[0]) not in ps.titled([lines[0], *lines[2:]], True)


@pytest.mark.parametrize("below", ("26. 腎年에", "제1절 章法石物節과 肝三"))
def test_a_chapter_as_long_as_the_lines_stands_alone_over_a_new_item(below):
    texts = ["제4장 下圖山節日溫에 關하여火湯", below, "水左에 土物에 肺論을 나무를 兩肝", "는 熱炒에 方升의 氣東의 깊다 三", "를 물은 달고 산은 經花을 흔든다."]
    lines = [ps.Line(t, k) for k, t in enumerate(texts)]
    assert id(lines[0]) in ps.titled(lines, True)


def test_a_chapter_named_in_the_contents_is_a_title_in_any_type():
    contents = ["목 차", "제1권 산과 물····1", "제1장 땅의 높이····1", "제1절 바람  6", "제2장 본다  8"]
    text = ["제2장 본다", "총론 가을에 그 깊다", "잎은 가을에 따뜻하고 글을 물은 그 따뜻하", "다 말린다 지나 뒷사람을 깊.", "뿌리는 하늘을 높고 제2장 본다 하였다."]
    pages = {n: [ps.Line(t, k) for k, t in enumerate(texts)] for n, texts in ((2, contents), (10, text))}
    ps._find_listed(pages)
    assert [l.listed for l in pages[10]] == [True, False, False, False, False] and not any(l.listed for l in pages[2])
    assert list(ps.titled(pages[10])) == [id(pages[10][0])]


def test_words_that_point_to_a_chapter_are_no_title():
    lines = [ps.Line(t, k) for k, t in enumerate(["제1권 산과 물", "第三章을 보라", "제1장 땅의 높이", "(一) 바람이 불고 골짜기를 지난다", "잎."])]
    roles = {g.text: g.role for g in ps._plain_groups(lines, {})}
    assert roles["第三章을 보라"] == "본문" and roles["제1권 산과 물"] == roles["제1장 땅의 높이"] == "장제목"


def test_a_chapter_over_a_page_whose_text_goes_on_is_told_by_its_length():
    """A sentence that goes on fills its first line; a line that stops well before the edge without an end is a title."""
    text = ["지나 깊다 胃論에 章丸가 하늘을 兩散는 골짜", "기를 月兩은 花酸가 그 上根에 木年이 깊다 산", "맛은 苦冬는 丸物은 兩水를 따뜻하고 火花은", "지나 北草가 短兩는 南血은 法長을 약재는 冬."]
    for title, wanted in (("제2장 物血圖春火秋風木", True), ("제2장 物血圖春火秋風木을 약재는 산은 물은", False)):
        lines = [ps.Line(t, k) for k, t in enumerate([title, *text])]
        assert (id(lines[0]) in ps.titled(lines, True)) is wanted


def test_a_volume_right_over_its_first_chapter_is_a_title_whatever_it_says():
    texts = ["卷之十三 성질은 그 가르쳤다", "第一篇 땅에 말린다", "옛사람은 물은 옛사람은 캐고 성질은 뿌리는", "있고 지나 지나 약재는 높고."]
    lines = [ps.Line(t, k) for k, t in enumerate(texts)]
    assert set(ps.titled(lines, True)) == {id(l) for l in lines[:2]} and ps._sure(lines)
    assert [g.role for g in ps._plain_groups(lines, {})][:2] == ["장제목", "장제목"]
    lines[1].text = "제3장에서 말한다"
    assert not ps.titled(lines, True)


def test_a_page_of_no_clear_make_up_keeps_its_title_and_its_lines():
    texts = ["第二章 湯血日南兩圖", "第三章을 보라", "溫書寒經月冬熱章煎炒火肺方在山中", "山 水", "藥根", "木 石", "春夏"]
    kind, _columns, groups = ps.plan({1: [ps.Line(t, k) for k, t in enumerate(texts)]})[1]
    assert kind == "본문" and [g.text for g in groups] == texts and [g.role for g in groups] == ["장제목"] + ["본문"] * 6


def test_a_line_that_points_elsewhere_between_a_volume_and_its_chapter():
    texts = ["卷之二 風人炒合", "제二卷을 보라", "第一篇 書山肺春肺南月과 法炒", "맛은 바람이 산은 골짜기를 물은 하늘을 지나", "나무를 흔든다."]
    lines = [ps.Line(t, k) for k, t in enumerate(texts)]
    assert [id(l) in ps.titled(lines) for l in lines] == [True, False, True, False, False]


def test_nothing_stands_under_an_entry_that_is_not_there():
    from yeone_ocr.page_structure import Line, plan
    texts = [("차례", 10.0), ("머리말 글쓴이····1", 1.2), ("일러두기····3", 0.0), ("산의 이름····5", 0.0), ("높은 산····6", 1.6), ("낮은 산····9", 1.6),
             ("물의 이름····12", 0.0)]
    lines = [Line(t, k, x, 24.0 if k else 14.0, k * 1.6, k * 1.6 + 1, placed=True) for k, (t, x) in enumerate(texts)]
    _kind, _columns, groups = plan({1: lines})[1]
    under = [g.text.split("\t")[0] for g in groups if g.role == "차례 하위"]
    assert under == ["높은 산", "낮은 산"]
