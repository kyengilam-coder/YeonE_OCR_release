"""Pages that came out as noise are found, and nothing else is. All text here is made up."""
import pytest

from yeone_ocr.garbled import garbled_pages, spans

CLEAN = "산은 높고 물은 깊으니 바람이 골짜기를 지나며 나무를 흔든다. 물가의 돌은 둥글고 산길의 돌은 모가 난다. "
NOISE = "콩뎌퓨 두르커, 냅찬쥬 \\ 혹 벼믈가 0 라더니, ; 쿡쳐보늘지 _ 노이 퓹 샌 두 < 흔더지 QX 鯨帆 6 멘처롱지 @ 킷뎌푸의쟁낱 "
CHINESE = "山高水長;谷深林密。“石圓者近水”,“石方者近山”;凡三十二種,取10g,水煎服。[1] 春風過谷,林木皆動;"


def record(number, text, **more):
    return {"pdf_page": number, "local_first": {"ai_page": None, **more},
            "merged": {"regions": [{"paragraphs": [{"columns": [{"text": text}]}]}]}}


@pytest.mark.parametrize("clean", [CLEAN, CHINESE])
def test_only_the_noise_is_found(clean):
    book = [record(n, clean * 4) for n in range(1, 9)]
    assert garbled_pages(book) == []
    assert garbled_pages([*book, record(9, NOISE * 2), record(10, clean + NOISE * 3)]) == [9, 10]


def test_a_page_the_ai_read_a_short_page_and_an_older_record_are_left():
    other = record(4, NOISE * 2)
    del other["local_first"]
    book = [record(1, CLEAN * 4), record(2, NOISE * 2, ai_page={"checks": []}), record(3, "0 ; NN"), other]
    assert garbled_pages(book) == []


def test_a_few_tangled_lines_on_a_good_page_are_found():
    book = [record(n, CLEAN * 4) for n in range(1, 25)]
    bad = "퓨른鯨帆橙燈겨쿠麥繩椅컵묘籠펴쟁棚豚麵캐둥뵤 뎌쿡麵椅는橙籠帆쟁豚繩펴麥燈쿠棚낱겨."
    assert garbled_pages([*book, record(25, CLEAN * 3 + bad)]) == [25]
    assert garbled_pages([*book, record(25, CLEAN * 3 + "山은 높고 水는 깊으니 風이 谷을 지난다. 이는 古人의 말이다.")]) == []


def test_the_book_tells_what_is_strange_and_only_the_chosen_pages_are_named():
    plain = "가을 하늘은 맑고 1 바람은 서늘하다. 비타민 C 와 A 는 채소에 많다. 들판의 벼는 누렇게 익어 고개를 숙인다. 농부는 낫을 갈아 둔다. "
    plain += "저녁이면 마을 어귀에 연기가 오르고 아이들은 집으로 돌아온다. 달이 뜨면 할머니는 옛이야기를 들려준다."
    assert garbled_pages([record(1, plain)]) == []
    book = [record(n, CLEAN * 4) for n in range(1, 9)]
    assert garbled_pages([*book, record(9, NOISE * 2), record(10, NOISE * 2)], {1, 10}) == [10]


def test_page_numbers_are_told_in_spans():
    assert spans([1, 2, 3, 7, 9, 10]) == "1-3, 7, 9-10"
