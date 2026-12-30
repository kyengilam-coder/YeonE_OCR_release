"""Vertical pages read by a local engine alone get paragraphs and headings too."""
from PIL import Image
import pytest
import numpy as np

from ab_ocr.ocr import _calm
from yeone_ocr.page_structure import Group, _levels, _placed, _plain_groups, Line, eligible, structure_records, unspaced

COLUMNS = [  # (text, first glyph's place)
    ("第十四節 二十四葬法", 14), ("가, 緖論", 0), ("龍을 觀察할 때에는 그 起處를 살펴야 하고 穴을 밝히려면 그", 1), ("止處를 밝혀야 한다.", 0),
    ("起함은 動이며 動은 生이다 그러므로 起한 곳을 먼저 찾고 다", 1), ("음에 그 止한 곳을 찾는다.", 0), ("一, 擔傘法", 0),
    ("이곳은 마치 陽傘을 펼쳐 들었을 때와 같으므로 이렇게 부르", 1), ("는 것이다.", 0),
]


def record(number=1):
    regions = []
    for k, (text, start) in enumerate(COLUMNS):
        length = sum(.5 if c in " ,." else 1 for c in text)
        x1 = 930 - 45 * k
        regions.append(dict(id=f"local-line-{k + 1}", kind="본문", bbox=[80 + 25 * start, x1 - 28, min(930, round(80 + 25 * (start + length))), x1],
                            reading_direction="세로(우→좌)", title_text="", title_level=0, table_rows=[], note="",
                            paragraphs=[dict(columns=[dict(col_from_right=1, text=text)], continues_from_previous=False)]))
    return dict(pdf_page=number, mode="vertical", local_first={}, merged=dict(pdf_page=number, regions=regions, uncertain=[]))


def test_engine_columns_become_paragraphs_and_graded_headings():
    page = record()
    assert eligible(page)
    assert structure_records([page], lambda _n: Image.new("L", (1000, 1000), 255)) == {1: "본문"}
    groups = page["_page_structure"]["groups"]
    assert [g[0] for g in groups] == ["분류", "소제목", "본문", "본문", "작은 제목", "본문"]
    text = "".join(c["text"] for r in page["merged"]["regions"] for p in r["paragraphs"] for c in p["columns"])
    assert "".join(text.split()) == "".join("".join(t.split()) for t, _s in COLUMNS)


def test_horizontal_engine_pages_are_told_apart_too():
    page = record()
    page["mode"] = "horizontal_zh"
    assert eligible(page)
    page["merged"]["regions"][0]["id"] = "r1"                 # not the lines of an engine
    assert not eligible(page)


def test_spaces_after_every_glyph_are_dropped_and_real_ones_kept():
    assert unspaced("第 十 四 節 二 十 四 葬 法 .") == "第十四節二十四葬法."
    assert unspaced("이 책은 風水의 바탕을 밝힌 것이다.") == "이 책은 風水의 바탕을 밝힌 것이다."


def test_only_grainy_paper_is_smoothed(tmp_path):
    clean, grainy = tmp_path / "a.png", tmp_path / "b.png"
    page = np.full((900, 700), 235.0)
    page[100:800:40, 60:640] = 40
    Image.fromarray(page.astype("uint8")).save(clean)
    noise = np.random.default_rng(1).normal(0, 12, page.shape)
    Image.fromarray((page + noise).clip(0, 255).astype("uint8")).save(grainy)
    before, details = clean.read_bytes(), {}
    _calm(clean, details)
    assert clean.read_bytes() == before and not details
    _calm(grainy, details)
    assert details["grain"]["level"] >= 4


def test_coarse_grain_is_not_taken_for_print(tmp_path):
    image, details = tmp_path / "c.png", {}
    page = np.full((900, 700), 255.0)
    page[100:800:40, 60:640], page[101:800:40, 60:640], page[102:800:40, 60:640], page[103:800:40, 60:640] = 40, 40, 40, 40
    noise = np.random.default_rng(1).normal(225, 40, page.shape).clip(90, 255) / 255
    Image.fromarray((page * noise).astype("uint8")).save(image)
    _calm(image, details)
    calm = np.asarray(Image.open(image).convert("L"))
    assert details["grain"] and np.median(calm[90:97, 100:600]) == 255 and calm[110:135, 100:600].min() > 150 and calm[101, 100:600].max() < 120


@pytest.mark.parametrize("texts,roles", [
    ("2. 앞에서 이어짐|나. 둘째|1. 하나|2. 둘|다. 셋째|1. 하나|2. 둘|라. 넷째|1. 하나|2. 둘", "작소작작소작작소작작"),
    ("一. 하나|二. 둘|三. 셋|1. 부록 하나", "소소소소"),
    ("1. 처음|1.1 가운데|1.1.1 아래|1.1.2 아래|1.2 가운데|2. 다음", "소작세세작소"),
    ("가, 처음|一, 하나|二, 둘|나, 다음", "소작작소"),
])
def test_heading_levels_follow_the_numbering_of_the_book(texts, roles):
    groups = [Group("소제목", [], t) for t in texts.split("|")]
    for group, text in zip(groups, texts.split("|")):
        group.text = text
    _levels({1: ("본문", 1, groups)})
    got = [{"소제목": "소", "작은 제목": "작", "세부 제목": "세"}[g.role] for g in groups]
    assert "".join(got) == roles


def test_numbered_sentences_are_not_headings():
    lines = [Line(t, k) for k, t in enumerate(("1. 물을 맑게 한다.", "2. 불을 끈다.", "가, 緖論", "본문이 이어진다."))]
    assert [g.role for g in _plain_groups(lines, set())] == ["본문", "본문", "소제목", "본문"]


def test_short_words_of_a_page_set_normally_keep_their_spaces():
    page = dict(merged=dict(regions=[dict(bbox=[80, 900 - 40 * k, 700, 928 - 40 * k]) for k in range(6)]))
    lines = [(0, "이 두 산 사이"), *((k, "기운은 바람을 타면 흩어지고 물을 만나면 멈춘다고 하였다.") for k in range(1, 6))]
    assert _placed(page, lines, (1000, 1000))[0].text == "이 두 산 사이"
