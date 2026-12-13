"""Choose a consistent, editable body style from repeated printed lines."""
from collections import Counter
import re
from statistics import median

from .ai_document_edit import _normalized
from .ai_document_pages import _glyph_width
from .ai_layout_plan import Profile
from .pdf_reflow import _text_width

_END = re.compile(r"[.。!?！？;；:：][』」”’）)]*$")
_BODY = ("본문","이어지는 본문")


def repair_fragments(groups):
    """A short last line at the middle of the page is often a sentence tail."""
    result = []
    for role,text in groups:
        key = _normalized(text)
        if role in ("제목","소제목") and (
                len(key)<2 or _END.search(text) or re.search("[,，;；]",text)):
            role = "이어지는 본문"
        if role=="이어지는 본문" and result and result[-1][0] in _BODY:
            prior,head = result[-1]
            if not _END.search(head) and (len(key)<=6 or (len(key)<=14 and _END.search(text))):
                space = " " if re.search("[a-zA-Z가-힣]$",head) and re.match("[가-힣a-zA-Z]",text) else ""
                result[-1] = prior, head+space+text
                continue
        result.append((role,text))
    return result


def _measure(doc, item):
    rows = item.rows
    if len(rows)<4:
        return None
    span = max(r[2] for r in rows)-min(r[0] for r in rows)
    if span<=0:
        return None
    scale = _text_width(doc,item.selected)/span
    # The PDF font box often includes leading or touches the neighbouring
    # line. Estimate the advance of one em from long, occupied lines instead.
    samples = []
    for left,_,right,h,text in rows:
        ems = sum(map(_glyph_width,text))
        if right-left>=span*.68 and ems>=14:
            samples.append((right-left)*scale/ems)
    if len(samples)<3:
        return None
    step = median([b[1]-a[1] for a,b in zip(rows,rows[1:])])*scale
    size = min(1550,max(900,round(median(samples)/50)*50))
    spacing = min(175,max(130,round(step*100/size/5)*5))
    return size,spacing


def book_profiles(doc, items):
    """Reuse styles for comparable pages while keeping distinct print sizes."""
    measured = {n:_measure(doc,item) for n,item in items.items() if item.kind=="prose"}
    counts = Counter(v for v in measured.values() if v)
    profiles = {}
    for n, pair in measured.items():
        if not pair:
            continue
        size,spacing = pair
        # A few pixels of scan jitter should not create a different style.
        size,spacing = max((k for k in counts if abs(k[0]-size)<=100 and abs(k[1]-spacing)<=10),
                           key=lambda k:(counts[k],-abs(k[0]-size),-abs(k[1]-spacing)))
        profiles[n] = Profile(n,"prose",size//10,round(size*.08),round(size*.132),
                              spacing,2,True,(),"","")
    return profiles
