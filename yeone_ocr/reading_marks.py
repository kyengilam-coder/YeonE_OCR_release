"""Carry only declared OCR review marks onto verified, reflowed source glyphs."""
from collections import defaultdict
import json

from lxml import etree

from .ai_document_edit import HH, HP, _units
from .collate.section_edit import _CHAR_PR_TAIL_ORDER, _without_grade
from .grades import GRADE_STYLE, SIMPLE_GRADE_STYLE
from .hwpx_writer import EDIT_PROVENANCE_PART


def _marks(doc):
    """A matching color by itself is not proof that the writer owns a style."""
    raw = doc.archive.entries.get(EDIT_PROVENANCE_PART)
    if not raw:
        return None
    try:
        manifest = json.loads(raw)
        declared = manifest["grade_styles"]
        if (manifest.get("producer") != "YeonE_OCR" or manifest.get("schema_version") != 1
                or not isinstance(declared, dict) or not declared):
            return None
    except (TypeError, ValueError, KeyError):
        return None
    chars = {c.get("id"): c for c in doc.header.iter(HH+"charPr")}
    author = {s.get("charPrIDRef") for s in doc.header.iter(HH+"style")}
    overlays = {}
    for current, base in declared.items():
        if (not isinstance(base, str) or current in author or base in declared
                or current not in chars or base not in chars):
            continue
        overlay, plain = chars[current], chars[base]
        if _without_grade(overlay) != _without_grade(plain):
            continue
        color = overlay.get("textColor", "").upper()
        shade = overlay.get("shadeColor", "none").upper()
        if shade in {"NONE", plain.get("shadeColor", "none").upper()}:
            shade = None
        line = overlay.find(HH+"underline")
        shape = None
        if line is not None and line.get("type") == "BOTTOM" and line.get("color", "").upper() == color:
            shape = line.get("shape")
        bold = overlay.find(HH+"bold") is not None and plain.find(HH+"bold") is None
        # Both simple display and review-letter mode can omit parts of a grade.
        if any(color == g["color"] and shade in (None, g["highlight"])
               and shape in (None, g["underline"]) and (not bold or g["bold"])
               for family in (GRADE_STYLE, SIMPLE_GRADE_STYLE) for g in family.values()):
            overlays[current] = (color, shade, shape, bold)
    return (manifest, overlays, {}) if overlays else None


def _child(style, name):
    node = style.find(HH+name)
    if node is None:
        node = etree.Element(HH+name)
        later = {HH+k for k in _CHAR_PR_TAIL_ORDER[_CHAR_PR_TAIL_ORDER.index(name)+1:]}
        pos = next((i for i, child in enumerate(style) if child.tag in later), len(style))
        style.insert(pos, node)
    return node


def _derive(doc, base, overlay):
    """Derive from the final role or bold-name font, not from the old OCR font."""
    from .pdf_reflow import _add

    manifest, _, cache = doc._reading_marks
    key = (base, overlay)
    if key not in cache:
        container = doc.header.find(".//"+HH+"charProperties")
        template = next(c for c in container if c.get("id") == base)
        style = _add(container, template)
        color, shade, shape, bold = overlay
        style.set("textColor", color)
        if shade:
            style.set("shadeColor", shade)
        if bold:
            _child(style, "bold")
        if shape:
            _child(style, "underline").attrib.update({"type": "BOTTOM", "shape": shape, "color": color})
        cache[key] = style.get("id")
        manifest["grade_styles"][cache[key]] = base
        doc.header_changed = True
    return cache[key]


def _unique(text, width):
    positions = {}
    for i in range(len(text)-width+1):
        key = text[i:i+width]
        if "\0" not in key:
            positions[key] = -1 if key in positions else i
    return positions


def _matches(before, after):
    """Map identical glyphs. Reordered columns need unique evidence in both directions."""
    for keep in (lambda c: c != "\0" and not c.isspace(), str.isalnum):
        old = [i for i,c in enumerate(before) if keep(c)]
        new = [i for i,c in enumerate(after) if keep(c)]
        if len(old) == len(new) and all(before[a] == after[b] for a,b in zip(old,new)):
            return zip(old,new)
    # Keep row boundaries while looking for unique substrings. Do not use
    # target text from a neighboring entry to disambiguate a repeated word.
    old = [i for i,c in enumerate(before) if c.isalnum() or c == "\0"]
    new = [i for i,c in enumerate(after) if c.isalnum() or c == "\0"]
    a, b = "".join(before[i] for i in old), "".join(after[i] for i in new)
    forward, reverse = defaultdict(set), defaultdict(set)
    for width in (1, 2, 3, 5, 8):
        src, dst = _unique(a, width), _unique(b, width)
        for key in src.keys() & dst.keys():
            if src[key] < 0 or dst[key] < 0 or key.isdigit():
                continue
            for k in range(width):
                x, y = old[src[key]+k], new[dst[key]+k]
                forward[x].add(y)
                reverse[y].add(x)
    return ((x,y) for x, choices in forward.items() if len(choices) == 1
            for y in choices if len(reverse[y]) == 1)


def preserve_marks(doc, selected, plan):
    """Annotate validated local literal rows before Document.stage; never edit input nodes."""
    if not hasattr(doc, "_reading_marks"):
        doc._reading_marks = _marks(doc)
    if not doc._reading_marks:
        return plan
    manifest, overlays, cache = doc._reading_marks
    previous_size = len(cache)
    allowed = {p.id: p for p in selected}
    for edit in plan["edits"]:
        rows = edit["rows"]
        # Non-literal pieces already carry their exact run references in render_row.
        if any(piece["id"] for row in rows for piece in row["pieces"]):
            continue
        source_ids = range(edit["start"], edit["end"]+1)
        if any(i not in allowed for i in source_ids):
            continue
        before = "\0".join(allowed[i].text for i in source_ids)
        marks = {}
        offset = 0
        for i in source_ids:
            units = _units(doc.archive.locations[i-1][1])
            if len(units) != len(allowed[i].text):
                break
            for j, (ref, c) in enumerate(units):
                if ref in overlays and c == allowed[i].text[j] and not c.isspace():
                    marks[offset+j] = overlays[ref]
            offset += len(units)+1
        if not marks or offset != len(before)+1:
            continue
        output, positions = [], []
        for row in rows:
            text = "".join(piece["text"] for piece in row["pieces"])
            original = doc.archive.locations[row["base"]-1][1]
            run = original.find(HP+"run")
            base = run.get("charPrIDRef","0") if run is not None else "0"
            if row["style"]:
                base = doc.styles[row["style"]].get("charPrIDRef", base)
            if base in overlays:
                # A colored first run is not the base style of the entire paragraph.
                base = row["_review_base"] = manifest["grade_styles"][base]
            bold, spans = row.get("_bold", (None, []))
            targets = [base]*len(text)
            for start, end in spans:
                targets[start:end] = [bold]*(end-start)
            output.append(text)
            positions.extend((row,j,ref) for j,ref in enumerate(targets))
            positions.append(None)
        for old, new in _matches(before, "\0".join(output)):
            if old in marks:
                row, j, ref = positions[new]
                row.setdefault("_review_styles", {})[j] = _derive(doc, ref, marks[old])
    if len(cache) != previous_size:
        doc.archive.entries[EDIT_PROVENANCE_PART] = json.dumps(
            manifest, sort_keys=True, ensure_ascii=False).encode("utf8")
    return plan
