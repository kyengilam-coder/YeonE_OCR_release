"""Lines Tesseract lost whole are read once more by themselves; the text and the word boxes change together."""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ab_ocr import lost_lines, ocr

HEAD = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
GOOD = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來"
AGAIN = "暑往秋收冬藏閏餘成歲律呂調陽雲騰致雨"


def page(path, rows=6, bare=()):
    image = Image.new("L", (1000, 700), 255)
    draw = ImageDraw.Draw(image)
    for row in range(rows):
        for k in range(18):
            if row in bare and 2 < k < 16:
                continue
            x, y = 100 + k * 40, 60 + row * 90
            draw.rectangle((x + 3, y + 3, x + 33, y + 33), outline=0, width=3)
            draw.line((x + 18, y + 3, x + 18, y + 33), fill=0, width=3)
    image.convert("RGB").save(path, dpi=(300, 300))
    return path


def reading(texts, lows=()):
    rows = [HEAD]
    for row, text in enumerate(texts):
        high = 12 if row in lows else 36
        rows.append(f"4\t1\t1\t1\t{row + 1}\t0\t100\t{60 + row * 90 + (12 if row in lows else 0)}\t720\t{high}\t-1\t\n")
        rows.append(f"5\t1\t1\t1\t{row + 1}\t1\t100\t{60 + row * 90 + (12 if row in lows else 0)}\t720\t{high}\t{20 if row in lows else 90}\t{text}\n")
    return "\n".join(texts) + "\n\f", "".join(rows)


def answer(text, conf=80, page_number=1):
    return HEAD + "".join((
        f"5\t{page_number}\t1\t1\t1\t1\t0\t0\t20\t70\t{conf}\t_\n",
        f"5\t{page_number}\t1\t1\t1\t2\t40\t38\t700\t60\t{conf}\t{text[:9]}\n",
        f"5\t{page_number}\t1\t1\t1\t3\t760\t38\t700\t60\t{conf}\t{text[9:]}_\n"))


def test_a_lost_line_comes_back_with_its_place(tmp_path):
    text, tsv = reading([GOOD, GOOD, "EL LE", GOOD, GOOD], lows={2})
    seen = []

    def read(sheet):
        with Image.open(sheet) as pages:
            seen.extend((getattr(pages, "n_frames", 1), pages.size))
        return answer(AGAIN)
    new, table, count = lost_lines.read_again(page(tmp_path / "p.png"), text, tsv, read, tmp_path)
    assert count == ["EL LE"] and seen[0] == 1 and seen[1][0] > 1400     # one strip, enlarged
    lines = new.splitlines()
    assert "".join(lines[2].split()) == AGAIN and [lines[k] for k in (0, 1, 3, 4)] == [GOOD] * 4 and new.endswith("\f")
    words = ocr.parse_tsv(table, 1000, 700)
    mine = [word for word in words if word["line"] == 3]
    assert "".join(word["text"] for word in mine) == AGAIN and len(words) == 6
    assert all(230 <= word["bbox"][1] < word["bbox"][3] <= 285 and 90 <= word["bbox"][0] < word["bbox"][2] <= 850 for word in mine)
    assert ["".join(line.split()) for line in lines if line.strip()] == ["".join(w["text"] for w in words if w["line"] == n) for n in range(1, 6)]


@pytest.mark.parametrize("again,conf", [("EL", 90), (AGAIN, 30), ("一一一一一一一一一一一一一一一一一一", 90), (AGAIN * 3, 90), ("", 90)])
def test_an_answer_that_is_no_better_changes_nothing(tmp_path, again, conf):
    text, tsv = reading([GOOD, GOOD, "EL LE", GOOD], lows={2})
    assert lost_lines.read_again(page(tmp_path / "p.png"), text, tsv, lambda _s: answer(again, conf), tmp_path) == (text, tsv, [])


def test_lines_that_are_short_for_a_reason_cost_nothing(tmp_path):
    never = lambda _sheet: pytest.fail("read again")
    image = page(tmp_path / "p.png", bare={2})
    text, tsv = reading([GOOD, GOOD, "甘草 12", GOOD], lows={2})         # a name and its page number, white between them
    assert lost_lines.read_again(image, text, tsv, never, tmp_path)[2] == []
    text, tsv = reading([GOOD] * 4)
    assert lost_lines.read_again(image, text, tsv, never, tmp_path)[2] == []
    text, tsv = reading(["It is a page of English words"] * 4)
    assert lost_lines.read_again(image, text, tsv, never, tmp_path)[2] == []
    text, tsv = reading([GOOD, GOOD, "EL", GOOD], lows={2})
    assert lost_lines.read_again(image, text.replace("EL", "LE"), tsv, never, tmp_path)[2] == []      # not certain which line is which


def test_the_box_of_the_line_follows_its_words(tmp_path):
    text, tsv = reading([GOOD, GOOD, "EL LE", GOOD], lows={2})
    _text, table, _first = lost_lines.read_again(page(tmp_path / "p.png"), text, tsv, lambda _s: answer(AGAIN), tmp_path)
    rows = [row.split("\t") for row in table.splitlines() if row.split("\t")[4] == "3"]
    top, height = int(rows[0][7]), int(rows[0][9])
    assert rows[0][0] == "4" and height >= 30 and all(top <= int(r[7]) and int(r[7]) + int(r[9]) <= top + height for r in rows[1:])


def test_no_line_is_written_twice(tmp_path):
    image = page(tmp_path / "p.png")
    text, tsv = reading([GOOD, GOOD, "EL LE", GOOD], lows={2})
    assert lost_lines.read_again(image, text, tsv, lambda _s: answer(GOOD), tmp_path) == (text, tsv, [])       # its neighbour
    stray = "5\t1\t1\t1\t{}\t1\t100\t{}\t720\t10\t20\tELLE\n"
    text, tsv = reading([GOOD, GOOD, GOOD, GOOD])                                                      # a stray box over a line
    never = lambda _sheet: pytest.fail("read again")
    assert lost_lines.read_again(image, text.replace("\f", "ELLE\n"), tsv + stray.format(9, 158), never, tmp_path)[2] == []
    text, tsv = reading([GOOD, GOOD, "EL LE", GOOD], lows={2})                                          # two over one lost line
    pages = []
    def read(sheet):
        with Image.open(sheet) as opened:
            pages.append(opened.n_frames)
        return answer(AGAIN)
    _t, _v, first = lost_lines.read_again(image, text.replace("\f", "ELLE\n"), tsv + stray.format(9, 262), read, tmp_path)
    assert pages == [1] and first == ["EL LE"]


def run_with(monkeypatch, tmp_path, second):
    calls = []
    text, tsv = reading([GOOD, GOOD, "EL LE", GOOD, GOOD], lows={2})
    monkeypatch.setattr(ocr, "doctor", lambda **_: dict(available=True, executable="x", version="5", languages=["chi_tra"],
                                                        message="", tessdata_dir=None))
    monkeypatch.setattr(ocr, "_engine_metadata", lambda *_: {})

    def run(argv, **_):
        calls.append(argv)
        if len(calls) > 1:
            if isinstance(second, Exception):
                raise second
            Path(argv[2] + ".tsv").write_text(second, encoding="utf-8")
            return
        Path(argv[2] + ".txt").write_text(text, encoding="utf-8")
        Path(argv[2] + ".tsv").write_text(tsv, encoding="utf-8")
    monkeypatch.setattr(ocr, "_run", run)
    return calls, page(tmp_path / "p.png")


def test_the_reading_of_a_page_has_the_recovered_line(tmp_path, monkeypatch):
    calls, source = run_with(monkeypatch, tmp_path, answer(AGAIN))
    result = ocr.recognize_file(source, languages="chi_tra", psm=6)
    assert AGAIN in "".join(result.text.split()) and "EL" not in result.text and result.preprocessing["lines_read_again"] == 1
    assert len(calls) == 2 and calls[1][calls[1].index("--psm") + 1] == "13" and calls[0][calls[0].index("--psm") + 1] == "6"


def test_a_failed_second_look_keeps_the_page_and_a_stop_stops(tmp_path, monkeypatch):
    calls, source = run_with(monkeypatch, tmp_path, ocr.OCRError("too long"))
    assert "EL LE" in ocr.recognize_file(source, languages="chi_tra", psm=6).text and len(calls) == 2
    calls, source = run_with(monkeypatch, tmp_path, ocr.OCRCancelled("중지"))
    with pytest.raises(ocr.OCRCancelled):
        ocr.recognize_file(source, languages="chi_tra", psm=6)


def test_the_second_look_has_a_time_of_its_own(tmp_path, monkeypatch):
    calls, source = run_with(monkeypatch, tmp_path, answer(AGAIN))
    limits, inner = [], ocr._run
    monkeypatch.setattr(ocr, "_run", lambda argv, **options: (limits.append(options["timeout"]), inner(argv, **options))[1])
    ocr.recognize_file(source, languages="chi_tra", psm=6, timeout=15)
    calls.clear()
    ocr.recognize_file(source, languages="chi_tra", psm=6, timeout=300)
    assert limits[1] <= 5 and limits[3] == 20
    calls.clear()
    ocr.recognize_file(source, languages="chi_tra", psm=6, timeout=5)
    assert len(limits) == 5


def grainy(tmp_path, specks):
    rng = np.random.default_rng(3)
    values = np.full((1400, 1100), 235.0)
    for row in range(100, 1300, 60):
        for x in range(100, 1000, 34):
            values[row:row + 3, x:x + 26] = values[row + 23:row + 26, x:x + 26] = values[row:row + 26, x + 12:x + 15] = 40
    if specks:
        spots = rng.random(values.shape) > 0.997
        for down in range(3):
            for right in range(3):
                values[np.roll(spots, (down, right), (0, 1))] = 100
    values += rng.normal(0, 11, values.shape)
    path = tmp_path / "g.png"
    Image.fromarray(values.clip(0, 255).astype("uint8")).save(path)
    details = {}
    assert ocr._calm(path, details)
    return details["grain"]["treatment"]


def test_grain_is_smoothed_lightly_and_dark_specks_firmly(tmp_path):
    assert grainy(tmp_path, False).startswith("gaussian 0.8") and grainy(tmp_path, True).startswith("gaussian 1.5")
