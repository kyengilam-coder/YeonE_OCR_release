"""The names a hand-made list of bookmarks lacks are found after its example (outline_fill, pdf_outline.filled_in)."""
import pytest

from _hwpx_fixtures import rec
from yeone_ocr import outline_fill, pdf_outline as outline

BLUE, BLACK = {"kind": 1, "color": (0, 0, 1), "bold": True}, {"kind": 1, "bold": True}


def line(number, text, top, left=100, tall=28, vertical=False):
    box = [top, left, top + tall, 900]
    if vertical:
        box = [left, 1000 - top - tall, 900, 1000 - top]
    return dict(id=f"local-line-{number}", kind="본문", bbox=box, reading_direction="세로(우→좌)" if vertical else "가로", title_text="", title_level=0,
                table_rows=[], note="", paragraphs=[dict(columns=[dict(col_from_right=1, text=text)], continues_from_previous=False)])


def entries(page, names, gap=" ", vertical=False):
    regions, top = [], 60
    for name in names:
        for k, text in enumerate((f"{name}{gap}味甘,平,无毒。主五脏百病,安魂魄,长肌肉", "益气,利血脉。其味甘美,久服轻身。一名山草。生山谷",
                                  "[今注] 此物生南方,气味辛香,七月采之,阴干用")):
            regions.append(line(len(regions), text, top, 170 if k == 0 else 100, vertical=vertical))
            top += 36
        top += 20
    return rec(page, regions)


OWN = [[1, "총목", 1, BLACK], [1, "권제3", 2, BLUE], [2, "감초", 2, BLACK], [2, "인삼", 3, BLACK], [2, "연호색(현호색)", 4, BLACK], [1, "권제4", 5, BLUE]]


@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize("gap", [" ", " ” "])
def test_every_entry_like_the_examples_gets_its_bookmark(gap, vertical):
    records = [rec(1, [line(k, "此书为宋代官修之本草,今据诸书所引辑录而成", 60 + 40 * k) for k in range(6)])]
    records += [entries(n, names, gap, vertical) for n, names in (
        (2, ["甘草", "白术"]), (3, ["人参", "干姜"]), (4, ["延胡索"]), (5, ["阿胶", "芦根"]), (6, ["甘草"]))]
    rows = outline.filled_in(OWN, records)
    assert [r[:3] for r in rows] == [[1, "총목", 1], [1, "권제3", 2], [2, "감초", 2], [2, "백출", 2], [2, "인삼", 3], [2, "건강", 3],
                                     [2, "연호색(현호색)", 4], [1, "권제4", 5], [2, "아교", 5], [2, "노근", 5], [2, "감초", 6]]
    assert all(any(r is own for own in OWN) or r[3]["bold"] and r[3]["color"] == (0, 0, 0) and r[3]["added"] for r in rows)
    assert outline.dress(rows)[3][1] == "백출"


def test_an_entry_before_one_of_the_original_on_its_page_stands_before_it():
    records = [entries(2, ["白术", "甘草"]), entries(3, ["人参"]), entries(4, ["延胡索"])]
    assert [r[1] for r in outline.filled_in(OWN[1:5], records)] == ["권제3", "백출", "감초", "인삼", "연호색(현호색)"]


@pytest.mark.parametrize("own,name", [(["甘草", "人參", "黃芪"], "白术"), (["감초(甘草)", "인삼(人參)", "황기(黃芪)"], "백출(白术)"), (["감초", "인삼", "황기"], "백출")])
def test_names_are_written_as_the_original_writes_them(own, name):
    records = [entries(1, ["甘草", "白术"]), entries(2, ["人参"]), entries(3, ["黄芪"])]
    rows = outline.filled_in([[1, t, n, BLACK] for n, t in enumerate(own, 1)], records)
    assert [r[1] for r in rows] == [own[0], name, *own[1:]]


def test_nothing_is_added_without_a_common_look():
    records = [entries(n, ["甘草", "白术"]) for n in (1, 2, 3, 4)]
    for own in ([[1, "감초", 1, BLACK], [1, "없는 이름", 2, BLACK]], [[1, "익기", 1, BLACK], [1, "금주", 2, BLACK], [1, "감초", 3, BLACK]]):
        assert outline.filled_in(own, records) == own


def test_names_on_lines_of_their_own():
    def page(n, *names):
        regions, top = [], 60
        for name in names:
            regions.append(line(len(regions), name, top, 100, 42)); top += 60
            for text in ("此药生于山谷,春秋采之,阴干备用,其性平和", "久服轻身", "主治诸病,煎汤服之,日三次"):
                regions.append(line(len(regions), text, top)); top += 34
            top += 30
        return rec(n, regions)
    records = [page(1, "甘草", "白术"), page(2, "人参"), page(3, "黄芪", "当归")]
    rows = outline.filled_in([[1, "감초", 1, BLACK], [1, "인삼", 2, BLACK], [1, "황기", 3, BLACK]], records)
    assert [r[1] for r in rows] == ["감초", "백출", "인삼", "황기", "당귀"]


def test_a_volume_left_empty_gets_its_small_headings():
    def page(n, *names):
        regions, top = [], 60
        for name in names:
            top += 40
            regions.append(line(len(regions), name, top, 80)); top += 34
            for herb in ("大黄", "巴豆", "石蜜"):
                regions.append(line(len(regions), f"{herb} 《本经》寒。", top, 110)); top += 34
        return rec(n, regions)
    lists = [page(1, "大便不通", "小便淋", "消渴"), page(2, "黄疸", "霍乱", "痰饮"), page(3, "宿食", "腰痛", "惊悸")]
    own = [[1, "권제2", 1, BLUE], [1, "권제3", 4, BLUE], [2, "감초", 4, BLACK], [2, "인삼", 5, BLACK], [2, "황기", 6, BLACK]]
    rows = outline.filled_in(own, lists + [entries(4, ["甘草"]), entries(5, ["人参"]), entries(6, ["黄芪"])])
    assert [r[1] for r in rows if r[2] == 1] == ["권제2", "대변불통", "소변림", "소갈"]
    assert [r[0] for r in rows if r[1] == "황달"] == [2]


def test_common_names_are_read_as_people_say_them():
    names = {"人参": "인삼", "白术": "백출", "干姜": "건강", "郁金": "울금", "肉苁蓉": "육종용", "大便不通": "대변불통", "不得眠": "부득면", "龟甲": "귀갑", "제2장 山": "제2장 산"}
    assert {k: outline_fill.read(k) for k in names} == names


@pytest.mark.parametrize("policy,rows", [("auto", 7), ("new", 7), ("original", 5)])
def test_the_choices_of_the_window(tmp_path, policy, rows):
    import pymupdf
    doc = pymupdf.open()
    for _ in range(4):
        doc.new_page()
    doc.set_toc([[1, "권제3", 1, BLUE], [2, "감초", 1, BLACK], [2, "인삼", 2, BLACK], [2, "황기", 3, BLACK], [1, "권제4", 4, BLUE]])
    first = entries(1, ["甘草", "白术"])
    first["merged"]["regions"].insert(0, line(99, "本草玉石部 卷第三", 20))
    last = entries(4, ["当归"])
    last["merged"]["regions"].insert(0, line(99, "本草草部 卷第四", 20))
    made, source = outline.make([first, entries(2, ["人参"]), entries(3, ["黄芪"]), last], doc, tmp_path, lambda _n: None, policy=policy)
    assert len(made) == rows and source == ("새로" if policy == "new" else "원본")
    assert [r[1] for r in made][:3] == (["권제3", "감초", "백출"] if rows == 7 else ["권제3", "감초", "인삼"])


def plain(number, *texts):
    """A page of ``texts``; one in a tuple is a heading, larger and apart."""
    regions, top = [], 60
    for text in texts:
        large = isinstance(text, tuple)
        top += 40 if large else 8
        regions.append(line(len(regions), text[0] if large else text, top, 100, 42 if large else 28))
        top += 42 if large else 28
    return rec(number, regions)


PROSE = ["우리는 산에서 이것을 자주 보았다", "그는 이 약을 자주 달여 먹었다고 전한다", "이 약재는 봄에 캐서 그늘에 말린다", "하루에는 세 번 먹는 것이 좋다고 한다"]


def own(*names):
    return [[1, name, page, dict(BLACK)] for page, name in enumerate(names, 1)]


def named(rows):
    return [(r[0], r[1], r[2]) for r in rows]


def test_a_particle_is_nothing_to_learn_from():
    records = [plain(n, f"{x}는 맛이 달고 독이 없다", *PROSE) for n, x in enumerate(["감초", "인삼", "황기", "당귀", "작약"], 1)]
    assert outline.filled_in(own("감초", "인삼", "황기", "당귀"), records) == own("감초", "인삼", "황기", "당귀")


def test_captions_formulas_and_running_heads_are_no_headings():
    records = [plain(1, ("서론",), *PROSE), plain(2, ("방법",), *PROSE, ("그림 1",), ("E=mc",)),
               *(plain(n, (name,), *PROSE, ("한국의학회지",), ("표 2",)) for n, name in ((3, "결과"), (4, "앞으로 할 일"), (5, "고찰")))]
    assert [r[1] for r in outline.filled_in(own("서론", "방법", "결과"), records)] == ["서론", "방법", "결과", "앞으로 할 일", "고찰"]


def test_numbered_names_are_found_with_their_numbers():
    records = [plain(n, (f"{n}. {x}",), *PROSE) for n, x in enumerate(["감초", "인삼", "황기", "당귀", "작약"], 1)]
    assert [r[1] for r in outline.filled_in(own("1. 감초", "2. 인삼", "3. 황기"), records)][3:] == ["4. 당귀", "5. 작약"]


def test_an_english_heading_may_be_long_and_in_capitals():
    records = [plain(n, (x,), "We propose a new way", "The results are shown below", "It is known that", "These are the ones") for n, x in enumerate(
        ["INTRODUCTION", "METHODS", "RESULTS", "Discussion and further work"], 1)]
    assert [r[1] for r in outline.filled_in(own("Introduction", "Methods", "Results"), records)][3:] == ["Discussion and further work"]


HERBS = [["甘草", "白术"], ["人参", "干姜"], ["黄芪"], ["阿胶", "芦根"], ["当归"]]


def herbs():
    return [entries(n, names) for n, names in enumerate(HERBS, 1)]


def test_the_levels_of_the_original_stay():
    rows = [[1, "권제1", 1, BLUE], [2, "상품", 1, BLUE], [3, "가", 1, BLACK], [3, "나", 3, BLACK], [1, "권제3", 5, BLUE]]
    assert named(outline.dress(outline.filled_in(rows, [], [[1, "제2권", 2, outline.VOLUME]]))) == named(rows)


def test_entries_without_a_level_between_stand_side_by_side():
    rows = [[1, "초부", 1, BLUE], [2, "상품", 1, BLUE], [3, "감초", 1, BLACK], [3, "인삼", 2, BLACK], [3, "황기", 3, BLACK], [1, "목부", 4, BLUE]]
    assert named(outline.filled_in(rows, herbs()))[-3:] == [(2, "아교", 4), (2, "노근", 4), (2, "당귀", 5)]


def test_a_volume_added_stands_over_its_entries_and_is_named_like_the_others():
    records = herbs()
    records[3]["merged"]["regions"].insert(0, line(99, "卷第四", 20))
    rows = [[1, "권제3", 1, BLUE], [2, "감초", 1, BLACK], [2, "인삼", 2, BLACK], [2, "황기", 3, BLACK]]
    assert named(outline.filled_in(rows, records, [[1, "卷第四", 4, outline.VOLUME]]))[-4:] == [(1, "권제4", 4), (2, "아교", 4), (2, "노근", 4), (2, "당귀", 5)]


def test_chapters_counted_anew_in_each_part():
    rows = [[1, "제1편 상", 1, BLUE], [2, "제1장 가나", 1, BLACK], [2, "제2장 다라", 2, BLACK], [1, "제2편 하", 3, BLUE]]
    ours = [[1, "제2편 하", 3, outline.VOLUME], [2, "제1장 마바", 3, outline.CHAPTER], [2, "제2장 사아", 4, outline.CHAPTER]]
    assert named(outline.filled_in(rows, [], ours)) == named(rows) + [(2, "제1장 마바", 3), (2, "제2장 사아", 4)]


def test_a_second_list_beside_the_text_and_a_parent_without_a_page():
    rows = [[1, "상편", -1, BLUE], [2, "감초", 1, BLACK], [2, "인삼", 2, BLACK], [2, "황기", 3, BLACK], [1, "그림 목록", 1, BLUE], [2, "그림 가", 1, BLACK], [2, "그림 나", 4, BLACK]]
    made = outline.filled_in(rows, herbs())
    assert [r[1] for r in made] == ["상편", "감초", "백출", "인삼", "건강", "황기", "아교", "노근", "당귀", "그림 목록", "그림 가", "그림 나"]
    assert [r for r in made if any(r is o for o in rows)] == rows


def test_a_full_list_costs_no_second_look_at_the_pages(tmp_path):
    import pymupdf
    doc, looked = pymupdf.open(), []
    for _ in range(24):
        doc.new_page()
    doc.set_toc([[1, f"제{n}장 이름{n}", n] for n in range(1, 13)])
    outline.make([plain(n, (f"제{n}장 이름{n}",), *PROSE) for n in range(1, 25)], doc, tmp_path, looked.append)
    assert looked == []


@pytest.mark.parametrize("text,sound", [("東征賦", "동정부"), ("郁達夫", "욱달부"), ("龜裂", "균열"), ("芦根", "노근"), ("郁金", "울금")])
def test_old_characters_keep_their_sound(text, sound):
    assert outline_fill.read(text) == sound
