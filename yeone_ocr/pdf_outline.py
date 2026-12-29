"""Bookmarks of the searchable PDF: the book's own, else its headings as read, else its pages.

The headings are those the last HWPX was built with, where the page still reads the same (an AI may have
told them apart); of other pages they are found here, on this computer alone."""
from __future__ import annotations

import hashlib
import json
import re

NAME = "pdf-outline.json"
VERSION = 1
LEVELS = {"책 제목": 1, "권제목": 2, "장제목": 3, "부록 제목": 3, "서목 제목": 3, "색인 제목": 3, "명단 제목": 3, "판권 제목": 3, "차례 제목": 3,
          "분류": 4, "부록 소제목": 4, "소제목": 5, "약재명": 5, "항목": 5, "작은 제목": 6, "세부 제목": 7}
LISTS = {"목차": "차례", "차례": "차례", "색인": "색인"}
LONGEST = 60
SPAN = 10                                  # pages under one bookmark where the book gives no headings
_WORD = re.compile(r"[가-힣㐀-鿿豈-﫿]|[A-Za-z]{2}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\ufeff]|[\ud800-\udfff]")


def _name(text):
    return " ".join(_CONTROL.sub(" ", text or "").split())


def _title(text):
    """A heading fit for a bookmark, or ""."""
    from .garbled import _STRAY
    name = _name(text).lstrip("■□●○◆◇▶▷◎★☆※•·* ")
    if not _WORD.search(name) or len(re.findall(r"[\\<>~^@|_{}=#$]", name)) > 1 or len(_STRAY.findall(name)) > max(2, len(name) / 8):
        return ""
    return name if len(name) <= LONGEST else name[:LONGEST - 1].rstrip() + "…"


def _region_text(region):
    return "".join(c.get("text") or "" for p in region.get("paragraphs") or () for c in p.get("columns") or ()) or region.get("title_text") or ""


def fingerprints(records):
    """{page: digest of its text as read}"""
    return {r["pdf_page"]: hashlib.sha256("".join(c for region in (r.get("merged") or {}).get("regions") or ()
            for c in _region_text(region) if c.isalnum()).encode("utf-8", "replace")).hexdigest()[:24] for r in records}


def headings(record):
    """[[level, title]] of a page as the document sets it."""
    out = []
    structure = record.get("_page_structure")
    regions = (record.get("merged") or {}).get("regions") or ()
    if structure:
        groups = [r for r in regions if str(r.get("id", "")).startswith(("page-group-", "page-table-")) and r.get("kind") != "머리말"]
        for region, (role, *_rest) in zip(groups, structure["groups"]):
            if role in LEVELS and (title := _title(_region_text(region))):
                out.append([LEVELS[role], title])
        if structure.get("kind") in LISTS:                   # the list, not its entries
            out = [h for h in out if h[0] == 3][:1] or [[3, LISTS[structure["kind"]]]]
        return out
    for region in regions:
        if region.get("kind") == "제목" and (title := _title(region.get("title_text") or _region_text(region))):
            out.append([{1: 3, 2: 4, 3: 5}.get(region.get("title_level") or 2, 5), title])
    return out


def keep(folder, prints, records):
    """Remember the headings of the pages of a document."""
    from .state import write_atomic
    pages = _saved(folder)
    pages.update({str(r["pdf_page"]): {"text": prints.get(r["pdf_page"]), "heads": headings(r)} for r in records})
    try:
        write_atomic(folder / NAME, json.dumps({"version": VERSION, "pages": pages}, ensure_ascii=False))
    except OSError:
        pass


def _saved(folder):
    try:
        saved = json.loads((folder / NAME).read_text(encoding="utf-8"))
        return dict(saved["pages"]) if saved["version"] == VERSION else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _found(records, doc, load_image, cache, title, stop):
    """{page: headings} of pages no document was built from."""
    from copy import deepcopy
    from .page_structure import eligible, structure_records
    from .schema import PageReading
    copies = deepcopy(records)
    known = [r for r in copies if eligible(r)]
    if known:
        try:
            structure_records(known, load_image, cache=cache, title=title, stop=stop)
        except InterruptedError:
            raise
        except Exception:                                    # the PDF never fails for want of a heading
            known = []
    others = [r for r in copies if not r.get("_page_structure")]
    if others and not stop():
        from .adaptive_layout import analyze_records
        try:
            for record in others:
                record["merged"] = PageReading.model_validate(record["merged"]).model_dump()
            analyze_records(others, doc, stop=stop)
        except Exception:
            pass
    return {r["pdf_page"]: headings(r) for r in copies}


def spans(total, size=SPAN):
    size = 1 if total <= 2 * size else size
    return [(f"{a}쪽" if size == 1 or a == total else f"{a}–{min(total, a + size - 1)}쪽", a) for a in range(1, total + 1, size)]


def entries(heads, total):
    """[[level, title, page]] for the PDF. ``heads``: {page: [[level, title]]}."""
    from .book_front import CONTENTS
    rows, last, listed = [], {}, -9
    for page in sorted(heads):
        for level, title in heads[page]:
            if CONTENTS.fullmatch(re.sub(r"\s", "", title)) or title in LISTS.values():
                goes_on, listed = listed == page - 1, page
                if goes_on and title in LISTS.values():      # the second page of a list has no title of its own
                    continue
            flat = re.sub(r"\W", "", title)
            if page - last.get((level, flat), -9) <= 2:      # printed again at the head of the next page
                last[level, flat] = page
                continue
            last[level, flat] = page
            rows.append([level, title, page])
    ranks = {level: k for k, level in enumerate(sorted({row[0] for row in rows}), 1)}
    out, depth = [], 0
    for level, title, page in rows:
        depth = min(ranks[level], depth + 1)
        out.append([depth, title, page])
    if len(out) >= max(2, total / 30) or total == 1 and out:
        return out
    pages = [[1, name, page] for name, page in spans(total)]     # a book without headings still opens at any place
    return [*out, [1, "쪽 바로 가기", 1], *([2, name, page] for _l, name, page in pages)] if out else pages


def entries_after(rows):
    """The first of these stands on the first level, as a PDF asks of a list that begins anew."""
    return [[1, *rows[0][1:]], *rows[1:]] if rows else rows


def make(records, doc, folder, load_image, title="", stop=lambda: False):
    """(entries, where from): "원본", "제목" or "쪽". The original's own bookmarks stay."""
    try:
        own = doc.get_toc()
    except Exception:
        own = []
    total = len(doc)
    good = sum(1 <= page <= total for _level, _title, page in own)
    if good > 1 and good >= len(own) / 2 or good and total <= SPAN:
        return own, "원본"
    few = [[1, title, page] for _level, title, page in own if 1 <= page <= total and title.strip()]
    prints, saved = fingerprints(records), _saved(folder)
    heads, rest = {}, []
    for record in records:
        page = saved.get(str(record["pdf_page"]))
        if isinstance(page, dict) and page.get("text") == prints[record["pdf_page"]] and isinstance(page.get("heads"), list):
            heads[record["pdf_page"]] = [h for h in page["heads"] if isinstance(h, list) and len(h) == 2 and isinstance(h[0], int) and isinstance(h[1], str)]
        else:
            rest.append(record)
    if rest:
        heads.update(_found(rest, doc, load_image, folder / "page-structure", title, stop))
    rows = entries({n: h for n, h in heads.items() if n <= total}, total)
    if few:                                                  # one or two of the original's own go before ours
        rows = few + [row for row in rows if row[1:] not in [f[1:] for f in few]]
        rows[len(few):] = entries_after(rows[len(few):])
    return rows, "제목" if any(heads.values()) else "쪽"
