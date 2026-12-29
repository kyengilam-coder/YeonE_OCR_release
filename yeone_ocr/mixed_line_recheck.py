"""Optional local re-recognition of horizontal Korean/Hanja body lines."""
from copy import deepcopy
from difflib import SequenceMatcher
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .schema import IMAGE_KINDS, Region, Paragraph, Column

HANGUL = re.compile(r"[가-힣]")
HANJA = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
PARENS = re.compile(r"[(（]([^()（）]{0,16})[)）]")
MEASURED_LINE = "혼용 정밀 재인식 · 원본 줄 좌표"
PRESERVED_TABLE_LINE = "혼용 정밀 재인식 · 표 판독 유지"
TABLE_KINDS = {"단순표", "복잡한표"}


def grid_boxes(image):
    """Return normalized top/left/bottom/right boxes for scanned grid components."""
    import cv2
    import numpy as np

    gray = image.convert("L")
    gray.thumbnail((920, 1400))
    ink = (np.asarray(gray) < 194).astype("uint8")
    h, w = ink.shape
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 8), np.uint8))
    horizontal = cv2.morphologyEx(horizontal, cv2.MORPH_OPEN, np.ones((1, 29), np.uint8))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((8, 1), np.uint8))
    vertical = cv2.morphologyEx(vertical, cv2.MORPH_OPEN, np.ones((25, 1), np.uint8))
    horizontal = cv2.dilate(horizontal, np.ones((3, 7), np.uint8))
    vertical = cv2.dilate(vertical, np.ones((7, 3), np.uint8))
    solid = cv2.dilate(cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8)), np.ones((3, 1), np.uint8))
    _, _, components, _ = cv2.connectedComponentsWithStats(horizontal | vertical)
    boxes = []
    for x, y, width, height, _ in components[1:]:
        if not (.086*w <= width <= .96*w and .024*h <= height <= .92*h):
            continue
        rows = horizontal[y:y+height, x:x+width]
        cols = vertical[y:y+height, x:x+width]
        if (np.count_nonzero(rows.sum(axis=1) >= min(.35*width, 57)) < 4
                or np.count_nonzero(cols.sum(axis=0) >= min(.35*height, 39)) < 4
                or cv2.connectedComponents(rows & cols)[0] < 4):
            continue
        if height < .05*h:                       # as high as a line of text: only between two printed rules
            across = np.count_nonzero(solid[y:y+height, x:x+width], axis=1) >= .8*width
            if not across.any() or np.ptp(np.flatnonzero(across)) < .5*height:
                continue
        boxes.append([max(0, round(1000*(y-3)/h)), max(0, round(1000*(x-4)/w)),
                      min(1000, round(1000*(y+height+3)/h)), min(1000, round(1000*(x+width+4)/w))])
    return boxes


def _inside(box, areas):
    top, left, bottom, right = box
    return any(a <= (top+bottom)/2 <= c and b <= (left+right)/2 <= d for a,b,c,d in areas)


def _overlaps_table(box, tables):
    top, left, bottom, right = box
    area = (bottom-top)*(right-left)
    return area > 0 and any(
        max(0, min(bottom,c)-max(top,a))*max(0, min(right,d)-max(left,b)) >= .35*area
        for a,b,c,d in tables)


def _same_row(a, b):
    return (min(a[3], b[3])-max(a[1], b[1]) >= .55*min(a[3]-a[1], b[3]-b[1])
            and abs(a[0]+a[2]-b[0]-b[2]) <= 1.03*max(a[2]-a[0], b[2]-b[0])
            and b[2]-b[0] <= 1.7*(a[2]-a[0]))


def _plain(region):
    return " ".join(c["text"] for p in region.get("paragraphs", ()) for c in p.get("columns", ()))


def _source_rows(page):
    import pymupdf

    w, h = page.rect.width, page.rect.height

    def normalized(bounds):
        x0,y0,x1,y1 = bounds
        return [max(0,min(1000,round(value*1000/extent))) for value,extent in
                ((y0,h),(x0,w),(y1,h),(x1,w))]

    raw = page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    for block in raw["blocks"]:
        for line in block.get("lines", ()):
            if line["dir"][0] < .92:
                continue
            chars = [char for span in line["spans"] for char in span["chars"]]
            value = "".join(char["c"] for char in chars)
            box = normalized(line["bbox"])
            if len(HANGUL.findall(value)) < 2 or not (5 <= box[2]-box[0] <= 65 and box[3]-box[1] >= 28):
                continue
            parts = {}
            for i, match in enumerate(PARENS.finditer(value)):
                if not HANJA.search(match[1]):
                    continue
                bounds = pymupdf.Rect()
                for char in chars[match.start(1):match.end(1)]:
                    bounds.include_rect(pymupdf.Rect(char["bbox"]))
                parts[i] = normalized(bounds)
            yield value.strip(), box, parts


def _pixels(box, size, pad):
    top,left,bottom,right = box
    w,h = size
    return [max(0,round(left*w/1000)-pad), max(0,round(top*h/1000)-pad),
            min(w,round(right*w/1000)+pad), min(h,round(bottom*h/1000)+pad)]


def _accept(seed, fresh, score, witnesses, hanja, convert):
    old_ko, new_ko = ("".join(HANGUL.findall(PARENS.sub("", t))) for t in (seed, fresh))
    if (score < .72 or not old_ko or not new_ko or not .86 <= len(new_ko)/len(old_ko) <= 1.19
            or SequenceMatcher(None, old_ko, new_ko, autojunk=False).ratio() < .67):
        return None
    source_groups, new_groups = (list(PARENS.finditer(t)) for t in (seed, fresh))
    if len(source_groups) != len(new_groups) or HANJA.search(PARENS.sub("", seed)):
        return None
    for i in range(len(new_groups)-1, -1, -1):
        original, candidate = source_groups[i][1], new_groups[i]
        if not HANJA.search(original):
            if original and not candidate[1]:
                return None
            continue
        reread, confidence = hanja.get(i, ("", 0))
        alternative = convert("".join(HANJA.findall(reread)))
        reference = "".join(HANJA.findall(original))
        corroborated = (len(alternative) == len(reference) and
                        (alternative == reference or any(alternative and alternative in witness for witness in witnesses)
                         or (len(reference) >= 2 and sum(x != y for x,y in zip(alternative, reference)) == 1)))
        missing_glyphs = (len(reference) < len(original) and 1 < len(alternative) <= len(original)
                          and reference in alternative)
        confirmed = confidence >= .87 and (corroborated or missing_glyphs)
        reread_gloss = confirmed and alternative != original
        if confirmed:
            original = alternative
        fresh = fresh[:candidate.start(1)] + original + fresh[candidate.end(1):]
        if reread_gloss:
            fresh = _match_gloss(fresh, candidate.start(), original)
    if seed.endswith(".") and fresh and fresh[-1] not in ".!?。？！":
        fresh += "."
    return _restore_spacing(fresh, seed)


def _match_gloss(text, parenthesis, characters):
    """Resolve a single similar initial consonant with an adjacent Hanja gloss."""
    from .collate.reading import char_readings

    end = len(text[:parenthesis].rstrip())
    start = end - len(characters)
    word = text[max(0, start):end]
    if start < 0 or len(characters) < 2 or HANGUL.fullmatch(word[:1]) is None:
        return text
    if len(HANGUL.findall(word)) != len(characters):
        return text
    mismatches = [(i, char_readings(c)) for i, c in enumerate(characters) if word[i] not in char_readings(c)]
    if len(mismatches) != 1:
        return text
    index, readings = mismatches[0]
    same_rime = [r for r in readings if HANGUL.fullmatch(r) and (ord(r)-0xac00) % 588 == (ord(word[index])-0xac00) % 588]
    if len(same_rime) == 1:
        position = start + index
        return text[:position] + same_rime[0] + text[position+1:]
    return text


def _restore_spacing(fresh, seed):
    text, reference = ("".join(t.split()) for t in (fresh, seed))
    positions = {}
    for a,b,size in SequenceMatcher(None, reference, text, autojunk=False).get_matching_blocks():
        positions.update((a+i,b+i) for i in range(size))
    spaces = set()
    for value, mapping in ((fresh, None), (seed, positions)):
        i = 0
        for char in value:
            if not char.isspace():
                i += 1
            elif mapping is None:
                spaces.add(i)
            elif i in mapping and mapping.get(i-1) == mapping[i]-1 and text[mapping[i]] not in ",.)，。］」":
                spaces.add(mapping[i])
    return "".join((" " if i and i in spaces else "")+char for i,char in enumerate(text))


def _refine_page(record, page, image, recognize, convert):
    current = deepcopy(record)
    regions = current["merged"]["regions"]
    tables = grid_boxes(image)
    rows = list(_source_rows(page))
    # A compact run of large printed letters can connect like ruled cells.
    # An existing coherent line spanning its width is stronger evidence.
    tables = [table for table in tables if not (table[3]-table[1] < 155 and table[2]-table[0] < 48 and any(
        len(HANGUL.findall(seed)) >= 6 and (box[3]-box[1]) >= 1.65*(table[3]-table[1])
        and box[1] <= table[1] and box[3] >= table[3] and abs(box[0]+box[2]-table[0]-table[2]) <= 16
        for seed,box,_ in rows))]
    for region in regions:
        if region["kind"] in TABLE_KINDS and not _overlaps_table(region["bbox"], tables):
            tables.append(region["bbox"])
    current["_protected_grid_boxes"] = tables
    table_regions = set()
    for index, region in enumerate(regions):
        if region["kind"] in TABLE_KINDS or _overlaps_table(region["bbox"], tables):
            table_regions.add(index)
            if region["kind"] in TABLE_KINDS | {"본문", "설명문", "소주", "기타"}:
                note = region.get("note")
                if not (note or "").startswith(PRESERVED_TABLE_LINE):
                    region["note"] = PRESERVED_TABLE_LINE + ("\n" + note if note else "")
    if recognize is None:
        return current, 0
    protected = tables + [r["bbox"] for r in regions if r["kind"] in IMAGE_KINDS or r["kind"] == "단순표"]
    candidates = []
    if not rows:
        rows = [(_plain(r).strip(),r["bbox"],{}) for r in regions
                if r["kind"] == "본문" and len(HANGUL.findall(_plain(r))) >= 4
                and 5 <= r["bbox"][2]-r["bbox"][0] <= 40
                and sum(len(p.get("columns",())) for p in r.get("paragraphs",())) == 1]
    for seed, box, parts in rows:
        if _inside(box, protected) or _overlaps_table(box, tables):
            continue
        near = [i for i,r in enumerate(regions) if r["kind"] == "본문" and _same_row(box,r["bbox"])]
        if near and not table_regions.intersection(near):
            candidates.append((seed,box,parts,near))
    if not candidates:
        return current, 0
    adopted = {}
    ornaments = []
    consumed = set()
    for start in range(0, len(candidates), 48):
        group = candidates[start:start+48]
        result = recognize("kor", [_pixels(box, image.size, 5) for _,box,_,_ in group])
        patches = [(j,i,_pixels(b,image.size,2)) for j,(_,_,parts,_) in enumerate(group) for i,b in parts.items()
                   if b[0] < b[2] and b[1] < b[3]]
        ornaments_pending = set()
        for j,((seed,box,_,near), answer) in enumerate(zip(group,result,strict=True)):
            t,l,b,r = box
            if (not answer["text"].strip() and len(seed) <= 5 and r-l < 90 and 370 < (l+r)/2 < 630
                    and len(near) >= 2 and .45 <= (b-t)/(r-l) <= 1.5):
                patches.append((j,-1,_pixels(box,image.size,4)))
                ornaments_pending.add(j)
        extra = {}
        for pos in range(0, len(patches), 192):
            batch = patches[pos:pos+192]
            for (j,i,_), answer in zip(batch, recognize("chi_tra", [b for _,_,b in batch]), strict=True):
                extra.setdefault(j,{})[i] = (answer["text"], answer["score"])
        for j,((seed,box,_,near), answer) in enumerate(zip(group,result,strict=True)):
            if consumed.intersection(near):
                continue
            if j in ornaments_pending and not extra.get(j, {}).get(-1, ("",1))[0].strip():
                bound = [max(0,box[0]-5),max(0,box[1]-5),min(1000,box[2]+5),min(1000,box[3]+5)]
                ornaments.append(bound)
                consumed.update(i for i,r in enumerate(regions) if i not in table_regions and r["kind"] == "본문" and
                                r["bbox"][3]-r["bbox"][1] < 90 and _inside(r["bbox"],[bound]))
                continue
            witnesses = [_plain(regions[i]) for i in near]
            fresh = _accept(seed, answer["text"], answer["score"], witnesses, extra.get(j,{}), convert)
            if not fresh:
                continue
            anchor = min(near)
            adopted[anchor] = Region(id=regions[anchor]["id"], kind="본문", bbox=box, reading_direction="가로",
                                     note=MEASURED_LINE, paragraphs=[Paragraph(columns=[Column(col_from_right=1,text=fresh)])]).model_dump()
            consumed.update(near)
    current["merged"]["regions"] = [adopted.get(i,r) for i,r in enumerate(regions) if i not in consumed or i in adopted]
    current["_protected_art_boxes"] = ornaments
    changed_ids = {regions[i]["id"] for i in consumed}
    current["merged"]["uncertain"] = [u for u in current["merged"].get("uncertain",[]) if u.get("region_id") not in changed_ids]
    current["local_grades"] = [g for g in current.get("local_grades",[]) if g.get("region_id") not in changed_ids]
    return current, len(adopted)


def refine_records(records, doc, work, *, engine_root=None, should_stop=None, protected_pages=(), log=print,
                   reread=True):
    """Return transient output records. Existing readings and comparison projects remain authoritative."""
    from contextlib import ExitStack
    from PIL import Image
    from opencc import OpenCC
    from ab_ocr.local_engines import RecognitionSession, inspect_engine
    from ab_ocr.ocr import OCRCancelled, OCRError, _cancelled
    import pymupdf
    from .textlayer import text_state

    available = reread and inspect_engine("rapidocr", engine_root=engine_root, should_stop=should_stop)["available"]
    if reread and not available:
        log("로컬 RapidOCR가 설치되면 본문을 재인식합니다. 이번 출력은 기존 판독으로 표의 글자 위치를 맞춥니다.")
    convert = OpenCC("s2t").convert
    states = work.load_state().get("pages", {})
    output = []
    total = 0
    with ExitStack() as stack, TemporaryDirectory(prefix="mixed-lines-", dir=work.dir, ignore_cleanup_errors=True) as temporary:
        sessions = {}
        path = Path(temporary) / "page.png"

        def recognize(language, boxes):
            if language not in sessions:
                sessions[language] = stack.enter_context(RecognitionSession(
                    "rapidocr", language, engine_root=engine_root, direction="horizontal", should_stop=should_stop))
            return sessions[language].recognize_file(path, regions=boxes).engine_metadata["region_results"]

        for record in records:
            _cancelled(should_stop)
            number = record["pdf_page"]
            if record.get("mode") != "horizontal_zh" or record.get("image_frame") != "full-page":
                output.append(record)
                continue
            can_reread = (available and number not in protected_pages and not record.get("verify")
                          and not record.get("_output_repairs")
                          and "원본 대조 완료(사람)" not in states.get(str(number), {}).get("statuses", ()))
            page = doc[number-1]
            if not page.get_image_info() or text_state(page) == "visible":
                output.append(record)
                continue
            try:
                from ab_ocr.ocr import MAX_PIXELS
                dpi = min(300 if can_reread else 150, int(72*(MAX_PIXELS/(page.rect.width*page.rect.height))**.5))
                pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
                pix.save(path)
                with Image.open(path) as image:
                    try:
                        updated, count = _refine_page(record, page, image, recognize if can_reread else None, convert)
                    except OCRError as exc:
                        if isinstance(exc, OCRCancelled):
                            raise
                        log(f"혼용 정밀 재인식 {number}쪽: 기존 판독으로 표의 글자 위치를 맞춥니다.")
                        updated, count = _refine_page(record, page, image, None, convert)
                output.append(updated)
                total += count
            except OCRCancelled:
                raise
            except (OCRError, OSError, ValueError, KeyError, ImportError) as exc:
                log(f"혼용 정밀 재인식 {number}쪽: 기존 판독 사용 ({type(exc).__name__})")
                output.append(record)
    if reread:
        log(f"혼용 정밀 재인식: 결과물에 {total}줄을 반영했습니다.")
    return output
