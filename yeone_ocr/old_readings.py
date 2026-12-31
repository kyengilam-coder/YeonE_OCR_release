"""Readings of earlier versions, seen the way today's typesetting wants them. The files are never changed.

A folder that was moved, or came from another computer, still names its comparison project by the old path; and before the
local engines, an AI read whole paragraphs, whose cells are the printed lines."""
from __future__ import annotations

from pathlib import Path, PureWindowsPath

_TEXT = {"본문", "제목", "설명문", "소주"}


def at_home(record, folder):
    """The record with its comparison project found beside it where the path it was written with is gone."""
    local = record.get("local_first") if isinstance(record, dict) else None
    path = local.get("project_path") if isinstance(local, dict) else None
    if not path or not isinstance(path, str):
        return record
    try:
        if Path(path).is_file():
            return record
    except (OSError, ValueError):
        pass
    name = PureWindowsPath(path).name                        # splits at / and \\ alike
    here = Path(folder) / "comparison" / name
    if name and here.is_file():
        return {**record, "local_first": {**local, "project_path": str(here)}}
    return record


def _moved_note(note, moved):
    for key in ("col_index", "col"):
        for name, _text, at in moved.get(note.get("region_id"), ()):
            if key in note and note[key] == at:
                return {**note, "region_id": name, key: 0}
    return note


def settle_doubts(record):
    """〔甲/乙〕 and 〔疑: 甲〕 as the letter the document shows, before the page is told apart; True when there was one.

    For a document that shows no doubts: left in, they hide the name of an entry or the call of a note, and the letters
    of the page no longer count to those of its paragraphs. The cells of a table keep them, as they always did. The record on the disk keeps them for the review."""
    from .blocks import simplify_marks
    maps = {}
    for region in (record.get("merged") or {}).get("regions") or ():
        if "〔" in (region.get("title_text") or ""):
            region["title_text"] = simplify_marks(region["title_text"])[0]
        columns = [c for p in region.get("paragraphs") or () for c in p.get("columns") or ()]
        for para, column in enumerate(columns):
            if "〔" in (column.get("text") or ""):
                text, origins, _red = simplify_marks(column["text"])
                if text != column["text"]:
                    column["text"] = text
                    maps[region.get("id"), para] = origins
    for key in ("local_grades", "_local_grades"):
        kept = []
        for grade in record.get(key) or ():
            origins = maps.get((grade.get("region_id"), grade.get("para", 0))) if isinstance(grade, dict) else None
            if origins is not None and "start" in grade:
                spot = [new for new, old in enumerate(origins) if grade["start"] <= old < grade["end"]]
                if not spot:
                    continue
                grade = {**grade, "start": spot[0], "end": spot[-1] + 1}
            kept.append(grade)
        if record.get(key):
            record[key] = kept
    return bool(maps)


def as_lines(record):
    """Rewrite the paragraphs of an old AI reading as one region per printed line; True when that was done.

    Which paragraph a line belonged to, and whether it was read as small type, is kept beside them. Tables keep the form they were read in."""
    if (record.get("local_first") or record.get("_lines_of_paragraphs")
            or any(str(r.get("id", "")).startswith("local-line-") for r in (record.get("merged") or {}).get("regions") or ())):
        return False                                         # lines already, with their places
    from .schema import IMAGE_KINDS, SKIP_KINDS
    regions = (record.get("merged") or {}).get("regions") or []
    from .page_entries import plain_leaders
    out, moved, titles, told, count, part = [], {}, {}, {}, 0, 0
    for region in regions:
        kind = region.get("kind")
        if kind in IMAGE_KINDS or kind in SKIP_KINDS:
            out.append(region)
            continue
        if kind == "단순표" and region.get("table_rows") and record.get("mode") != "vertical":
            out.append(region)                               # a table read as one stays where it is between the lines
            continue
        if kind not in _TEXT or region.get("table_rows"):
            return False
        paragraphs = region.get("paragraphs") or []
        if kind == "소주" and record.get("mode") == "vertical":
            return False                                     # set in two columns between the lines of the text
        cells, where = [], []
        for p in paragraphs:
            row = sorted(p.get("columns") or (), key=lambda c: c.get("col_from_right", 0))
            part += 1
            cells += row
            where += [(part, bool(p.get("continues_from_previous")) and p is paragraphs[0])] * len(row)
        numbered = list(enumerate(cells))
        title = (region.get("title_text") or "").strip()
        if title and kind == "제목":                          # its text; the paragraphs under it are a copy at most
            whole = "".join("".join((c.get("text") or "").split()) for c in cells)
            if whole != "".join(title.split()):
                numbered = [(-1, {"text": title})]
        elif title and title not in "".join(c.get("text") or "" for c in cells):
            numbered = [(-1, {"text": title}), *numbered]
        numbered = [(at, cell) for at, cell in numbered if (cell.get("text") or "").strip()]
        for at, cell in numbered:
            count += 1
            name = f"local-line-{count}"
            text = plain_leaders(cell["text"])
            moved.setdefault(region.get("id"), []).append((name, text, at))
            number, goes_on = where[at] if at >= 0 else (100_000 + count, False)
            if kind == "제목":                                # a heading never runs into the text around it
                number = -number
            told[name] = (number, kind == "소주", goes_on)
            if kind == "제목" or at < 0:
                titles[name] = region.get("title_level") or 2 if kind == "제목" else 3
            out.append({**region, "id": name, "kind": "본문", "bbox": [0, 0, 1000, 1000], "title_text": "", "title_level": 0, "table_rows": [],
                        "paragraphs": [{"columns": [{"col_from_right": 1, "text": text}], "continues_from_previous": False}]})
    if count < 6:                                            # too few to tell a page apart by
        return False
    record["_as_read"] = {"merged": record["merged"]}
    for key, notes in list(record.items()):                  # what was noted of a letter is found by its region and column
        if not isinstance(notes, list) or not any(isinstance(n, dict) and n.get("region_id") in moved for n in notes):
            continue
        record["_as_read"][key] = notes
        record[key] = [_moved_note(note, moved) if isinstance(note, dict) else note for note in notes]
    merged = {**record["merged"], "regions": out}
    if merged.get("uncertain"):
        import re
        flat = lambda t: re.sub(r"[\W_]|疑", "", t or "")
        kept = []
        for item in merged["uncertain"]:
            lines = moved.get(item.get("region_id"))
            if lines:
                context = flat(item.get("context"))
                item = {**item, "region_id": next((name for size in (len(context), 6, 4, 2) for name, text, _at in lines if size > 1 and context[:size] and context[:size] in flat(text)), lines[0][0])}
            kept.append(item)
        merged["uncertain"] = kept
    record["merged"], record["_lines_of_paragraphs"], record["_line_titles"] = merged, True, titles
    record["_line_parts"] = told
    return True


def as_read(record):
    """Back to its paragraphs: the page was not told apart."""
    if record.pop("_lines_of_paragraphs", None):
        record.update(record.pop("_as_read"))
        record.pop("_line_titles", None)
        record.pop("_line_parts", None)
        for figure in record.get("_page_figures") or ():
            figure.pop("read", None)
