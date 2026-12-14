"""Reconstruct numbered, two-column contents separated by full-width headings.

Each item keeps its own editable label. Use the OCR rectangles to establish
column membership, independently of the PDF search layer's reading order.
Only trust contiguous runs that agree with both the numbers and the geometry.
"""
from __future__ import annotations

import re
from statistics import median

from .pdf_contents import _geometry
from .reading_lists import _region_text

_TITLE = re.compile(r"(?:目[錄录]|.{0,45}卷(?:之|第)?[一二三四五六七八九十百千〇零\d]+)")
_MARK = re.compile(r"(?:^|(?<=[\s|]))(\d{1,5})(?:[.．。]|(?=\t))")
_DOTS = " \t.…⋯．•・·"
_END = re.compile(r"[（(]*\s*(\d{1,4})\s*[）)]*[.．]?$")
_ENTRY = "차례 항목"


def _valid_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(isinstance(x, (int, float)) for x in box))


def _positions(regions):
    """Find the printed centre line for each item and the right edges of both columns."""
    points, ends = {}, [[], []]
    for reg in regions:
        if reg.get("table_rows") or reg.get("kind") in ("단순표", "복잡한표"):
            return {}, []
        parts = _region_text(reg)
        box = reg.get("bbox")
        if not parts or not _valid_box(box):
            continue
        top, left, bottom, right = box
        if not 0 <= top < bottom <= 1000 or not 0 <= left < right <= 1000:
            continue
        text = "".join(parts).strip()
        mark = _MARK.match(text)
        if not mark and "|" in text:
            mark = _MARK.search(text, text.index("|")+1)
            if mark:
                left = max(left, 500)
        if mark:
            number = int(mark[1])
            if number in points:
                return {}, []
            points[number] = (int(left > 375), (top + bottom)/2)
        if re.search(r"\d[)）]$", text):
            if 320 < right < 550:
                ends[0].append(right)
            if 750 < right < 995:
                ends[1].append(right)
    return points, ends


def _digits(image, y, edge):
    """Only measure separated digit components inside a printed pair of parentheses."""
    import cv2
    h, w = image.shape
    patch = image[max(0,int((y-14)*h/1000)):int((y+14)*h/1000),
                  int((edge-122)*w/1000):int((edge+10)*w/1000)]
    if not patch.size:
        return []
    _, ink = cv2.threshold(patch, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    stats = cv2.connectedComponentsWithStats(ink, 8)[2][1:]
    boxes = sorted((x,y,width,height) for x,y,width,height,_ in stats if height >= h*.007)
    if not 3 <= len(boxes) <= 6:
        return []
    height = (boxes[0][3] + boxes[-1][3])/2
    if any(dx > height*.44 or abs(dy-height) > height*.12 for _,_,dx,dy in (boxes[0],boxes[-1])):
        return []
    digits = []
    for x, top, dx, dy in boxes[1:-1]:
        if not .60 < dy/height < .96 or not .25 < dx/dy < .91:
            return []
        im = cv2.resize(ink[top:top+dy,x:x+dx], (18,24), interpolation=cv2.INTER_AREA)
        digits.append(im.astype("float32").ravel())
    return digits


def _measured(page, positions, ends, refs):
    """Read damaged references by matching ink against other references on this page."""
    if not hasattr(page, "get_pixmap") or not ends or min(map(len, ends)) < 2:
        return {}
    try:
        import cv2
        import numpy as np
        import pymupdf
    except ImportError:
        return {}
    try:
        return _read_ink(page, positions, ends, refs, np, pymupdf)
    except (cv2.error, RuntimeError, ValueError):
        # A failed optional raster analysis still permits verified text-layer references.
        return {}


def _read_ink(page, positions, ends, refs, np, pymupdf):
    scale = 1800 / max(page.rect.width, page.rect.height / 1.6, 1)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale,scale), colorspace=pymupdf.csGRAY, alpha=False)
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    edges = [median(col) for col in ends]
    samples, labels, pending = [], [], {}
    for number, ref in refs.items():
        side, y = positions[number]
        glyphs = _digits(image,y,edges[side])
        if not glyphs:
            continue
        if len(ref) == len(glyphs):
            samples.extend(glyphs)
            labels.extend(ref)
        elif len(ref) < len(glyphs):
            pending[number] = glyphs
    if len(set(labels)) < 4 or not pending:
        return {}

    def norm(arr):
        v = np.stack(arr)
        v -= v.mean(axis=1,keepdims=True)
        return v/np.maximum(1, np.linalg.norm(v,axis=1,keepdims=True))

    templates = norm(samples)
    recovered = {}
    for number, glyphs in pending.items():
        value = ""
        for scores in norm(glyphs) @ templates.T:
            best = int(scores.argmax())
            runner = max(s for s,label in zip(scores,labels) if label != labels[best])
            if scores[best] < .82 or scores[best] - runner < .08:
                break
            value += labels[best]
        if len(value) == len(glyphs) and not value.startswith("0"):
            recovered[number] = value
    return recovered


def _split(raw):
    raw = raw.strip()
    # OCR sometimes leaves a lone digit after an empty parenthesis,
    # or repeats the last digit at the very end of a dotted leader.
    raw = re.sub(r"(?<=…)\(\)(?=\d+$)", "", raw)
    raw = re.sub(r"(?<=…)(\d)\s*(?=\(\d*\1\)$)", "", raw)
    m = _END.search(raw)
    if m and (m.start() == 0 or raw[m.start()] in "(（ \t" or raw[m.start()-1] in _DOTS
              or raw.endswith((")", "）"))):
        return raw[:m.start()].rstrip(_DOTS), m[1]
    if re.search(r"[…⋯]+[（()）·]*$", raw):
        raw = re.sub(r"[…⋯]+[（()）·]*$", "", raw)
    return raw.rstrip(_DOTS), ""


def _wrap(rows, positions, side, value, y):
    """Assign a wrapped reference to the preceding row on the same side only."""
    target = next((k for k in reversed(rows) if positions[k][0] == side), None)
    if target is None or rows[target][1] or not -12 <= y-positions[target][1] <= 42:
        return False
    rows[target] = rows[target][0], value
    return True


def _blocks(texts, positions):
    """Keep independent lists above and below an intervening volume heading."""
    blocks = []
    rows = {}
    for text in texts:
        if _TITLE.fullmatch("".join(text.split())):
            if rows:
                blocks.append(rows)
                rows = {}
            blocks.append(text)
            continue
        marks = list(_MARK.finditer(text))
        if not marks:
            value = re.fullmatch(r"[（(](\d{1,4})[)）]", text)
            if not value or not rows:
                return None
            side, y = positions[next(reversed(rows))]
            if not _wrap(rows, positions, side, value[1], y):
                return None
            continue
        if len(marks)>2 or any(int(m[1]) not in positions for m in marks):
            return None
        prefix = text[:marks[0].start()].strip()
        if prefix:
            # A wrapped left reference precedes the next entry on the right.
            side, y = positions[int(marks[0][1])]
            value = re.fullmatch(r"[（(](\d{1,4})[)）]", prefix)
            if not value or not side or not _wrap(rows, positions, 0, value[1], y):
                return None
        for m, stop in zip(marks, [x.start() for x in marks[1:]]+[len(text)]):
            key = int(m[1])
            if key in rows or str(key) != m[1]:
                return None
            part = text[m.end():stop].strip().rstrip("|")
            if len(part) > 55:
                return None
            # The OCR may place a right-side continuation after a complete
            # left cell on the same baseline. Both references need brackets.
            extra = re.search(r"(?<=[)）])[. …⋯·]+[（(](\d{1,4})[)）]$",part)
            if extra:
                side, y = positions[key]
                if side or len(marks)>1 or not _wrap(rows, positions, 1, extra[1], y):
                    return None
                part = part[:extra.start()]
            rows[key] = _split(part)
    if rows:
        blocks.append(rows)
    return blocks


def _single_column(texts):
    """A list may end with a distinct full-width afterword and appendix."""
    for i, text in enumerate(texts):
        if (i < 3 or _MARK.search(text) or not text[0].isalpha() and text[0] not in "《『["
                or not re.search(r"[（(]\d+[)）]$", text)):
            continue
        tail, numbers = [], set()
        for line in texts[i:]:
            if (not re.search(r"[（(]\d{1,4}[)）]$", line)
                    or len(list(_MARK.finditer(line))) > 1):
                break
            label, ref = _split(line)
            if not ref or not any(c.isalpha() for c in label):
                break
            if mark := _MARK.match(label):
                numbers.add(int(mark[1]))
            tail.append(("차례 한 단", f"{label}\t({ref})"))
        else:
            if len(tail) >= 3:
                return texts[:i], tail, numbers
    return texts, [], set()


def _resolve_references(page, positions, ends, refs, notes):
    """Check the reference before using it to look up the corresponding article."""
    printed = _geometry(page, {str(k) for k in refs})[0] if hasattr(page, "get_text") else {}
    measured = _measured(page, positions, ends, refs)
    previous = 0
    for number, ref in refs.items():
        anchor = printed.get(str(number))
        source = anchor[2] if anchor and anchor[1] == positions[number][0] else None
        candidate = measured.get(number) or source
        # Never invent a folio from the positions of its neighbours. A damaged
        # field must agree with the original visible digits in order.
        if candidate and len(candidate) > len(ref):
            digits = iter(candidate)
            if all(c in digits for c in ref) and int(candidate) >= previous:
                ref = refs[number] = candidate
        if not ref or int(ref) < previous:
            notes.append(f"{number}번 목차 참조 쪽수 대조 필요")
        else:
            previous = int(ref)


def _verified_names(page, positions, ends, refs, all_records, bodies):
    """Require a matching number, name and reference from independent sources."""
    if not all_records or not bodies or not all(ends) or not hasattr(page, "get_text"):
        return {}
    from .collate.zh import compare_key

    pages = {}
    for n, record in all_records.items():
        key = str(record.get("merged", {}).get("print_page", ""))
        if key.isdecimal() and n > page.number + 1:
            pages[key] = n if key not in pages else None
    words = sorted(page.get_text("words"))
    h, w = page.rect.height, page.rect.width
    boundary = median(ends[0]) + 10
    labels = {}
    for number, ref in refs.items():
        n = pages.get(ref)
        if n not in bodies:
            continue
        side, y = positions[number]
        line = "".join("".join(x[4].split()) for x in words
                       if abs((x[1]+x[3])*500/h-y) < 10 and (x[0]*1000/w > boundary) == side)
        match = re.fullmatch(r"(\d+)[.。．]([㐀-鿿]{1,12})\W+[（(](\d+)[)）]", line.strip("|I"))
        if not match or int(match[1]) != number or match[3] != ref:
            continue
        name = match[2]
        # A complete headword in the article, not just a prefix shared with the TOC.
        title = re.compile(rf"(?<!\d){number}[.．。]\s*([㐀-鿿]{{{len(name)}}})(?=$|[味性\[（( ])")
        found = [m[1] for para in bodies[n][0] for m in title.finditer(para)]
        if len(found) == 1 and compare_key(found[0]) == compare_key(name):
            labels[number] = found[0]
    return labels


def resolve_toc(page, record, selected, *, warnings=None, all_records=None, bodies=None):
    """Return native column groups only if original OCR and HWPX agree on item IDs."""
    if not record or len(selected) < 3:
        return None
    texts = [line.strip() for p in selected for line in p.text.splitlines() if line.strip()]
    if sum(len(re.findall(r"\d[)）]", t)) for t in texts) < 3:
        return None
    merged = record.get("merged", {})
    n = record.get("pdf_page")
    if (not isinstance(n,int) or n != merged.get("pdf_page", n)
            or n != getattr(page, "number", n-1)+1):
        return None
    regions = merged.get("regions", [])
    positions, ends = _positions(regions)
    if not positions:
        return None
    notes = []
    # A speck on the divider sometimes becomes a one-character paragraph.
    # Require its original thumbnail-sized bounding box in the gutter.
    for r in regions:
        box = r.get("bbox")
        if not _valid_box(box):
            continue
        top, x, bottom, end = box
        if 445 < x < 560 and end-x < 10 and bottom-top < 10:
            dot = "".join(_region_text(r)).strip()
            if dot in (":", "：", "|") and dot in texts:
                texts.remove(dot)
                notes.append(f"가운데 단 구분선에서 분리한 기호 · {dot}")
    paired, appendix, appendix_ids = _single_column(texts)
    blocks = _blocks(paired, positions)
    if not blocks or isinstance(blocks[-1], str):
        return None
    numbers = [k for d in blocks if isinstance(d,dict) for k in sorted(d)]
    if (len(numbers) < 5 or set(numbers) != positions.keys() - appendix_ids
            or numbers != list(range(numbers[0],numbers[0]+len(numbers)))):
        return None
    refs = {}
    for block in blocks:
        if isinstance(block,str):
            continue
        sides = [[k for k in sorted(block) if positions[k][0]==j] for j in range(2)]
        if not all(sides) or sides[0]+sides[1] != sorted(block):
            return None
        if any(positions[a][1] >= positions[b][1] for col in sides for a,b in zip(col,col[1:])):
            return None
        if abs(positions[sides[0][0]][1]-positions[sides[1][0]][1])>14:
            return None
        refs.update((k, block[k][1]) for k in sorted(block))
    _resolve_references(page, positions, ends, refs, notes)
    verified = _verified_names(page, positions, ends, refs, all_records, bodies)
    result = []
    for block in blocks:
        if isinstance(block,str):
            result.append(("차례 제목",block))
            continue
        right = False
        for number in sorted(block):
            side = positions[number][0]
            role = "오른쪽 "+_ENTRY if side and not right else _ENTRY
            right = bool(side)
            label = block[number][0]
            ref = refs[number]
            if number in verified and re.fullmatch(r"[㐀-鿿]*", label):
                longer = verified[number]
                letters = iter(longer)
                if len(longer) > len(label) and all(c in letters for c in label):
                    label = longer
            text = f"{number}. {label}".rstrip()
            if ref:
                text += f"\t({ref})"
            if not any(c.isalpha() for c in label):
                notes.append(f"{number}번 목차 항목명 대조 필요")
            result.append((role,text))
    if warnings is not None:
        warnings.extend(notes)
    return result + appendix
