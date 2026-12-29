"""The AI marks the paragraphs of a book; the letters stay as they were read. All texts here are invented."""
import json
import re

import pytest

from yeone_ocr import ai_editor

KOREAN = "가을 들판에 바람이 불어오니 곡식이 익어 가는 소리가 들린다"


class Client:
    available = True

    def __init__(self, marks):
        self.marks, self.prompts = marks, []

    def request(self, *, prompt, images, **_):
        assert images == []
        self.prompts.append(prompt)
        marks = self.marks(prompt) if callable(self.marks) else self.marks
        if isinstance(marks, Exception):
            raise marks
        return json.dumps({"marks": marks}), True, None


def edit(pages, marks, **options):
    client = Client(marks)
    edited, aside, failed, asked = ai_editor.edit(pages, client, "m", log=lambda *_: None, **options)
    return client, {n: [(g.role, g.text) for g in page[3]] for n, page in edited.items()}, aside, failed, asked


def letters(texts):
    return sorted(c for c in "".join(texts) if c.isalnum())


def flat(rows):
    """Without the spaces: where printed lines meet, word_gaps decides."""
    return [(role, "".join(text.split())) for role, text in rows]


def test_roles_paragraphs_and_a_cut_within_a_line():
    pages = {1: ["第一章 가을 들", "秋風吹野. 五穀自熟.", KOREAN + ".", "그래서 사람들이 모였다. 다음 날에는", "비가 왔다."]}
    _c, out, aside, failed, asked = edit(pages, "1 C\n2 O\n3 R\n4 B\n4 B @다음 날")
    assert [r for r, _t in out[1]] == ["장제목", "원문", "번역문", "본문", "본문"]
    assert out[1][-1][1] == "다음 날에는 비가 왔다."
    assert (aside, failed, asked) == ([], [], 1)
    assert letters(t for _r, t in out[1]) == letters(pages[1])


def test_a_paragraph_goes_on_over_the_page_and_past_a_page_number():
    pages = {1: [KOREAN, "- 7 -"], 2: ["그리고 저녁이 되었다."]}
    client = Client("1 B\n2 X\n3 J")
    edited, *_ = ai_editor.edit(pages, client, "m", log=lambda *_: None)
    assert [g.role for g in edited[1][3]] == ["본문", "쪽머리"]
    assert edited[2][3][0].joins and edited[2][3][0].role == "본문"


def test_noise_is_set_aside_but_sentences_are_kept():
    pages = {1: ["오오 =. % N\\ 7 ;; ANN", "秋風吹野五穀熟, 農夫負擔歸故鄕.", "山 水", KOREAN + "."]}
    _c, out, aside, *_ = edit(pages, "1 Z\n2 Z\n3 Z\n4 B")
    assert aside == [(1, "오오 =. % N\\ 7 ;; ANN", "Z")]
    assert [r for r, _t in out[1]] == ["쪽머리", "원문", "그림 속 글자", "본문"]


def test_a_printed_line_is_not_dropped_as_a_page_number():
    pages = {1: [KOREAN + ".", "세상에 하나뿐인 문장이다"]}
    _c, out, aside, *_ = edit(pages, "1 B\n2 X")
    assert letters(t for _r, t in out[1]) == letters(pages[1]) and aside == []


def test_contents_get_their_page_numbers():
    pages = {1: ["차례", "첫째 이야기 三一", "둘째 이야기 四五"]}
    _c, out, *_ = edit(pages, "1 C\n2 I\n2 p @三一\n3 I\n3 p @四五")
    assert out[1] == [("차례 제목", "차례"), ("차례 한 단", "첫째 이야기\t三一"), ("차례 한 단", "둘째 이야기\t四五")]


@pytest.mark.parametrize("marks", ["", "nonsense", "99 B"])
def test_an_answer_that_does_not_fit_leaves_the_pages_to_the_program(marks):
    client, out, _a, failed, _n = edit({1: [KOREAN]}, marks)
    assert out == {} and len(failed) == 1 and len(client.prompts) == 2


def test_one_failed_part_does_not_touch_the_others():
    pages = {n: [f"{KOREAN} {n}." * 300] for n in (1, 2, 3)}
    _c, out, _a, failed, asked = edit(pages, lambda p: ValueError("끊김") if f"{KOREAN} 2." in p.split("Lines:")[1] else "1 B")
    assert sorted(out) == [1, 3] and [f[:2] for f in failed] == [(2, 2)] and asked == 2


def test_answers_are_kept_and_not_asked_for_again(tmp_path):
    pages = {1: [KOREAN + "."]}
    assert edit(pages, "1 B", cache=tmp_path)[4] == 1
    client, out, _a, _f, asked = edit(pages, "1 H", cache=tmp_path)
    assert asked == 0 and client.prompts == [] and out[1][0][0] == "본문"


def test_every_letter_of_any_marks_is_in_the_page_or_set_aside():
    import random
    draw = random.Random(3)
    codes = "TWPVCSHhORBNGQIpDXZJ"
    for _ in range(300):
        pages = {n: ["".join(draw.choice("가나다라 秋風野熟,. AB7-") for _ in range(draw.randint(1, 40))) for _ in range(draw.randint(1, 7))] for n in (1, 2, 3)}
        count = sum(map(len, pages.values()))
        marks = "\n".join(f"{k} {draw.choice(codes)}" for k in range(1, count + 1) if draw.random() < .7) or "1 B"
        client = Client(marks)
        edited, aside, _f, _n = ai_editor.edit(pages, client, "m", log=lambda *_: None)
        got = [t for page in edited.values() for g in page[3] for t in [g.text]]
        assert letters(got) == letters(line for page in pages.values() for line in page)
        for number, page in edited.items():                       # and every stretch of every line stands in one group
            hidden = sorted(g.text for g in page[3] if g.role == "쪽머리" and any(c.isalnum() for c in g.text))
            assert hidden == sorted(t for n, t, _c in aside if n == number and any(c.isalnum() for c in t))          # nothing is left out in silence
            assert sorted(re.sub(r"\s", "", "".join(t for _i, t in page[0]))) == sorted(re.sub(r"\s", "", "".join(pages[number])))


def test_a_number_that_belongs_to_the_text_stays():
    pages = {1: [KOREAN + " 그해는 서기"], 2: ["1994", "년이었고 비가 많았다."], 3: ["(一)", KOREAN + "."]}
    _c, out, aside, *_ = edit(pages, "1 B\n4 X\n5 B")
    assert aside == [] and out[2][0][1].startswith("1994") and out[3][0][1] == "(一)"


def test_quoted_words_over_the_end_of_a_line_are_found():
    pages = {1: [KOREAN + ". 秋風", "吹野五穀自熟農夫歸鄕. 가을바람이", "들에 불었다."]}
    _c, out, *_ = edit(pages, "1 B\n2 O @秋風吹野\n3 R @가을바람이")
    assert flat(out[1]) == flat([("본문", KOREAN + "."), ("원문", "秋風吹野五穀自熟農夫歸鄕."), ("번역문", "가을바람이 들에 불었다.")])


def test_korean_is_never_taken_for_chinese():
    assert not ai_editor._HAN.search("가힣") and ai_editor._HAN.search("山") and ai_editor._HAN.search("\uf900")
    _c, out, *_ = edit({1: ["나무 아래에서 할머니가 옛날이야기를, 들려주셨다"]}, "1 O")
    assert out[1][0][0] == "본문"


def test_headings_agree_within_their_chapter_only():
    text = {"S": ["一· 봄 노래", "二· 여름 노래", "三, 가을 노래", "四, 겨울 노래"], "H": ["一, 물", "二, 불", "三, 흙", "四, 나무", "五, 쇠"]}
    lines = ["第一章 노래", *text["S"], "第二章 다섯", *text["H"]]
    _c, out, *_ = edit({1: lines}, "\n".join(f"{k} {c}" for k, c in enumerate("CSSSSCHHHHH", 1)))
    assert [r for r, _t in out[1]] == ["장제목", *["분류"] * 4, "장제목", *["소제목"] * 5]


def test_the_end_of_a_sentence_leaves_the_heading():
    _c, out, *_ = edit({1: [KOREAN + " 하여", "집안이 크게 번창한다．第二 봄 노래"]}, "1 B\n2 H")
    assert flat(out[1]) == flat([("본문", KOREAN + " 하여 집안이 크게 번창한다．"), ("소제목", "第二 봄 노래")])


def test_words_stay_apart_on_a_page_that_is_not_set_glyph_by_glyph():
    _c, out, *_ = edit({1: [KOREAN + ".", "이 두 산 사이"]}, "1 B\n2 B")
    assert out[1][1][1] == "이 두 산 사이"


def test_an_unmarked_line_after_a_contents_number_is_an_entry():
    _c, out, *_ = edit({1: ["첫째 이야기 三一", "아름다운 부록 이야기"]}, "1 I\n1 p @三一")
    assert [t for _r, t in out[1]] == ["첫째 이야기\t三一", "아름다운 부록 이야기"]


def test_a_stop_in_the_last_part_stops_the_build():
    stopped = []
    def marks(_prompt):
        stopped.append(1)
        return ValueError("중지")
    with pytest.raises(InterruptedError):
        edit({1: [KOREAN]}, marks, stop=lambda: bool(stopped))


def test_another_page_range_uses_the_kept_answers(tmp_path):
    pages = {n: [f"{KOREAN} {n}."] for n in range(1, 61)}
    assert edit(pages, "1 B", cache=tmp_path)[4] == 3
    del pages[3]
    assert edit(pages, "1 B", cache=tmp_path)[4] == 1


def screen(**held):
    class Held:
        def __init__(self, value): self.value = value
        def get(self): return self.value

    class App:
        pass
    app = App()
    app.cfg = held.pop("cfg", {})
    for name, value in held.items():
        setattr(app, name, Held(value))
    return app


@pytest.mark.parametrize("cfg, expected", [
    ({}, "auto"), ({"local_ai_plan": "claude"}, "claude"), ({"ocr_strategy": "local-fast"}, "off"),
    ({"local_ai_review": False}, "off"), ({"local_ai_subscription": False}, "off")])
def test_the_text_is_sent_only_where_the_reading_may_use_ai(cfg, expected):
    from yeone_ocr.gui_hwpx_layout import editor_choice
    assert editor_choice(screen(cfg=cfg, v_hwpx_editor_ai=True)) == expected
    assert editor_choice(screen(cfg=cfg, v_hwpx_editor_ai=False)) == "off"


def test_the_books_own_choice_is_kept():
    from yeone_ocr.state import clean_book_values
    assert clean_book_values({"hwpx_editor_ai": False}).get("hwpx_editor_ai") is False


def test_the_typeface_is_never_installed_by_tests_or_elsewhere_than_windows():
    from yeone_ocr import book_font
    assert book_font.ensure(lambda *_: pytest.fail("installed")) is False and book_font.FILE.is_file()


def test_running_text_called_a_contents_is_text_again():
    from yeone_ocr.ai_editor import assemble
    prose = ["제2장 산과 물"] + ["물은 낮은 곳으로 흐르고 바람은 골짜기를 지나며"] * 6
    contents = ["목차"] + [f"제{k}장 산과 물의 이치를 논하는 글 {k}" for k in range(1, 7)]
    marks = lambda lines: [(k, 0, len(t), "I") for k, t in enumerate(lines)]
    pages, _aside = assemble({1: contents, 2: prose, 3: prose[1:]}, {1: marks(contents), 2: marks(prose), 3: marks(prose[1:])})
    assert [pages[n][1] for n in (1, 2, 3)] == ["차례", "본문", "본문"]
    assert pages[2][3][0].role == "장제목"
    assert assemble({1: contents[1:]}, {1: marks(contents[1:])})[0][1][1] == "차례"          # without its title and numbers
