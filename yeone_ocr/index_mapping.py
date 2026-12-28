"""Locate short name/number index entries using the same book's local OCR."""
from difflib import SequenceMatcher
import json
from pathlib import Path
import re

from .output_names import result_folder
from .ai_document_edit import _normalized


def _read(folder, path, number):
    """Retain OCR reading order including split names, excluding the printed folio."""
    try:
        record = json.loads((folder / f"p{number:03d}.json").read_text(encoding="utf8"))
        merged = record["merged"]
        if (record["file"] != path.name or record["pdf_page"] != number
                or merged.get("pdf_page", number) != number):
            return []
        regions = merged["regions"]
        texts = ["".join(c["text"] for p in r["paragraphs"] for c in p["columns"]).strip()
                 for r in regions]
        if (texts and texts[-1].isdigit() and texts[-1] == str(merged.get("print_page"))
                and regions[-1]["bbox"][0] >= 860):
            texts.pop()
        return texts
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return []


def _index_start(paragraphs):
    candidates = []
    for i, p in enumerate(paragraphs):
        if not re.search("索引|색인", p.text[:16]):
            continue
        title = re.match(r"^[가-힣一-鿿]{0,10}?(?:索引|색인)", _normalized(p.text))
        if not title or not p.editable:
            continue
        # Reject a table of contents entry that mentions the index.
        if sum(bool(re.search(r"\t\s*\d+\s*$", row.text)) for row in paragraphs[i+1:i+21]) >= 5:
            candidates.append((i, title.group()))
    return candidates[0] if len(candidates) == 1 else None


def _numbers(texts):
    return [num for line in texts for num in re.findall(r"\d+", line)]


def _names(texts):
    return re.sub(r"\d+", "", _normalized("".join(texts)))


def _matched_page(paragraphs, start, texts):
    """Allow a local swap between columns, never an ambiguous page boundary."""
    digits = _numbers(texts)
    if len(digits) < 5:
        return ()
    found = []
    for end in range(start, len(paragraphs)):
        p = paragraphs[end]
        if not p.editable or p.section != paragraphs[start].section:
            return ()
        found.extend(_numbers([p.text]))
        if len(found) >= len(digits):
            break
    if (len(found) != len(digits) or found[0] != digits[0] or found[-1] != digits[-1]
            or SequenceMatcher(None, digits, found, autojunk=False).ratio() < .93):
        return ()
    rows = tuple(paragraphs[start:end+1])
    # A colophon or ISBN can also contain several numbers. Require short,
    # tab-separated index entries on *each* page, not just at the heading.
    if sum(len(p.text) <= 20 and "\t" in p.text for p in rows) < max(5, len(rows) // 3):
        return ()
    names = _names(texts)
    if (len(names) < 5 or SequenceMatcher(None, names, _names(p.text for p in rows),
                                          autojunk=False).ratio() < .85):
        return ()
    return rows


def index_ranges(doc, original):
    """Return only verified, contiguous page spans from a corroborated index title."""
    start = _index_start(doc.paragraphs)
    if not start or not original.name:
        return {}
    pos, heading = start
    path = Path(original.name).resolve()
    folder = result_folder(path) / "작업자료"
    try:
        meta = json.loads((folder / "source.json").read_text(encoding="utf8"))
        if Path(meta["path"]).resolve() != path:
            return {}
    except (OSError, TypeError, ValueError, KeyError):
        return {}
    readings = folder / "readings"
    if not readings.is_dir():
        return {}
    # Back matter is usually near the end, and page numbers vary across editions.
    for first in range(len(original), 0, -1):
        texts = _read(readings, path, first)
        if texts and _normalized(texts[0]) == heading:
            break
    else:
        return {}
    result = {}
    for n in range(first, len(original)+1):
        if n != first:
            texts = _read(readings, path, n)
        rows = _matched_page(doc.paragraphs, pos, texts)
        if not rows:
            break
        result[n] = rows
        pos += len(rows)
    return result
