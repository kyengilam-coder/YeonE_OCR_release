"""Recover illustrations from scans using the captions and text already in the book."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipInfo

from lxml import etree

from .ai_document_edit import HP, _normalized
from .automatic_output import _text
from .collate.hwpx_edit import paragraph_text
from .pdf_reflow import _text_width

_CAPTION = "그림 설명"
_MARK = re.compile(r"(?:[圖图]|그림|Fig(?:ure)?\.?)\s*(\d{1,5})(?!\d)", re.I)
_BODY = re.compile(r"[。！？，；：!?;]|[.…·]{3,}")
_SKIP = {"쪽번호", "꼬리말", "머리말"}
# Only compare these glyph variants when the figure number and box also agree.
# The characters in the document are always copied from the source paragraphs.
_VARIANTS = str.maketrans("靑幷沈楡", "青并沉榆")


def _key(text):
    return _normalized(text).translate(_VARIANTS)


@dataclass(frozen=True)
class _Band:
    top: int
    bottom: int
    left: int
    right: int
    labels: tuple
    inscriptions: tuple
    detached: str = field(default="",repr=False)


def _detached(cells, row, left, right):
    """Verify that OCR read a nearby body line between a name and its number."""
    if (len(row)!=2 or (left==33 and right==967) or not _MARK.fullmatch(row[0][-1])
            or _MARK.match(row[1][-1]) or len(_key(row[1][-1]))<2):
        return ""
    i,j = cells.index(row[1]),cells.index(row[0])
    if not 2<=j-i<=4:
        return ""
    gap = cells[i+1:j]
    top,_,bottom,_,_ = row[0]
    if any(y>=bottom or b<=top or (x<right and r>left) or _MARK.search(t)
           for y,x,b,r,t in gap):
        return ""
    return _key("".join(c[-1] for c in cells[i:j]))


def _edges(cells, row, y, x, right, prior):
    """A side plate requires a repeated text margin on the opposite side."""
    if sum(bool(_MARK.match(t)) for *_,t in row)>1:
        return 33,967
    adjacent = [(x1,r1) for y1,x1,b1,r1,_ in cells if y-345<=y1<y+12 and
                165<=r1-x1<=600 and b1-y1<52]
    if x>=520:
        ends = [r for _,r in adjacent if 330<=r<x-8]
        # A single wider line above a marginal illustration bounds it vertically.
        # Only a repeated body margin can establish its horizontal edge.
        edge = max((r for r in ends if sum(abs(r-e)<=15 for e in ends)>=2),default=0)
        if prior and prior.left>edge+16 and y-prior.bottom<500:
            edge = max([edge]+[r for r in ends if abs(prior.left-r)<=15])
        if edge:
            return edge+3,967
    if right<=480:
        starts = [a for a,_ in adjacent if right+8<a<=670]
        edge = min((a for a in starts if sum(abs(a-s)<=15 for s in starts)>=2),default=1000)
        if prior and prior.right<edge-16 and y-prior.bottom<500:
            edge = min([edge]+[a for a in starts if abs(prior.right-a)<=15])
        if edge<1000:
            return 33,edge-3
    return 33,967


def _bands(record):
    """One band can contain several woodcuts with separate labels on the same line."""
    merged = record.get("merged") or {}
    if merged.get("pdf_page") != record.get("pdf_page") or record.get("mode") == "vertical":
        return []
    cells = []
    for region in merged.get("regions", []):
        box = region.get("bbox")
        if region.get("kind") in _SKIP or not box or len(box) != 4:
            continue
        if region.get("table_rows") or region.get("kind") in ("삽화", "그림", "도판", "단순표", "복잡한표"):
            return []
        if not all(isinstance(x,(int,float)) and 0 <= x <= 1000 for x in box):
            continue
        y,x,b,r = map(round, box)
        text = _text(region).strip()
        if y < b and x < r and text:
            cells.append((y,x,b,r,text))
    bands = []
    for y,x,b,r,text in sorted(cells):
        if not _MARK.match(text) or b-y > 54 or any(abs(y-band.bottom)<14 for band in bands):
            continue
        # A figure reference within a sentence, a TOC line or a table is not a caption.
        row = sorted((v for v in cells if abs((v[0]+v[2])-(y+b))<=20 and v[2]-v[0]<55),
                     key=lambda v:v[1])
        left,right = _edges(cells,row,y,x,r,bands[-1] if bands else None)
        row = [v for v in row if v[1]>=left and v[3]<=right]
        if not row or not _MARK.match(row[0][-1]):
            continue
        # A dot separating the number and the name can be a full-width stop.
        if any(_BODY.search(t[m.end():].removeprefix("。") if (m:=_MARK.match(t)) else t)
               for *_,t in row):
            continue
        labels = []
        for _,_,_,_,t in row:
            if _MARK.match(t):
                labels.append(t)
            else:
                # Keep a stray leading digit in a separate name box out of the
                # figure number. The corresponding OCR text is left untouched.
                sep = " " if _MARK.fullmatch(labels[-1]) and t[0].isdigit() else ""
                labels[-1] += sep+t
        if (max(len(t) for t in labels)>40 or min(v[0] for v in row) < 95
                or len(labels)==1 and (row[-1][3]-row[0][1]>695 or not 360<row[0][1]+row[-1][3]<1640)):
            continue
        # OCR labels inside a drawing are often short vertical text islands.
        bottom = min(v[0] for v in row)
        inner = set()
        if len(labels)>1:
            # Paired short names just inside the frames may repeat the captions.
            names = [_normalized(_MARK.sub("",t)) for t in labels]
            for y1,x1,b1,r1,t1 in cells:
                key = _normalized(t1)
                if (0<bottom-b1<=40 and r1-x1<=150 and len(t1)<=7 and
                        len(key)>=2 and any(key[:2] in name for name in names)):
                    inner.add((y1,x1,b1,r1))
            if len(inner)<2:
                inner.clear()
        top = max([25] + [b1 for y1,x1,b1,r1,t1 in cells if y1 < bottom-14 and
                         b1<bottom and b1-y1<=58 and (y1,x1,b1,r1) not in inner and (_MARK.match(t1) or
                         (r1-x1>=112 and (x1<240 or r1>840 or r1-x1>255)
                          and r1>left and x1<right))])
        if bottom-top < 75:
            continue
        small = tuple(_normalized(t) for y1,x1,b1,r1,t in cells if y1>=top+3 and b1<bottom-5
                      and left<=x1<r1<=right and (r1-x1<112 or (y1,x1,b1,r1) in inner)
                      and len(t)<28 and not _BODY.search(t))
        bands.append(_Band(top,bottom,left,right,tuple(labels),small,_detached(cells,row,left,right)))
    return bands


def _match_end(text, start, expected):
    """Match script variants without rewriting any characters or inventing a label."""
    key = _key(expected)
    seen = 0
    for pos in range(start, min(len(text), start+100)):
        if text[pos].isalnum():
            seen += 1
            if seen == len(key):
                if _key(text[start:pos+1]) != key:
                    return None
                end = pos+1
                while end < len(text) and text[end] in "]】）)」』":
                    end += 1
                return end
    return None


def _name_first(lines, before, text, mark, label, mapping):
    """Recover 'name 圖n' and 'name name 圖n 圖m' without reordering text."""
    names = label[_MARK.match(label).end():]
    end = mark.end()
    following = _MARK.match(text,len(text)-len(text[end:].lstrip()))
    if following and following[1] in mapping and mapping[following[1]][0]==mapping[mark[1]][0]:
        second = mapping[following[1]][1]
        if not _match_end(text,following.start(),second):
            names += second[_MARK.match(second).end():]
            end = following.end()
    key = _key(names)
    if len(key)<2:
        return None
    prefix = before
    across = len(_key(prefix))<len(key)
    if across:
        if not lines or lines[-1][0] in (_CAPTION,"그림 속 글자","장제목","권제목","책 제목"):
            return None
        prefix = lines[-1][1]+prefix
    offsets = [i for i,c in enumerate(prefix) if c.isalnum()]
    if len(offsets)<len(key):
        return None
    start = offsets[-len(key)]
    name = prefix[start:]
    if _key(name)!=key or _BODY.search(name) or re.search(r"[.;!?]\s*$",name):
        return None
    if across:
        prior,_ = lines.pop()
        if prefix[:start].strip():
            lines.append((prior,prefix[:start].strip()))
        before = ""
    else:
        before = prefix[:start]
    return before.strip(), name+text[mark.start():end], end


def _inscription(lines, band):
    """Separate only a complete, position-confirmed transcription at the caption edge."""
    label = "".join(band.inscriptions)
    if not lines or not label or len(label)>100:
        return
    for j in range(len(lines)-1, max(-1,len(lines)-17), -1):
        role, text = lines[j]
        if role in (_CAPTION,"그림 속 글자","장제목","권제목","책 제목"):
            return
        joined = "".join(t for _,t in lines[j:])
        key = _normalized(joined)
        if len(key)<len(label):
            continue
        if not key.endswith(label):
            return
        count = len(key)-len(label)
        offsets = [i for i,c in enumerate(text) if c.isalnum()]
        if count>=len(offsets) or count and len(label)<2:
            return
        start = offsets[count]
        prefix = [(role,text[:start].strip())] if text[:start].strip() else []
        inscription = " ".join([text[start:]]+[t for _,t in lines[j+1:]])
        lines[j:] = prefix + [("그림 속 글자",inscription)]
        return


def caption_groups(groups, record):
    """Split out a caption even when the OCR paragraph also contains prose."""
    if not any(_MARK.search(text) for _,text in groups):
        return groups
    bands = _bands(record)
    matches = [(m[1],j,t) for j,band in enumerate(bands) for t in band.labels
               if (m:=_MARK.match(t))]
    counts = Counter(num for num,_,_ in matches)
    counts2 = Counter(m[1] for _,t in groups for m in _MARK.finditer(t))
    mapping = {num:(j,t) for num,j,t in matches if counts[num]==counts2[num]==1}
    if not mapping:
        return groups
    # A caption number and its label can be two OCR boxes, even across a
    # paragraph boundary. Join only a complete prefix confirmed by the label.
    groups = list(groups)
    for i in range(len(groups)-1,0,-1):
        left,part = groups[i-1]
        right,tail = groups[i]
        marks = list(_MARK.finditer(part))
        if not marks or marks[-1][1] not in mapping:
            continue
        mark = marks[-1]
        _,label = mapping[mark[1]]
        if len(part)-mark.start()>=len(label) or _match_end(part,mark.start(),label):
            continue
        end = _match_end(part+tail,mark.start(),label)
        if end is None or end<=len(part):
            continue
        count = end-len(part)
        groups[i-1] = (left,part+tail[:count])
        if tail[count:].strip():
            groups[i] = (right,tail[count:].strip())
        else:
            groups.pop(i)
    result = []
    last = None
    for role,text in groups:
        start = 0
        for match in _MARK.finditer(text):
            if match[1] not in mapping or match.start()<start:
                continue
            j, label = mapping[match[1]]
            end = _match_end(text,match.start(),label)
            before = text[start:match.start()]
            if end is None:
                recovered = _name_first(result,before,text,match,label,mapping)
                if recovered:
                    before,part,end = recovered
                elif (bands[j].detached and not text[match.end():].strip() and
                      _key("".join(t for _,t in result[-4:])+before).endswith(bands[j].detached)):
                    # Keep the separated name and intervening prose exactly in place.
                    before,part,end = before.strip(),match[0],match.end()
                else:
                    continue
            else:
                before = before.strip()
                part = text[match.start():end]
            if before:
                result.append((role,before))
                last = None
            _inscription(result,bands[j])
            if j==last:
                result[-1] = (_CAPTION,result[-1][1]+"　"+part)
            else:
                result.append((_CAPTION,part))
            start = end
            last = j
        tail = text[start:].strip()
        if tail:
            result.append((role if not start else "본문",tail))
            last = None
    # A split footnote opener may have been absorbed into the preceding heading.
    for i in range(len(result)-2,0,-1):
        if (result[i-1][0]==_CAPTION and result[i][1] in ("[","【","(")
                and re.match(r"\d+[]】)]",result[i+1][1])):
            _,opening = result.pop(i)
            result[i] = (result[i][0], opening+result[i][1])
        elif result[i][1].endswith("[") and re.match(r"\d+\]",result[i+1][1]):
            if len(result[i][1])>1:
                result[i] = (result[i][0],result[i][1][:-1].rstrip())
                result[i+1] = (result[i+1][0],"["+result[i+1][1])
    return result


def caption_only(selected, record):
    """On ambiguous pages retain existing paragraph boundaries except at verified labels."""
    if not selected or any(not p.editable or "\t" in p.text for p in selected):
        return None
    groups = [("본문",p.text) for p in selected]
    result = caption_groups(groups,record)
    if not any(role==_CAPTION for role,_ in result):
        return None
    return result


def _box(page, band):
    """Bound the ink above one caption. Require non-text vertical extent."""
    import numpy as np
    import pymupdf
    rect = page.rect
    scale = min(1000/rect.height,1450/rect.width)
    top,bottom = band.top,band.bottom
    clip = pymupdf.Rect(rect.width*band.left/1000,rect.height*top/1000,
                        rect.width*band.right/1000,rect.height*(bottom-2)/1000)
    thumb = page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),clip=clip,
                            colorspace=pymupdf.csGRAY,alpha=False,annots=False)
    ink = np.frombuffer(thumb.samples,dtype=np.uint8).reshape(thumb.height,thumb.stride)<172
    ys = np.flatnonzero(ink.sum(axis=1)>=2)
    if ys.size<35:
        return None
    runs = [r for r in np.split(ys,np.flatnonzero(np.diff(ys)>7)+1) if r.size>=34]
    if not runs or thumb.height-runs[-1][-1]>112:
        return None
    low, high = int(runs[0][0]), int(runs[-1][-1])+1
    if high-low<42:
        return None
    xs = np.flatnonzero(ink[low:high].sum(axis=0)>=3)
    if xs.size<46 or xs[-1]-xs[0]<65:
        return None
    a,z = int(xs[0]),int(xs[-1])+1
    if not .008 < ink[low:high,a:z].mean()<.78:
        return None
    # Leading and trailing clear space around the engraving, never its caption.
    return pymupdf.Rect((thumb.x+a-4)/scale,(thumb.y+low-5)/scale,
                         (thumb.x+z+4)/scale,(thumb.y+high+5)/scale) & clip


def _crop(page, band):
    import pymupdf
    box = _box(page,band)
    if box is None:
        return None
    scale = min(250/72,1900/max(box.width,box.height))
    image = page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),clip=box,
                            colorspace=pymupdf.csRGB,alpha=False,annots=False)
    return tuple(box),image.tobytes("jpeg",jpg_quality=91)


def _art(page, band, cache):
    if cache is None:
        return _crop(page,band)
    folder, source_digest = cache
    key = sha256(repr((source_digest,page.number,band)).encode()).hexdigest()[:40]
    entry = folder/(key+".crop")
    # Cache by source and geometry, verify the crop before using it again.
    try:
        if entry.stat().st_size < 10_000_000:
            with entry.open("rb") as f:
                box,digest = json.loads(f.readline(220))
                data = f.read()
            if (len(box)==4 and 0<=box[0]<box[2]<=page.rect.width and
                    0<=box[1]<box[3]<=page.rect.height and data.startswith(b"\xff\xd8") and
                    sha256(data).hexdigest()==digest):
                return box,data
    except (OSError,ValueError,TypeError,IndexError,KeyError):
        pass
    item = _crop(page,band)
    if item:
        from .state import write_atomic_with
        box,data = item
        try:
            payload = json.dumps([box,sha256(data).hexdigest()]).encode()+b"\n"+data
            write_atomic_with(entry,lambda path:path.write_bytes(payload))
        except OSError:
            pass
    return item


def _attach(doc, manifest, node, width, height, data, seq):
    from hwpx.oxml.objects import _create_picture_element
    item = f"BIN{seq:04d}"
    href = f"BinData/{item}.jpg"
    element = _create_picture_element(item,width,height,align="CENTER",treat_as_char=True)
    picture = etree.fromstring(ElementTree.tostring(element))
    image = etree.Element(HP+"run",charPrIDRef=node[0].get("charPrIDRef","0"))
    image.append(picture)
    etree.SubElement(etree.SubElement(image,HP+"t"),HP+"lineBreak")
    info = ZipInfo(href)
    ns = etree.QName(manifest).namespace
    etree.SubElement(manifest,f"{{{ns}}}item" if ns else "item",
                     {"id":item,"href":href,"media-type":"image/jpeg","isEmbeded":"1"})
    doc.archive.entries[href] = data
    doc.archive.infos.append(info)
    node.insert(0,image)
    return item


def _pending_bands(all_records, report, stop):
    """Only pages selected for this export, including held paragraph boundaries."""
    held = report.get("held",{})
    scope = {**dict.fromkeys(held,{}),**report.get("pages",{})}
    pending = {}
    for k,output in scope.items():
        if stop():
            raise InterruptedError
        record = all_records.get(int(k))
        if (not record or output.get("kind")=="art" or record.get("_output_repairs")
                or record.get("source_row_layout")=="measured" or
                held.get(k) in ("세로쓰기 또는 사용자가 지정한 배치 유지","그림·표 사이의 문단 유지",
                                "주석·개체 또는 구역 유지","기존 표·주석·책갈피 유지",
                                "빈 쪽·그림·표 또는 앞 쪽에 연결한 문단")):
            continue
        if bands:=_bands(record):
            pending[k]=bands
    return pending


def embed_figures(doc, pdf, all_records, report, stop, *, cache=None):
    """Keep an illustration and its editable caption in one native paragraph."""
    import pymupdf

    pending = _pending_bands(all_records,report,stop)
    if not pending:
        return
    # Empty lists identify detected plates without a safe paragraph anchor.
    # Where an image extraction failed, also include its paragraph numbers.
    issues = {k:[] for k in pending}
    report["figure_checks"] = issues
    style = doc.styles.get("출판 "+_CAPTION)
    if style is None:
        return
    path = "Contents/content.hpf"
    package = etree.fromstring(doc.archive.entries[path],etree.XMLParser(resolve_entities=False,no_network=True))
    manifest = package.find("{*}manifest")
    if manifest is None:
        return
    used = {str(child.get("id")).upper() for child in manifest}
    used.update(Path(name).stem.upper() for name in doc.archive.entries)
    nodes = [p for section in doc.archive.roots.values() for p in section if p.tag==HP+"p"]
    max_width = _text_width(doc,doc.paragraphs)
    figures = {}
    seq = 0
    crop_cache = None
    if cache:
        from ab_ocr.ocr import stable_file_sha256
        try:
            folder = Path(cache)/"figures-v1"
            folder.mkdir(parents=True,exist_ok=True)
            crop_cache = (folder,stable_file_sha256(pdf))
        except OSError:
            pass
    with pymupdf.open(pdf) as source:
        for k,output in report.get("pages",{}).items():
            if stop():
                raise InterruptedError
            if k not in pending:
                continue
            n = int(k)
            seen = set()
            for i in range(output["first"]-1,output["last"]):
                node = nodes[i]
                if node.get("styleIDRef") != style.get("id"):
                    continue
                text = paragraph_text(node)
                m = _MARK.search(text)
                band = next((b for b in pending[k]
                             if m and any(_MARK.match(t)[1]==m[1] for t in b.labels)),None)
                if not band or band in seen:
                    continue
                if node.find(".//"+HP+"pic") is not None:
                    seen.add(band)
                    continue
                try:
                    pg = source[n-1]
                    crop = _art(pg,band,crop_cache)
                    if not crop:
                        issues[k].append(i+1)
                        continue
                    box,data = crop
                    w,h = box[2]-box[0],box[3]-box[1]
                    ratio = min(.92*max_width/w,1.12*max_width/pg.rect.width,.90*max_width/h)
                    seq += 1
                    while f"BIN{seq:04d}" in used:
                        seq += 1
                    item = _attach(doc,manifest,node,round(w*ratio),round(h*ratio),data,seq)
                    figures.setdefault(k,[]).append(dict(id=item,paragraph=i+1,box=list(box)))
                    seen.add(band)
                except (ValueError,RuntimeError,OSError,ImportError,IndexError,TypeError):
                    issues[k].append(i+1)
            if len(seen)==len(pending[k]):
                del issues[k]
    if figures:
        doc.archive.entries[path] = etree.tostring(package,encoding="utf-8",xml_declaration=True,standalone=True)
        report["figures"] = figures
    if not issues:
        report.pop("figure_checks",None)
