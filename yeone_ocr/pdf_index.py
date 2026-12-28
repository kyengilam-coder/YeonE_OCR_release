"""Pair index references in their own column, preserving existing HWPX spellings."""
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
import json
import re

from .output_names import result_folder
from .ai_document_edit import _normalized

HEADING = r"(?:[一二三四五六七八九十百零〇]+|\d{1,2})[畫画劃划획]"
TOKEN = re.compile(r"(?P<header>"+HEADING+r")|(?P<mark>\[[^\[\]]{0,9}\]|[)）]一\])|(?P<num>\d+)")
LEADER = "⋯…．.·• \t\r\n"
TITLE = re.compile(r"^[가-힣一-鿿]{0,10}?(?:索引|색인)")


def _entries(text):
    end = 0
    for m in TOKEN.finditer(text):
        label = text[end:m.start()].strip(LEADER)
        end = m.end()
        if m.lastgroup == "num":
            yield m[0], label + "\t" + m[0]
        else:
            if label:
                yield "orphan", label
            if m.lastgroup == "header":
                yield _normalized(m[0]), m[0]
            else:
                yield "mark", m[0]
    rest = text[end:].strip(LEADER)
    if rest:
        yield "orphan", rest


def _locations(page, record=None):
    path = Path(page.parent.name).resolve()
    folder = result_folder(path)/"작업자료"
    number = page.number+1
    data = record if record is not None else json.loads((folder/"readings"/f"p{number:03d}.json").read_text(encoding="utf8"))
    if data["file"] != path.name or data["pdf_page"] != number:
        return []
    results = []
    for reg in data["merged"]["regions"]:
        y,x,b,r = reg["bbox"]
        t = "".join(c["text"] for p in reg["paragraphs"] for c in p["columns"]).strip(LEADER)
        if y >= 900 or not t:
            continue
        if t.isdigit():
            key = t
        elif re.fullmatch(HEADING,t):
            key = _normalized(t)
        elif "[" in t or "]" in t:
            key = "mark"
        else:
            continue
        results.append((key, (x+r)/2>500, (y+b)/2))
    return results


def index_groups(page, selected, *, record=None):
    prefix = []
    if title := TITLE.match(selected[0].text):
        prefix.append(("색인 제목", title[0]))
        note = selected[0].text[title.end():].strip()
        if note:
            prefix.append(("색인 안내",note))
        selected = selected[1:]
    text = " ".join(p.text for p in selected)
    units = list(_entries(text))
    try:
        coords = _locations(page, record)
    except (KeyError, AttributeError, TypeError, IndexError, OSError, ValueError):
        return None
    keys = [k for k,t in units]
    locs = [k for k,x,y in coords]
    if len(units)<5 or not coords:
        return None
    alignment = SequenceMatcher(None,keys,locs,autojunk=False)
    if alignment.ratio() < .92:
        return None
    mapping = {m.a+i:m.b+i for m in alignment.get_matching_blocks() for i in range(m.size)}
    remaining = set(range(len(coords))) - set(mapping.values())
    sides = [[],[]]
    for i,(key,t) in enumerate(units):
        pos = mapping.get(i)
        if pos is None:
            candidates = [k for k in remaining if locs[k]==key and abs(k-i)<=3]
            if len(candidates)==1:
                pos=candidates[0]
                remaining.discard(pos)
            elif key=="orphan":
                # Keep the name separate if its reference was not recognized.
                k = mapping.get(i+1, mapping.get(i-1))
                if k is None:
                    return None
                _,side,y = coords[k]
                sides[side].append((y-1 if i+1 in mapping else y+1,"색인 미확인",t))
                continue
            else:
                return None
        _,side,y = coords[pos]
        role = ("색인 부호" if key=="mark" else "색인 획수" if not key.isdigit()
                else "색인 미확인" if t.startswith("\t") else "색인 항목")
        sides[side].append((y,role,t))
    if not all(sides):
        return None
    result = prefix[:]
    for side, rows in enumerate(sides):
        for j,(_,role,t) in enumerate(sorted(rows)):
            result.append((("오른쪽 " if side and not j else "")+role,t))
    if Counter(text.translate(str.maketrans("","",LEADER))) != Counter(
            "".join(t for _,t in result[len(prefix):]).translate(str.maketrans("","",LEADER))):
        return None
    return result
