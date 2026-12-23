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
THREE_GAP = 1100
DEFAULTS = {"reading": (1100, 950, 1300, 150), "contents": (1150, 1000, 1400, 145), "columns": (1150, 1050, 1300, 145),
            "index": (1200, 1050, 1500, 150)}
SUBJECT = re.compile(r"^([㐀-鿿豈-﫿]{1,7}?)\s*((?:(?:微|大|小)?[寒熱热溫温涼凉平]|主|治|味|有毒|無毒).*)$")
NUMBER = re.compile(r"^\d{1,5}\s*[.．、]")
RIGHT = "오른쪽 "
MIDDLE = "가운데 "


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


def resolve(kind, page, selected, restore, *, record=None):
    if kind == "index":
        groups = index_groups(page, selected, record=record)
    elif kind == "columns":
        groups = parallel_groups(page, selected, record=record)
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


def _appearance(doc, role, height, spacing, width, *, three=False):
    # A distinct style keeps changes to the three-column stop from altering
    # an earlier two-column list of the same size in this document.
    label = "세 단 "+role if three and role in ("색인 항목","차례 항목") else role
    style = style_for(doc,label,height,spacing, fixed_spaces=role in ("두 단 본문", "두 단 계속"))
    prop = doc.properties[doc.styles[style].get("paraPrIDRef")]
    if role in ("색인 항목", "차례 항목", "차례 한 단", "색인 한 단"):
        stop_width = width if role.endswith("한 단") else (width-GAP)//2
        _tab(doc,prop,(width-2*THREE_GAP)//3 if three else stop_width)
    hanging = 2*height if role=="약재 항목" else height if role=="차례 항목" else 0
    for key,value in {"intent":height if role=="두 단 본문" else -hanging, "left":0, "right":0,
                      "prev": height//2 if role in ("분류 표제","색인 획수","차례 제목") else 0,
                      "next":height//2 if role in ("차례 요약","색인 안내","차례 제목","색인 제목") else 0}.items():
        for margin in prop.iter(HC+key):
            margin.set("value",str(value))
    for br in prop.iter(HH+"breakSetting"):
        br.set("keepWithNext","1" if role in ("색인 획수","색인 부호","분류 표제","차례 제목","두 단 소제목") else "0")
        br.set("keepLines","0" if role in ("두 단 본문","두 단 계속") else "1")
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


def _narrow_entry(text, width, height):
    """Reserve space for the tab and reference on the last line of a name."""
    label, tab, ref = text.partition("\t")
    if not tab or not ref or "\n" in label:
        return text
    capacity = (width-350)/height - 1
    available = capacity - sum(map(_glyph_width,ref))
    if sum(map(_glyph_width,label)) <= available:
        return text
    # Prefer a word boundary over splitting the middle of a botanical name.
    # A line break stays in the same editable paragraph as the printed folio.
    split = len(label)
    end_width = 0
    for i in range(len(label)-1,0,-1):
        end_width += _glyph_width(label[i])
        if end_width > available:
            break
        if label[i-1] in " -·,，":
            split = i
    if split == len(label):
        return text
    return label[:split].rstrip()+"\n"+label[split:]+tab+ref


def plan(doc, selected, kind, groups, profile=None, *, original_text=False, punctuation=True,
         punctuation_rules=None, source_typography=True):
    width = _text_width(doc,selected)
    size,small,heading,spacing = DEFAULTS[kind]
    if profile and source_typography:
        size,small,heading = (profile.body_tenths*10, profile.small_tenths*10, profile.heading_tenths*10)
        spacing = profile.line_percent
    begin,end = selected[0].id,selected[-1].id
    rows, metadata = [], []
    roles = [r.removeprefix(RIGHT).removeprefix(MIDDLE) for r,t in groups]
    middle = [i for i,(r,_) in enumerate(groups) if r.startswith(MIDDLE)]
    if middle:
        right = [i for i,(r,_) in enumerate(groups) if r.startswith(RIGHT)]
        if (kind not in ("contents","index") or len(middle)!=1 or len(right)!=1
                or not 0 < middle[0] < right[0]):
            raise ValueError("세 단의 읽는 순서를 확인할 수 없습니다.")
        col_width = (width-2*THREE_GAP)//3
        if col_width < 10000 or not any("\t" in text for _,text in groups):
            # Preserve reading order when even reduced type would be cramped.
            groups = [({"차례 항목":"차례 한 단","색인 항목":"색인 한 단"}.get(role,role),text)
                      for role,(_,text) in zip(roles,groups)]
            middle = []
            roles = [r for r,_ in groups]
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
        if kind == "reading":
            role = {"본문":"두 단 본문", "이어지는 본문":"두 단 계속", "소제목":"두 단 소제목"}.get(role, role)
            if role == "두 단 소제목":
                height = heading
        three = bool(middle and role not in ("색인 제목","색인 안내","차례 제목","차례 요약"))
        line_spacing = spacing
        if three:
            height = min(height,1100 if role=="색인 획수" else 950)
            line_spacing = min(spacing,130)
            if not original_text:
                t = _narrow_entry(t,col_width,height)
        elif role == "차례 항목" and not original_text:
            t = _fit_folio(t, width, height)
        style = _appearance(doc,role,height,line_spacing,width,three=three)
        if spans and source_typography and (profile is None or profile.bold_names):
            metadata.append((j, "_bold", (_bold_ref(doc,style),spans)))
        if "\t" in t:
            metadata.append((j, "_leader", True))
        rows.append(dict(base=begin,alignment="keep",style=style,
                         page_break="start" if j==0 and kind in ("columns","index","reading") else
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
        if middle:
            if middle[0] <= first:
                raise ValueError("첫 단을 확인할 수 없습니다.")
            metadata.append((first,"_three_columns",(middle[0]-first,j-first,last-first)))
        else:
            metadata.append((first,"_columns",(j-first,last-first)))
        if kind in ("columns", "index", "reading") and last == len(groups)-1:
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
        if "_flow" in row:
            vars(doc).setdefault("_flow",[]).append((result[i],row["_flow"],bool(row.get("_leader") or row.get("_list"))))
        block = row.get("_three_columns") or row.get("_columns")
        if block:
            for offset in block[:-1]:
                result[i+offset].set("columnBreak","1")
            vars(doc).setdefault("_spreads",[]).append(
                (result[i],result[i+block[-1]],row.get("_sheet_end",False),len(block)))


def apply_columns(doc):
    """Restore the original column control at the next surviving paragraph."""
    from .publication_structure import apply_flow
    apply_flow(doc)
    blocks = getattr(doc, "_spreads", ())
    firsts = {a for a,b,_,_ in blocks}
    prior = None
    previous_end = None
    for a,b,separate,count in blocks:
        root=a.getparent()
        if previous_end is None or previous_end.getnext() is not a:
            prior = _prior_columns(list(root),root.index(a))
        _columns(a,count,THREE_GAP if count==3 else GAP)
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
