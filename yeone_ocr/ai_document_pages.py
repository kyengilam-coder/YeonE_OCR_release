"""Page navigation for the AI editor's HWPX text preview."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
import re
from unicodedata import east_asian_width

from .ai_document_edit import HH, HP, Document

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7a3]")


@dataclass(frozen=True)
class PageText:
    paragraph: int
    text: str
    alignment: str


@dataclass(frozen=True)
class HwpxPages:
    document: Document
    pages: tuple[tuple[PageText, ...], ...]
    mode: str


def _cached_layout(document):
    """Follow section/page controls and cached vertical resets across columns."""
    page, column, columns = 0, 0, 1
    previous_section, previous_y = None, None
    layout = []
    for section, paragraph in document.archive.locations:
        has_previous = previous_section is not None
        new_section = previous_section != section
        if new_section:
            columns = 1
        previous_section = section
        control = next((c for r in paragraph.findall(HP + "run")
                        for wrapper in r if wrapper.tag in (HP + "ctrl", HP + "secPr")
                        for c in wrapper if c.tag == HP + "colPr"), None)
        changed_columns = control is not None
        if changed_columns:
            columns = max(1, int(control.get("colCount", "1")))
            column = 0
        if has_previous and (new_section or paragraph.get("pageBreak") == "1"):
            page += 1
            column, previous_y = 0, None
        elif paragraph.get("columnBreak") == "1":
            column += 1
            if column >= columns:
                page += 1
                column = 0
            previous_y = None
        cache = paragraph.findall(HP + "linesegarray" + "/" + HP + "lineseg")
        if not cache:
            layout.append((page,))
            continue
        pages = []
        for i, line in enumerate(cache):
            y = int(line.get("vertpos", "0"))
            if previous_y is not None and y < previous_y and not (i == 0 and changed_columns):
                column += 1
                if column >= columns:
                    page += 1
                    column = 0
            pages.append(page)
            previous_y = y
        layout.append(tuple(pages))
    return page + 1, layout


def _line_offsets(p, text, count):
    """Translate HWPX UTF-16 cache positions into Python string offsets."""
    cache = p.findall(HP + "linesegarray" + "/" + HP + "lineseg")
    if len(cache) != count:
        return None
    positions = [int(line.get("textpos", "0")) for line in cache]
    if not positions or positions[0] or any(a >= b for a, b in zip(positions, positions[1:])):
        return None
    offsets = {0: 0}
    units = 0
    for i, char in enumerate(text, 1):
        units += 2 if ord(char) > 65535 else 1
        offsets[units] = i
    if any(pos not in offsets for pos in positions):
        return None
    return [offsets[pos] for pos in positions] + [len(text)]


@lru_cache(maxsize=8192)
def _glyph_width(char):
    """Approximate widths in ems of the body font used for CJK OCR exports."""
    if char == " ":
        return .26
    if char == "\t":
        return 2
    if char in ",.:;·":
        return .35
    if char in "()":
        return .40
    if char in "0123456789":
        return .55
    return .5 if east_asian_width(char) in ("Na", "H", "N") else 1


def _line_starts(text, first_width, width, keep_words):
    """Offsets in Python characters, including blank lines and existing breaks."""
    starts = [0]
    used, space = 0, None
    for pos, char in enumerate(text):
        if char == "\n":
            starts.append(pos + 1)
            used, space = 0, None
            continue
        used += _glyph_width(char)
        if char == " ":
            space = pos + 1, used
        elif pos > starts[-1] and used > (first_width if len(starts) == 1 else width):
            if keep_words and space:
                starts.append(space[0])
                used -= space[1]
            else:
                starts.append(pos)
                used = _glyph_width(char)
            space = None
    return starts


def _column_widths(root, locations, width):
    """Recognise explicit, equal left/right columns produced by source_lists."""
    controls = list(root.iter(HP + "colPr"))
    if all(c.get("colCount", "1") == "1" for c in controls):
        return None if any(p.get("columnBreak") == "1" for _, p in locations) else {}
    changes = {}
    active = split = False
    found = 0
    for i, (_, node) in enumerate(locations):
        local = node.findall(HP + "run/" + HP + "ctrl/" + HP + "colPr")
        if len(local) > 1:
            return None
        if local:
            found += 1
            control = local[0]
            count = control.get("colCount", "1")
            if active and not split:
                return None
            if count == "2":
                gap = int(control.get("sameGap", "0"))
                if (control.get("type") != "NEWSPAPER" or control.get("layout") != "LEFT"
                        or control.get("sameSz") != "1" or any(c.tag != HP + "colLine" for c in control)
                        or not 0 <= gap < width):
                    return None
                changes[i] = (width - gap) // 2
            elif count == "1":
                changes[i] = width
            else:
                return None
            active, split = count == "2", False
        elif active and node.get("pageBreak") == "1":
            if not split:
                return None
            split = False
        if node.get("columnBreak") == "1":
            if not active or split or local or node.get("pageBreak") == "1":
                return None
            split = True
    if found != len(controls) or (active and not split):
        return None
    return changes


def _fast_pages(document):
    """Avoid full font shaping on long, uncached CJK texts."""
    paragraphs = document.paragraphs
    length = sum(len(p.text) for p in paragraphs)
    if length < 50000 or len(document.archive.roots) != 1:
        return None
    if sum(len(_CJK.findall(p.text)) for p in paragraphs) < length / 3:
        return None
    root = next(iter(document.archive.roots.values()))
    if any(node.get("textDirection", "HORIZONTAL") != "HORIZONTAL" for node in root.iter(HP + "secPr")):
        return None
    if any(root.find(".//" + HP + tag) is not None for tag in
           ("tbl", "pic", "footNote", "endNote", "equation", "drawText", "container", "rect")):
        return None
    if sum(1 for _ in root.iter(HP + "linesegarray")) > len(paragraphs) // 10:
        return None
    paper = root.find(".//" + HP + "pagePr")
    if paper is None or paper.get("landscape") == "NARROWLY":
        return None
    margin = paper.find(HP + "margin")
    if margin is None:
        return None
    width = int(paper.get("width", 0)) - sum(int(margin.get(k, 0)) for k in ("left", "right", "gutter"))
    height = int(paper.get("height", 0)) - sum(int(margin.get(k, 0)) for k in ("top", "bottom", "header", "footer"))
    if min(width, height) <= 0:
        return None
    sizes = {c.get("id"): int(c.get("height", 1000)) for c in document.header.iter(HH + "charPr")}
    changes = _column_widths(root, document.archive.locations, width)
    if changes is None:
        return None
    pages = [[]]
    column_width = width
    y = top = left_end = 0
    right = False
    for index, (p, (_, node)) in enumerate(zip(paragraphs, document.archive.locations)):
        prop = document.properties.get(node.get("paraPrIDRef"))
        if prop is None:
            return None
        spacing = prop.find(".//" + HH + "lineSpacing")
        if spacing is not None and spacing.get("type") != "PERCENT":
            return None
        percent = int(spacing.get("value", 160)) if spacing is not None else 160
        br = prop.find(HH + "breakSetting")
        flags = br.attrib if br is not None else {}
        # Prefer the modern HwpUnitChar case over doubled legacy fallback values.
        margins = prop.find(".//" + HH + "margin")
        values = {e.tag.rsplit("}", 1)[-1]: int(e.get("value", 0))
                  for e in margins} if margins is not None else {}
        size = max((sizes.get(r.get("charPrIDRef"), 1000) for r in node.findall(HP + "run")), default=1000)
        pitch = round(size * percent / 100)
        if pitch <= 0 or size <= 0:
            return None
        if pages[-1] and (node.get("pageBreak") == "1" or flags.get("pageBreakBefore") == "1"):
            pages.append([])
            y = top = left_end = 0
            right = False
        if index in changes:
            # A heading can span both columns. Text after a restored one-column
            # control must resume below whichever column was longer.
            y = top = max(y, left_end)
            left_end = 0
            right = False
            column_width = changes[index]
        if node.get("columnBreak") == "1":
            if right:
                pages.append([])
                y = top = left_end = 0
                right = False
            else:
                left_end, y, right = y, top, True
        # Reserve a glyph for variable advances and forbidden line-end characters.
        room = column_width - values.get("left", 0) - values.get("right", 0) - size
        indent = values.get("intent", 0)
        if room - abs(indent) < size:
            return None
        starts = _line_starts(p.text, (room - max(indent, 0)) / size, (room + min(indent, 0)) / size,
                              flags.get("breakLatinWord") == "KEEP_WORD")
        if y:
            y += values.get("prev", 0)
        at = 0
        next_line = flags.get("keepWithNext") == "1"
        for i, offset in enumerate(starts):
            available = 1 + (height - y - size) // pitch
            keep = not i and flags.get("keepLines") == "1" and available < len(starts) + next_line
            widow = (flags.get("widowOrphan") == "1" and available == 1
                     and ((not i and len(starts) > 1) or len(starts) - i == 2))
            if y and (available < 1 or keep or widow):
                if offset > at:
                    pages[-1].append(PageText(p.id, p.text[at:offset], p.alignment))
                at = offset
                if column_width < width and not right and height - top >= size:
                    left_end, y, right = y, top, True
                else:
                    pages.append([])
                    y = top = left_end = 0
                    right = False
            y += pitch
        pages[-1].append(PageText(p.id, p.text[at:], p.alignment))
        y += values.get("next", 0)
    return HwpxPages(document, tuple(tuple(page) for page in pages), "빠른 쪽 배치 추정")


def read_hwpx_pages(path):
    document = Document(path)
    if not document.paragraphs:
        return HwpxPages(document, (), "빈 문서")
    try:
        fast = _fast_pages(document)
    except ValueError:  # Non-integer layout attributes require the full reader.
        fast = None
    if fast is not None:
        return fast
    from hwpx.experimental import estimate_pages
    estimate = estimate_pages(document.archive.data)
    if estimate.pages and len(estimate.lines) == len(document.paragraphs):
        layout = [tuple(line.page for line in lines) for lines in estimate.lines]
        count, mode = estimate.pages, "쪽 배치 추정"
    else:
        count, layout = _cached_layout(document)
        cached = any(p.find(HP + "linesegarray") is not None for _, p in document.archive.locations)
        mode = "저장된 쪽 배치 기준" if cached else "구역·쪽 나누기 기준"
    pages = [[] for _ in range(count)]
    previous_page = 0
    for paragraph, (_, node), lines in zip(document.paragraphs, document.archive.locations, layout):
        if not lines:
            lines = (previous_page,)
        offsets = _line_offsets(node, paragraph.text, len(lines)) if lines[0] != lines[-1] else None
        start = 0
        for page, run in groupby(lines):
            end = start + sum(1 for _ in run)
            text = paragraph.text if offsets is None else paragraph.text[offsets[start]:offsets[end]]
            pages[page].append(PageText(paragraph.id, text, paragraph.alignment))
            start = end
        previous_page = lines[-1]
    return HwpxPages(document, tuple(tuple(page) for page in pages), mode)
