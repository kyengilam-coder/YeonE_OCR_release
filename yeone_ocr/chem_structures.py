"""화학구조식을 원본 그림으로 넣기: 구조식 속 원자 기호 줄(OH·HO·CH₂OH·OGlc…)을 본문에서 빼고 `도식` 영역으로 바꾼다.

로컬 OCR은 구조식의 원자 기호를 한 줄씩 본문으로 읽는다(편집용 HWPX에 `0`·`HO`·`OH` 줄이 쌓이고, 원본 배치 HWPX에서는
그림 위에 큰 글자로 겹친다). 문서를 만들 때만 쓰는 출력 기록을 바꾸므로 판독 기록·비교 프로젝트·사람 교정은 그대로다.

1) 줄 판별: 원자 기호·당 약어·숫자·결합 부호로만 된 줄(숫자만 있는 줄은 다른 구조식 줄 곁에 있을 때만).
2) 묶기: 가까운 구조식 줄끼리 묶는다. 사이에 일반 글자 줄(화합물 이름 등)이 끼면 묶지 않는다.
3) 넓히기: 쪽 이미지의 먹 덩어리(결합선·고리)를 따라 넓힌다. 일반 글자 줄의 먹은 넣지 않는다.
4) 다듬기: 그림에 걸친 이름 줄(`aucubin : R=H`)은 그림 경계를 줄여 글자로 남긴다.
모델 호출은 없다. 가로쓰기 전체 쪽 판독(image_frame=full-page)에만 적용한다.
"""
from __future__ import annotations

from copy import deepcopy
from statistics import median
import re

from .schema import IMAGE_KINDS, Region

TEXT_LINE_KINDS = {"본문", "설명문", "소주", "기타"}
_ATOM = r"(?:Glc|glc|Gal|gal|Rha|rha|Ara|ara|Xyl|xyl|Api|Glu|glu|Fru|Me|Et|Ac|Bz|Cl|Br|[CHONSPRXFI]|[oöóòÖÓ])"
_BOND = r"[0-9₀-₉¹²³⁴⁵⁶⁷⁸⁹⁰\-=≡+′'`^·.,:;/\\()\[\]{}_$~|°*αβ]"
CHEM_TOKEN = re.compile(rf"(?:{_ATOM}|{_BOND})+")
STRONG = re.compile(r"[HOÖöóNS]|CH|Glc|glc|Rha|COO")
MAX_LINE_CHARS = 40


def line_text(region: dict) -> str:
    return " ".join(c.get("text", "") for p in region.get("paragraphs", ()) for c in p.get("columns", ()))


def classify(text: str) -> str | None:
    """'strong'(원자 기호 줄) · 'weak'(숫자·부호만, 구조식 곁에서만 인정) · None(일반 글자 줄)."""
    if sum(not c.isspace() for c in text) > MAX_LINE_CHARS:
        return None
    tokens = [t for t in text.split() if any(c.isalnum() for c in t)]   # ':' '·' alone say nothing
    if not tokens:
        return None
    chem = [t for t in tokens if CHEM_TOKEN.fullmatch(t)]
    # A row of structures read in one line mixes atom labels with compound names (rutin, daidzin…):
    # it still belongs to the figure when the labels dominate.
    if len(chem) < max(1, .6 * len(tokens)):
        return None
    if any(STRONG.search(t) for t in chem):
        return "strong"
    return "weak" if len(chem) == len(tokens) else None


PROSE = re.compile(r"[가-힣].*[가-힣]|[㐀-鿿豈-﫿].*[㐀-鿿豈-﫿]|[A-Za-z]{4}")


def is_prose(text: str) -> bool:
    """사람이 읽는 글 줄(본문·화합물 이름): 한글 2자·한자 2자·라틴 낱말 4자 이상. 이런 줄은 그림이 덮지 않는다.
    그 밖의 짧은 줄(`0-ㅡ006`, `“Clc`, `据`)은 그림을 OCR한 찌꺼기일 수 있다."""
    return bool(PROSE.search(text or ""))


def _points(bbox, width, height):
    top, left, bottom, right = bbox
    return [left * width / 1000, top * height / 1000, right * width / 1000, bottom * height / 1000]


def _normalized(box, width, height):
    x0, y0, x1, y1 = box
    clamp = lambda v: max(0, min(1000, round(v)))
    return [clamp(y0 * 1000 / height), clamp(x0 * 1000 / width), clamp(y1 * 1000 / height), clamp(x1 * 1000 / width)]


def _grow(box, pad):
    return [box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad]


def _meets(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _overlap(a, b):
    return _area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def _x_share(line, box):
    return max(0, min(line[2], box[2]) - max(line[0], box[0])) / max(1e-6, line[2] - line[0])


def _between(text_box, a, b):
    """A text line lying between two label lines (and under/over both) separates two structures."""
    upper, lower = (a, b) if a[1] <= b[1] else (b, a)
    span = [min(a[0], b[0]), upper[3], max(a[2], b[2]), lower[1]]
    centre = (text_box[1] + text_box[3]) / 2
    return span[1] <= centre <= span[3] and _x_share(text_box, span) >= .5


def find_clusters(lines, texts, pitch, extents=None):
    """lines: [(index, box_pt, 'strong'|'weak')]; texts: 일반 글자 줄 상자; extents: 줄마다 먹(결합선·고리)을 따라
    넓힌 상자(없으면 줄 상자). 가깝거나 같은 먹 덩어리에 닿은 줄끼리 묶는다. 돌려주는 값: 줄 묶음 목록."""
    reach = 1.6 * pitch
    extents = extents or [box for _, box, _ in lines]
    parent = list(range(len(lines)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (_, a, _) in enumerate(lines):
        for j in range(i + 1, len(lines)):
            b = lines[j][1]
            near = _meets(_grow(a, reach), b) or _meets(_grow(extents[i], .5 * pitch), extents[j])
            if near and not any(_between(t, a, b) for t in texts):
                parent[root(i)] = root(j)
    groups = {}
    for i in range(len(lines)):
        groups.setdefault(root(i), []).append(i)
    clusters = []
    for members in groups.values():
        strong = sum(lines[i][2] == "strong" for i in members)
        if strong >= 2 or (strong == 1 and len(members) >= 3):
            clusters.append([lines[i] for i in members])
    return clusters


def _ink_extent(core, ink, scale, texts, page_box, pitch):
    """Follow bonds and rings from the label box. Ink that belongs to ordinary text lines stays out."""
    import cv2
    import numpy as np

    box = list(core)
    height, width = ink.shape
    for _ in range(4):
        window = [max(0, int((box[0] - 3 * pitch) * scale)), max(0, int((box[1] - 3 * pitch) * scale)),
                  min(width, int((box[2] + 3 * pitch) * scale) + 1), min(height, int((box[3] + 3 * pitch) * scale) + 1)]
        part = ink[window[1]:window[3], window[0]:window[2]]
        if not part.size:
            break
        joined = cv2.dilate(part, np.ones((3, 3), np.uint8), iterations=2)
        count, _, stats, _ = cv2.connectedComponentsWithStats(joined, 8)
        grown = list(box)
        for x, y, w, h, _ in stats[1:count]:
            comp = [(window[0] + x) / scale, (window[1] + y) / scale, (window[0] + x + w) / scale, (window[1] + y + h) / scale]
            if not _meets(comp, _grow(box, .25 * pitch)) or _area(comp) > .5 * _area(page_box):
                continue
            if any(_overlap(comp, t) > .3 * max(1e-6, _area(comp)) for t in texts):
                continue
            grown = _union([grown, comp])
        if grown == box:
            break
        box = grown
    return box


def _trim(box, core, texts):
    """Keep compound names under/over a structure editable: pull the figure edge back off them."""
    centre = (core[1] + core[3]) / 2
    for t in texts:
        if _x_share(t, box) < .5 or not _meets(t, box):
            continue
        if t[1] >= core[3] - 1 and (t[1] + t[3]) / 2 > centre:
            box[3] = min(box[3], t[1] - .5)
        elif t[3] <= core[1] + 1 and (t[1] + t[3]) / 2 < centre:
            box[1] = max(box[1], t[3] + .5)
    return box


def structure_regions(regions, width, height, ink=None, scale=1.0):
    """regions: 출력 기록의 영역 목록(dict). 돌려주는 값: [(쓴 영역 번호 집합, 그림 상자 [t,l,b,r] 0~1000)]."""
    page_box = [0, 0, width, height]
    figures = [_points(r["bbox"], width, height) for r in regions if r.get("kind") in IMAGE_KINDS]
    lines, texts, noise, heights = [], [], [], []
    for index, region in enumerate(regions):
        if region.get("kind") not in TEXT_LINE_KINDS or sum(len(p.get("columns", ())) for p in region.get("paragraphs", ())) != 1:
            continue
        box = _points(region["bbox"], width, height)
        if any(_overlap(box, f) > .5 * max(1e-6, _area(box)) for f in figures):
            continue
        kind = classify(line_text(region))
        if kind:
            lines.append((index, box, kind))
            heights.append(box[3] - box[1])
        elif is_prose(line_text(region)):
            texts.append(box)
        elif line_text(region).strip():
            noise.append((index, box))
    if not lines:
        return []
    pitch = max(4.0, median(heights))
    extents = None
    if ink is not None:
        extents = [_ink_extent(box, ink, scale, texts, page_box, pitch) for _, box, _ in lines]
        extents = [ext if ext[2] - ext[0] <= .95 * width and ext[3] - ext[1] <= .7 * height else box
                   for ext, (_, box, _) in zip(extents, lines)]
    found = []
    for cluster in find_clusters(lines, texts, pitch, extents):
        core = _union([box for _, box, _ in cluster])
        box = _ink_extent(core, ink, scale, texts, page_box, pitch) if ink is not None else _grow(core, .5 * pitch)
        if box[2] - box[0] > .95 * width or box[3] - box[1] > .7 * height:
            box = _grow(core, .5 * pitch)
        box = _trim([max(0, box[0]), max(0, box[1]), min(width, box[2]), min(height, box[3])], core, texts)
        found.append(({i for i, _, _ in cluster}, box))
    merged = []
    for used, box in sorted(found, key=lambda item: (item[1][1], item[1][0])):
        for item in merged:
            if _overlap(item[1], box) > .2 * min(_area(item[1]), _area(box)):
                item[0].update(used)
                item[1] = _union([item[1], box])
                break
        else:
            merged.append([set(used), box])
    # Bits of a drawing the OCR turned into junk (`0-ㅡ006`, `“Clc`, `据`) are part of the picture.
    used_all = set().union(*(item[0] for item in merged)) if merged else set()
    for index, line in noise + [(i, box) for i, box, _ in lines if i not in used_all]:
        for item in merged:
            if _overlap(line, item[1]) >= .6 * max(1e-6, _area(line)):
                item[0].add(index)
                break
    return [(used, _normalized(box, width, height)) for used, box in merged]


def apply_to_record(record, width, height, ink=None, scale=1.0):
    """구조식 줄을 `도식` 영역으로 바꾼 출력 기록(사본)과 구조식 수. 바꿀 것이 없으면 (record, 0)."""
    regions = (record.get("merged") or {}).get("regions") or []
    found = structure_regions(regions, width, height, ink, scale)
    if not found:
        return record, 0
    current = deepcopy(record)
    regions = current["merged"]["regions"]
    first = {min(used): (k, bbox) for k, (used, bbox) in enumerate(found, 1)}
    consumed = set().union(*(used for used, _ in found))
    output = []
    for index, region in enumerate(regions):
        if index in first:
            k, bbox = first[index]
            output.append(Region(id=f"chem-{k}", kind="도식", bbox=bbox, reading_direction="해당없음").model_dump())
        if index not in consumed:
            output.append(region)
    changed = {regions[i]["id"] for i in consumed}
    current["merged"]["regions"] = output
    current["merged"]["uncertain"] = [u for u in current["merged"].get("uncertain", []) if u.get("region_id") not in changed]
    current["local_grades"] = [g for g in current.get("local_grades", []) if g.get("region_id") not in changed]
    current["_chem_structure_boxes"] = [bbox for _, bbox in found]
    return current, len(found)


def structure_output_records(records, doc, *, log=print, dpi=150):
    """문서 만들기용 출력 기록에 구조식 그림 영역을 넣는다. 쪽 이미지는 후보가 있는 쪽만 그린다."""
    import numpy as np
    import pymupdf

    output, total, pages = [], 0, 0
    for record in records:
        regions = (record.get("merged") or {}).get("regions") or []
        from_ai = ((record.get("local_first") or {}).get("ai_page") or {}).get("used")
        if (record.get("mode") != "horizontal_zh" or record.get("image_frame") != "full-page" or from_ai   # its boxes are guesses: page_figures looks at the page
                or not any(region.get("kind") in TEXT_LINE_KINDS and classify(line_text(region)) == "strong"
                           for region in regions)):
            output.append(record)
            continue
        page = doc[record["pdf_page"] - 1]
        width, height = page.rect.width, page.rect.height
        try:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
            ink = (np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width) < 160).astype(np.uint8)
            scale = pix.width / width
        except (RuntimeError, ValueError):
            ink, scale = None, 1.0
        try:
            updated, count = apply_to_record(record, width, height, ink, scale)
        except ImportError:                         # OpenCV missing: label boxes only
            updated, count = apply_to_record(record, width, height)
        output.append(updated)
        total += count
        pages += bool(count)
    if total:
        log(f"화학구조식 {total}개({pages}쪽)를 원본 그림으로 넣었습니다. 구조식 속 원자 기호 줄은 본문에서 뺐습니다"
            f"(판독 기록과 비교·교정 창에는 그대로 있음 · 끄려면 --no-chem-structures).")
    return output
