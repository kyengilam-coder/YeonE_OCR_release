"""Where one printed line of Korean goes on in the next, the book's own spacing decides."""
import random

from yeone_ocr.page_structure import join_lines, words_of

NOUNS = "바람 기운 사람 마을 구름 나무 골짜기 형세 물길 바위".split()
VERBS = "모인다 흩어진다 머무른다 돌아온다 이어진다 드러난다".split()


def book(spaced=True):
    pick = random.Random(3)
    lines = [" ".join(f"{pick.choice(NOUNS)}{p}" for p in ("은", "에서", "으로")) + f" {pick.choice(VERBS)}." for _ in range(120)]
    return [line if spaced else line.replace(" ", "") for line in lines]


def test_a_word_cut_in_two_is_mended_and_two_words_stay_two():
    words = words_of(book())
    assert words.weights is not None
    assert join_lines(["골짜기에서 바", "람으로 모인다."], words) == "골짜기에서 바람으로 모인다."
    assert join_lines(["형세는 마을에서", "물길으로 이어진다."], words) == "형세는 마을에서 물길으로 이어진다."


def test_a_book_printed_without_spaces_gets_none():
    words = words_of(book(spaced=False))
    assert join_lines(["바람은마을에서", "구름으로모인다."], words) == "바람은마을에서구름으로모인다."


def test_little_korean_leaves_it_to_the_rules():
    lines = ["人蔘은 甘草와 함께", "쓴다."]
    words = words_of(lines)
    assert words.weights is None and join_lines(lines, words) == join_lines(lines, dict(words))


def test_the_same_book_always_gives_the_same_spacing():
    assert words_of(book()).digest == words_of(book()).digest != ""


def test_letters_are_never_lost():
    pieces = ["골짜기에서 바", "", "람으로", "人蔘 甘草", "(蓇葖果)는 물", "을 만난다"]
    assert "".join(join_lines(pieces, words_of(book())).split()) == "".join("".join(pieces).split())
