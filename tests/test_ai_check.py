"""Two independent AI readings, the enlarged second look, and what goes into the document."""
import json

from PIL import Image

from yeone_ocr import ai_check


def reading(text, uncertain=()):
    return {"text": text, "uncertain": list(uncertain), "model": "test", "cached": False, "usage": {}}


class Looker:
    subscription = True

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def request(self, **kwargs):
        self.sent.append(kwargs)
        return json.dumps({"answers": self.answers.pop(0)}), True, "end_turn", {"input_tokens": 1}, "test"


def check(first, second, engine, *answers):
    client = Looker(*answers)
    words, at = [], 0
    for char in engine:
        words.append({"text": char, "bbox": [at * 40, 40, at * 40 + 36, 76]})
        at += 1
    result = ai_check.check_page(Image.new("RGB", (40 * len(engine) + 80, 120), "white"), first, second,
                                 {"text": engine, "words": words}, direction="horizontal", client=client, model="test")
    return result, client


def test_places_where_the_readings_differ_are_found_and_the_same_glyph_is_not():
    items, long = ai_check.doubts("天地玄黃宇宙洪荒", "天地玄黃字宙洪荒", (), "")
    assert [(i["start"], i["options"][:2]) for i in items] == [(4, ["宇", "字"])] and not long
    assert ai_check.doubts("天地玄黃", "天地玄黃", (), "天地玄黃") == ([], [])


def test_equal_readings_are_verified_and_unequal_ones_are_not():
    text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
    assert check(reading(text), reading(text), text)[0]["verified"]
    assert not check(reading(text), reading(text[:8] + "寒來暑往秋收冬藏閏餘成歲律呂調陽"), text)[0]["verified"]


def test_a_page_of_a_few_words_is_verified_despite_one_different_glyph():
    assert ai_check._agree("天地玄黃宇宙", "天地玄黃字宙", 5 / 6, []) and not ai_check._agree("天地", "日月", 0.0, [])


def test_one_enlarged_look_does_not_overrule_two_equal_readings():
    text = "天地咸黃宇宙洪荒"
    seen = [{"id": 1, "seen": "地威黃", "printed": "威", "clear": True}]
    other = [{"id": 1, "seen": "地咸黃", "printed": "咸", "clear": True}]
    kept, client = check(reading(text), reading(text), text.replace("咸", "威"), seen, other)
    assert kept["text"] == text and len(client.sent) == 2 and kept["open"]          # marked, not changed
    changed, _ = check(reading(text), reading(text), text.replace("咸", "威"), seen, seen)
    assert changed["text"] == text.replace("咸", "威")


def test_an_answer_from_the_wrong_place_is_not_used():
    text = "天地玄黃宇宙洪荒"
    wrong = [{"id": 1, "seen": "日字月", "printed": "字", "clear": True}]
    result, _ = check(reading(text), reading(text.replace("宇", "字")), text, wrong)
    assert result["text"] == text and result["open"]


def test_an_unused_syllable_loses_when_the_print_does_not_settle_it():
    assert not ai_check._standard("핟") and ai_check._standard("함쫓")
    assert ai_check._likelier({"options": ["핟", "함"]}) == "함"
    assert ai_check._likelier({"options": ["가", "나"]}) == "가"
    assert ai_check._likelier({"options": ["가", "나"], "engine": "나"}) == "나"


def test_the_document_text_keeps_the_ai_characters_and_marks_what_stayed_open():
    page = {**reading("天地玄黃 宇宙洪荒"), "agreement": 1.0, "open": [(2, 3)], "long": 0, "checks": []}
    text, red, summary = ai_check.compose("天地玄黃\n宇宙洪荒", page)
    assert "".join(text.split()) == "天地玄黃宇宙洪荒" and [text[a:b] for a, b in red] == ["玄"]
    marks = ai_check.grades(text, red)
    assert summary["used"] and summary["policy"] == ai_check.CHECK_VERSION
    assert [(m["region_id"], m["start"], m["end"], m["grade"]) for m in marks] == [("local-line-1", 2, 3, "red")]


def test_the_three_readings_never_look_at_the_same_strips():
    from yeone_ocr import ai_page
    for size in range(3, 9000):
        assert len({ai_page._pieces(size, t) for t in (ai_page.STRIP, ai_page.SECOND_STRIP, ai_check.THIRD_STRIP)}) == 3


def test_a_disagreement_is_settled_by_a_real_third_reading(tmp_path):
    from PIL import ImageDraw
    good, wrong = "天地玄黃宇宙洪荒日月盈昃辰宿列張", "寒來暑往秋收冬藏閏餘成歲律呂調陽"
    for height in (1000, 1300, 2000, 2800):
        page = Image.new("RGB", (900, height + 80), "white")
        draw = ImageDraw.Draw(page)
        for y in range(40, height + 40, 50):
            draw.rectangle((40, y, 860, y + 20), fill="black")
        counts = []

        class Client:
            subscription = True

            def request(self, **kwargs):
                counts.append(len(kwargs["images"]))
                text = good if len(kwargs["images"]) - 1 != ai_check_second(height) else wrong
                return json.dumps({"lines": [text], "uncertain": []}), True, "end_turn", {}, "test"

        def ai_check_second(_height):
            from yeone_ocr import ai_page
            ink = ai_page.strips(page, "horizontal", ai_page.SECOND_STRIP)[1]
            return len(ink)
        result = ai_check.read_checked(page, raw=None, direction="horizontal", profile="traditional", client=Client(),
                                       model="test", cache_dir=tmp_path / str(height))
        assert len(counts) == 3 and len(set(counts)) == 3
        assert result["verified"] and result["text"] == good


def test_a_line_only_one_reading_has_at_the_very_top_is_asked_about():
    items, _long = ai_check.doubts("天地玄黃宇宙洪荒", "第一章總論天地玄黃宇宙洪荒")
    assert [(i["start"], i["end"], i["options"]) for i in items] == [(0, 1, ["天", "第一章總論天"])]
    items, _long = ai_check.doubts("第一章總論天地玄黃宇宙洪荒", "天地玄黃宇宙洪荒")
    assert [(i["start"], i["end"], i["options"]) for i in items] == [(0, 6, ["第一章總論天", "天"])]


def test_every_difference_between_the_readings_is_asked_about_or_left_open():
    first = "".join(chr(0x4e00 + i) for i in range(1200))
    second = "".join("口" if i % 25 == 3 else c for i, c in enumerate(first))
    items, long = ai_check.doubts(first, second)
    assert len(items) == 48 > ai_check.MAX_ITEMS and not long
    second = "".join("口" if i % 12 == 3 else c for i, c in enumerate(first))
    items, long = ai_check.doubts(first, second)
    assert len(items) == ai_check.MAX_READINGS and len(items) + len(long) == 100


def test_text_only_the_engine_has_is_reported_wherever_it_is():
    body = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏"
    extra = "閏餘成歲律呂調陽雲騰致雨露結爲霜"
    page = {**reading(body), "agreement": 1.0, "open": [], "checks": []}
    for engine in (body[:12] + "\n" + extra + "\n" + body[12:], extra[:8] + "\n" + extra[8:] + "\n" + body,
                   body + "\n" + extra[:8] + "\n" + extra[8:]):
        _text, red, summary = ai_check.compose(engine, page)
        assert summary["engine_only"] == [extra] and red
    # One line at the top or the bottom is a running head or a page number.
    for engine in (body, "104 開寶本草玉石等部上品卷第三\n" + body, body + "\n- 104 -"):
        assert ai_check.compose(engine, page)[2]["engine_only"] == []


def test_lines_the_engine_missed_get_their_own_place():
    from yeone_ocr.local_reading import reading_from_run
    lines = ["天地玄黃宇宙洪荒", "日月盈昃辰宿列張", "寒來暑往秋收冬藏", "閏餘成歲律呂調陽", "雲騰致雨露結爲霜"]

    def boxes(kept, texts):
        raw = {"text": "\n".join(texts), "image_width": 1000, "image_height": 1000,
               "words": [{"text": t, "bbox": [100, 100 + 90 * k, 500, 150 + 90 * k]} for k, t in zip(kept, texts)]}
        return [r.bbox for r in reading_from_run(raw, 1, "horizontal", text="\n".join(lines), spread=True).regions]
    assert [b[0] for b in boxes((0, 1, 3, 4), [lines[i] for i in (0, 1, 3, 4)])] == [100, 190, 240, 370, 460]
    assert boxes((0, 1), ["夫三口卜丨一乙曰", "干工土士王玉主五"]) == [[0, 0, 1000, 1000]] * 5
    assert [b[0] for b in boxes(range(5), ["夫三口卜丨一乙曰"] * 5)] == [100, 190, 280, 370, 460]      # places kept


def test_a_lone_old_vowel_is_the_middle_dot():
    from yeone_ocr.ai_page import _middle_dot
    assert _middle_dot("수평ㆍ수직 봄\u119e가을") == "수평·수직 봄·가을" and _middle_dot("ᄆ\u119e슴 ㄱㆍ") == "ᄆ\u119e슴 ㄱㆍ"


def test_an_engine_that_crosses_columns_does_not_report_text_the_reading_has():
    left = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏"
    right = "閏餘成歲律呂調陽雲騰致雨露結爲霜金生麗水玉出崑岡"
    lost = "劍號巨闕珠稱夜光果珍李柰菜重芥薑"
    page = {**reading(left + "\n" + right), "agreement": 1.0, "open": [], "checks": []}
    engine = "\n".join(a for i in range(0, 24, 12) for a in (left[i:i + 12], right[i:i + 12]))
    assert ai_check.compose(engine, page)[2]["engine_only"] == []
    engine = "\n".join((left[:12], right[:12], lost, left[12:], right[12:]))
    assert any(lost in text for text in ai_check.compose(engine, page)[2]["engine_only"])


def test_the_finer_strips_are_the_text_where_the_print_settles_nothing(tmp_path, monkeypatch):
    from yeone_ocr import ai_page
    text = "天地玄黃宇宙洪荒日月盈昃"
    monkeypatch.setattr(ai_page, "read_page", lambda _image, strip, **_kwargs: reading(
        text if strip == ai_page.SECOND_STRIP else text.replace("宇", "字")))
    client = Looker([{"id": 1, "seen": "黃字宙", "printed": "字", "clear": False}])
    result = ai_check.read_checked(Image.new("RGB", (900, 1200), "white"), raw=None, direction="horizontal",
                                   profile="traditional", client=client, model="test")
    assert result["verified"] and result["text"] == text and result["open"] == [(4, 5)]


def test_characters_are_placed_along_the_printed_lines_without_an_engine():
    from PIL import ImageDraw
    from yeone_ocr import line_places
    face = ai_check._face(36)
    lines = ["天地玄黃宇宙洪荒日月盈昃辰宿列張", "寒來暑往秋收冬藏閏餘成歲", "律呂調陽雲騰致雨露結爲霜金生麗水", "玉出崑岡劍號"]
    for columns, direction in ((1, "horizontal"), (2, "horizontal"), (1, "vertical")):
        page, spots = Image.new("L", (1500, 1000), 255), []
        draw = ImageDraw.Draw(page)
        for column in range(columns):
            for row, line in enumerate(lines):
                for k, char in enumerate(line):
                    x, y = ((1300 - 70 * row, 80 + 42 * k) if direction == "vertical" else
                            (80 + 730 * column + 38 * k, 80 + 70 * row))
                    draw.text((x, y), char, font=face, fill=0)
                    spots.append((x + 18, y + 22))
        where = line_places.places(page, "\n".join(lines * columns), direction)
        for index, (x, y) in enumerate(spots):
            box = where(index, index + 1)
            assert box and box[0] <= x <= box[2] and box[1] <= y <= box[3], (columns, direction, index)
            assert min(box[2] - box[0], box[3] - box[1]) < 80
    assert line_places.places(Image.new("L", (400, 400), 255), "天地", "horizontal")(0, 1) is None
