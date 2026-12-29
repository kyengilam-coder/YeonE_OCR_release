"""Lines a reader drew in a book: found, lifted for the local engine, and a reason to read the page a second time."""
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2")
from ab_ocr import ocr, pen_lines
from yeone_ocr import ai_economy


def page(upright=False, em=36):
    """Rows of small crosses and boxes in the size and grid of print."""
    image = Image.new("L", (1200, 1600), 255)
    draw = ImageDraw.Draw(image)
    for row in range(16):
        for column in range(24):
            x, y = 120 + column * 40, 150 + row * 80
            if (row * 7 + column * 3) % 5:
                draw.rectangle((x + 4, y + 4, x + em - 6, y + em - 4), outline=0, width=3)
                draw.line((x + em // 2, y + 4, x + em // 2, y + em - 4), fill=0, width=3)
            else:
                draw.line((x + 4, y + em // 2, x + em - 6, y + em // 2), fill=0, width=3)
                draw.line((x + em // 2, y + 2, x + em // 2, y + em - 2), fill=0, width=3)
    return image.transpose(Image.Transpose.ROTATE_90) if upright else image


def underlined(rows=(2, 5, 9), upright=False):
    image = page()
    draw = ImageDraw.Draw(image)
    for row in rows:
        y = 150 + row * 80 + 42
        draw.line([(x, y + round(3 * np.sin(x / 90))) for x in range(150 + row * 10, 700 + row * 20, 6)], fill=30, width=4)
    return image.transpose(Image.Transpose.ROTATE_90) if upright else image


@pytest.mark.parametrize("upright", (False, True))
def test_lines_drawn_beside_the_print_are_found_and_lifted(upright):
    clean, marked = page(upright), underlined(upright=upright)
    found, _em = pen_lines.strokes(marked)
    assert sum(stroke.pen for stroke in found) == 3 and all(stroke.upright == upright for stroke in found)
    plain = np.asarray(pen_lines.without_pen(marked).convert("L"), int)
    before, after = np.asarray(clean, int), np.asarray(marked, int)
    drawn = (after < 128) & (before > 128)
    assert (plain[drawn] < 128).mean() < 0.02                    # the lines are gone ...
    assert (plain[before < 128] < 128).mean() > 0.99             # ... and the print is not


def test_print_alone_is_left_as_it_is():
    assert pen_lines.without_pen(page()) is None and pen_lines.without_pen(page(True)) is None
    assert pen_lines.without_pen(underlined((4,))) is None       # one line: a printed one is as likely
    assert pen_lines.without_pen(Image.new("RGB", (900, 1200), "white")) is None
    assert pen_lines.without_pen(Image.new("RGB", (900, 1200), "black")) is None
    assert pen_lines.without_pen(Image.new("L", (1, 1), 0)) is None


def test_the_rules_of_a_table_and_a_frame_are_not_taken_for_a_readers():
    image = page()
    draw = ImageDraw.Draw(image)
    for y in range(140, 1430, 80):
        draw.line((100, y, 1090, y), fill=0, width=3)
    for x in (100, 430, 760, 1090):
        draw.line((x, 140, x, 1420), fill=0, width=3)
    assert not any(stroke.pen for stroke in pen_lines.strokes(image)[0])


def test_tesseract_gets_its_own_copy_without_the_lines(tmp_path):
    marked, clean, details = tmp_path / "a.png", tmp_path / "b.png", {}
    underlined().save(marked, dpi=(300, 300))
    page().save(clean, dpi=(300, 300))
    before = clean.read_bytes()
    assert ocr._without_pen(marked, details) and details["pen_lines"] == "lifted"
    with Image.open(marked) as image:
        assert image.size == (1200, 1600) and round(image.info["dpi"][0]) == 300
    assert not ocr._without_pen(clean, {}) and clean.read_bytes() == before


class Client:
    """Answers page readings and enlarged places as told; an exception among the answers is raised."""

    def __init__(self, *answers, model="claude-test"):
        self.answers, self.model, self.images = list(answers), model, []

    def request(self, **kwargs):
        self.images.append(kwargs["images"])
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
            answer = {"lines": [answer], "uncertain": []}
        return json.dumps(answer), True, "end_turn", {"input_tokens": 10}, self.model


TEXT = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏" * 3


def read(image, client, engine="", **more):
    return ai_economy.read_economy(image, raw={"text": engine}, direction="horizontal", profile="traditional", client=client, **{"pen": True, **more})


def test_a_marked_page_is_read_again_without_the_lines_and_the_print_decides_where_they_differ():
    wrong = TEXT.replace("洪", "供", 1)
    look = {"answers": [{"id": 1, "seen": "宇宙洪荒日", "printed": "洪", "clear": True}]}
    client = Client(wrong, TEXT, look)
    result = read(underlined(), client)
    assert result["text"] == TEXT and result["verified"] and result["pen"] and result["calls"] == 3
    assert result["open"] == [] and [c["applied"] for c in result["checks"]] == [True]
    assert client.images[0] != client.images[1]
    assert result["usage"]["input_tokens"] == 30
    look["answers"][0]["clear"] = False                                       # hardly seen, but two against one
    result = read(underlined(), Client(wrong, TEXT, look))
    assert result["text"] == TEXT and result["open"] == [(6, 7)]              # corrected, and a person is still shown it
    unclear = Client(wrong, TEXT, {"answers": []})
    result = read(underlined(), unclear)
    assert result["text"] == wrong and (6, 7) in result["open"]              # nobody could tell: a person looks


def test_a_clean_page_costs_one_request_and_equal_readings_cost_no_third():
    clean, same = Client(TEXT), Client(TEXT, TEXT)
    assert read(page(), clean)["calls"] == 1 and "pen" not in read(page(), Client(TEXT))
    assert read(underlined(), same)["calls"] == 2 and not same.answers


def test_the_second_look_is_only_for_those_who_ask_for_it():
    result = read(underlined(), Client(TEXT), pen=False)
    assert result["calls"] == 1 and "pen" not in result


@pytest.mark.parametrize("second", (RuntimeError("한도"), TimeoutError("늦음"), "天地", "가나다라마바사아자차카타파하" * 5))
def test_a_failed_or_useless_second_look_leaves_the_first_reading(second):
    logs = []
    look = {"answers": []}
    result = read(underlined(), Client(TEXT, second, look, look, look, look), log=logs.append)
    assert result["text"] == TEXT and result["verified"] and result["calls"] == 1 and result["pen"] and logs


def test_a_dose_the_engine_saw_otherwise_stays_marked_on_a_marked_page():
    text = "右爲細末每服三錢不可多服忌生冷油膩之物" * 2
    result = read(underlined(), Client(text, text), engine=text.replace("三", "五", 1))
    assert (6, 7) in result["open"]


def test_a_page_is_read_even_when_its_lines_cannot_be_looked_for(monkeypatch):
    monkeypatch.setattr(pen_lines, "without_pen", lambda _image: 1 / 0)
    logs = []
    assert read(underlined(), Client(TEXT), log=logs.append)["text"] == TEXT and logs


def test_differences_stay_marked_when_the_plan_stops_before_the_enlarged_look():
    wrong = TEXT.replace("洪", "供", 1)
    result = read(underlined(), Client(wrong, TEXT, RuntimeError("한도")))
    assert result["text"] == wrong and (6, 7) in result["open"] and result["check_failure"] and result["usage"]["input_tokens"] == 20


def test_an_enlarged_look_at_another_place_is_no_vote():
    wrong = TEXT.replace("洪", "供", 1)
    look = {"answers": [{"id": 1, "seen": "甲乙洪丙丁", "printed": "洪", "clear": False}]}
    result = read(underlined(), Client(wrong, TEXT, look))
    assert result["text"] == wrong and (6, 7) in result["open"]


def test_a_stopped_run_is_not_a_failed_reading():
    from yeone_ocr.comparison_ai import AIReviewCancelled
    with pytest.raises(AIReviewCancelled):
        read(underlined(), Client(TEXT, AIReviewCancelled("취소")))
