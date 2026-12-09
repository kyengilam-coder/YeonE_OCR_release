"""Page navigation for the AI editor's HWPX text preview."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

from .ai_document_edit import HP, Document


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


def read_hwpx_pages(path):
    from hwpx.experimental import estimate_pages
    document = Document(path)
    if not document.paragraphs:
        return HwpxPages(document, (), "빈 문서")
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
