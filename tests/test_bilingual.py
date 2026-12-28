"""Classical Chinese originals and their Korean translation in the typeset document."""
import re

import pytest

from yeone_ocr.bilingual import cut, is_edition, is_original, set_apart

ORIGINAL = "葬者乘生氣也. 五氣行乎地中發而生乎萬物."
KOREAN = "장사를 지낸다는 것은 생기를 타는 일이다. 다섯 가지 기운이 땅속을 흐르다가 피어나면 만물을 낳는다."


class Styles:
    def get(self, role):
        return "출판 " + role


def row(text, role="본문", **extra):
    return dict(base=1, style="출판 " + role, page_break="flow", pieces=[dict(id=0, text=text)], _role=role, **extra)


def test_original_and_translation_in_one_paragraph_are_cut():
    assert cut(ORIGINAL + " " + KOREAN) == [("원문", ORIGINAL), ("본문", KOREAN)]


def test_an_unpunctuated_original_ends_where_korean_begins():
    parts = cut("夫陰陽之氣噫而爲風升而爲雲降而爲雨 무릇 음양의 기는 내뿜으면 바람이 된다.")
    assert [role for role, _ in parts] == ["원문", "본문"]


@pytest.mark.parametrize("text", [
    "氣乘風則散하고 界水則止하나니 古人이 聚之使不散하며 行之使有止라 故로 謂之風水니라.",
    "外氣橫形하야 內氣止生이라 하니 蓋言此也니라.",
])
def test_reading_particles_belong_to_the_original(text):
    assert is_original(text)


@pytest.mark.parametrize("text", [
    "後二杖法은 凶하므로 되도록이면 避해야 하겠기로 垂戒라 하는 것이다.",
    "縮杖一法은 곧 高點穴法이다.",
    "又 倒杖法 가운데는 穿, 對, 截等 三杖法은 모두 中停取穴法인 것이다.",
    "當歸 川芎 白芍 各一錢, 人蔘 三兩",
    "人蔘 白朮 茯苓 甘草 當歸 川芎", "李滉 李珥 宋時烈 金長生 趙光祖", "論語 孟子 大學 中庸 詩經", "甲子年 乙丑年 丙寅年 丁卯年",
    "一九四五年 八月 十五日 光復. 一九四八年 八月 十五日 政府 樹立.",
    "大韓民國 臨時政府 樹立 記念 特別 展示會 서울 광화문에서 열렸다.",
    "공자는 제자들에게 말하였다. 學而時習之不亦說乎有朋自遠方來. 이 말은 배움의 기쁨을 뜻한다.",
    "龍虎가 一長一短하고 堂氣가 必히 寬한데 邊方이 長하면 穴을 向의 長邊에다 定함이 마땅하니",
])
def test_modern_korean_in_mixed_script_and_drug_lists_are_not_originals(text):
    assert [role for role, _ in cut(text)] == ["본문"]


def test_only_a_book_with_several_pairs_counts():
    assert is_edition([ORIGINAL, KOREAN] * 3)
    assert not is_edition([ORIGINAL, KOREAN, KOREAN])
    assert not is_edition([ORIGINAL] * 30)


def test_rows_keep_every_character_and_their_page_control():
    rows = [dict(row(ORIGINAL + " " + KOREAN), page_break="start"), row(KOREAN), row("가, 生氣의 뜻", "소제목"), row(KOREAN)]
    out = set_apart(Styles(), rows)
    assert [r["_role"] for r in out] == ["원문", "번역문", "본문", "소제목", "본문"]
    assert [r["page_break"] for r in out] == ["start", "flow", "flow", "flow", "flow"]
    flat = lambda rs: re.sub(r"\s", "", "".join(r["pieces"][0]["text"] for r in rs))
    assert flat(out) == flat(rows)


def test_a_paragraph_going_on_from_the_page_before_is_not_taken_for_an_original():
    out = set_apart(Styles(), [row("之山水而止也. " + KOREAN, _joins=True)], before="본문")
    assert [r["_role"] for r in out] == ["본문"]
    assert set_apart(Styles(), [row(KOREAN, _joins=True)], before="번역문")[0]["_role"] == "번역문"


def test_lists_and_quotations_do_not_make_a_book_an_edition():
    drugs = ["人蔘 白朮 茯苓 甘草 當歸 川芎", "기를 보하고 비장을 튼튼하게 하는 약재들이다."]
    assert not is_edition(drugs * 5)
    assert not is_edition([ORIGINAL, KOREAN] * 3 + [KOREAN] * 300)


def test_the_number_of_a_passage_stays_with_it():
    assert cut("가. " + ORIGINAL + " " + KOREAN) == [("원문", "가. " + ORIGINAL), ("본문", KOREAN)]
    assert cut("一. " + ORIGINAL)[0] == ("원문", "一. " + ORIGINAL)


def test_regular_verse_is_an_original():
    assert cut("山中無曆日, 寒盡不知年. 산속에는 달력이 없으니 추위가 다해도 해를 모른다.")[0][0] == "원문"


def test_a_translation_cut_short_goes_on_in_the_next_paragraph():
    rows = [row(ORIGINAL), row("장사는 생기를 타는 일이다."), row("기운이 땅속을 흐르다가 피어나면 만물을 낳는 것이다."), row("이 구절은 책의 바탕이 되는 말이다.")]
    assert [r["_role"] for r in set_apart(Styles(), rows)] == ["원문", "번역문", "번역문", "본문"]


def test_an_original_and_its_translation_go_on_over_the_page():
    out = set_apart(Styles(), [row("而爲生氣. " + KOREAN, "계속")], before="원문")
    assert [r["_role"] for r in out] == ["원문", "번역문"] and out[0]["_goes_on"]
    assert set_apart(Styles(), [row(KOREAN, "계속")], before="원문")[0]["_role"] == "번역문"


def test_the_halves_of_an_original_are_joined():
    from types import SimpleNamespace
    from yeone_ocr.publication import _join
    last = row("夫陰陽之氣噫而爲風升而爲雲", "원문")
    plans = [(1, dict(edits=[dict(start=1, end=1, rows=[last])]))]
    rows = set_apart(Styles(), [row("降而爲雨行乎地中而爲生氣. " + KOREAN, "계속")], before="원문")
    assert _join(plans, 2, [SimpleNamespace(id=2)], rows)
    assert last["pieces"][0]["text"] == "夫陰陽之氣噫而爲風升而爲雲降而爲雨行乎地中而爲生氣." and [r["_role"] for r in rows] == ["번역문"]


def test_alignment_chosen_by_the_user_holds_for_every_kind_of_body_text():
    from yeone_ocr.publication_styles import Appearance
    roles = ("본문", "작은 본문", "큰 본문", "원문", "번역문")
    assert {Appearance(11.5, 180, {"align": "LEFT"}).align(r) for r in roles} == {"LEFT"}
    assert {Appearance(11.5, 180, {"align": "JUSTIFY"}).align(r) for r in roles} == {"JUSTIFY"}
    assert {r: Appearance(11.5, 180, {}).align(r) for r in roles} == {**dict.fromkeys(roles, "JUSTIFY"), "원문": "LEFT"}   # verses keep their phrases


def test_every_level_of_heading_gets_a_bookmark():
    from yeone_ocr.publication import MARKED
    assert {"소제목", "작은 제목", "세부 제목"} <= MARKED
