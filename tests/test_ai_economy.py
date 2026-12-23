"""Which model reads a page, and when one reading is not enough."""
import json

import numpy as np
from PIL import Image

from yeone_ocr import ai_economy


def page(noise=0, paper=255, ink=0):
    gray = np.full((400, 400), float(paper))
    gray[100:300:20, 40:360] = ink
    gray[101:301:20, 40:360] = ink
    if noise:
        gray += np.random.default_rng(0).normal(0, noise, gray.shape)
    return Image.fromarray(gray.clip(0, 255).astype("uint8"))


class Client:
    def __init__(self, *answers, model="claude-test"):
        self.answers, self.model, self.sent = list(answers), model, []

    def request(self, **kwargs):
        self.sent.append((kwargs["model_name"], kwargs.get("effort")))
        text, uncertain = self.answers.pop(0)
        return json.dumps({"lines": [text], "uncertain": uncertain}), True, "end_turn", {"input_tokens": 10}, self.model


def read(image, client, engine=""):
    return ai_economy.read_economy(image, raw={"text": engine}, direction="horizontal", profile="traditional", client=client)


def test_every_page_is_read_once_by_the_most_accurate_model_and_a_poor_scan_is_told():
    assert not ai_economy.page_quality(page())["hard"]
    assert ai_economy.page_quality(page(noise=12))["hard"] and ai_economy.page_quality(page(paper=170, ink=80))["hard"]
    assert not ai_economy.page_quality(Image.new("L", (50, 50), 255))["hard"]          # a blank page is not a poor scan
    clean, poor = Client(("天地玄黃", [])), Client(("天地玄黃", []))
    assert read(page(), clean)["verified"] and read(page(noise=12), poor)["verified"]
    assert clean.sent == poor.sent == [ai_economy.READER]


def test_another_plans_answer_or_a_short_one_is_not_taken_alone():
    assert read(page(), Client(("天地玄黃", []), model="gpt-test")) is None
    assert read(page(), Client(("天地", [])), engine="天地玄黃宇宙洪荒日月盈昃") is None


def test_one_doubted_common_character_is_one_doubt():
    text = "治之和之補之瀉之溫之清之汗之下之吐之消之"
    client = Client((text, ["之"]))
    result = read(page(), client)
    assert client.sent == [ai_economy.READER] and len(result["open"]) == 10


def test_marks_come_from_doubts_and_from_a_reliable_engine_only():
    text = "天地玄黃宇宙洪荒日月盈昃辰宿列張" * 4
    assert ai_economy.open_places(text, [], text.replace("宇", "字", 1)) == ([(4, 5)], False)
    assert ai_economy.open_places(text, ["洪荒"], "") == ([(k * 16 + 6, k * 16 + 8) for k in range(4)], False)
    noisy = "".join({"日": "曰", "宇": "字", "月": "巳", "宿": "宿"}.get(c, c) for c in text * 3)
    assert ai_economy.open_places(text * 3, [], noisy) == ([], True)              # said, not hidden


def test_a_dose_or_denial_the_engine_read_differently_is_marked():
    right = "右爲細末每服三錢不可多服忌生冷油膩之物"
    for wrong, where in ((right.replace("三", "五"), "五"), (right.replace("不", ""), "錢可"), (right.replace("三錢", "三兩"), "兩")):
        places, _unused = ai_economy.open_places(wrong, [], right)
        assert [wrong[a:b] for a, b in places] == [where]
    dropped = right.replace("忌生冷", "")
    assert [dropped[a:b] for a, b in ai_economy.open_places(dropped, [], right)[0]] == ["服油"]
    assert ai_economy.open_places(right, [], right) == ([], False)
    assert ai_economy.open_places(right, [], "五不" + right[9:] + "三")[0] == []     # nothing around it agrees


TEXT = "天地玄黃宇宙洪荒日月盈昃辰宿列張"


def provisional(*clients, engine=TEXT):
    said = []
    result = ai_economy.read_provisional(page(), raw={"text": engine}, direction="horizontal", profile="traditional",
                                         clients=list(clients), log=said.append)
    return result, said


def test_a_provisional_page_is_the_first_plans_text_with_the_seconds_differences_marked():
    google, chatgpt = Client((TEXT, []), model="g"), Client((TEXT.replace("洪", "供"), []), model="c")
    result, _said = provisional(("Google", google, "g"), ("ChatGPT", chatgpt, "c"))
    assert result["text"].strip() == TEXT and result["provisional"] == ["Google", "ChatGPT"]
    assert [TEXT[a:b] for a, b in result["open"]] == ["洪"]


def test_a_provisional_page_needs_one_plan_that_answers_with_enough_text():
    class Broken:
        def request(self, **_kwargs):
            raise RuntimeError("quota")
    result, said = provisional(("Google", Broken(), "g"), ("ChatGPT", Client((TEXT, []), model="c"), "c"))
    assert result["provisional"] == ["ChatGPT"] and "Google" in said[0]
    assert provisional(("Google", Broken(), "g"))[0] is None
    assert provisional(("Google", Client(("天地", []), model="g"), "g"))[0] is None
