from lxml import etree
import pytest

from yeone_ocr import hwpx_outline
from yeone_ocr.hwpx_outline import HP, arrange


def paragraphs(*rows):
    nodes, roles = [], {}
    for role, text, *marks in rows:
        node = etree.Element(HP + "p")
        run = etree.SubElement(node, HP + "run", charPrIDRef="7")
        etree.SubElement(run, HP + "t").text = text
        for name in marks:
            hwpx_outline.put(node, name)
        nodes.append(node)
        roles[node] = role
    return nodes, lambda node: roles.get(node, "")


def names(nodes):
    return [mark.get("name") for node in nodes for mark in node.iter(HP + "bookmark")]


def test_levels_show_in_the_names_and_scraps_have_none():
    nodes, role = paragraphs(("장제목", "머리말", "머리말"), ("차례 제목", "目 次"), ("권제목", "第一卷 山", "第一卷 山"), ("장제목", "第一章 水", "第一章 水"),
                             ("분류", "第一節 風", "第一節 風"), ("본문", "바람이 분다."), ("작은 제목", "所屬", "所屬"), ("소제목", "一, 東山", "一, 東山"),
                             ("장제목", "第二章 水", "第二章 水"), ("색인 제목", "찾아보기"))
    kinds = arrange(nodes, role, True)
    assert names(nodes) == ["◆ 머리말", "◆ 목차", "■ 제1권 산", "●    제1장 수", "○        제1절 풍", "·            1. 동산", "●    제2장 수", "◆ 찾아보기"]
    assert len(kinds) == 8 and hwpx_outline._text(nodes[2]) == "第一卷 山"          # the printed title stays as it is
    nodes, role = paragraphs(("권제목", "第一卷 山"), ("장제목", "第一章 水"))
    arrange(nodes, role, False)
    assert names(nodes) == ["■ 第一卷 山", "●    第一章 水"]


def test_a_chapter_set_as_plain_text_is_marked_only_where_its_number_is_open():
    nodes, role = paragraphs(("장제목", "제1장 산"), ("본문", "제2장 물"), ("본문", "제3장에서는 산을 본다."), ("새 차례 장", "제3장 들"), ("장제목", "제4장 들"))
    arrange(nodes, role, True)
    assert names(nodes) == ["● 제1장 산", "● 제2장 물", "● 제4장 들"]
    for rows in ((("장제목", "제1장 산"), ("본문", "글"), ("본문", "제2장 물"), ("장제목", "제2장 물")),
                 (("장제목", "머리말"), ("본문", "제1장 산"), ("본문", "제2장 물"), ("장제목", "제1장 산"), ("장제목", "제2장 물"))):
        nodes, role = paragraphs(*rows)
        arrange(nodes, role, True)
        assert not any(names([n]) for n in nodes if role(n) == "본문") and names(nodes)[-1] == "● 제2장 물"
    nodes, role = paragraphs(("장제목", "제1장 산"), ("본문", "2부 술에 담근다"), ("본문", "10장 분량의 종이"), ("참고문헌", "제2장 물"))
    arrange(nodes, role, True)
    assert names(nodes) == ["● 제1장 산"]


def test_every_drug_keeps_its_bookmark():
    rows = [("장제목", f"제{n}장 약") for n in range(1, 5)] + [("약재명", t) for t in ("人蔘", "葛", "鹿茸 100", "B12", "황기(黃芪)", "인삼 人蔘")]
    nodes, role = paragraphs(*rows)
    arrange(nodes, role, True)
    assert names(nodes)[4:] == ["·    인삼", "·    갈", "·    녹용 100", "·    B12", "·    황기", "·    인삼 (2)"]


def test_contents_and_index_without_a_title_are_marked_where_they_begin():
    nodes, role = paragraphs(("본문", "글"), ("차례 한 단", "산 …… 1"), ("차례 항목", "물 …… 2"), ("장제목", "제1장 산"), ("약재명", "/·%(10)"), ("약재명", "E· % H I ( K )"), ("색인 표제", "가"), ("색인 항목", "가람 3"))
    arrange(nodes, role, True)
    assert names(nodes) == ["◆ 목차", "● 제1장 산", "◆ 색인"]


def test_other_bookmarks_stay_and_no_name_comes_twice():
    nodes, role = paragraphs(("권제목", "제1권 산"), ("장제목", "제1장 총론", "제1장 총론", "12쪽"), ("권제목", "제2권 물"), ("장제목", "제1장 총론", "제1장 총론 (2)"), ("장제목", "제1장 각론"))
    arrange(nodes, role, True)
    found = names(nodes)
    assert "12쪽" in found and len(set(found)) == len(found) == 6 and "●    제1장 총론 (2)" in found


def test_a_name_in_the_next_paragraph_joins_its_chapter_but_no_other_heading_does():
    nodes, role = paragraphs(("장제목", "제1장", "제1장"), ("장제목", "산과 물", "산과 물"), ("본문", "글"))
    arrange(nodes, role, True)
    assert names(nodes) == ["● 제1장 산과 물"]
    nodes, role = paragraphs(("권제목", "제1권"), ("장제목", "서론"), ("권제목", "제2권"), ("차례 제목", "그림 차례"), ("권제목", "제3권 산 제1장 물"))
    arrange(nodes, role, True)
    assert names(nodes) == ["■ 제1권", "●    서론", "■ 제2권", "◆ 그림 차례", "■ 제3권 산", "●    제1장 물"]
    assert len(names(nodes)) == 6


def test_the_document_without_headings_is_left_alone():
    nodes, role = paragraphs(("본문", "글"), ("", "제목", "제목"))
    assert arrange(nodes, role, True) == [] and names(nodes) == ["제목"]


def test_no_name_begins_with_a_space_or_is_endless():
    nodes, role = paragraphs(("권제목", "제1권"), ("장제목", "제1장 " + "산" * 200), ("분류", "강 " * 90))
    arrange(nodes, role, True)
    assert all(n == n.strip() and len(n) < 90 for n in names(nodes))


@pytest.mark.parametrize("name", ["●    제1장 산수", "■ 제1권 산수"])
def test_the_comparison_reads_the_names_without_signs(name):
    from yeone_ocr.collate.sections import normalize_name
    assert normalize_name(name) == normalize_name(name.lstrip("■● "))


def test_the_printed_title_is_found_behind_its_hangul_bookmark():
    from yeone_ocr.collate.sections import _printed_name
    assert _printed_name("○        제1절 총론", "第一節 總論") == "第一節 總論"
    assert _printed_name("●    제1장 총론 (2)", "第一章 總論") == "第一章 總論"
    assert _printed_name("○ 제2절 산", "第一節 總論") == "" and _printed_name("第一節 總論", "第一節 總論") == "" and _printed_name("12쪽", "산") == ""


def test_headings_the_pages_give_join_the_list_once():
    nodes, role = paragraphs(("장제목", "제1장 약물"), ("본문", "1. 계피 Cinnamomi Cortex"), ("본문", "글 2. 석고 Gypsum 글"), ("장제목", "제2장 응용"))
    page = {id(n): p for n, p in zip(nodes, (1, 1, 2, 3))}
    others = [(3, "장", "제1장 약물", 1), (6, "항목", "1. 계피 Cinnamomi Cortex", 1), (6, "항목", "2. 석고 Gypsum", 2), (6, "항목", "3. 없는 약", 2), (3, "장", "제2장 응용", 3)]
    kept = []
    arrange(nodes, role, True, lambda n: page[id(n)], others, kept)
    assert [r[1:3] for r in kept] == [["제1장 약물", 1], ["1. 계피 Cinnamomi Cortex", 1], ["2. 석고 Gypsum", 2], ["제2장 응용", 3]]
    assert len(names(nodes)) == 4
