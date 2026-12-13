"""Restore editable, paired entries from numbered two-column source catalogues."""
from __future__ import annotations

import re
from lxml import etree

from .ai_document_edit import HH, HP

# A number alone is not evidence of a catalogue. Require repeated pairs on
# printed lines, the same number sequence in HWPX, and short source labels.
_NUMBER = re.compile(r"(?<!\d)(\d{1,5})\s*[.．、](?!\d)")
_SOURCE_LABEL = r"(?:本[經经]|[別别][錄录]|唐本先附|唐[藥药]?附|今附|新[補补]|新定|[續续]注)"
_SOURCE = re.compile(r"(?<=\S)" + _SOURCE_LABEL)
_SUMMARY = re.compile(r"右[^.\n\d]{1,24}?合[一二三四五六七八九十百千零〇兩两\d]+[种種]")
_VOLUME = re.compile(r"卷第[一二三四五六七八九十百千零〇\d]+")
_CREDIT = re.compile(r"太常|奉[敕勅敷][修撰]|校正[醫医][書书]")


def _cell(value):
    number = _NUMBER.match(value)
    body = value[number.end():].strip()
    # Ignore spacing in the name and bibliographic suffix while matching,
    # but do not alter interior editorial spacing in the annotation.
    source = _SOURCE.search(re.sub(r"\s+", "", body))
    if source:
        offset = [i for i, ch in enumerate(body) if not ch.isspace()][source.start()]
        body = body[:offset].rstrip() + " " + body[offset:]
    return number.group().rstrip() + " " + body, bool(source)


def catalog_names(text):
    """Only emphasize names delimited by an identified source label."""
    result = []
    for m in re.finditer(r"(?:^|\t)\s*\d{1,5}\s*[.．、]\s*([^,\t]+)", text):
        name = re.match(r"(.+?)\s+" + _SOURCE_LABEL, m[1])
        if name:
            result.append((m.start(1), m.start(1) + name.end(1)))
    return result


def _printed_columns(page, first):
    """Separate PDF columns before grouping lines; the two baselines may drift."""
    middle = page.rect.width * .5
    words = page.get_text("words")
    result = []
    for side in (False, True):
        groups = []
        for w in sorted((w for w in words if (w[0] >= middle) == side), key=lambda w: w[1]):
            if not groups or abs(w[1]-groups[-1][0][1]) > .5*(w[3]-w[1]):
                groups.append([])
            groups[-1].append(w)
        cells = ["".join(w[4] for w in sorted(g)) for g in groups]
        start = next((i for i, t in enumerate(cells)
                      if (m := _NUMBER.match(t)) and int(m[1]) == first[int(side)]), None)
        if start is None:
            return None
        result.append(cells[start:])
    return result


def _wrapped_rows(page, numbers, entries):
    """A wrapped note is in the *preceding* numbered slice of row-major OCR."""
    from .ai_document_edit import _normalized
    if page is None or sorted(numbers) != list(range(numbers[0], numbers[0]+len(numbers))):
        return None
    columns = _printed_columns(page, numbers[:2])
    if not columns:
        return None
    left, right = columns
    geometry = []
    cursor = 0
    for l, r in zip(left, right):
        cells = (l, r)
        for side, cell in enumerate(cells):
            if cursor >= len(numbers):
                break
            if _NUMBER.match(cell):
                if (numbers[cursor] >= numbers[1]) != bool(side):
                    return None
                geometry.append((cursor, cell))
                cursor += 1
            else:
                if not geometry or geometry[-1][0] is None:
                    return None
                geometry.append((None, cell))
    if cursor != len(numbers):
        return None
    output = []
    for i, (index, printed) in enumerate(geometry):
        if index is None:
            continue
        raw = entries[index]
        if int(_NUMBER.match(printed)[1]) != numbers[index]:
            return None
        if i + 1 < len(geometry) and geometry[i+1][0] is None:
            # Split only at a well-anchored boundary. Keep OCR spellings.
            prefix = _normalized(printed)
            suffix = _normalized(geometry[i+1][1])
            folded = _normalized(raw)
            width = len(prefix)
            if not suffix or len(folded) <= width or abs(len(folded)-width-len(suffix)) > 2:
                return None
            if folded[width-2:width] != prefix[-2:] and folded[width:width+2] != suffix[:2]:
                return None
            split = [i for i, ch in enumerate(raw) if ch.isalnum()][width]
            output.extend((raw[:split].rstrip(), raw[split:].lstrip()))
        else:
            output.append(raw)
    return output


def catalog_groups(rows, selected, *, page=None):
    """Group only source-supported pairs, retaining the HWPX character order."""
    pairs = set()
    for row in rows:
        ids = [int(m[1]) for m in _NUMBER.finditer(row[-1])]
        if len(ids) == 2 and ids[1] > ids[0] + 1:
            pairs.add(tuple(ids))
    if len(pairs) < 2:
        return None
    text = "".join(p.text for p in selected).strip()
    markers = list(_NUMBER.finditer(text))
    nums = [int(m[1]) for m in markers]
    if len(nums) < 4 or len(set(nums)) != len(nums):
        return None
    count = (len(nums) + 1) // 2
    regular = (nums[::2] == list(range(nums[0], nums[0]+count)) and
               nums[1::2] == list(range(nums[0]+count, nums[0]+len(nums))))
    expected = set(zip(nums[::2], nums[1::2]))
    if regular and 2 * len(expected & pairs) < max(len(expected), len(pairs)):
        return None

    head = text[:markers[0].start()].strip()
    result = []
    if head:
        volume = _VOLUME.search(head)
        if volume:
            result.append(("제목", head[:volume.end()].strip()))
            head = head[volume.end():].strip()
        if head:
            if not _CREDIT.search(head):
                return None
            result.append(("편자", head))

    summary = _SUMMARY.search(text, markers[-1].end())
    end = summary.start() if summary else len(text)
    entries = []
    labels = 0
    for marker, stop in zip(markers, [m.start() for m in markers[1:]] + [end]):
        raw = text[marker.start():stop].strip()
        if len(raw) > 48 or len(raw) <= len(marker.group()):
            return None
        cell, labelled = _cell(raw)
        entries.append(cell)
        labels += labelled
    if labels * 2 < len(entries):
        return None

    if not regular:
        entries = _wrapped_rows(page, nums, entries)
        if not entries:
            return None
    for i in range(0, len(entries), 2):
        result.append(("목록", "\t".join(entries[i:i+2])))
    if summary:
        result.append(("목록 요약", text[end:]))
    return result


def install_tab(doc, style_name, section=None):
    """Give the generated catalogue style a left stop at half the text width."""
    from .source_layout_hwpx import _compatible_units

    style = doc.styles[style_name]
    prop = doc.properties[style.get("paraPrIDRef")]
    tabs = doc.header.find(".//" + HH + "tabProperties")
    if tabs is None:
        raise ValueError("목록을 정렬할 HWPX 탭 설정이 없습니다.")
    root = doc.archive.roots[section] if section else next(iter(doc.archive.roots.values()))
    page = root.find(".//" + HP + "pagePr")
    width = 42500
    if page is not None and (margin := page.find(HP + "margin")) is not None:
        width = int(page.get("width")) - sum(int(margin.get(k, "0")) for k in ("left", "right", "gutter"))
    # A small gap past the centre leaves room for extended left-hand entries.
    position = round(width * 0.525)
    for tab in tabs:
        items = list(tab.iter(HH + "tabItem"))
        if (len(items) == 2 and [i.get("pos") for i in items] == [str(position), str(position*2)]
                and all(i.get("type") == "LEFT" and i.get("leader") == "NONE" for i in items)):
            break
    else:
        ident = str(max((int(t.get("id")) for t in tabs), default=-1) + 1)
        tab = etree.SubElement(tabs, HH + "tabPr", id=ident, autoTabLeft="0", autoTabRight="0")
        switch = etree.SubElement(tab, HP + "switch")
        for branch, factor in _compatible_units(switch):
            item = etree.SubElement(branch, HH + "tabItem", pos=str(position*factor), type="LEFT", leader="NONE")
            if factor == 1:
                item.set("unit", "HWPUNIT")
        tabs.set("itemCnt", str(len(tabs)))
    prop.set("tabPrIDRef", tab.get("id"))
    prop.find(HH + "align").set("horizontal", "LEFT")
    for br in prop.iter(HH + "breakSetting"):
        br.set("keepLines", "1")
    doc.header_changed = True
