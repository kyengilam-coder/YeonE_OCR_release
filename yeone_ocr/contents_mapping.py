"""Identify contents pages by their text, independent of HWPX pagination."""
from collections import Counter
import re

from .ai_document_edit import _normalized
from .korean_forms import korean_forms
from .pdf_reflow import lines, _reading_lines


_TITLES = {"目录", "总目", "总目录", "목록", "목차", "차례", "contents", "tableofcontents"}


def _title(text):
    return _normalized(text).casefold() in _TITLES


def _chapter(paragraphs):
    starts = [i for i, p in enumerate(paragraphs) if len(p.text) < 40 and _title(p.text)]
    if len(starts) != 1:
        return ()
    start, = starts
    for i in range(start + 1, len(paragraphs)):
        p = paragraphs[i]
        if re.search(r"(?:目录|总目|목차|목록)(?:终|完|끝)$", _normalized(p.text)):
            return paragraphs[start:i+1]
        if not p.editable and p.text and re.search(r"卷第|^제\s*\d+\s*장", p.text):
            return paragraphs[start:i]
    return ()


def _outline(original):
    outline = original.get_toc()
    for i, (level, title, page, *_) in enumerate(outline):
        if _title(title) and 1 <= page <= len(original):
            stop = next((p for depth, _, p, *_ in outline[i+1:] if depth <= level and p > page),
                        len(original)+1)
            return page, min(stop, len(original)+1)
    return None, len(original)+1


def _grams(s):
    return {s[i:i+6] for i in range(len(s)-5) if not s[i:i+6].isdigit()}


def _tail_matches(paragraphs, chunks):
    # Page numbers and short names can be split into several small paragraphs.
    # Never bridge to the next page without seeing these fragments in the PDF.
    fragments = [korean_forms(_normalized(p.text)) for p in paragraphs]
    haystack = [korean_forms(s) for s in chunks]
    return all(any(f in s for s in haystack) for f in fragments)


def contents_ranges(doc, original):
    """Return only supported, non-overlapping page spans, including heading controls."""
    paragraphs = _chapter(doc.paragraphs)
    if not paragraphs:
        return {}
    index = {}
    for p in paragraphs:
        for gram in _grams(_normalized(p.text)):
            index[gram] = p.id if gram not in index else None
    if not index:
        return {}
    first, stop = _outline(original)
    anchors, chunks = {}, {}
    for n in range(first or 1, stop):
        page = original[n-1]
        rows = lines(page)
        if first is None:
            if not any(_title(r[-1]) for r in rows[:4]):
                continue
            first = n
        words = {_normalized(row[-1]) for row in rows + _reading_lines(page)}
        hits = Counter(index[g] for g in set().union(*(_grams(s) for s in words)) if index.get(g))
        if sum(hits.values()) < 5:
            break
        begin, end = min(hits), max(hits)
        if n == first:
            if begin == paragraphs[0].id + 1 and any(_title(r[-1]) for r in rows[:4]):
                begin -= 1
            if begin != paragraphs[0].id:
                break
        if any(right-left > 5 for left, right in zip(sorted(hits), sorted(hits)[1:])):
            continue
        # Isolated, long unmatched text can indicate an unrelated section
        # between two usable anchors. Only tolerate short OCR fragments.
        if any(p.id not in hits and len(_normalized(p.text)) >= 12
               for p in doc.paragraphs[begin:end-1]):
            continue
        anchors[n] = begin, end
        chunks[n] = words
        if end == paragraphs[-1].id:
            break

    result = {}
    for n, (begin, end) in anchors.items():
        if n > first and (n-1 not in anchors or begin <= anchors[n-1][1]):
            continue
        if n+1 in anchors:
            next_begin = anchors[n+1][0]
            if next_begin <= end:
                continue
            if next_begin > end+1:
                tail = doc.paragraphs[end:next_begin-1]
                if not _tail_matches(tail, chunks[n]):
                    continue
                end = next_begin-1
        elif end != paragraphs[-1].id:
            continue
        result[n] = tuple(doc.paragraphs[begin-1:end])
    return result
