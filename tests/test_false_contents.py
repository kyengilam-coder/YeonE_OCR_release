"""What is no contents and no index, in books of many kinds, whatever an edit calls its pages (invented books)."""
import pytest

from test_ai_outline import BODY, NAMES, WORKS, reading
from yeone_ocr import pdf_outline as O

KOREAN = ["이 책은 여러 사람이 오래 모은 글을 한데 엮은 것이며 빠진 곳은 뒤에 따로 적어 두었다", "그 뜻을 다시 새기면 처음에 말한 바와 크게 다르지 않음을 알 수 있을 것이다"]
SCORES = ["각 반의 점수", "가반 87", "나반 42", "다반 95", "라반 13", "마반 66", "바반 28"]
CITED = [f"[{k}] 홍길동. 산의 모양에 대하여. 어느학보, 19{60 + k};{k}(2):{90 - k}-{95 - k}" for k in range(1, 12)]
VERSE = ["春山如笑", "夏山如滴", "秋山如妝", "冬山如睡", "春水滿澤", "夏雲奇峰", "秋月揚輝", "冬嶺孤松"]


def book(special, size=120, text=BODY, chapters=(20, 45, 70, 95)):
    pages = {n: list(text) for n in range(1, size + 1)}
    for k, n in enumerate(chapters, 1):
        pages[n] = [f"第{'一二三四'[k - 1]}章 山水{k}論", *text]
    pages.update(special)
    return [reading(n, lines) for n, lines in pages.items()]


def lists(records, heads=None):
    return [(r[1], r[2]) for r in O.rows_of(heads or {}, max(r["pdf_page"] for r in records), records) if r[3] == O.LIST]


@pytest.mark.parametrize("word", ["차례", "색인"])
@pytest.mark.parametrize("name, lines", [("본문", BODY), ("국문", KOREAN), ("약재 나열", NAMES), ("논문 목록", WORKS), ("참고 문헌", CITED), ("시", VERSE), ("점수표", SCORES)])
@pytest.mark.parametrize("page", [8, 60, 110])
def test_a_page_is_no_list_because_an_edit_says_so(word, name, lines, page):
    records = book({page: list(lines), page + 1: list(lines)})
    heads = {page: [[3, word], [3, "甲의 論"]], page + 1: [[3, word]]}
    assert lists(records, heads) == [], name


@pytest.mark.parametrize("word", ["차례", "색인"])
def test_an_edit_that_calls_every_page_a_list_hides_no_chapter(word):
    records = book({6: ["目次", *(f"第{'一二三四'[k]}章 山水{k + 1}論 …… {n}" for k, n in enumerate((20, 45, 70, 95)))]})
    rows = O.rows_of({n: [[3, word]] for n in range(1, 121)}, 120, records)
    assert [(r[1], r[2]) for r in rows if r[3] == O.LIST] == [("목차", 6)]
    assert [r[2] for r in rows if r[3] == O.CHAPTER] == [20, 45, 70, 95]


@pytest.mark.parametrize("body", [
    ["이 책의", "목차", *KOREAN, *KOREAN, "는 여러 번 고쳤다"],
    ["目錄", *BODY, *BODY, *BODY]])
def test_the_word_over_or_within_a_text_is_no_contents(body):
    assert lists(book({80: body})) == []


@pytest.mark.parametrize("name, pages", [
    ("쪽 번호", {5: ["目次", "序 …… 1", "山論 …… 20", "水論 …… 45", "火論 …… 70"]}),
    ("괄호 쪽 번호", {5: ["目录", "序（1）", "山論（20）", "水論（45）", "火論（70）"]}),
    ("항목 두 개", {5: ["차례", "산 …… 20", "물 …… 45"]}),
    ("번호 없는 장 이름", {5: ["目錄", "第一章 山水1論", "第二章 山水2論", "第三章 山水3論", "第四章 山水4論"]}),
    ("두 쪽", {5: ["目次", "甲論 …… 3", "乙論 …… 9", "丙論 …… 14"], 6: ["丁論 …… 20", "戊論 …… 45", "己論 …… 70"]}),
    ("글자를 띄운 제목", {5: ["目", "錄", "甲論 …… 3", "乙論 …… 9", "丙論 …… 14"]})])
def test_a_real_contents_stays(name, pages):
    assert lists(book(pages)) == [("목차", 5)], name


def test_an_untitled_contents_is_found_by_what_it_lists():
    """Its title was not read, and an edit calls it a contents: pages that rise, or titles that come again, bear it out."""
    paged = book({5: ["甲論 …… 3", "乙論 …… 9", "丙論 …… 14", "丁論 …… 20"]})
    assert lists(paged, {5: [[3, "차례"]]}) == [("목차", 5)]
    titles = ["山之形", "水之勢", "火之性", "土之德", "金之聲"]
    again = book({5: titles, **{30 + k * 10: [t, *BODY] for k, t in enumerate(titles)}})
    assert lists(again, {5: [[3, "차례"]]}) == [("목차", 5)]


def test_a_contents_with_a_badly_read_page_gets_one_bookmark():
    entry = lambda a: [f"{'甲乙丙丁戊己'[k]}論{a} …… {a + k * 3}" for k in range(6)]
    records = book({5: ["目次", *entry(1)], 6: ["꾸꾸 꾸"], 7: entry(40)})
    assert lists(records, {7: [[3, "차례"]]}) == [("목차", 5)]


def test_an_index_stays_and_a_contents_does_not_run_into_it():
    records = book({110: ["藥名索引", "二畫", "丁香 …… 53", "三畫", "大黃 …… 9"], 111: ["四畫", "木香 …… 32", "牛黃 …… 77", "五畫", "白芷 …… 12"]})
    for heads in ({}, {110: [[3, "차례"]], 111: [[3, "차례"]]}, {110: [[3, "색인"]], 111: [[3, "색인"]]}):
        rows = O.rows_of(heads, 120, records)
        assert [(r[1], r[2]) for r in rows if r[3] == O.LIST] == [("藥名索引", 110)]
        assert [r[1] for r in rows if r[2] >= 110 and r[3] != O.LIST] == ["二畫", "三畫", "四畫", "五畫"]


def test_a_label_under_every_entry_is_no_bookmark():
    names = ["甘草", "人參", "黃芪", "白朮", "當歸", "川芎"]
    records = book({10 + k: [t, *BODY, "[校注]", *BODY] for k, t in enumerate(names)}, chapters=())
    heads = {10 + k: [[5, t], [5, "[校注]"]] for k, t in enumerate(names)}
    assert [r[1] for r in O.rows_of(heads, 120, records)] == names


def test_the_document_drops_a_list_its_pages_do_not_bear_out():
    from lxml import etree
    from yeone_ocr import hwpx_outline as H
    records = book({80: list(WORKS)})
    others = O.ranked({80: [[3, "차례"]]}, 120, records)
    texts = [("장제목", "第一章 山水1論", 20), ("장제목", "第二章 山水2論", 45), ("장제목", "第三章 山水3論", 70), ("차례 한 단", WORKS[0], 80), ("장제목", "第四章 山水4論", 95)]
    nodes = []
    for _role, text, _page in texts:
        node = etree.Element(H.HP + "p"); etree.SubElement(etree.SubElement(node, H.HP + "run", charPrIDRef="0"), H.HP + "t").text = text
        nodes.append(node)
    told = {id(n): t for n, t in zip(nodes, texts)}
    kept = []
    H.arrange(nodes, lambda n: told[id(n)][0], False, lambda n: told[id(n)][2], others, kept)
    assert [r[2] for r in kept] == [20, 45, 70, 95]
