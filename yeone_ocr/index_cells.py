"""An index whose names and numbers the local engine read as boxes of their own, over two printed columns.

The engine gives the boxes from left to right over the whole page: 甲草 … | 320 | 乙石 … | 138. Here each number goes back to the name
in its own row and column, and one column is read to its end before the next. No letter of an entry is changed.

Chinese indexes stand under the strokes the names begin with, [一丨]. An engine takes those strokes for 1, ) or a dash, so they
are told by their shape on the page picture."""
from __future__ import annotations

import re
from statistics import median

_NUMBER = re.compile(r"[\s.…⋯·・．‥•∙⋅_\-–—]*(\d{1,4}(?:\s*[,，、]\s*\d{1,4})*)[\s.…⋯·・．‥•∙⋅]*$")
_DOTS = re.compile(r"[\s.…⋯·・．‥•∙⋅_]+$")
_ONLY_DOTS = re.compile(r"[\s.…⋯·・．‥•∙⋅_\-–—]*$")
_ENDS_IN_NUMBER = re.compile(r"(.*[^\d\s.…⋯·・．‥•∙⋅,，、])[\s.…⋯·・．‥•∙⋅]*(\d{1,4})[\s.…⋯·・．‥•∙⋅]*$")
_COUNT = re.compile(r"[\d一二三四五六七八九十廿卅]+\s*[畫画劃划획]$")
_SIGN = re.compile(r"[\[［【(（]?\s*(?:[一—–\-1lI|丨)）丿/、丶,，乛→フ7]\s*){1,4}[\]］】]$")
FEWEST = 8                                                    # numbers in boxes of their own


def may_be(texts):
    """Are there enough numbers in boxes of their own for such a list?"""
    return sum(bool(_NUMBER.match(t)) for t in texts) >= max(FEWEST, 0.25 * sum(bool(t.strip()) for t in texts))


def is_sign(text):
    return bool(_SIGN.match(text.strip()))


# ---------------------------------------------------------------- the strokes over a group, from the picture

def sign_of(image, box):
    """[丨乛] as it is printed in this box (left, top, right, bottom) of the picture; "" where its shapes are not clear."""
    import cv2
    import numpy as np
    x0, y0, x1, y1 = box
    high = y1 - y0
    left, top = max(0, int(x0 - 0.35 * high)), max(0, int(y0 - 0.1 * high))
    crop = np.asarray(image.crop((left, top, min(image.width, int(x1 + 0.35 * high)), min(image.height, int(y1 + 0.1 * high)))).convert("L"))
    if crop.size == 0 or int(crop.max()) - int(crop.min()) < 60:
        return ""
    _, ink = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    count, marks, stats, _centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
    found = [(int(x), int(y), int(w), int(h), (marks[y:y + h, x:x + w] == k)) for k, (x, y, w, h, area) in enumerate(stats) if k and area >= 0.004 * high * high]
    found.sort(key=lambda part: part[0])
    a = next((k for k, part in enumerate(found) if _bracket(part[4], high) > 0), None)
    b = next((k for k in range(len(found) - 1, -1, -1) if _bracket(found[k][4], high) < 0), None)
    if a is None or b is None or a >= b:
        return ""
    tall = max(found[a][3], found[b][3])
    inside = [part for part in found[a + 1:b] if max(part[2], part[3]) >= 0.2 * tall]
    signs = [_stroke(part[4], tall) for part in inside]
    return f"[{''.join(signs)}]" if 1 <= len(signs) <= 4 and all(signs) else ""


def _bracket(mask, high):
    """1 for [, -1 for ], 0 for another shape: tall and thin, with both its ends turned to the same side."""
    import numpy as np
    height, width = mask.shape
    if height < 0.5 * high or width > 0.5 * height or width < 3:
        return 0
    end = max(2, height // 8)
    places = [np.nonzero(part.any(0))[0] for part in (mask[:end], mask[-end:], mask[height // 3:2 * height // 3])]
    if not all(len(p) for p in places):
        return 0
    upper, lower, middle = places
    right = min(upper[-1], lower[-1]) - middle[-1]
    left = middle[0] - max(upper[0], lower[0])
    far = max(2, 0.06 * height)
    return 1 if right >= far and right > left else -1 if left >= far and left > right else 0


def _stroke(mask, tall):
    import numpy as np
    height, width = mask.shape
    if width >= 1.6 * height or height < 0.35 * tall and width >= 1.3 * height:
        # The hook of 乛 hangs below its line at the right end; 一 rises a little to the right.
        lowest = [int(np.nonzero(mask[:, x])[0].max()) for x in range(width) if mask[:, x].any()]
        return "乛" if max(lowest[int(0.6 * len(lowest)):]) - min(lowest[:max(1, len(lowest) // 4)]) >= 0.03 * tall else "一"
    if height >= 0.5 * tall:
        end = max(1, height // 6)
        centre = lambda part: float(np.nonzero(part)[1].mean())
        return "丿" if centre(mask[:end]) - centre(mask[-end:]) >= 0.1 * height else "丨"
    return "丶"


# ---------------------------------------------------------------- rows and columns

def _cut(lines):
    """Where the two columns part (in thousandths of the page width), or None."""
    def crossed(x):
        return sum(line.page_box[1] < x < line.page_box[3] for line in lines)
    numbers = [line for line in lines if _NUMBER.match(line.text)]
    best = min((crossed(x), x) for x in range(330, 671, 5))[0]
    if best > max(3, 0.08 * len(lines)):
        return None
    free = [x for x in range(330, 671, 5) if crossed(x) == best]
    stretches = [[free[0]]]
    for x in free[1:]:
        if x - stretches[-1][-1] == 5:
            stretches[-1].append(x)
        else:
            stretches.append([x])
    for stretch in sorted(stretches, key=len, reverse=True):
        middle = (stretch[0] + stretch[-1]) / 2
        sides = [[n for n in numbers if (n.page_box[3] <= middle) == side] for side in (True, False)]
        named = [sum(not _NUMBER.match(l.text) and not _ONLY_DOTS.match(l.text) and (l.page_box[3] <= middle) == side for l in lines) for side in (True, False)]
        if min(map(len, sides)) >= 3 and min(named) >= 3:
            return middle
    return None


def _rows(cells):
    """The boxes of one column as printed rows, each from left to right."""
    if not cells:
        return []
    middle = lambda line: (line.page_box[0] + line.page_box[2]) / 2
    high = median(line.page_box[2] - line.page_box[0] for line in cells)
    rows = []
    for line in sorted(cells, key=middle):
        if rows and middle(line) - sum(map(middle, rows[-1])) / len(rows[-1]) < 0.5 * high:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(row, key=lambda line: line.page_box[1]) for row in rows]


def _entry(row):
    """[name, number] of a printed row; either may be ""."""
    words = [line for line in row if not _ONLY_DOTS.match(line.text)]
    numbers = []
    while words and (match := _NUMBER.match(words[-1].text)):
        numbers.insert(0, match[1])
        words.pop()
    name = "".join(_DOTS.sub("", line.text.strip()) for line in words)
    number = "".join(numbers)
    if not number and (match := _ENDS_IN_NUMBER.match(name)):
        name, number = match[1], match[2]
    name = _DOTS.sub("", name)
    return [name.rstrip(":：;；,，、 ") or name if number else name, number]      # the first dots of a leader read as a colon


def arrange(lines, group, title=None, before="", joined="".join):
    """[group] of an index page in the order it is to be read, or None where it is no such page.

    ``lines``: page_structure.Line with its place; ``group``: page_structure.Group; ``title``: what the name of an index looks like;
    ``before``: the kind of list the page before held; ``joined``: how the lines of a paragraph are put together."""
    lines = [line for line in lines if line.text.strip()]
    if not may_be([line.text for line in lines]) or not all(line.placed and line.page_box for line in lines):
        return None
    head = next((line for line in lines[:3] if title and title.match(line.flat)), None)
    signs = [line for line in lines if is_sign(line.text) or _COUNT.match(line.text.strip())]
    if head is None and before != "색인" and len(signs) < 2:
        return None
    rest = [line for line in lines if line is not head]
    first = min((line.page_box[0] for line in rest if _NUMBER.match(line.text)), default=0)
    notes = [line for line in rest if line.page_box[2] <= first and len(line.flat) > 12]      # a remark between the title and the first entry
    rest = [line for line in rest if line not in notes]
    cut = _cut(rest)
    wide = [line for line in rest if cut and line.page_box[1] < cut < line.page_box[3]]
    if wide:
        return None                                           # something runs over both columns: not for us to part
    out = [group("색인 제목", [head], head.text.strip())] if head is not None else []
    if notes:
        out.append(group("차례 요약", notes, joined([line.text for line in notes])))
    for side in (True, False) if cut else (None,):
        entries = []
        for row in _rows([line for line in rest if side is None or (line.page_box[3] <= cut) == side]):
            text = "".join(line.text.strip() for line in row)
            if _COUNT.match(text) or is_sign(text):
                sign = next((line.sign for line in row if line.sign), "") if not _COUNT.match(text) else ""
                entries.append(["색인 표제" if _COUNT.match(text) else "색인 분류", sign or text, "", row])
                continue
            entries.append(["", *_entry(row), row])
        for k, (role, name, number, row) in enumerate(entries):       # a number a little above or below its name
            if role or name or not number:
                continue
            near = [e for e in entries[max(0, k - 1):k + 2] if not e[0] and e[1] and not e[2] and e[3]
                    and abs(e[3][0].page_box[0] - row[0].page_box[0]) < row[0].page_box[2] - row[0].page_box[0]]
            if len(near) == 1:
                near[0][2], near[0][3] = number, near[0][3] + row
                entries[k][3] = []
        for role, name, number, row in entries:
            if row:
                out.append(group(role or ("색인 항목" if cut else "색인 한 단"), row, (name + "\t" + number if name and number else name or number), columns=2 if cut else 1,
                                 right=side is False))
    listed = [g for g in out if g.role in ("색인 항목", "색인 한 단")]
    return out if listed and sum("\t" in g.text for g in listed) >= 0.7 * len(listed) else None
