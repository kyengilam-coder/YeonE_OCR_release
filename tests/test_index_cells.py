"""An index read by the local engine: names and numbers in boxes of their own, over two columns (no model, no engine)."""
from PIL import Image, ImageDraw
import pytest

from yeone_ocr import index_cells, page_structure as ps

W, H = 1000, 1400
STROKES = {"一": [((2, 16), (30, 14))], "乛": [((4, 14), (28, 11)), ((28, 11), (23, 19))], "丨": [((16, 2), (16, 32))],
           "丿": [((22, 2), (20, 16)), ((20, 16), (8, 32))], "丶": [((12, 10), (20, 19))]}


def draw_sign(draw, x, y, signs):
    """[丨乛] in thin lines, as a book prints it; returns its box."""
    draw.line(((x + 7, y), (x, y), (x, y + 34), (x + 7, y + 34)), fill=0, width=2)
    at = x + 18
    for sign in signs:
        for a, b in STROKES[sign]:
            draw.line(((at + a[0], y + a[1]), (at + b[0], y + b[1])), fill=0, width=3)
        at += 42
    draw.line(((at, y), (at + 7, y), (at + 7, y + 34), (at, y + 34)), fill=0, width=2)
    return x, y, at + 7, y + 34


LEFT = ["二画", ("一丨", "[一1]"), ("丁香", "466"), ("丁公寄", "1042"), ("人参", "147"), ("丨乛", "[1一]"), ("山兰", "249"), ("山豆根", "418"), ("山枝子", "487")]
RIGHT = [("女萎", "138"), ("女萎", "240"), ("女菀", "247"), ("丿丶", "[、]"), ("马刀", "749"), ("马陆", "746"), ("乛丿", "[一)]"), ("马乳", "600"), ("马勃", "367")]


def index_page(number=1, title=True, left=LEFT, right=RIGHT, change=None):
    """(reading, picture): the boxes stand in the order of the engine, from left to right over both columns."""
    image = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(image)
    cells = [("药名索引", (420, 60, 580, 100))] if title else []
    for k in range(max(len(left), len(right))):
        y = 160 + 50 * k
        for x, rows in ((110, left), (560, right)):
            if k >= len(rows):
                continue
            row = rows[k]
            if isinstance(row, str):
                cells.append((row, (x + 130, y, x + 200, y + 34)))
            elif row[1].startswith("["):
                cells.append((row[1], draw_sign(draw, x + 120, y, row[0])))
            else:
                cells += [(row[0], (x, y, x + 34 * len(row[0]), y + 34)), (row[1], (x + 330, y + 2, x + 380, y + 32))]
    cells = change(cells) if change else cells
    regions = [{"id": f"local-line-{k}", "kind": "본문", "bbox": [round(b[1] * 1000 / H), round(b[0] * 1000 / W), round(b[3] * 1000 / H), round(b[2] * 1000 / W)],
                "title_text": "", "title_level": 0, "table_rows": [], "paragraphs": [{"columns": [{"text": t}], "continues_from_previous": False}]}
               for k, (t, b) in enumerate(cells)]
    return {"pdf_page": number, "mode": "horizontal_zh", "merged": {"regions": regions, "uncertain": []}}, image


def texts(source):
    return ["".join(c["text"] for p in r["paragraphs"] for c in p["columns"]) for r in source["merged"]["regions"] if r["id"].startswith("page-group")]


def expected(rows):
    return [row if isinstance(row, str) else f"[{row[0]}]" if row[1].startswith("[") else "\t".join(row) for row in rows]


def test_each_number_stays_with_its_name_and_one_column_is_read_before_the_next():
    source, image = index_page()
    assert ps.structure_records([source], lambda _n: image.copy()) == {1: "색인"}
    assert texts(source) == ["药名索引", *expected(LEFT), *expected(RIGHT)]
    assert source["_page_structure"]["columns"] == 2


def test_the_index_goes_on_over_the_next_page_without_a_title():
    first, a = index_page(1)
    second, b = index_page(2, title=False, left=[r for r in LEFT if r != "二画" and not r[1].startswith("[")], right=[r for r in RIGHT if not r[1].startswith("[")])
    assert ps.structure_records([first, second], lambda n: (a if n == 1 else b).copy()) == {1: "색인", 2: "색인"}
    assert "女萎\t138" in texts(second) and not any(t.isdigit() for t in texts(second))


def test_a_name_in_two_boxes_and_dots_read_beside_a_number_make_one_entry():
    def change(cells):
        out = []
        for text, box in cells:
            if text == "女菀":
                out += [("女", (box[0], box[1], box[0] + 34, box[3])), ("菀", (box[0] + 40, box[1], box[2] + 6, box[3]))]
            elif text == "487":
                out += [("……", (box[0] - 150, box[1], box[0] - 90, box[3])), ("…. 487", (box[0] - 60, box[1], box[2], box[3]))]
            elif text == "马勃":
                out.append(("马勃……", (box[0], box[1], box[2] + 80, box[3])))
            elif text == "山豆根":
                out.append(("山豆根：", box))
            else:
                out.append((text, box))
        return out
    source, image = index_page(change=change)
    ps.structure_records([source], lambda _n: image.copy())
    assert {"女菀\t247", "山豆根\t418", "山枝子\t487", "马勃\t367"} <= set(texts(source))


def test_a_number_whose_name_was_not_read_is_not_given_to_another_entry():
    source, image = index_page(change=lambda cells: [c for c in cells if c[0] != "马陆"])
    ps.structure_records([source], lambda _n: image.copy())
    found = texts(source)
    assert found[found.index("马刀\t749") + 1] == "746"


def test_a_page_of_numbers_that_is_no_index_is_left_to_the_other_rules():
    rows = [r for r in LEFT + RIGHT if not isinstance(r, str) and not r[1].startswith("[")]
    source, image = index_page(title=False, left=rows[:6], right=rows[6:])
    lines = ps._placed(source, [(k, t) for k, t in enumerate(c["paragraphs"][0]["columns"][0]["text"] for c in source["merged"]["regions"])], image.size)
    assert index_cells.arrange(lines, ps.Group, ps.INDEX) is None


@pytest.mark.parametrize("signs", ["一丨", "一一", "一乛", "丨乛", "丿一", "丿丶", "乛丿", "乛乛", "丶一", "丿丨"])
@pytest.mark.parametrize("scale", [1, 2])
def test_strokes_are_told_by_their_shape(signs, scale):
    image = Image.new("L", (200, 80), 255)
    box = draw_sign(ImageDraw.Draw(image), 30, 20, signs)
    image = image.resize((200 * scale, 80 * scale), Image.LANCZOS)
    assert index_cells.sign_of(image, tuple(v * scale for v in box)) == f"[{signs}]"


def test_an_unclear_sign_is_left_as_it_was_read():
    assert index_cells.sign_of(Image.new("L", (100, 50), 255), (10, 10, 90, 40)) == ""
