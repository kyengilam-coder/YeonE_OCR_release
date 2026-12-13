"""Recognize ordinary TOC/index pages during OCR export.

OCR regions provide evidence and column geometry. All output characters come
from the selected editable HWPX paragraphs, including the printed references.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re

from .source_lists import key as _normalized

_DIGITS = r"\d{1,5}"
_NUMBER = _DIGITS + r"(?:\s*[-–—~～,，、·]\s*" + _DIGITS + r")*"
_REFERENCE = (r"(?:[（(]\s*" + _NUMBER + r"\s*[)）]|" + _NUMBER
              + r"|[IVXLCDMivxlcdm]{1,7}|[Ⅰ-Ⅻⅰ-ⅻ])")
_DOTS = r"(?:(?:[.…⋯·．•・][ \u3000]*){2,}|[⋯…])"
# A plain space is accepted only at the end of a line. Internal numbers
# such as 'Chapter 1' and '제 2 편' belong to the label.
_END = re.compile(r"(?P<gap>[ \u3000]*(?:" + _DOTS + r"|\t+)[ \u3000]*|[ \u3000]+|(?=[(（]))"
                  r"(?P<ref>" + _REFERENCE + r")$")
_EXPLICIT = re.compile(r"(?:\t+|" + _DOTS + r")\s*" + _REFERENCE + r"(?=\s|$)")
_TOC = re.compile(r"(?:목차|차례|目[錄录次]|(?:tableof)?contents)$", re.I)
_INDEX = re.compile(r"(?:색인|찾아보기|찾기표|索引|index|indexof(?:names|subjects|terms))$",re.I)
_CATEGORY = re.compile(r"(?:\[?[\u3131-\u314eA-Z]\]?|[\d一二三四五六七八九十百]+\s*[획畫画劃划])$")
_CHAPTER = re.compile(r"(?:제\s*\d+\s*[장절부편권]|(?:part|chapter|section|vol\.?)\s*(?:\d+|[ivxlcdm]+)"
                      r"|[卷巻篇章節]之?[一二三四五六七八九十百零〇\d]+|第[一二三四五六七八九十百\d]+[卷篇章節])$",re.I)
_FOOTER = re.compile(r"[-—·•]?\s*\d{1,4}\s*[-—·•]?$")
_ENCLOSED = re.compile(r"[（(]\s*"+_NUMBER+r"\s*[)）]")
_REF_ONLY = re.compile(r"(?:" + _DOTS + r")?\s*(?P<ref>" + _REFERENCE + r")$")
_NOTE = re.compile(r"^\[\d+\]\s+")
_PROSE = re.compile(r"[。!?！？;；]|\. [A-Z][a-z]+ .*\. ")


@dataclass(frozen=True)
class _Line:
    label: str
    ref: str = ""
    leader: bool = False

    @property
    def text(self):
        return self.label + ("\t" + self.ref if self.ref else "")


def _parse(text):
    """Strip only the leader that directly precedes a page reference."""
    if not text or _CHAPTER.fullmatch(text) or _CATEGORY.fullmatch(text):
        return _Line(text)
    match = _END.search(text)
    if not match or not match.start():
        return _Line(text)
    label = text[:match.start()].strip()
    ref = match["ref"]
    leader = "\t" in match["gap"] or bool(match["gap"].strip()) or len(match["gap"])>=3
    if (not any(ch.isalpha() for ch in label) or len(label) > 140
            or (not leader and not any(ch.isdigit() for ch in ref))):
        return _Line(text)
    return _Line(label, ref, leader)


def _parts(text):
    """Some OCR engines emit two or more complete entries in one paragraph."""
    stops = list(_EXPLICIT.finditer(text))
    if len(stops) > 1 and stops[-1].end() == len(text):
        parts = [_parse(text[start:m.end()].strip())
                 for start,m in zip([0]+[s.end() for s in stops], stops)]
        if all(part.ref for part in parts):
            return parts
    return [_parse(text)]


def _region_text(region):
    lines = []
    for p in region.get("paragraphs") or ():
        text = "".join(c.get("text","") for c in p.get("columns") or ())
        lines.extend(line.strip() for line in text.splitlines() if line.strip())
    if not lines:
        title = (region.get("title_text") or region.get("text") or "").strip()
        if title:
            lines.append(title)
    return lines


def _region_rows(regions):
    """Join detached numeric references to a label on the same baseline."""
    fragments = []
    for region in regions:
        lines = _region_text(region)
        bbox = region.get("bbox")
        if (len(lines)==1 and isinstance(bbox,(tuple,list)) and len(bbox)==4
                and all(isinstance(n,(float,int)) for n in bbox)):
            top, x, bottom, right = bbox
            if 0 < right-x <= 950 and 0 < bottom-top < 130:
                fragments.append(((top+bottom)/2, x, right, bottom-top, lines[0]))
                continue
        for line in lines:
            yield line, None, None
    rows = []
    for fragment in sorted(fragments):
        y, _, _, h, _ = fragment
        if not rows or y-rows[-1][0][0] > .45*min(h, rows[-1][0][3]):
            rows.append([])
        rows[-1].append(fragment)
    for row in rows:
        cells = []
        for y, x, right, _, text in sorted(row,key=lambda p:p[1]):
            if (cells and _REF_ONLY.fullmatch(text) and not _parse(cells[-1][2]).ref
                    and any(c.isalpha() for c in cells[-1][2])):
                start, _, prev = cells.pop()
                cells.append((start,right,prev+" "+text))
            else:
                cells.append((x,right,text))
        for x, right, text in cells:
            side = 0 if right <= 530 else 1 if x >= 470 else None
            yield text, side, y


def _dense_parts(text, evidence):
    """Recover multiple index entries collapsed into one HWPX paragraph.

    Verify each boundary against a complete source entry. Do not treat
    parenthetical years in prose as a reason to split an ordinary paragraph.
    """
    stops = list(_ENCLOSED.finditer(text))
    if len(stops)<2 or stops[-1].end() != len(text):
        return _parts(text)
    result = []
    for start, match in zip([0]+[m.end() for m in stops], stops):
        raw = text[start:match.end()].strip()
        item = _parse(raw)
        if not item.ref:
            return _parts(text)
        if _normalized(item.text) not in evidence:
            # A stroke-count or alphabet header may be attached to the name.
            for j in range(1,min(10,len(item.label))):
                label, name = item.label[:j].strip(), item.label[j:].strip()
                if (_CATEGORY.fullmatch(label) and _normalized(label) in evidence and name
                        and _normalized(name+item.ref) in evidence):
                    result.append(_Line(label))
                    item = _Line(name,item.ref,item.leader)
                    break
            else:
                return _parts(text)
        result.append(item)
    return result


def _join_references(items, evidence):
    """Join HWPX paragraphs only when the same pair occurs in the OCR rows."""
    seen = {_normalized(t.text) for t in evidence if t.ref}
    result = []
    for item in items:
        if result and not item.ref and not result[-1].ref and _REF_ONLY.fullmatch(item.label):
            prior = result[-1]
            candidate = _parse(prior.label + " " + item.label)
            if candidate.ref and _normalized(candidate.text) in seen:
                result[-1] = candidate
                continue
        result.append(item)
    return result


def _source(regions):
    """Return text for corroboration and side hints from complete printed items."""
    lines, positions = [], defaultdict(list)
    for text, side, y in _region_rows(regions):
        parts = _parts(text)
        for i, part in enumerate(parts):
            lines.append(part)
            if not part.ref and not _CATEGORY.fullmatch(part.label):
                continue
            column = i if len(parts)==2 else side if len(parts)==1 else None
            if column is not None:
                positions[_normalized(part.text)].append((column,y))
    return lines, positions


def _ordered(entries, positions, index):
    """Decline to reorder unless each cell has a unique side and reading order."""
    columns = [[], []]
    for item in entries:
        locations = positions.get(_normalized(item.text), ())
        if len(locations) != 1:
            return None
        side, y = locations[0]
        columns[side].append((y,item))
    if min(map(len, columns)) < 2:
        return None
    if all(y is not None for col in columns for y,_ in col):
        left, right = columns
        if max(y for y,_ in left) < min(y for y,_ in right) or max(y for y,_ in right) < min(y for y,_ in left):
            return None
    result = []
    for j, column in enumerate(columns):
        if all(y is not None for y,_ in column):
            column.sort(key=lambda p:p[0])
        for i, (_,item) in enumerate(column):
            role = "색인 획수" if not item.ref else "색인 항목" if index else "차례 항목"
            result.append((("오른쪽 " if j and not i else "") + role, item.text))
    return result


def _dense_geometry(regions, texts, kind):
    """Undo interleaved OCR lines when 2–3 distinct folio edges are visible."""
    cells = defaultdict(list)
    ends = []
    for reg in regions:
        box = reg.get("bbox")
        if not box or len(box)!=4 or not all(isinstance(n,(int,float)) for n in box):
            continue
        top, x, bottom, right = box
        lines = _region_text(reg)
        if len(lines)!=1 or not 0<bottom-top<70:
            continue
        text = lines[0]
        key = _normalized(text)
        if key:
            cells[key].append(((top+bottom)/2,x,right))
        if re.search(r"\d[)）]?$",text) and (x>0 and right-x<460):
            ends.append(right)
    if len(ends)<12:
        return None
    groups = []
    for x in sorted(ends):
        if not groups or x-groups[-1][0] > 40:
            groups.append([])
        groups[-1].append(x)
    edges = [round(sum(g)/len(g)) for g in groups if len(g)>=max(4,len(ends)*.16)]
    if len(edges) not in (2,3) or min(b-a for a,b in zip(edges,edges[1:]))<150:
        return None

    # Require a lossless partition of the editable text into source cells.
    # OCR is never substituted into the HWPX, even for missing numbers.
    columns = [[] for _ in edges]
    titles = []
    for line in texts:
        key = _normalized(line)
        offsets = [i for i,c in enumerate(line) if c.isalnum()]
        if not key or len(offsets)!=len(key):
            return None
        start = 0
        while key:
            match = max((k for k in cells if cells[k] and key.startswith(k)),key=len,default="")
            if not match:
                return None
            y,x,right = cells[match].pop(0)
            key = key[len(match):]
            offsets = offsets[len(match):]
            stop = offsets[0] if offsets else len(line)
            if offsets:
                gap = line[start:stop]
                # Leave opening punctuation with the following entry.
                cut = re.search(r"\s+[\[(（【]*$",gap)
                if cut:
                    stop = start + cut.start()
            value = line[start:stop].strip()
            if _normalized(value)!=match:
                return None
            start = stop
            wide = right-x > max(b-a for a,b in zip(edges,edges[1:]))*1.2
            if wide:
                # One OCR box occasionally spans two neighbouring columns.
                # Split only after an explicit complete reference.
                crossed = [k for k,edge in enumerate(edges) if x<=edge and (k==0 or edges[k-1]+32<right)]
                m = re.search(_DOTS+r"\s*\d{1,4}(?!\d)",value)
                if (len(crossed)==2 and m and _parse(value[:m.end()]).ref
                        and any(c.isalpha() for c in value[m.end():])):
                    a,b = crossed
                    columns[a].append((y,x,edges[a],value[:m.end()].rstrip()))
                    columns[b].append((y,edges[a]+1,right,value[m.end():].lstrip()))
                    continue
            if wide or (not any(columns) and y<200 and x>350 and not _parse(value).ref
                        and not _CATEGORY.fullmatch(value)):
                if columns[0] or len(titles)>2:
                    return None
                titles.append(value)
                continue
            j = next((j for j,edge in enumerate(edges) if right<=edge+32), None)
            if j is None:
                return None
            columns[j].append((y,x,right,value))
    if any(y>=125 for entries in cells.values() for y,_,_ in entries):
        return None

    result = []
    markers = 0
    for col, edge in zip(columns,edges):
        baselines = []
        for cell in sorted(col):
            if not baselines or cell[0]-baselines[-1][0][0] >= 8:
                baselines.append([])
            baselines[-1].append(cell)
        rows = []
        for y,x,end,text in (cell for row in baselines for cell in sorted(row,key=lambda t:t[1])):
            if rows and not _CATEGORY.fullmatch(text):
                prev_y, prev, prev_end, prev_x = rows[-1]
                same_line = abs(prev_y-y)<9 and prev_end <= x+5
                wrapped = (9<=y-prev_y<=23 and x>=prev_x+10 and _parse(text).ref
                           and prev_end < edge-24 and prev.isascii() and len(prev)>3)
                if ((same_line or wrapped) and not _parse(prev).ref and not _CATEGORY.fullmatch(prev)):
                    rows[-1] = (y, prev+" "+text, end, prev_x)
                    continue
            rows.append((y,text,end,x))
        items = []
        for y, line, end, _ in rows:
            part = _parse(line)
            if not part.ref and abs(end-edge)<24:
                # A printed reference list may use a dot between page
                # numbers. Preserve the punctuation and never supply digits.
                dotted = re.search(r"(?:" + _DOTS + r"|\t)\s*(\d{1,4}(?:\.\d{1,4})*\.?)$",line)
                if dotted and any(c.isalpha() for c in line[:dotted.start()]):
                    part = _Line(line[:dotted.start()].rstrip(),dotted[1],True)
                elif m := re.search(r"(?<=[A-Za-z])\d{2,3}(?:,\s*\d{2,3})*$",line):
                    # Some Latin labels touch the number at the printed edge.
                    part = _Line(line[:m.start()],m[0])
            markers += bool(_CATEGORY.fullmatch(part.label) and not part.ref)
            items.append(part)
        if not items or sum(bool(item.ref) for item in items)<len(items)*.4:
            return None
        result.append(items)
    if (sum(bool(item.ref) for col in result for item in col) < sum(map(len,result))*.55
            or sum(item.leader for col in result for item in col) < len(ends)*.38):
        return None
    index = kind=="index" or (kind!="contents" and (markers or len(edges)==3))
    # Equal-width native columns are appropriate only when the observed
    # right edges have consistent spacing and overlap in vertical extent.
    steps = [b-a for a,b in zip(edges,edges[1:])]
    single = len(edges)==3 and (
        max(steps) > min(steps)*1.2 or
        max(min(r[0] for r in col) for col in columns) >= min(max(r[0] for r in col) for col in columns)
    )
    header = "색인 제목" if index else "차례 제목"
    output = [(header,t) for t in titles]
    for j, items in enumerate(result):
        for i,item in enumerate(items):
            if index:
                role = ("색인 획수" if not item.ref and _CATEGORY.fullmatch(item.label) else
                        "색인 미확인" if not item.ref else "색인 한 단" if single else "색인 항목")
            else:
                role = "차례 한 단" if single else "차례 항목"
            prefix = ""
            if not single and j and not i:
                prefix = "가운데 " if j==1 and len(edges)==3 else "오른쪽 "
            output.append((prefix + role,item.text))
    return output


def reading_list_groups(regions, selected, *, kind=None):
    """Return native pdf_sheets roles for a verified list, else None."""
    if not selected or not regions or any(not getattr(p,"editable", True) for p in selected):
        return None
    if any(r.get("kind") in ("단순표","복잡한표") or r.get("table_rows") for r in regions):
        return None
    if len({getattr(p,"section",None) for p in selected}) != 1:
        return None
    texts = [line.strip() for p in selected for line in p.text.splitlines() if line.strip()]
    if not texts or any(len(t)>4096 for t in texts):
        return None
    header = re.sub(r"\s+", "", texts[0])
    toc = len(header) <= 40 and _TOC.search(header)
    index = len(header) <= 40 and _INDEX.search(header)
    hint = bool(toc or index or kind in ("index","contents"))
    if not any(_END.search(t) or _REF_ONLY.fullmatch(t) for t in texts):
        return None
    if len(regions)>=12 and sum(bool(_EXPLICIT.search(t)) for t in texts)>=4:
        dense = _dense_geometry(regions,texts,"contents" if toc else "index" if index else kind)
        if dense:
            return dense
    source, positions = _source(regions)
    if not source:
        return None
    entries_seen = {_normalized(t.text) for t in source}
    items = [part for line in texts for part in _dense_parts(line, entries_seen)]
    items = _join_references(items,source)
    # Unresolved leaders inside labels indicate fused entries. Do not
    # cast arbitrary fragments of a damaged table of contents as headings.
    if any(_EXPLICIT.search(item.label) for item in items):
        return None
    entries = [item for item in items if item.ref]
    count = len(entries)
    if count < (2 if hint else 3) or count < len(items)*.5:
        return None
    if any(len(item.label)>140 or _PROSE.search(item.label) for item in items):
        return None
    # Compare normalized source spellings, while retaining the HWPX glyphs.
    evidence = "".join(_normalized(t.text) for t in source)
    keys = [_normalized(item.text) for item in entries]
    matches = sum(bool(key) and key in evidence for key in keys)
    if matches < count*.68:
        return None
    printed_leaders = {_normalized(t.text) for t in source if t.leader}
    explicit = sum(item.leader or key in printed_leaders for item, key in zip(entries, keys))
    enclosed = sum(item.ref.startswith(("(", "（")) for item in entries)
    short = sum(len(item.label)<=24 for item in entries)
    if not hint and explicit < count*.6:
        if count < 5 or enclosed < count*.8 or short < count*.85:
            return None
        if all(re.fullmatch(r"[（(](?:19|20)\d\d[）)]", item.ref) for item in entries):
            return None
    index = bool(index or (not toc and (kind=="index" or any(
        _CATEGORY.fullmatch(item.label) for item in items if not item.ref))))
    single = "색인 한 단" if index else "차례 한 단"
    title = "색인 제목" if index else "차례 제목"
    result = []
    body = []
    for i, item in enumerate(items):
        if item.ref:
            body.append(item)
        elif index and _CATEGORY.fullmatch(item.label):
            body.append(item)
        elif not body and i < 4:
            result.append((title,item.label))
        else:
            break
    else:
        ordered = _ordered(body,positions,index)
        if ordered:
            return result + ordered

    result = []
    for item in items:
        if item.ref:
            role = single
        elif _FOOTER.fullmatch(item.label) or _NOTE.match(item.label):
            role = "색인 안내" if index else "차례 요약"
        elif index and _CATEGORY.fullmatch(item.label):
            role = "색인 획수"
        elif len(item.label) <= 60 and "\t" not in item.label:
            role = title
        else:
            return None
        result.append((role, item.text))
    return result
