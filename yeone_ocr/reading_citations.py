"""Recover quoted commentaries and separate narrow printed marginal columns.

Only local OCR boxes establish boundaries. Characters always come from the
fresh editable document, including poorly recognized running titles or notes.
"""
from __future__ import annotations
from collections import Counter
import re

from .ai_document_edit import _normalized, validate_plan
from .pdf_reflow import _bold_ref, style_for

_SOURCE = re.compile(r"[『《][^『』《》]{1,28}[』》]")
_CJK = re.compile(r"[㐀-鿿豈-﫿]{1,4}")


def _locate(text, cells):
    key = _normalized(text)
    query = "".join(_normalized(t) for _,t in cells)
    # A protected title may precede the first editable paragraph.
    while len(query)>len(key) and cells and len(cells[0][1]) < 40:
        query = query[len(_normalized(cells.pop(0)[1])):]
    if len(key) < 40 or len(query) != len(key) or not cells:
        return []
    if sum(a!=b for a,b in zip(key,query)) > .045*len(key):
        return []
    positions = [i for i,c in enumerate(text) if c.isalnum()]
    if len(positions) != len(query):
        return []
    result = []
    begin = pos = 0
    for i,(box,source) in enumerate(cells):
        length = len(_normalized(source))
        if not length or (length>=5 and sum(a==b for a,b in zip(
                key[pos:pos+length],query[pos:pos+length])) < length*.7):
            return []
        pos += length
        stop = len(text) if i+1==len(cells) else positions[pos]
        while stop>begin and text[stop-1] in "『《「“‘【（(":
            stop -= 1
        if stop<=begin:
            return []
        result.append((box,text[begin:stop]))
        begin = stop
    if begin<len(text):
        return []
    return result


def _author(page, box, text):
    """Require a visible gap after the name, plus agreement on following text."""
    y,x,b,r = box
    sx,sy = 1000/page.rect.width,1000/page.rect.height
    words = sorted((x0*sx,x1*sx,s) for x0,y0,x1,y1,s,*_ in page.get_text("words")
                   if y-3 <= (y0+y1)*sy/2 <= b+3 and x-6 <= x0*sx <= r)
    if not words or abs(words[0][0]-x)>12:
        return 0
    for split in (2,1):
        if len(words)<=split:
            continue
        parts = [t for _,_,t in words[:split]]
        if split==2 and not all(len(t)==1 for t in parts):
            continue
        name = "".join(parts)
        if not 2<=len(name)<=4 or not _CJK.fullmatch(name):
            continue
        w = (words[split-1][1]-words[0][0])/len(name)
        if words[split][0]-words[split-1][1] < .38*w:
            continue
        key = _normalized(text)
        if not _CJK.fullmatch(text[:len(name)]) or _normalized(name)[0]!=key[:1]:
            continue
        rest = _normalized(words[split][2])
        if len(rest)>=3 and key[len(name):len(name)+3]==rest[:3]:
            return len(name)
    return 0


def commentaries(page, selected, cells):
    """A right-aligned standalone title closes a quotation, never starts one."""
    if not any(x>560 and _SOURCE.fullmatch(t.strip()) for (y,x,b,r),t in cells):
        return None
    raw = "".join(p.text for p in selected)
    aligned = _locate(raw, list(cells))
    rows = [(box,t) for box,t in aligned if box[2]-box[0]<=90]
    if len(rows)<5:
        return None
    # An interleaved table or two streams require independent column handling.
    if any(b[0][0] - a[0][0] < 5 for a,b in zip(rows,rows[1:])):
        return None
    left = min(box[1] for box,t in rows)
    right = max(box[3] for box,t in rows)
    if sum(box[3]-box[1]>450 for box,t in rows)<3:
        return None
    notes = []
    for (y,x,b,r),t in aligned:
        if b-y>90:
            if r-x>80 or b-y<2.8*(r-x) or not (r<left or x>right):
                return None
            notes.append(t)
    sources = [i for i,((y,x,b,r),t) in enumerate(rows) if x>560 and _SOURCE.fullmatch(t.strip())]
    if not sources or not sources[0]:
        return None
    first = "".join(t for _,t in rows[:sources[0]])
    overview = re.match(r"^[甘酸苦鹹咸辛淡澀涩微大].{1,45}[歸归].{1,28}[經经]", first.strip())
    if len(sources)<2 and not overview:
        return None
    divisions = {0: "이어지는 본문"}
    if overview:
        cuts = [j for j in range(1,sources[0]) if rows[j][0][1]-left>=24 and
                "".join(t for _,t in rows[:j]).rstrip().endswith((".", "。"))]
        if not cuts:
            return None
        divisions[0] = "약성 개요"
        divisions[cuts[0]] = "본문"
    elif rows[0][0][1]-left>=24:
        divisions[0] = "본문"
    for i in sources:
        if i+1<len(rows):
            divisions[i+1] = "본문"
    cuts = sorted(divisions)
    groups = []
    for start,end in zip(cuts,cuts[1:]+[len(rows)]):
        role = divisions[start]
        last = end-1 if end-1 in sources else end
        text = "".join(t for _,t in rows[start:last]).strip()
        if len(text)<6:
            return None
        if last!=end:
            text += "   "+rows[last][1].strip()
        n = _author(page,rows[start][0],text) if role=="본문" else 0
        if n and not text[n:].lstrip().startswith(("：",":")):
            name = text[:n] if n!=2 else text[0]+" "+text[1]
            text = name+"："+text[n:].lstrip()
        groups.append((role,text))
    if notes:
        groups.append(("난외주", " ".join(s.strip() for s in notes)))
    if Counter(_normalized(raw))!=Counter(_normalized("".join(t for _,t in groups))):
        return None
    return groups


def plan(doc, selected, groups, profile=None):
    size = profile.body_tenths*10 if profile else 1250
    small = profile.small_tenths*10 if profile else 1000
    spacing = profile.line_percent if profile else 155
    start = selected[0].id
    rows, accents = [], []
    for role,text in groups:
        style = style_for(doc,role,small if role=="난외주" else size, spacing,
                          fixed_spaces=True, indent=profile.indent_chars if profile else 2)
        mark = re.match(r"^[㐀-鿿豈-﫿](?: ?[㐀-鿿豈-﫿]){1,3}(?=：)",text)
        if role=="본문" and mark and (profile is None or profile.bold_names):
            accents.append((len(rows),style,mark.span()))
        rows.append(dict(base=start,alignment="keep",style=style,
                         page_break="flow" if rows else "keep",pieces=[dict(id=0,text=text)]))
    result = validate_plan(dict(reply="", warnings=[], edits=[
        dict(start=start,end=selected[-1].id,rows=rows)]), selected, doc.styles)
    for i,style,span in accents:
        result["edits"][0]["rows"][i]["_bold"] = (_bold_ref(doc,style),[span])
    return result
