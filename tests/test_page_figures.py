"""Drawings and photographs of a scanned page go into the document where they stood."""
import hashlib
import io
import json
import math
import re
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pymupdf
import pytest
from lxml import etree
from PIL import Image, ImageDraw, ImageFont

from yeone_ocr import page_figures as pf

FONT = next((Path(pf.__file__).parent / "assets" / "fonts").glob("*.otf"))
TEXT = "산의 기운은 물을 만나면 머물고 바람을 맞으면 흩어지므로 옛사람은 바람을 감추고 물을 얻는 곳을 으뜸으로 삼았다. "
W, H = 1000, 1400


class Page:
    def __init__(self, vertical, seed=0):
        self.image, self.vertical, self.at, self.lines = Image.new("L", (W, H), 246), vertical, seed, []
        self.draw, self.font = ImageDraw.Draw(self.image), ImageFont.truetype(str(FONT), 24)

    def line(self, x, y, end):
        """One printed line from (x, y) on, up to ``end`` along the line."""
        text, x0, y0 = "", x, y
        while (y if self.vertical else x) + 24 <= end:
            c = TEXT[self.at % len(TEXT)]
            self.at += 1
            text += c
            step = 10 if c == " " else 24
            if c != " ":
                self.draw.text((x, y), c, font=self.font, fill=20)
            x, y = (x, y + step) if self.vertical else (x + step, y)
        box = [y0, x0, y, x0 + 24] if self.vertical else [y0, x0, y0 + 30, x]
        self.lines.append((text.strip(), [round(1000 * v / s) for v, s in zip(box, (H, W, H, W))]))

    def fill(self, boxes=()):
        """Text all over the page but for the boxes."""
        if self.vertical:
            for x in range(880, 90, -43):
                hit = [b for b in boxes if b[0] - 20 < x + 24 and x < b[2] + 20]
                top, bottom = (min(b[1] for b in hit) - 30, max(b[3] for b in hit) + 30) if hit else (1260, 1260)
                if top > 260:
                    self.line(x, 140, top)
                if bottom < 1150:
                    self.line(x, bottom, 1260)
        else:
            for y in range(140, 1240, 43):
                if not any(b[1] - 20 < y + 24 and y < b[3] + 20 for b in boxes):
                    self.line(100, y, 900)
        return self

    def ring(self, box):
        """Characters set in a circle, as on a compass."""
        x0, y0, x1, y1 = box
        cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2 - 22
        for k in range(24):
            a = 2 * math.pi * k / 24
            glyph = Image.new("L", (44, 44), 255)
            ImageDraw.Draw(glyph).text((10, 6), "天地玄黃宇宙洪荒"[k % 8], font=self.font, fill=20)
            glyph = np.array(glyph.rotate(-math.degrees(a), fillcolor=255))
            at = int(cx + r * math.sin(a) - 22), int(cy - r * math.cos(a) - 22)
            under = self.image.crop((*at, at[0] + 44, at[1] + 44))
            self.image.paste(Image.fromarray(np.minimum(np.array(under), glyph)), at)
        return self

    def tree(self, box):
        x0, y0, x1, y1 = box
        self.draw.line([(x0 + x1) // 2, y0, (x0 + x1) // 2, y0 + 80], fill=10, width=3)
        self.draw.line([x0, y0 + 80, x1, y0 + 80], fill=10, width=3)
        for x in (x0, (x0 + x1) // 2, x1):
            self.draw.line([x, y0 + 80, x, y1 - 40], fill=10, width=3)
            self.draw.text((x - 12, y1 - 32), "山", font=self.font, fill=20)
        return self

    def photo(self, box):
        x0, y0, x1, y1 = box
        yy, xx = np.mgrid[0:y1 - y0, 0:x1 - x0]
        tone = 120 + 60 * np.sin(xx / 37) * np.cos(yy / 29) + np.random.default_rng(3).normal(0, 6, xx.shape)
        self.image.paste(Image.fromarray(tone.clip(0, 255).astype("uint8")), (x0, y0))
        return self


def near(box, found, slack=0.03):
    want = box[0] / W, box[1] / H, box[2] / W, box[3] / H
    return any(all(abs(a - b) < slack + 0.03 for a, b in zip(want, f)) for f in found)


@pytest.mark.parametrize("vertical", [True, False])
def test_drawings_and_photographs_are_found_among_the_text(vertical):
    box = (330, 480, 670, 820)
    for kind in ("ring", "tree", "photo"):
        page = Page(vertical).fill([box])
        found = pf.find(getattr(page, kind)(box).image)
        assert len(found) == 1 and near(box, found), (kind, found)


@pytest.mark.parametrize("vertical", [True, False])
def test_a_page_of_text_has_no_pictures(vertical):
    assert pf.find(Page(vertical).fill().image) == []
    assert pf.find(Image.new("L", (W, H), 250)) == []


def test_two_drawings_side_by_side_stay_two():
    boxes = [(120, 700, 460, 1040), (540, 700, 880, 1040)]
    page = Page(True).fill(boxes)
    for box in boxes:
        page.ring(box)
    found = pf.find(page.image)
    assert len(found) == 2 and all(near(b, found) for b in boxes)


def test_lines_before_and_after_a_picture():
    columns = [(.8, .1, .84, .9), (.6, .1, .64, .3), (.6, .7, .64, .9), (.3, .1, .34, .9)]
    assert pf.settle(columns, [(.5, .35, .7, .65)], True) == (set(), [2])
    rows = [(.1, .1, .9, .13), (.1, .2, .9, .23), (.1, .8, .9, .83)]
    assert pf.settle(rows, [(.3, .3, .7, .7)], False) == (set(), [2])
    assert pf.settle([*rows[:2], (.4, .5, .5, .52), rows[2]], [(.3, .3, .7, .7)], False) == ({2}, [2])
    assert pf.settle([], [(.3, .3, .7, .7)], False) == (set(), [0])


def book(folder, vertical):
    """A scanned book of five pages with a reading of a local engine: a drawing in the text, two side by side, and a page of one alone."""
    pages = [Page(vertical).fill()]
    box = (330, 480, 670, 820)
    pages.append(Page(vertical, 7).fill([box]).ring(box))
    pages[-1].lines.insert(5, ("口日꾸乙", [400, 450, 500, 480]))          # what an engine reads inside a drawing
    pages.append(Page(vertical).tree((250, 400, 750, 900)))
    pair = [(120, 700, 460, 1040), (540, 700, 880, 1040)]
    pages.append(Page(vertical, 20).fill(pair).ring(pair[0]).ring(pair[1]))
    pages.append(Page(vertical, 31).fill())
    work = folder / "work"
    (work / "readings").mkdir(parents=True)
    pdf = pymupdf.open()
    for n, page in enumerate(pages, 1):
        data = io.BytesIO()
        page.image.save(data, "PNG")
        sheet = pdf.new_page(width=W * .48, height=H * .48)
        sheet.insert_image(sheet.rect, stream=data.getvalue())
        regions = [dict(id=f"local-line-{k}", kind="본문", bbox=box, reading_direction="세로(우→좌)" if vertical else "가로", title_text="", title_level=0,
                        table_rows=[], note="", paragraphs=[dict(columns=[dict(col_from_right=1, text=text)], continues_from_previous=False)])
                   for k, (text, box) in enumerate(page.lines, 1)]
        record = dict(pdf_page=n, file="book.pdf", mode="vertical" if vertical else "horizontal_zh", local_first={},
                      merged=dict(pdf_page=n, regions=regions, uncertain=[]))
        (work / "readings" / f"p{n:03d}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    source = folder / "book.pdf"
    pdf.save(source)
    digest = hashlib.sha256(b"book.pdf\0" + hashlib.sha256(source.read_bytes()).digest()).hexdigest()
    (work / "source.json").write_text(json.dumps(dict(sha256=digest, path=str(source), image_pipeline=2, dpi=150)), encoding="utf-8")
    return source, work, "".join(text for page in pages for text, _box in page.lines)


def build(source, work, vertical, *more):
    from yeone_ocr import cli
    code = cli.main(["build", str(source), "--work", str(work), "--mode", "vertical" if vertical else "horizontal_zh", "--dpi", "150", "--no-highlight",
                     "--no-context", "--no-context-model", *more])
    assert code == 0
    return max((work / "out").glob("*.hwpx"), key=lambda p: p.stat().st_mtime)


def flow(path):
    """[text or "그림×n"] of the paragraphs of the document."""
    out = []
    with ZipFile(path) as z:
        for p in etree.fromstring(z.read("Contents/section0.xml")).iterchildren("{*}p"):
            pictures = len(list(p.iter("{*}pic")))
            out.append(f"그림×{pictures}" if pictures else "".join("".join(t.itertext()) for t in p.iterfind("{*}run/{*}t")))
        assert sum(name.startswith("BinData/") for name in z.namelist()) == sum(int(t[3:]) for t in out if t.startswith("그림×"))
    return [t for t in out if t]


@pytest.mark.parametrize("vertical", [True, False])
def test_the_typeset_document_has_the_pictures_in_their_places(tmp_path, vertical):
    source, work, read = book(tmp_path, vertical)
    out = flow(build(source, work, vertical, "--layout", "flow", "--hwpx-auto-layout", "--hwpx-publication"))
    kinds = [t if t.startswith("그림×") else "글" for t in out]
    assert re.fullmatch(r"(글 )+그림×1 (글 )*그림×1 (글 )+그림×(2|1 (글 )*그림×1) (글 ?)+", " ".join(kinds)), kinds
    aside = (work / pf.INSIDE).read_text(encoding="utf-8")
    assert "[2쪽] 口日꾸乙" in aside
    letters = lambda text: Counter(c for c in text if c.isalnum())
    assert letters("".join(t for t in out if not t.startswith("그림×")) + "口日꾸乙") == letters(read)


@pytest.mark.parametrize("layout", [["--layout", "page"], ["--layout", "flow"], ["--layout", "source"]])
def test_other_documents_have_them_too(tmp_path, layout):
    source, work, _read = book(tmp_path, False)
    path = build(source, work, False, *layout)
    with ZipFile(path) as z:
        assert sum(name.startswith("BinData/") for name in z.namelist()) == 4


def lines_of(page):
    return [((b[1] / 1000, b[0] / 1000, b[3] / 1000, b[2] / 1000), t) for t, b in page.lines]


@pytest.mark.parametrize("vertical", [True, False])
def test_an_engine_line_across_a_drawing_does_not_make_it_text(vertical, tmp_path):
    box = (330, 480, 670, 820)
    page = Page(vertical).fill([box]).ring(box)
    pf.ink_map(page.image).save(tmp_path / "map.png")
    figure = {"box": pf.find(page.image)[0], "map": str(tmp_path / "map.png")}
    whole = lines_of(Page(vertical).fill())                  # read from edge to edge, as if nothing stood between
    assert not pf.of_text(figure, whole)
    seal = Page(vertical).fill()
    seal.draw.rectangle([330, 480, 510, 660], outline=90, width=10)
    pf.ink_map(seal.image).save(tmp_path / "map.png")
    assert pf.of_text({"box": (0.3, 0.3, 0.6, 0.6), "map": str(tmp_path / "map.png")}, whole)


def test_a_wide_ring_of_scattered_characters_is_found():
    box = (250, 450, 750, 950)
    found = pf.find(Page(True).fill([box]).ring(box).image)
    assert len(found) == 1 and pf._share((0.25, 0.32, 0.75, 0.68), found[0]) > 0.9
    assert pf.find(Page(True).fill().image) == []


@pytest.mark.parametrize("words", ["으뜸으로 삼으며 ", "藏風得水爲上先察山之來龍次觀水之去路"])
def test_text_without_sentence_ends_does_not_carry_the_picture_away(tmp_path, monkeypatch, words):
    monkeypatch.setitem(globals(), "TEXT", words)
    source, work, _read = book(tmp_path, True)
    order = flow(build(source, work, True, "--layout", "flow", "--hwpx-auto-layout", "--hwpx-publication"))
    at = [k for k, t in enumerate(order) if t.startswith("그림×")]
    assert at and any(not order[k].startswith("그림×") for k in range(at[0]))
    assert sum(sum(c.isalnum() for c in t) for t in order[:at[0]] if not t.startswith("그림×")) < 1600


def test_a_page_of_pictures_alone_is_a_document(tmp_path):
    source, work, _read = book(tmp_path, True)
    record = json.loads((work / "readings" / "p003.json").read_text(encoding="utf-8"))
    order = flow(build(source, work, True, "--layout", "flow", "--hwpx-auto-layout", "--hwpx-publication", "--pages", "3"))
    assert record["pdf_page"] == 3 and any(t.startswith("그림×") for t in order)


def test_a_second_build_does_not_look_again(tmp_path, monkeypatch):
    source, work, _read = book(tmp_path, True)
    build(source, work, True, "--layout", "page")
    monkeypatch.setattr(pf, "find", lambda _image, **_k: pytest.fail("looked again"))
    build(source, work, True, "--layout", "page")


def test_labels_round_a_diagram_leave_the_text_but_a_list_stays():
    from yeone_ocr.page_structure import _round_about
    ring = ["子一金", "癸四火", "丑四火", "艮三水", "寅一金", "甲四火"]
    lines = ["다음은 本文이다.", *ring, "壬子癸丑艮寅甲卯乙辰巽巳丙午丁未坤申", "本文이 이어진다."]
    assert _round_about(lines, set(range(1, 7))) == set(range(1, 8))
    assert _round_about(["人蔘", "黃芪", "白朮", "當歸", "川芎", "甘草", "生薑"], set()) == set()      # a printed list
    assert _round_about(["甲乙丙丁戊己庚辛"], {0}) == set()


def test_a_picture_stands_where_its_labels_were_read():
    lines = [(0.8, 0.1, 0.84, 0.9), None, None, (0.2, 0.1, 0.24, 0.9)]
    assert pf.settle(lines, [(0.4, 0.3, 0.6, 0.6)], True, {1, 2})[1] == [3]


def test_large_type_of_a_title_is_no_drawing():
    page = Page(False)
    big = ImageFont.truetype(str(FONT), 84)
    for text in ("목 차", "제1장 약리"):
        page.draw.rectangle((0, 0, W, H), fill=246)
        page.at, page.lines = 0, []
        page.draw.text((W / 2, 260), text, font=big, fill=20, anchor="mm")
        page.fill([(90, 180, 910, 340)])
        assert pf.find(page.image) == []


def test_a_name_in_latin_letters_never_leaves_with_a_drawing():
    from yeone_ocr import page_structure as ps
    page = Page(False)
    page.draw.ellipse((330, 500, 670, 760), outline=20, width=4)
    page.draw.line((330, 630, 670, 630, 500, 500), fill=20, width=4)
    page.fill([(320, 490, 680, 830)])
    page.draw.text((500, 800), "cinnamaldehyde", font=page.font, fill=20, anchor="mm")
    above = [t for t, b in page.lines if b[0] < 340]
    texts = above + ["OH", "cinnamaldehyde"] + [t for t, b in page.lines if b[0] >= 340]
    record = {"pdf_page": 1, "_page_figures": [{"box": list(b), "file": "x", "drawn": True, "keep": False} for b in pf.find(page.image)]}
    assert record["_page_figures"]
    ps.around_figures(record, [(f"local-line-{k}", t) for k, t in enumerate(texts)], lambda _n: page.image)
    assert len(above) + 1 not in record["_inside_figures"]


@pytest.mark.parametrize("sections", [1, 3])
def test_a_template_of_several_sections_takes_every_picture(tmp_path, sections):
    """The sections after the first are taken out of the template; the pictures put in later must all stay on the package's list."""
    from hwpx import HwpxDocument
    template = tmp_path / "양식.hwpx"
    doc = HwpxDocument.new()
    for _ in range(sections - 1):
        doc.add_section()
    doc.save_to_path(str(template))
    doc.close()
    source, work, _read = book(tmp_path, False)
    path = build(source, work, False, "--layout", "flow", "--template", str(template))
    with ZipFile(path) as z:
        parts = {name for name in z.namelist() if name.startswith("BinData/")}
        listed = {item.get("href") for item in etree.fromstring(z.read("Contents/content.hpf")).iter("{*}item")}
        assert len(parts) == 4 and parts <= listed
        assert sum(name.startswith("Contents/section") for name in z.namelist()) == 1
