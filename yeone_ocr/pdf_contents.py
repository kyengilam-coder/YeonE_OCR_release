"""Map printed contents rows to editable, tab-aligned HWPX entries.

Keep spellings from the editable document.  Use the PDF text layer only to
confirm the page, column and row and, on request, repair a damaged folio.
"""
from __future__ import annotations

import re
from statistics import median

from .pdf_catalog import _NUMBER, _cell

_FOLIO = re.compile(r"[（(]+\s*(\d{1,4})\s*[）)]")
_LEADERS = re.compile(r"(?:[.…]\s*)+(?=[（(]+\s*\d{1,4}\s*[）)])")
_HEADING = re.compile(r"卷第[一二三四五六七八九十百\d]+$|^[『《].*研究資料$|^[『《].*硏究資料$|^目[錄录]$")
_SUMMARY = re.compile(r"^右.{1,26}[种種]")
_PAIR = "차례 항목"


def contents_key(text, *, ignore_folios=False):
    """Compare the original text ignoring only folio ornamentation."""
    value = _LEADERS.sub("", re.sub(r"\s+", "", text))
    value = re.sub(r"\({2,}(?=\d+\))", "(", value)
    value = re.sub(r"(?<=[)）])…+$", "", value)
    return _FOLIO.sub("", value).replace("…", "") if ignore_folios else value


def contents_equivalent(text_before, text_after, *, ignore_folios=False):
    """A complete numbered entry can move, but never part of it."""
    a, b = (contents_key(t, ignore_folios=ignore_folios) for t in (text_before, text_after))
    if a == b:
        return True

    def indexed(text):
        marks = list(_NUMBER.finditer(text))
        if len(marks) < 2 or len({m[1] for m in marks}) != len(marks):
            return None
        stops = [m.start() for m in marks[1:]] + [len(text)]
        return text[:marks[0].start()], {m[1]:text[m.start():end] for m, end in zip(marks, stops)}

    original = indexed(a)
    return original is not None and original == indexed(b)


def _pair_fragments(texts, pairs, anchors):
    """Recover separate OCR paragraphs from each side of a printed row."""
    # Require a known preceding left/right pair and consecutive numbering
    # down both columns.  Never move a fragment containing a wrapped note.
    previous = None
    result = []
    i = 0
    while i < len(texts):
        nums, text = pairs[i], texts[i]
        if len(nums) == 2:
            previous = tuple(map(int, nums))
        elif previous and len(nums) == 1 and i+1 < len(texts) and len(pairs[i+1]) == 1:
            order = (nums[0], pairs[i+1][0])
            left, right = sorted(order, key=int)
            following = (int(left), int(right))
            lines = dict(zip(order, texts[i:i+2]))
            if (following == (previous[0]+1, previous[1]+1)
                    and all(_NUMBER.match(t) and (m := _FOLIO.search(t)) and m.end() == len(t)
                            for t in lines.values())
                    and anchors.get(left, (None, 0))[1] == 0
                    and anchors.get(right, (None, 1))[1] == 1
                    and (order[0] == left or (i+2 < len(texts) and _NUMBER.match(texts[i+2])))):
                text = lines[left] + " " + lines[right]
                nums = (left, right)
                previous = following
                i += 1
            else:
                previous = None
        else:
            previous = None
        result.append((text, nums))
        i += 1
    return result


def _geometry(page, numbers):
    """Index the two columns independently; a scanned divider often reads 1 or I."""
    words = page.get_text("words")
    if not words:
        return {}, set()
    width = page.rect.width
    starts = [w[0] for w in words if w[0] < width*.22 and re.match(r"\d", w[4])]
    if not starts:
        return {}, set()
    split = median(starts) + .403*width
    found, pairs = {}, set()
    rows = []
    for w in sorted(words, key=lambda w: w[1]+w[3]):
        mid = (w[1]+w[3])/2
        if not rows or mid-rows[-1][0] > max(2, .55*(w[3]-w[1])):
            rows.append((mid, [], []))
        rows[-1][1+int(w[0] >= split)].append(w)
    for i, (_, left, right) in enumerate(rows):
        keys = []
        for side, parts in enumerate((left, right)):
            text = "".join(w[4] for w in sorted(parts, key=lambda w:w[0])).strip("I|")
            marker = _NUMBER.match(text)
            if not marker:
                continue
            number = marker[1]
            if side and number not in numbers and number.startswith("1"):
                number = number[1:]
            if number not in numbers:
                continue
            folio = _FOLIO.search(text, marker.end())
            continuation = "" if side else "".join(w[4] for w in sorted(right, key=lambda w:w[0]))
            following = rows[i+1][1+side] if i+1 < len(rows) else []
            next_line = "".join(w[4] for w in sorted(following, key=lambda w:w[0])).strip("I|")
            cell = (i, side, folio[1] if folio else None, continuation.strip("I|"), next_line)
            found[number] = cell if number not in found else None
            keys.append(number)
        if len(keys) == 2:
            pairs.add(tuple(keys))
    return {k:v for k,v in found.items() if v is not None}, pairs


def _printed_note_cut(raw, anchor):
    """An unnumbered right column may continue the entry one row above."""
    from .ai_document_edit import _normalized

    if not anchor or anchor[1] or anchor[2] or not anchor[3] or _NUMBER.match(anchor[3]):
        return len(raw)
    note = anchor[3]
    printed = _FOLIO.search(note)
    actual = re.search(r"[（(]*\d{1,4}[）)]+$", raw)
    end = len(raw)
    if printed:
        if not actual or not printed[1].endswith(re.search(r"\d+", actual[0])[0]):
            return end
        end = actual.start()
        note = note[:printed.start()]
    suffix = _normalized(note)
    if not suffix:
        return end
    # Only break a name/annotation at an existing, source-confirmed gap.
    for m in re.finditer(r"\s+", raw[:end]):
        if _normalized(raw[m.end():end]) == suffix:
            return m.end()
    return len(raw)


def _fields(text):
    return (text.split("\t")+[""]*4)[:4]


def _restore_wrapped_folios(groups, anchors):
    """Require consecutive PDF identifiers directly above/below the missing folio."""
    from .ai_document_edit import _normalized

    for i in range(1,len(groups)-1):
        triple = groups[i-1:i+2]
        if any(role != _PAIR for role, _ in triple):
            continue
        before, current, after = [_fields(t) for _,t in triple]
        for side in (0,1):
            j = 2*side
            if before[j+1] or current[j+1] or _NUMBER.match(current[j]):
                continue
            a, b = _NUMBER.match(before[j]), _NUMBER.match(after[j])
            if not a or not b or int(a[1])+1 != int(b[1]):
                continue
            first, last = anchors.get(a[1]), anchors.get(b[1])
            if (not first or not last or first[1] != side or last[1] != side
                    or first[2] or first[0]+2 != last[0]):
                continue
            note = first[4]
            m = _FOLIO.search(note)
            if (not m or m.end() != len(note) or _NUMBER.match(note)
                    or _normalized(note[:m.start()]) != _normalized(current[j])):
                continue
            # OCR may already supply this folio in the opposite field.
            if m[0] in (current[1], current[3]):
                continue
            current[j] = current[j].rstrip("… ")
            current[j+1] = m[0]
            groups[i] = (_PAIR, "\t".join(current).rstrip())


def contents_columns(lines):
    """Resolve single-cell OCR fragments between intact pairs.

    Reassign a number only if both inferred streams are in strictly increasing
    order. Use a detached page reference only once, in an unfinished entry.
    """
    rows = [(p[:2], p[2:]) for p in map(_fields, lines)]
    columns = [[], []]
    starts = [[], []]
    left_refs = []
    sequence = []
    right_refs = []
    for row in rows:
        markers = [_NUMBER.match(label) for label, _ in row]
        sequence.extend(int(m[1]) for m in markers if m)
        if markers[1]:
            starts[1].append(int(markers[1][1]))
            if ref := _FOLIO.fullmatch(row[1][1]):
                right_refs.append(int(ref[1]))
        if all(markers):
            starts[0].append(int(markers[0][1]))
            refs = [_FOLIO.fullmatch(ref) for _, ref in row]
            if all(refs) and int(refs[0][1]) < int(refs[1][1]):
                left_refs.append(int(refs[0][1]))
    boundary = min(starts[1]) if starts[1] else 0
    consistent = (len(starts[0]) >= 2 and max(starts[0]) < boundary
                  and all((part := [n for n in sequence if (n >= boundary) == side])
                          == sorted(set(part)) for side in (0, 1)))
    if not consistent:
        boundary = 0
    right_refs = [n for n in right_refs if n > max(left_refs, default=0)]
    right_min = min(right_refs) if boundary and len(right_refs) >= 2 else None

    def pending(side):
        col = columns[side]
        return bool(col and _NUMBER.match(col[-1]) and "\t" not in col[-1])

    def add(side, label, folio):
        part = label + ("\t" + folio if folio else "")
        if not part:
            return
        if pending(side) and not _NUMBER.match(part) and not part.startswith("["):
            columns[side][-1] += part
        else:
            columns[side].append(part)

    for left, right in rows:
        if any(left) and not any(right):
            label, folio = left
            marker = _NUMBER.match(label)
            if boundary and marker and int(marker[1]) >= boundary:
                add(1, label, folio)
                continue
            if pending(1):
                ref = _FOLIO.fullmatch(folio)
                if not marker and not pending(0) and not label.startswith("["):
                    add(1, label, folio)
                    continue
                if ref and right_min and int(ref[1]) >= right_min:
                    # The OCR paragraph contains a left annotation followed
                    # by the other column's page number.
                    add(0, label, "")
                    add(1, "", folio)
                    continue
        add(0, *left)
        add(1, *right)

    # The final left entry sometimes wraps to the top of the right column.
    left, right = columns
    if (boundary and pending(0) and right and not _NUMBER.match(right[0])
            and not right[0].startswith("[") and int(_NUMBER.match(left[-1])[1]) == boundary-1):
        if "\t" not in right[0] and len(right) > 1 and right[1].startswith("\t"):
            right[0] += right.pop(1)
        if "\t" in right[0]:
            left[-1] += right.pop(0)
    return columns


def _cell_fields(raw, anchor, restore):
    raw = _LEADERS.sub("", raw.strip())
    folio = ""
    for m in _FOLIO.finditer(raw):
        if m.end() == len(raw):
            folio = m.group()
            if folio.startswith("(("):
                folio = folio[1:]
            raw = raw[:m.start()].rstrip()
    # A lone closing bracket or doubled closing bracket also denotes
    # a printed folio. Keep this OCR spelling, never append a duplicate.
    damaged = None if folio else re.search(r"[（(]*\d{1,4}[）)]+$", raw)
    if damaged:
        folio = damaged[0]
        raw = raw[:damaged.start()].rstrip()
    if _NUMBER.match(raw):
        raw = _cell(raw)[0]
        if restore and anchor and anchor[2] and not damaged and not re.search(r"\d$", raw):
            # Only use an intact parenthesized folio, tied to the exact
            # same entry.  Do not override an equally plausible reading.
            source = anchor[2]
            if not folio or len(folio)-2 < len(source):
                folio = "(" + source + ")"
    return raw, folio


def _bookends(page, source, printed, anchors, numbers, restore):
    """Some OCR engines coalesce the single-column preface or appendix."""
    text = re.sub(r"(?<=[)）])\s*…+$", "", _LEADERS.sub("", source))
    result = []
    if len(printed) >= 2 and len(numbers) == 2*len(printed) and "卷第" in source:
        # Accept rejoining fragments only if every numbered pair agrees.
        markers = list(_NUMBER.finditer(text))
        if not all(pair in printed for pair in zip(numbers[::2], numbers[1::2])):
            return None
        cells = []
        for m, stop in zip(markers, [m.start() for m in markers[1:]]+[len(text)]):
            raw = text[m.start():stop].strip()
            if not _FOLIO.search(raw):
                return None
            cells.extend(_cell_fields(raw.replace("\n", ""), None, False))
        rows = [(_PAIR, "\t".join(cells[i:i+4])) for i in range(0, len(cells), 4)]
        text = text[:markers[0].start()]
    elif (len(anchors) >= 2 and not printed and re.search(r"目[錄录]終\s*$", source)
          and len(anchors) == len(numbers)):
        rows = []
    else:
        return None
    for part in re.split(r"(^目[錄录]|[『《][^『《\n]{2,24}卷第[一二三四五六七八九十]+|[『《][^\n]*目[錄录]終$)", text):
        part = part.strip()
        if not part:
            continue
        if _HEADING.search(part) or part.endswith(("目錄終","目录終")):
            result.append(("차례 제목", part))
            continue
        start = 0
        for m in _FOLIO.finditer(part):
            label = part[start:m.start()].strip()
            if restore:
                label = label.lstrip("… ")
                if "…" in label and result and result[-1][1].startswith("\t"):
                    # OCR may put a folio before its label. Move it only
                    # where the same printed line resolves the ambiguity.
                    first, rest = label.split("…", 1)
                    folio = result[-1][1].strip()
                    from .ai_document_edit import _normalized
                    from .pdf_reflow import lines
                    if any(_normalized(r[-1]).endswith(_normalized(folio))
                           and _normalized(first)[:3] == _normalized(r[-1])[:3] for r in lines(page)):
                        result[-1] = ("차례 한 단", first.rstrip()+"\t"+folio)
                        label = rest.strip()
            if _NUMBER.match(label):
                label = _cell(label)[0]
            result.append(("차례 한 단", label + "\t" + m[0]))
            start = m.end()
        if part[start:].strip():
            return None
    return result + rows


def contents_groups(page, selected, *, restore_folios=False):
    """Return paired rows with name, folio, name, folio separated by tabs."""
    if page is None or len(selected) < 2:
        return None
    texts = [p.text.strip() for p in selected]
    source = "\n".join(texts)
    numbers = [m[1] for m in _NUMBER.finditer(source)]
    if len(numbers) < 3 or len(_FOLIO.findall(source)) < len(numbers)*.55:
        return None
    pairs = [tuple(m[1] for m in _NUMBER.finditer(t)) for t in texts]
    anchors, printed = _geometry(page, set(numbers))
    if len(printed.intersection(pairs)) < 2:
        bookends = _bookends(page, source, printed, anchors, numbers, restore_folios)
        if bookends and contents_key(source, ignore_folios=restore_folios) == contents_key(
                "".join(t for _,t in bookends), ignore_folios=restore_folios):
            return bookends
        return None

    result = []
    single = False
    for text, nums in _pair_fragments(texts, pairs, anchors):
        if not text:
            continue
        if _HEADING.search(text):
            result.append(("차례 제목", text))
            single = text.endswith(("研究資料", "硏究資料"))
            continue
        if _SUMMARY.search(text):
            result.append(("차례 요약", text))
            continue
        if result and result[-1][0] == "차례 요약" and not nums and not _FOLIO.search(text):
            result[-1] = ("차례 요약", result[-1][1] + (" " if result[-1][1][-1] in ",.;:" else "") + text)
            continue
        if len(nums) > 2 or len(text) > 100:
            return None

        markers = list(_NUMBER.finditer(text))
        first = markers[0] if markers else None
        folio = _FOLIO.search(text)
        cut = len(text)
        if len(nums) == 2:
            cut = markers[1].start()
        elif first and first.start():
            cut = first.start()
        elif folio and text[folio.end():].strip():
            cut = folio.end()
        elif first and anchors.get(first[1], (0, 0))[1]:
            cut = 0
        elif first:
            cut = _printed_note_cut(text, anchors.get(first[1]))
        elif category := re.match(r"^\[[^\]]{1,6}\]\s+(?=\S)", text):
            cut = category.end()
        cells = []
        for side, value in enumerate((text[:cut],text[cut:])):
            marker = _NUMBER.match(value.strip())
            anchor = anchors.get(marker[1]) if marker else None
            if anchor and anchor[1] != side:
                anchor = None
            cells.extend(_cell_fields(value, anchor, restore_folios))
        result.append(("차례 한 단" if single else _PAIR, "\t".join(cells).rstrip()))
    if restore_folios:
        _restore_wrapped_folios(result, anchors)
    raw = "".join(t for _, t in result)
    if not contents_equivalent(source, raw, ignore_folios=restore_folios):
        return None
    return result or None
