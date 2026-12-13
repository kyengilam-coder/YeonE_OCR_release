"""Native HWPX columns, hanging entries and right-aligned reference tabs."""
from collections import Counter
from itertools import groupby
import re

from .ai_document_edit import HP, HH, HC, validate_plan
from .ai_document_pages import _glyph_width
from .pdf_contents import contents_groups, contents_equivalent
from .pdf_index import index_groups, LEADER
from .pdf_parallel import parallel_groups
from .pdf_reflow import _text_width, _add, _bold_ref, style_for, output_punctuation
from .source_lists import _columns, _prior_columns, _restore_columns
from .source_layout_hwpx import _compatible_units

GAP = 1800
DEFAULTS = {"contents": (1150, 1000, 1400, 145), "columns": (1150, 1050, 1300, 145),
            "index": (1200, 1050, 1500, 150)}
SUBJECT = re.compile(r"^([㐀-鿿豈-﫿]{1,7}?)\s*((?:(?:微|大|小)?[寒熱热溫温涼凉平]|主|治|味|有毒|無毒).*)$")
NUMBER = re.compile(r"^\d{1,5}\s*[.．、]")
RIGHT = "오른쪽 "


def _contents_blocks(groups):
    """Read each bounded two-column block downwards. Preserve full-width titles."""
    result = []
    for paired, stream in groupby(groups, key=lambda item:item[0]=="차례 항목"):
        if not paired:
            for role, text in stream:
                if role == "차례 한 단":
                    # A single-column appendix has one tab, even when its
                    # folio was extracted in the far-right field.
                    text = re.sub(r"\t+", "\t", text.strip())
                result.append((role, text))
            continue
        from .pdf_contents import contents_columns
        cells = contents_columns(row for _, row in stream)
        if not all(cells):
            result.extend(("차례 한 단", t) for side in cells for t in side)
            continue
        for j, col in enumerate(cells):
            for i,t in enumerate(col):
                result.append(((RIGHT if j and not i else "")+"차례 항목", t))
    return result


def resolve(kind, page, selected, restore):
    if kind == "index":
        groups = index_groups(page, selected)
    elif kind == "columns":
        groups = parallel_groups(page, selected)
    else:
        groups = contents_groups(page, selected, restore_folios=restore)
        if groups:
            before = "".join(p.text for p in selected)
            paired = "".join(t for role,t in groups)
            if not contents_equivalent(before, paired, ignore_folios=restore):
                raise ValueError("목차의 약명과 항목 번호를 검증하지 못했습니다.")
            groups = _contents_blocks(groups)
            if Counter("".join(paired.split())) != Counter("".join("".join(t.split()) for _,t in groups)):
                raise ValueError("목차에서 열을 나누는 중 글자가 바뀌었습니다.")
    if not groups or not all(t.strip() for _,t in groups):
        raise ValueError("원본과 열별 항목을 대조하지 못했습니다.")
    return groups


def _tab(doc, prop, width):
    tabs = doc.header.find(".//"+HH+"tabProperties")
    if tabs is None:
        raise ValueError("HWPX에 탭 설정이 없습니다.")
    pos = max(100, width-350)
    for tab in tabs:
        items = list(tab.iter(HH+"tabItem"))
        if (len(items)==2 and [item.get("pos") for item in items] == [str(pos), str(2*pos)]
                and all(item.get("type")=="RIGHT" and item.get("leader")=="DOT" for item in items)):
            break
    else:
        from lxml import etree
        tid = str(max((int(e.get("id")) for e in tabs), default=-1)+1)
        tab = etree.SubElement(tabs, HH+"tabPr",id=tid,autoTabLeft="0",autoTabRight="0")
        switch = etree.SubElement(tab, HP+"switch")
        for branch, factor in _compatible_units(switch):
            item = etree.SubElement(branch,HH+"tabItem",type="RIGHT",pos=str(pos*factor),leader="DOT")
            if factor == 1:
                item.set("unit","HWPUNIT")
        tabs.set("itemCnt",str(len(tabs)))
    prop.set("tabPrIDRef",tab.get("id"))


def _appearance(doc, role, height, spacing, width):
    style = style_for(doc,role,height,spacing)
    prop = doc.properties[doc.styles[style].get("paraPrIDRef")]
    if role in ("색인 항목", "차례 항목", "차례 한 단"):
        _tab(doc,prop,width if role=="차례 한 단" else (width-GAP)//2)
    hanging = 2*height if role=="약재 항목" else height if role=="차례 항목" else 0
    for key,value in {"intent":-hanging, "left":0, "right":0,
                      "prev": height//2 if role in ("분류 표제","색인 획수","차례 제목") else 0,
                      "next":height//2 if role in ("차례 요약","색인 안내","차례 제목","색인 제목") else 0}.items():
        for margin in prop.iter(HC+key):
            margin.set("value",str(value))
    for br in prop.iter(HH+"breakSetting"):
        br.set("keepWithNext","1" if role in ("색인 획수","색인 부호","분류 표제","차례 제목") else "0")
        br.set("keepLines","1")
    doc.header_changed = True
    return style


def _name(text, role):
    if role=="약재 항목":
        m=SUBJECT.match(text)
        if m:
            return m[1]+" "+m[2], [m.span(1)]
    if role=="차례 항목":
        m=re.match(r"^\d{1,5}[.．、]\s*([㐀-鿿豈-﫿]{1,9})(?= )",text)
        if m:
            return text, [m.span(1)]
    return text, []


def _fit_folio(text, width, height):
    """Keep a long entry and its right tab in one paragraph in Hancom."""
    label, tab, ref = text.partition("\t")
    if not tab or not ref or "\n" in label:
        return text
    # When the tab is beyond the last tab stop Hancom leaves the folio
    # alone on the next line. Wrap a phrase together with the reference.
    room = (width - GAP - 700) / (2 * height)
    if sum(map(_glyph_width, label + ref)) + 1.35 <= room:
        return text
    cuts = [m.end() for m in re.finditer(r"[,，、·；;] *", label)]
    split = next((j for j in reversed(cuts) if len(label) - j >= 3
                  and sum(map(_glyph_width, label[:j])) < room - 1), None)
    if split is None and len(label) >= 12:
        split = len(label) - 4
    if split is None or split <= 5:
        return text
    return label[:split].rstrip() + "\n" + label[split:] + tab + ref


def plan(doc, selected, kind, groups, profile=None, *, original_text=False, punctuation=True,
         punctuation_rules=None, source_typography=True):
    width = _text_width(doc,selected)
    size,small,heading,spacing = DEFAULTS[kind]
    if profile and source_typography:
        size,small,heading = (profile.body_tenths*10, profile.small_tenths*10, profile.heading_tenths*10)
        spacing = profile.line_percent
    begin,end = selected[0].id,selected[-1].id
    rows, metadata = [], []
    roles = [r.removeprefix(RIGHT) for r,t in groups]
    for j, ((side,t),role) in enumerate(zip(groups,roles)):
        if side.startswith(RIGHT) and not j:
            raise ValueError("첫 단을 확인할 수 없습니다.")
        if punctuation and not original_text and role in ("약재 항목","약재 계속","차례 요약","색인 안내"):
            t = output_punctuation(t,punctuation_rules)
        spans = []
        if not original_text:
            t,spans = _name(t,role)
        height = (heading if role in ("차례 제목","색인 제목","분류 표제","색인 획수") else
                  small if role in ("색인 부호","색인 안내","차례 요약") else size)
        if role == "차례 항목" and not original_text:
            t = _fit_folio(t, width, height)
        style = _appearance(doc,role,height,spacing,width)
        if spans and source_typography and (profile is None or profile.bold_names):
            metadata.append((j, "_bold", (_bold_ref(doc,style),spans)))
        if "\t" in t:
            metadata.append((j, "_leader", True))
        rows.append(dict(base=begin,alignment="keep",style=style,
                         page_break="start" if j==0 and kind in ("columns","index") else
                                    "keep" if not j else "flow", pieces=[dict(id=0,text=t)]))

    for j,(role,_) in enumerate(groups):
        if not role.startswith(RIGHT):
            continue
        first, last = j-1, j
        def in_block(k):
            return (roles[k]=="차례 항목" if kind=="contents" else
                    roles[k] not in ("색인 제목","색인 안내"))
        while first>0 and in_block(first-1):
            first-=1
        while last+1<len(groups) and in_block(last+1):
            last+=1
        metadata.append((first,"_columns",(j-first,last-first)))
        if kind in ("columns", "index") and last == len(groups)-1:
            metadata.append((first, "_sheet_end", True))
    raw=dict(reply="",warnings=[],edits=[dict(start=begin,end=end,rows=rows)])
    result=validate_plan(raw,selected,doc.styles)
    for j,key,value in metadata:
        result["edits"][0]["rows"][j][key]=value
    return result


def collect(doc, result, rows):
    for i, row in enumerate(rows):
        if row.get("_leader"):
            for tab in result[i].iter(HP+"tab"):
                tab.set("type","2")
                tab.set("leader","3")
        if "_columns" in row:
            right,last = row["_columns"]
            result[i+right].set("columnBreak","1")
            vars(doc).setdefault("_spreads",[]).append((result[i],result[i+last],row.get("_sheet_end",False)))


def apply_columns(doc):
    """Restore the original column control at the next surviving paragraph."""
    blocks = getattr(doc, "_spreads", ())
    firsts = {a for a,b,_ in blocks}
    prior = None
    previous_end = None
    for a,b,separate in blocks:
        root=a.getparent()
        if previous_end is None or previous_end.getnext() is not a:
            prior = _prior_columns(list(root),root.index(a))
        _columns(a,2,GAP)
        control = next(a.iter(HP+"colPr"))
        if control.find(HP+"colLine") is None:
            control.append(control.makeelement(HP+"colLine", {
                "type": "SOLID", "width": "0.12 mm", "color": "#666666"}))
        following=b.getnext()
        if following is not None and following not in firsts and following.tag==HP+"p":
            _restore_columns(following,prior)
            if separate and following.get("columnBreak") != "1":
                following.set("pageBreak","1")
        previous_end=b
