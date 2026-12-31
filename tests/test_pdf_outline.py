"""The searchable PDF always has bookmarks."""
import json
import re

import pymupdf

from test_page_figures import book
from yeone_ocr import cli, pdf_outline


def searchable(source, work, out):
    assert cli.main(["textlayer", str(source), "--work", str(work), "--dpi", "150", "--out", str(out)]) == 0
    with pymupdf.open(out) as pdf:
        return pdf.get_toc(), pdf.pagemode


def test_a_book_without_headings_gets_its_pages(tmp_path):
    source, work, _read = book(tmp_path, True)
    toc, mode = searchable(source, work, tmp_path / "out.pdf")
    assert toc == [[1, f"{n}쪽", n] for n in range(1, 6)] and mode == "UseOutlines"


def test_headings_of_the_reading_become_bookmarks(tmp_path):
    source, work, _read = book(tmp_path, True)
    for n, title in ((1, "第一章 산의 모양"), (5, "第二章 바람")):
        path = work / "readings" / f"p{n:03d}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        first = record["merged"]["regions"][0]
        first["paragraphs"][0]["columns"][0]["text"] = title
        first["bbox"][0], first["bbox"][2] = 330, 520
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    toc, _mode = searchable(source, work, tmp_path / "out.pdf")
    assert [(t, p) for _l, t, p in toc] == [("제1장 산의 모양", 1), ("제2장 바람", 5)]


def test_the_original_bookmarks_stay_and_broken_ones_do_not(tmp_path):
    source, work, _read = book(tmp_path, True)
    pdf = pymupdf.open(source)
    pdf.set_toc([[1, "머리말", 1], [2, "산", 2], [1, "물", 4]])
    pages = lambda: [json.loads(p.read_text(encoding="utf-8")) for p in sorted((work / "readings").glob("*.json"))]
    rows, source_of = pdf_outline.make(pages(), pdf, work, None)
    assert [r[:3] for r in rows] == [[1, "머리말", 1], [2, "산", 2], [1, "물", 4]] and source_of == "원본"
    contents = pages()
    contents[4] = reading(5, "目次", "산 …… 1", "물 …… 4")
    rows_, _from = pdf_outline.make(contents, pdf, work, None)
    assert [1, "목차", 5] in [r[:3] for r in rows_] and len(rows_) == 4        # what the original lacks is added
    pdf.set_toc(pdf_outline.dress(rows_), collapse=1)
    assert len(pdf.get_toc()) == 4
    pdf.set_toc([[1, "목차", -1]])
    assert pdf_outline.make(pages(), pdf, work, None)[1] == "쪽"


def put(record, text):
    """This text as the first line of a page."""
    next(region for region in record["merged"]["regions"] if region.get("paragraphs"))["paragraphs"][0]["columns"][0]["text"] = text


def reading(page, *lines, regions=None):
    regions = regions or [[line] for line in lines]
    return {"pdf_page": page, "merged": {"regions": [{"paragraphs": [{"columns": [{"text": t} for t in lines]}]} for lines in regions]}}


def rows(*pages, heads=None, total=None):
    total = total or max(p["pdf_page"] for p in pages)
    return [r[:4] for r in pdf_outline.rows_of(heads or {}, total, list(pages))]


BODY = "산의 기운은 물을 만나면 머물고 바람을 만나면 흩어지니 이를 잘 살펴야 한다"


def test_names_tell_the_levels_and_nothing_is_missed():
    found = rows(reading(1, "第一卷 산", "第一章 산의 모양", "第一節 봉우리", BODY), reading(3, BODY, "제2절 골짜기", BODY), reading(5, "第二章 바람", BODY),
                 reading(9, "第二卷 물", "第一章 물길", BODY), reading(10, "第一章 물길", BODY), heads={1: [[5, "第一章 산의 모양"]], 9: [[3, "第二卷 물"]]})
    assert found == [[1, "第一卷 산", 1, "권"], [2, "第一章 산의 모양", 1, "장"], [3, "第一節 봉우리", 1, "절"], [3, "제2절 골짜기", 3, "절"],
                     [2, "第二章 바람", 5, "장"], [1, "第二卷 물", 9, "권"], [2, "第一章 물길", 9, "장"]]


def test_a_mention_in_the_text_is_no_heading():
    assert rows(reading(1, "第一章에서 말한 바와 같이", "제2장은 산을 다룬다.", "第三章 산은 높고 물은 깊다고 한다.", BODY)) == []


def test_contents_and_index_stand_on_the_first_level():
    contents = reading(4, "目 次", "第一章 산 …… 一 — 三", "第二章 물 …… 四 — 六", "第三章 바람 …… 七 — 九", "第四章 땅 …… 一〇 — 一二")
    more = reading(5, "第五章 하늘 …… 一三", "第六章 사람 …… 一五", "第七章 집 …… 一七")
    pages = [reading(1, "머리말", BODY), contents, more, *(reading(n, f"第{c}章 {t}", BODY) for n, c, t in (
        (6, "一", "산"), (9, "二", "물"), (12, "三", "바람"), (15, "四", "땅"), (18, "五", "하늘"), (20, "六", "사람"), (22, "七", "집"))),
        reading(30, "藥名索引", "감초 3", "인삼 9"), reading(31, "색인", "황기 20"), reading(32, "處方索引", "사물탕 5")]
    found = rows(*pages, heads={1: [[3, "머리말"]]})
    assert found[:3] == [[1, "머리말", 1, "앞뒤"], [1, "목차", 4, "목차·색인"], [1, "第一章 산", 6, "장"]]
    assert found[-2:] == [[1, "藥名索引", 30, "목차·색인"], [1, "處方索引", 32, "목차·색인"]] and len(found) == 11


def test_the_contents_give_a_chapter_the_page_did_not():
    contents = reading(1, "目次", *(f"第{c}章 {t} …… {p}" for c, t, p in (("一", "산천의 모양", 1), ("二", "물길의 모양", 4), ("三", "바람의 모양", 7), ("四", "땅속의 모양", 9))))
    pages = [contents, reading(3, "第一章 산천의 모양", BODY), reading(6, "第二章 물길의 모양", BODY), reading(9, f"-7-第三章 바람의 모양 {BODY}", BODY), reading(11, "第四章 땅속의 모양", BODY)]
    assert [3 - 2, "第三章 바람의 모양", 9, "장"] in rows(*pages)
    pages[3] = reading(9, BODY)                              # nothing of it on the page: not invented
    assert len(rows(*pages)) == 4


def test_a_preface_has_nothing_below_it_and_the_title_holds_the_volumes():
    heads = {1: [[1, "地理書"]], 2: [[3, "序文"]], 4: [[1, "地理書"], [3, "序說"]], 5: [[2, "第一卷 산"]], 6: [[3, "第一章 물"]], 9: [[3, "부록"]]}
    assert [r[:3] for r in pdf_outline.rows_of(heads, 10)] == [[1, "序文", 2], [1, "地理書", 4], [2, "序說", 4], [2, "第一卷 산", 5], [3, "第一章 물", 6], [1, "부록", 9]]


def test_repeats_are_dropped_and_levels_never_jump():
    heads = {1: [[4, "가나"]], 2: [[3, "제1장"], [5, "1. 나라"]], 3: [[3, "제1장"], [5, "2. 다리"]], 9: [[3, "제2장"]], 10: [[3, "제3장 가"]]}
    found = pdf_outline.entries(heads, 10)
    assert [r[:3] for r in found] == [[1, "가나", 1], [1, "제1장", 2], [2, "1. 나라", 2], [2, "2. 다리", 3], [1, "제2장", 9], [1, "제3장 가", 10]]
    pdf = pymupdf.open()
    for _ in range(10):
        pdf.new_page()
    pdf.set_toc(pdf_outline.dress(found), collapse=1)
    assert [r[:3] for r in found] == pdf.get_toc()


def test_contents_pages_get_one_bookmark():
    assert [r[1:3] for r in pdf_outline.rows_of({3: [[3, "目 錄"]], 4: [[3, "차례"]], 5: [[3, "차례"]], 9: [[3, "제1장"]]}, 20)] == [["目錄", 3], ["제1장", 9]]


def test_a_long_book_with_few_headings_keeps_its_pages_too():
    found = [r[:3] for r in pdf_outline.entries({40: [[3, "제1장"]]}, 400)]
    assert found[0] == [1, "제1장", 40] and found[1] == [1, "쪽 바로 가기", 1] and found[2] == [2, "1–10쪽", 1] and len(found) == 42


def test_scraps_below_the_sections_are_left_out_but_drugs_stay():
    chapters = {n: [[3, f"제{n}장 가나"], [5, "所屬"], [5, "一, 산을 보는 법"], [5, "이렇게 한다고,"], [5, "東 西 南 北"]] for n in range(1, 5)}
    assert [r[1] for r in pdf_outline.rows_of(chapters, 9)][:2] == ["제1장 가나", "一, 산을 보는 법"] and len(pdf_outline.rows_of(chapters, 9)) == 8
    drugs = {n: [[5, name]] for n, name in enumerate(("人蔘", "黃芪", "白朮", "266中醫藥論選", "各論一·植物藥類 265"), 1)}
    assert [r[1] for r in pdf_outline.rows_of(drugs, 9)] == ["人蔘", "黃芪", "白朮"]


def test_names_in_hangul():
    names = {"第二卷 靑山經및 靑水要語": "제2권 청산경 및 청수요어", "第三節 內說下": "제3절 내설하", "十二, 觀山法": "12. 관산법", "第一〇章": "제10장", "二十四山法": "이십사산법",
             "제3장 산": "제3장 산", "① 圓形石": "① 원형석", "書誌略說": "서지약설", "第六問. 八方": "제6문. 팔방"}
    assert {k: pdf_outline.in_hangul(k) for k in names} == names
    assert [pdf_outline.number(t) for t in ("一", "十二", "一〇六", "二十四", "百二", "上", "12", "산")] == [1, 12, 106, 24, 102, 1, 12, None]


def test_colour_and_weight_tell_the_levels(tmp_path):
    source, work, _read = book(tmp_path, True)
    for n, title in ((1, "第一卷 山"), (5, "第一章 水")):
        path = work / "readings" / f"p{n:03d}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        put(record, title)
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    searchable(source, work, tmp_path / "out.pdf")
    with pymupdf.open(tmp_path / "out.pdf") as pdf:
        found = {title: (level, style["color"], style.get("bold")) for level, title, _page, style in pdf.get_toc(simple=False)}
    assert found["제1권 산"][0] == 1 and found["제1장 수"][0] == 2 and found["제1권 산"][2] and found["제1장 수"][2]
    orange, red, (blue, bold) = found["제1권 산"][1], found["제1장 수"][1], pdf_outline.LOOKS[pdf_outline.SECTION]
    assert orange[0] > .8 > orange[1] > .3 and red[0] > .8 and red[1] < .1 and blue[2] > .8 and blue[0] < .1 and bold


def test_noise_is_no_title():
    assert pdf_outline._title("| ~ 2 ^") == "" and pdf_outline._title("12") == "" and pdf_outline._title("■ 凡例") == "凡例"
    assert len(pdf_outline._title("산" * 200)) == 60


def titles(*pages, **more):
    return [[r[0], r[1], r[2]] for r in rows(*pages, **more)]


def test_the_page_behind_the_contents_keeps_its_headings():
    contents = reading(1, "목차", "제1부 산 …… 2", "제1장 가람 …… 2", "제1절 나루 …… 2", "제2절 다리 …… 4", "제2장 라일 …… 6")
    found = titles(contents, reading(2, "제1부 산", "제1장 가람", "제1절 나루", BODY, BODY, BODY), reading(4, "제2절 다리", BODY), reading(6, "제2장 라일", BODY))
    assert found == [[1, "목차", 1], [1, "제1부 산", 2], [2, "제1장 가람", 2], [3, "제1절 나루", 2], [3, "제2절 다리", 4], [2, "제2장 라일", 6]]


def test_contents_run_on_without_dots():
    pages = [reading(3, "차례", "제1장 산의 모양 10", "제2장 물의 모양 20", "제3장 바람의 모양 30"), reading(4, "제4장 땅의 모양 40", "제5장 하늘의 모양 50"),
             reading(5, "제6장 사람의 모양 60", "찾아보기 75"), reading(12, "제1장 산의 모양", BODY)]
    assert titles(*pages) == [[1, "목차", 3], [1, "제1장 산의 모양", 12]]


def test_other_ways_to_name_a_chapter():
    assert titles(reading(1, "1장 산의 모양", BODY), reading(4, "2장 물의 모양", BODY)) == [[1, "1장 산의 모양", 1], [1, "2장 물의 모양", 4]]
    assert titles(reading(1, "PART II Water", BODY), reading(2, "Chapter 1 Rivers", BODY), reading(4, "Chapter 2", BODY)) == [[1, "PART II Water", 1], [2, "Chapter 1 Rivers", 2], [2, "Chapter 2", 4]]
    assert titles(reading(1, "상권", BODY), reading(2, "제1장 총론", BODY), reading(4, "하권", BODY), reading(5, "제1장 총론", BODY)) == [
        [1, "상권", 1], [2, "제1장 총론", 2], [1, "하권", 4], [2, "제1장 총론", 5]]
    assert pdf_outline.rows_of({1: [[3, "산의 모양"], [4, "봉우리"]], 4: [[3, "물의 모양"]]}, 9) == [[1, "산의 모양", 1, "장"], [2, "봉우리", 1, "분류"], [1, "물의 모양", 4, "장"]]


def test_a_name_on_the_next_line_belongs_to_its_chapter():
    assert titles(reading(1, "제1장", "산과 물의 모양", BODY), reading(5, "第三章 땅과", "하늘의 모양", BODY)) == [[1, "제1장 산과 물의 모양", 1], [1, "第三章 땅과 하늘의 모양", 5]]
    assert titles(reading(1, "제1장", "산과 물의 모양", BODY), heads={1: [[3, "제1장"], [3, "산과 물의 모양"]]}) == [[1, "제1장 산과 물의 모양", 1]]


def test_words_like_a_chapter_are_none():
    for text in ("제1부대의 이동", "제2권역 개발 계획", "제3편집실", "제3절기", "제3장 참조", "제3장 제2절에서 본", "제3장에서는 산을", "제4장이라 하는 것", "제2권 제3호"):
        assert pdf_outline.named(text) is None, text


def test_every_kind_of_contents_and_index_is_found():
    for name in ("내용 차례", "세부 목차", "상세목차", "Table of Contents", "목 차 (하권)", "目 錄"):
        assert titles(reading(2, name, "산 1", "물 5"), reading(9, BODY)) == [[1, "목차", 2]], name
    assert titles(reading(2, "목차", "산 1", "물 5"), reading(3, "표 차례", "표 1 산 7", "표 2 물 9"), reading(9, BODY)) == [[1, "목차", 2], [1, "표 차례", 3]]
    for name in ("인명 찾아보기", "찾아보기(인명)", "색인(索引)", "INDEX OF NAMES", "처방명 색인"):
        assert titles(reading(1, BODY), reading(9, name, "산 1", "물 5")) == [[1, name, 9]], name
    assert titles(reading(1, BODY), reading(8, "인명 색인", "갑 1"), reading(9, "찾아보기", "산 1")) == [[1, "인명 색인", 8], [1, "찾아보기", 9]]


def test_no_reading_and_no_original_can_break_the_pdf(tmp_path):
    pdf = pymupdf.open()
    for _ in range(30):
        pdf.new_page()
    records = [reading(1, "제1부 산", BODY), reading(2, "제1장 산 \ud800\x00", BODY), reading(3, "제1절 봉우리", BODY), reading(5, "제2장 물", BODY)]
    for own in ([[1, "제1장 산", 2]], [[1, "제1부 산", 1]], [[1, "판권", 30]], []):
        pdf.set_toc(own)
        found, _from = pdf_outline.make(records, pdf, tmp_path, None)
        dressed = pdf_outline.dress(found)
        pdf.set_toc(dressed)
        toc = pdf.get_toc()
        assert [t for _l, t, _p in toc if t != "판권"] == ["제1부 산", "제1장 산", "제1절 봉우리", "제2장 물"] and [r[0] for r in toc][:4] == [1, 2, 3, 2]
    pdf.set_toc([[1, "책", 1], [2, "제1장 산", 5], [2, "제2장 물", 8]])
    found, _from = pdf_outline.make([reading(2, "목차", "산 5", "물 8")], pdf, tmp_path, None)
    assert [r[:3] for r in found] == [[1, "책", 1], [2, "목차", 2], [2, "제1장 산", 5], [2, "제2장 물", 8]]


FIGURES = "一 二 三 四 五 六 七".split()
PARTS = ("總說上", "總說下", "玉石部", "草部", "花木部", "穀部", "雜用諸物")


def herbal(paged):
    """A book of herbs: the contents over two pages with (page), seven volumes, some not read in full, and an index by strokes."""
    title = lambda k: f"『靑山本草』{PARTS[k]}卷第{FIGURES[k]}"
    listed = [[title(k) + (f"({1 + k * 4})" if paged else ""), *(f"[{PARTS[k][0]}上]{k * 9 + j}. 甲草乙新補({2 + k * 4 + j})" for j in range(3))] for k in range(7)]
    pages = [reading(1, "目錄", *sum(listed[:4], [])), reading(2, *sum(listed[4:], []))]
    seen = {1: ["『靑山本草』", "總說下卷第 總說下"], 3: ["꾸꾸"], 4: ["『靑山本草』木部卷第五"], 5: ["『靑山本草』部卷第"]}
    for k in range(7):
        pages += [reading(3 + k * 4, *seen.get(k, [title(k)]), BODY, BODY), *(reading(3 + k * 4 + j, BODY, BODY) for j in (1, 2, 3))]
    pages += [reading(31, "藥名索引", "二畫", "甲草 …… 3", "三畫", "乙草 …… 9"), reading(32, "十四畫[|][——]", "丙草 …… 12")]
    heads = {2: [[2, listed[4][0]], [5, listed[4][1]]], 7: [[2, "『靑山本草』"], [3, "總說下卷第 總說下"]], 31: [[3, "藥名索引"], [4, "二畫"]], 32: [[4, "十四畫[|][——]"]]}
    return pages, heads, [title(k) for k in range(7)]


def test_volumes_are_whole_and_the_contents_are_no_headings():
    for paged in (True, False):
        pages, heads, volumes = herbal(paged)
        assert titles(*pages, heads=heads) == [[1, "목차", 1], *([1, t, 3 + k * 4] for k, t in enumerate(volumes)),
                                               [1, "藥名索引", 31], [2, "二畫", 31], [2, "三畫", 31], [2, "十四畫", 32]]


def test_a_volume_is_not_put_right_by_guess():
    pages = [reading(n, t, BODY) for n, t in ((1, "『靑山本草』草部卷第一"), (5, "『靑山本草』部卷第九"), (9, "『靑山本草』穀部卷第三"))]
    assert [t for _l, t, _p in titles(*pages)] == ["『靑山本草』草部卷第一", "『靑山本草』部卷第九", "『靑山本草』穀部卷第三"]      # no contents tells its name
    assert titles(reading(1, "제1장 산", BODY), reading(5, "三畫", BODY)) == [[1, "제1장 산", 1]]                           # no index, no part of one
    assert pdf_outline.in_hangul("『靑山本草』穀部卷第十五") == "『청산본초』 곡부 제15권"


def test_what_only_looks_like_a_contents_or_a_volume_is_none():
    drugs = ("人蔘(3)", "甘草(2)", "白朮(4)", "生薑(1)", BODY)
    found = titles(reading(1, "차례", "제1장 처방 …… 2", "제2장 약물 …… 8"), reading(2, "제1장 처방", "제1절 갑을탕", *drugs),
                   *(reading(n, f"제{n - 1}절 갑을탕", *drugs) for n in range(3, 8)), reading(8, "제2장 약물", BODY))
    assert [r[0] for r in found] == [1, 1, 2, 2, 2, 2, 2, 2, 1]
    for source in ("『靑山寶鑑』卷三", "《靑山綱目》卷十四"):      # where a passage is from
        assert [r[0] for r in titles(reading(1, "제1장 감기", BODY), reading(2, "제1절 갑을탕", BODY, source, BODY), reading(5, "제2장 기침", BODY))] == [1, 2, 1]


def test_the_title_of_the_book_stays_beside_its_volumes():
    assert [r[:3] for r in pdf_outline.rows_of({1: [[1, "『靑山集』"], [2, "卷之一"]], 5: [[2, "卷之二"]]}, 9)] == [[1, "『靑山集』", 1], [2, "卷之一", 1], [2, "卷之二", 5]]
    assert [r[1] for r in pdf_outline.rows_of({1: [[1, "『靑山集』"], [3, "卷頭言"]]}, 9)] == ["『靑山集』", "卷頭言"]
    pages = [reading(n, t, BODY) for n, t in ((1, "木部卷第九十九"), (5, "木部卷第"), (9, "穀部卷第一百一"))]
    assert "木部卷第" in [t for _l, t, _p in titles(*pages, heads={5: [[2, "木部卷第"]]})]


def test_two_indexes_on_one_page_keep_their_own_parts():
    found = titles(reading(1, "제1장 산", BODY), reading(20, "病名索引", "一畫", "二畫", "藥名索引", "一畫", "二畫"), reading(21, "十畫", "三畫"))
    assert [t for _l, t, _p in found] == ["제1장 산", "病名索引", "一畫", "二畫", "藥名索引", "一畫", "二畫", "三畫", "十畫"]


def test_pages_of_the_contents_in_any_dress():
    for tail in (" 215", "(215쪽)", " (215면)", "[215]", "〔215〕", " / 215", "(215)."):
        assert pdf_outline._entry("『靑山』穀部卷第十五" + tail) == [("『靑山』穀部卷第十五", 215)], tail


def numbered_book():
    """A book in 简体 whose document is in 正體: a contents of two columns read across with its pages wide apart, a table before it, names of volumes
    cut short, forty herbs numbered through the volumes that each list theirs first, and an index of two columns."""
    parts = ["总说上", "鸟云部", "龙马部", "草部", "果部"]
    herbs = [f"{a}{b}" for a in "甲乙丙丁" for b in "云雨风雪山水火土木石"]
    title = lambda k: f"《青山本草》{parts[k]}卷第{'一二三四五'[k]}"
    of = lambda k: range(k * 8 + 1, k * 8 + 9)
    pages = [reading(1, "《青山本草》卷次统计", "卷2 鸟云部 8 1 (12)", "卷4 草部 8 0 (9)", BODY)]
    contents = [[title(k), *(f"{n}. {herbs[n - 1]}新补……( {5 + k * 4} ）{n + 4}. {herbs[n + 3]}别录…（{6 + k * 4}）" for n in list(of(k))[:4])] for k in range(5)]
    pages += [reading(2, "目 录", *contents[0], *contents[1]), reading(3, *contents[2], *contents[3]), reading(4, *contents[4], "《青山本草》目录终")]
    cut = {1: "《青山本草 》鸟部卷第二 鸟部", 2: "《青山本 草》马部卷第三", 4: "《青山本草》部卷第"}
    for k in range(5):
        page = 5 + k * 4
        pages.append(reading(page, cut.get(k, title(k)), f"[{parts[k][0]}上]", *(f"{n}. {herbs[n - 1]}新补 {n + 4} . {herbs[n + 3]}别录" for n in list(of(k))[:4])))
        for j in range(3):
            pages.append(reading(page + 1 + j, *([f"[{parts[k][0]}上]"] if not j else []),
                                 *sum(([f"{n} . {herbs[n - 1][0]} {herbs[n - 1][1]}味甘，平，无毒。主寒热。", BODY] for n in list(of(k))[j * 3:j * 3 + 3]), [])))
    pages += [reading(25, "药名索引", "甲云…… 1 三 画 甲雪…… 4", "二 画 甲雨…… 2", "[一1]"), reading(26, "十四画[|][——]", "十二画 甲土…… 8")]
    heads = {1: [[2, "卷2 鳥雲部 8 1"], [2, "卷4 草部 8 0"]], 3: [[2, title(2)], [5, "17. 乙火新補"]], 25: [[3, "藥名索引"], [4, "二畫"]], 26: [[4, "十四畫[|][——]"]]}
    for k in range(5):
        heads[5 + k * 4] = [[2, cut.get(k, title(k))], [5, f"[{parts[k][0]}上]"]]
        heads[6 + k * 4] = [[5, f"[{parts[k][0]}上]"], [5, f"{k * 8 + 1}. {herbs[k * 8]}"]]
    return pages, heads, herbs


class Formed:
    traditional = korean_forms = punctuation = True


def test_a_book_in_other_letters_and_two_columns_is_whole():
    pages, heads, herbs = numbered_book()
    form = pdf_outline.document_form(Formed)
    ranked = pdf_outline.ranked(heads, 26, pages, form)
    rows = [r[:3] for r in pdf_outline.nested(ranked)]
    names = ["總說上", "鳥雲部", "龍馬部", "草部", "果部"]
    assert [r for r in rows if "卷第" in r[1]] == [[1, form(f"『青山本草』{name}卷第{'一二三四五'[k]}"), 5 + k * 4] for k, name in enumerate(names)]
    items = [r for r in rows if r[1][:1].isdigit()]
    assert [r[1] for r in items] == [f"{n}. {form(name)}" for n, name in enumerate(herbs, 1)]
    assert [r[2] for r in items] == [6 + k * 4 + j // 3 for k in range(5) for j in range(8)] and {r[0] for r in items} <= {2, 3}
    assert rows[-5:] == [[1, "藥名索引", 25], [2, "二畫", 25], [2, "三畫", 25], [2, "十二畫", 26], [2, "十四畫", 26]]
    assert [r for r in rows if r[2] < 5] == [[1, "목차", 2]]                    # neither the table nor a line of the contents
    assert len(rows) == 1 + 5 + 5 + 40 + 5                                      # one [草上] in each volume, over its entries


def test_the_reading_alone_gives_the_same_book():
    pages, heads, herbs = numbered_book()
    assert len([r for r in titles(*pages, heads=heads) if r[1][:1].isdigit()]) == 40


def test_numbers_that_begin_anew_are_no_entries_of_the_book():
    pages = [reading(n, *(f"{k}. 甲{'云雨风雪山水火土木石'[k % 10]} 味甘" for k in range(1, 9)), BODY) for n in range(1, 9)]
    assert pdf_outline.running_entries({p["pdf_page"]: p for p in pages}, set(), 99) == ({}, set())


def test_a_title_the_text_ran_into_is_cut_among_short_ones():
    rows = [(6, pdf_outline.ITEM, f"{c}毒", 1) for c in "甲乙丙丁戊己庚辛"]
    assert pdf_outline.without_text([*rows, (6, pdf_outline.ITEM, "石毒, 俄頃飮之名", 1)])[-1][2] == "石毒"
    assert pdf_outline.without_text([*rows, (6, pdf_outline.ITEM, "中風, 半身不遂", 1)])[-1][2] == "中風, 半身不遂"
    assert pdf_outline.without_text([*rows, (6, pdf_outline.ITEM, "大蒜(葫, 葫蒜)", 1)])[-1][2] == "大蒜(葫, 葫蒜)"
    assert pdf_outline.without_text([(6, pdf_outline.ITEM, "論陰陽, 寒熱", 1)])[0][2] == "論陰陽, 寒熱"


def test_numbers_alone_make_no_entry():
    """Problems with their key, works cited and brackets in the text are no entries and no contents."""
    problems = [reading(n + 1, *([f"제{n // 5 + 1}장 세포의 이해"] if n % 5 == 0 else []), *(f"{n * 4 + k}. {'갑을병정'[k - 1]}{'동서남북중'[n % 5]}의 정의를 쓰시오" for k in range(1, 5)), "이 글은 앞의 물음을 풀어 쓴 것이다.") for n in range(15)]
    key = [reading(16, "정답 및 해설", *(f"{k}. 정답 ③" for k in range(1, 61))), reading(17, *(f"{k}. 김철수, 『산의 책』, 2001." for k in range(61, 99)))]
    assert [t[1] for t in titles(*problems, *key)] == ["제1장 세포의 이해", "제2장 세포의 이해", "제3장 세포의 이해"]
    prose = "이 약은 몸을 덥게 하여 찬 기운을 흩어 준다."
    book = [reading(1, "차례", "제1장 총론 (3)", "제2장 각론 (9)"),
            *(reading(n, *({3: ["제1장 총론"], 9: ["제2장 각론"]}.get(n, [])), f"人蔘({n + 8}) 甘草({n + 10})", f"人蔘({n + 9}) 甘草({n + 11})", prose, prose, prose) for n in range(2, 15))]
    assert titles(*book) == [[1, "목차", 1], [1, "제1장 총론", 3], [1, "제2장 각론", 9]]


def test_a_title_of_the_document_is_kept_whole():
    names = [f"그 {'봄여름갈겨울산물불흙쇠'[k % 10]}의 끝에서 {'갑을병정'[k // 10]}" for k in range(40)]
    pages = [reading(1, "차례", *(f"{k}. {t} …… {k + 1}" for k, t in enumerate(names, 1))), *(reading(k + 1, f"{k}. {t}", "글을 쓴다는 것은 산을 오르는 일이다.") for k, t in enumerate(names, 1))]
    for level in (3, 4):
        rows = titles(*pages, heads={k + 1: [[level, f"{k}. {t}"]] for k, t in enumerate(names, 1)})
        assert [t for _l, t, _p in rows][1:] == [f"{k}. {t}" for k, t in enumerate(names, 1)]


def test_a_volume_before_the_contents_stays_where_it_does_not_come_again():
    pages = [reading(1, "제1권 봄", BODY), reading(2, "목차", "제1권 봄", "제2권 여름", "제3권 가을", "제4권 겨울"), *(reading(k, t, BODY) for k, t in ((6, "제2권 여름"), (10, "제3권 가을"), (14, "제4권 겨울")))]
    assert [1, "제1권 봄", 1] in titles(*pages)


def test_an_entry_points_at_its_text_and_one_not_read_has_its_own_name():
    pages, heads, herbs = numbered_book()
    rows = [r for r in pdf_outline.ranked(heads, 26, pages, pdf_outline.document_form(Formed)).running]
    first = {5 + k * 4 for k in range(5)}                    # each lists its herbs, the last of them only there
    assert not [r for r in rows if r[0] in first]
    names = [a + b for a in "甲乙丙丁戊己" for b in "草木花石水火"]
    book = [reading(1, "목차", *(f"{k}. {t} …… {k + 2}" for k, t in enumerate(names, 1)))]
    book += [reading(k + 2, "글자가 깨진 줄이다" if k in (7, 8) else f"{k}. {t} 味甘，平", BODY) for k, t in enumerate(names, 1)]
    assert [t for _l, t, _p in titles(*book)][1:] == [f"{k}. {t}" for k, t in enumerate(names, 1)]


def test_a_list_of_the_original_that_names_hardly_a_volume_is_filled_to_the_entries(tmp_path):
    """목록, 권제1 and the index by hand: the other volumes, their herbs and colours come from the book, and no row of a table."""
    pages, heads, herbs = numbered_book()
    form = pdf_outline.document_form(Formed)
    ours = pdf_outline.rows_of({n: [[l, form(t)] for l, t in v] for n, v in heads.items()}, 26, pdf_outline._formed(pages, form))
    plain = {"kind": 1, "bold": True}
    table = [[1, "권제2 조운부8112", 1, plain], [1, "권제3 용마부", 1, plain], [1, "권제4 초부", 1, plain]]
    own = [[1, "표지", 1, plain], *table, [1, "목록", 2, plain], [1, "권제1", 5, plain], [1, "약명색인", 25, plain], [2, "2-3획", 25, plain], [2, "12획", 26, plain]]
    kept = pdf_outline._without_tables(own, ours, {2, 3, 4})
    assert [r[1] for r in own if r not in kept] == [r[1] for r in table]
    rows = pdf_outline.stocked(pdf_outline.filled_in(kept, pages, ours, {2, 3, 4, 25, 26}), kept, ours)
    volumes = [r for r in rows if r[1].startswith("권제")]
    assert [(r[1][:3], r[2]) for r in volumes] == [(f"권제{k + 1}", 5 + k * 4) for k in range(5)]
    assert all(r[3]["color"] == pdf_outline.LOOKS[pdf_outline.VOLUME][0] for r in volumes)
    assert [int(r[1].split(".")[0]) for r in rows if re.match(r"\d+\. ", r[1])] == list(range(1, 41))
    assert [r[1] for r in rows][-3:] == ["약명색인", "2-3획", "12획"]


def test_a_list_with_its_own_volumes_is_left_as_it_is():
    blue = {"kind": 1, "color": (0, 0, 1), "bold": True}
    own = [[1, f"권제{k}", k * 4, blue] for k in range(1, 6)]
    ours = [r for k in range(1, 7) for r in ([1, f"제{k}권", k * 4, pdf_outline.VOLUME], [2, "감초", k * 4 + 1, pdf_outline.ITEM])]
    assert pdf_outline.stocked(own, own, ours) == own
    assert pdf_outline.stocked(filled := pdf_outline.filled_in(own, [], ours), own, ours) == filled


def test_years_and_a_list_of_volumes_are_no_table():
    volumes = ["제1권 1876-1910", "제2권 1910-1945", "제3권 1945-1960", "제4권 1960-1987"]
    own = [[1, t, 3 + 5 * k, {"kind": 1}] for k, t in enumerate(volumes)]
    ours = [[1, t, 3 + 5 * k, pdf_outline.VOLUME] for k, t in enumerate(volumes)]
    assert pdf_outline._without_tables(own, ours, {2}) == own and pdf_outline._without_tables(own, ours, set()) == own
    book = [reading(1, "목차", "제1장 뿌리 …… 3", "제2장 1919. 3. 1 운동 …… 8", "제3장 1·2·3차 교육과정 …… 13"),
            *(reading(p, t, BODY) for p, t in ((3, "제1장 뿌리"), (8, "제2장 1919. 3. 1 운동"), (13, "제3장 1·2·3차 교육과정")))]
    assert [p for _l, t, p in titles(*book, heads={p: [[2, t]] for p, t in ((3, "제1장 뿌리"), (8, "제2장 1919. 3. 1 운동"), (13, "제3장 1·2·3차 교육과정"))}) if t.startswith("제")] == [3, 8, 13]
    names = ["제1권 봄", "제2권 여름", "제3권 가을", "제4권 겨울"]      # the contents stands at the end, a half title names them all
    book = [reading(1, *names), *(reading(3 + 5 * k, t, BODY) for k, t in enumerate(names)), reading(24, "목차", *(f"{t} …… {3 + 5 * k}" for k, t in enumerate(names)))]
    assert [(t, p) for _l, t, p in titles(*book) if t in names] == [(t, 3 + 5 * k) for k, t in enumerate(names)]


def test_entries_asked_again_behind_them_stay_where_they_are():
    names = [a + b for a in "甲乙丙丁戊己" for b in "草木花石水火"]
    book = [reading(1, "목차", *(f"{k}. {t} …… {(k - 1) // 6 + 2}" for k, t in enumerate(names, 1)))]
    book += [reading(p + 2, *(f"{p * 6 + k + 1}. {t} 味甘，平" for k, t in enumerate(names[p * 6:p * 6 + 6]))) for p in range(6)]
    book.append(reading(8, "복습 문제", *(f"{k}. {t}" for k, t in enumerate(names, 1) if k % 2)))
    assert [p for _l, t, p in titles(*book) if re.match(r"\d+\. ", t)] == [(k - 1) // 6 + 2 for k in range(1, 37)]


def test_a_chapter_the_original_has_is_not_put_in_again():
    plain = {"kind": 1}
    own = [[1, "제1권", 2, plain], *([1, f"제{k}장 이름{k}", k + 2, plain] for k in range(1, 4))]
    ours = [[1, "제1권", 2, pdf_outline.VOLUME], *([2, f"제{k}장 이름{k}", k + 2, pdf_outline.CHAPTER] for k in range(1, 4)),
            *([1, f"제{k}권", 10 * k, pdf_outline.VOLUME] for k in range(2, 6))]
    rows = pdf_outline.stocked(pdf_outline.filled_in(own, [], ours), own, ours)
    assert len({r[1] for r in rows}) == len(rows) and len(rows) == 8


def test_a_volume_named_twice_gets_its_entries_once():
    plain = {"kind": 1}
    own = [[1, "권제1", 2, plain], [1, "권제1", 2, plain]]
    ours = [r for k in range(1, 7) for r in ([1, f"제{k}권", k * 4, pdf_outline.VOLUME], [2, f"{k}. 갑초", k * 4, pdf_outline.ITEM])]
    ours[0][2] = ours[1][2] = 2
    rows = pdf_outline.stocked(pdf_outline.filled_in(own, [], ours), own, ours)
    assert [r[1] for r in rows if ". " in r[1]] == [f"{k}. 갑초" for k in range(1, 7)]
