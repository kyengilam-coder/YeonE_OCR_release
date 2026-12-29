"""Lines that Tesseract lost whole: a printed line of Chinese or Korean that came back as "EL LE" or a few letters.

It took the line for a much lower one than it is, and read a squeezed picture of it. Cut out, enlarged and read as a
single line, most of them come back. The text and the TSV are changed together, or not at all."""
from __future__ import annotations

import csv
import io
import re
from difflib import SequenceMatcher

OWN = re.compile("[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u9fff\uac00-\ud7a3\uf900-\ufaff]")
KEY = ("page_num", "block_num", "par_num", "line_num")
MOST = 60                        # lines read again on one page


def _amount(text):
    """The width the text needs, in glyphs: a Latin letter, a digit or a stop takes half of one."""
    own = len(OWN.findall(text))
    return own + 0.5 * (sum(not c.isspace() for c in text) - own)


def _parsed(tsv):
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    return reader.fieldnames, list(reader)


def _lines(rows):
    """[(row numbers of the words, box, text, confidence)] of the lines, in the order of the TSV."""
    found = {}
    for number, row in enumerate(rows):
        if int(row["level"]) == 5 and (row["text"] or "").strip():
            found.setdefault(tuple(row[k] for k in KEY), []).append(number)
    out = []
    for numbers in found.values():
        boxes = [[int(float(rows[n][k])) for k in ("left", "top", "width", "height")] for n in numbers]
        box = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)]
        out.append((numbers, box, "".join(rows[n]["text"] for n in numbers),
                    sum(float(rows[n]["conf"]) for n in numbers) / len(numbers)))
    return out


def lost(lines):
    """[(index, box)] of the lines whose text is much too short for their width, and the usual width of a glyph."""
    widths = sorted((box[2] - box[0]) / _amount(text) for _n, box, text, _c in lines if len(OWN.findall(text)) > 8)
    if len(widths) < 3:
        return [], 0
    em = widths[len(widths) // 2]
    return [(k, box) for k, (_n, box, text, _c) in enumerate(lines)
            if box[2] - box[0] > 5 * em and _amount(text) < 0.5 * (box[2] - box[0]) / em][:MOST], em


def _printed(piece, em):
    """Glyphs all along the strip: not a name, a row of dots and a page number, nor two words far apart."""
    import numpy as np
    values = np.asarray(piece, np.int16)
    paper, ink = np.percentile(values, 80), np.percentile(values, 2)
    cells = max(1, round(values.shape[1] / em))
    dark = values < paper - 0.4 * (paper - ink)
    filled = [dark[:, values.shape[1] * k // cells:values.shape[1] * (k + 1) // cells].mean() > 0.05 for k in range(cells)]
    return paper - ink > 30 and sum(filled) >= 0.75 * cells


def _middle(dark, box, em):
    """The row in the middle of the printed line at the box, whose own height is not to be trusted."""
    import numpy as np
    guess, half, reach = (box[1] + box[3]) / 2, 0.5 * em, round(0.4 * em)
    ink = np.concatenate(([0], np.cumsum(dark[:, box[0]:box[2]].sum(axis=1))))
    row = lambda value: int(min(max(round(value), 0), len(ink) - 1))
    held = lambda shift: ink[row(guess + shift + half)] - ink[row(guess + shift - half)]
    best = max(held(shift) for shift in range(-reach, reach + 1))
    good = [shift for shift in range(-reach, reach + 1) if held(shift) >= 0.98 * best]
    return guess + (good[0] + good[-1]) / 2


def _beside(a, b):
    """Whether two boxes share a good part of the narrower one's width."""
    return min(a[2], b[2]) - max(a[0], b[0]) > 0.3 * min(a[2] - a[0], b[2] - b[0])


def read_again(image_path, text, tsv, read, folder):
    """(text, tsv, what the recovered lines were at first). ``read(picture) -> tsv`` reads a TIFF with one line on each page."""
    import numpy as np
    from PIL import Image
    names, rows = _parsed(tsv)
    lines = _lines(rows)
    wanted, em = lost(lines)
    if not wanted:
        return text, tsv, []
    parts = text.splitlines(keepends=True)
    written = [k for k, part in enumerate(parts) if part.strip()]
    bare = lambda value: "".join(value.split())
    if len(written) != len(lines) or any(bare(parts[k]) != bare(line[2]) for k, line in zip(written, lines)):
        return text, tsv, []                              # not certain which line is which
    cuts, pieces, tried = [], [], []
    asked = {index for index, _box in wanted}
    held = [(box, (box[1] + box[3]) / 2) for k, (_n, box, _t, _c) in enumerate(lines) if k not in asked]
    with Image.open(image_path) as opened:
        page = opened.convert("L")
        values = np.asarray(page)
        paper, ink = np.percentile(values, 60), np.percentile(values, 1)
        dark = values < (paper + ink) / 2
        for index, box in wanted:
            middle, half, side = _middle(dark, box, em), 0.95 * em, 0.6 * em
            # A stray box over a line that was read, or a second one over the same line, would write that line twice.
            if any(_beside(box, other) and abs(middle - row) < 0.6 * em for other, row in held):
                continue
            held.append((box, middle))
            cut = [max(0, round(box[0] - side)), max(0, round(middle - half)),
                   min(page.width, round(box[2] + side)), min(page.height, round(middle + half))]
            piece = page.crop(cut)
            if not _printed(piece, em):
                continue
            tried.append((index, box, middle))
            pieces.append(piece.resize((piece.width * 2, piece.height * 2), Image.Resampling.LANCZOS))
            cuts.append(cut)
    if not pieces:
        return text, tsv, []
    sheet = folder / "lines.tif"
    pieces[0].save(sheet, save_all=True, append_images=pieces[1:], dpi=(300, 300))
    _names, again = _parsed(read(sheet))
    by_page = {}
    for line in _lines(again):
        by_page.setdefault(int(again[line[0][0]]["page_num"]), []).append(line)
    taken, given = {}, []
    for number, ((index, box, middle), cut) in enumerate(zip(tried, cuts), 1):
        found = by_page.get(number, [])
        if len(found) != 1:
            continue
        numbers, _box, new, sure = found[0]
        _n, _b, old, before = lines[index]
        # The ends of the strip read as a dash each.
        words = [again[n]["text"] for n in numbers]
        while words and not words[0].strip("_-—|"):
            words, numbers = words[1:], numbers[1:]
        while words and not words[-1].strip("_-—|"):
            words, numbers = words[:-1], numbers[:-1]
        if not words:
            continue
        words[0], words[-1] = words[0].lstrip("_-—|"), words[-1].rstrip("_|")
        new = "".join(words)
        room = (box[2] - box[0]) / em
        if (sure < 45 or sure < before or not 0.6 * room <= _amount(new) <= 1.4 * room
                or len(OWN.findall(new)) < max(4, len(OWN.findall(old)) + 3) or len(set(new)) < 0.4 * min(len(new), 20)):
            continue                                     # a picture, a row of dots, or no better than it was
        near = [bare(text) for k, (_n, other, text, _c) in enumerate(lines)
                if k != index and abs((other[1] + other[3]) / 2 - middle) < 5 * em] + given
        if any(len(text) > 3 and SequenceMatcher(None, new, text, autojunk=False).ratio() > 0.6 for text in near):
            continue                                     # the line above or below, not this one
        given.append(new)
        high, low = round(middle - 0.55 * em), round(middle + 0.55 * em)
        taken[index] = []
        for word, n in zip(words, numbers):
            left, top, width, height = (int(again[n][k]) // 2 for k in ("left", "top", "width", "height"))
            top, bottom = max(high, cut[1] + top), min(low, cut[1] + top + height)
            if bottom <= top:
                top, bottom = high, low
            taken[index].append(again[n] | {"text": word, "left": cut[0] + left, "top": top, "width": max(1, width),
                                            "height": bottom - top})
    if not taken:
        return text, tsv, []
    gone, put = set(), {}
    heads = {tuple(row[k] for k in KEY): row for row in rows if int(row["level"]) == 4}
    for index, words in taken.items():
        numbers = lines[index][0]
        gone.update(numbers)
        key = {k: rows[numbers[0]][k] for k in KEY}
        head = heads.get(tuple(key.values()))
        if head:                                         # the glyph check looks at the box of the line
            left, top = min(word["left"] for word in words), min(word["top"] for word in words)
            head.update(left=left, top=top, width=max(word["left"] + word["width"] for word in words) - left,
                        height=max(word["top"] + word["height"] for word in words) - top)
        put[numbers[0]] = [word | key | {"word_num": n} for n, word in enumerate(words, 1)]
        ending = parts[written[index]][len(parts[written[index]].rstrip("\r\n")):]
        parts[written[index]] = " ".join(word["text"] for word in words) + ending
    out = ["\t".join(names)]
    for number, row in enumerate(rows):
        for one in put.get(number, [] if number in gone else [row]):
            out.append("\t".join(str(one[name] if one[name] is not None else "") for name in names))
    return "".join(parts), "\n".join(out) + "\n", [lines[index][2] for index in taken]
