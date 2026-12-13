"""Determine editable page spans and choose a bounded set of design samples."""
from .ai_document_edit import CHARACTER_LIMIT, PARAGRAPH_LIMIT
from . import pdf_reflow as flow
from .contents_mapping import contents_ranges
from .index_mapping import index_ranges
from .pdf_parallel import parallel_ranges


def map_sections(doc, original, numbers, stop):
    selected = set(numbers)
    special = {}
    for kind, find in (("contents",contents_ranges), ("index",index_ranges), ("columns",parallel_ranges)):
        if stop and stop():
            raise InterruptedError("구역 분석을 중지했습니다.")
        matches = find(doc, original, numbers) if find is parallel_ranges else find(doc, original)
        for n, rows in matches.items():
            if n not in selected:
                continue
            while rows and not rows[0].editable:
                rows = rows[1:]
            if rows and all(p.editable and p.section==rows[0].section for p in rows):
                special.setdefault(n,(kind,rows))
    return special


def example_kind(groups):
    kinds = {role for role,_ in groups}
    if "약물" in kinds:
        return "entries"
    if "목록" in kinds:
        return "catalog"
    return "prose"


def samples_for(doc, original, numbers, special, index, check, kinds=None):
    """Pick one verified page of each kind first, then fill explicit small ranges."""
    cases = {}
    for number in numbers:
        if number in special:
            kind, span = special[number]
            if len(span)<=PARAGRAPH_LIMIT and sum(len(p.text) for p in span)<=CHARACTER_LIMIT:
                cases.setdefault(kind,[]).append((number,span))
    candidates = [n for n in numbers if n not in special]
    if len(candidates)>60:
        candidates = [candidates[i*(len(candidates)-1)//59] for i in range(60)]
    for n in candidates:
        check()
        try:
            page = original[n-1]
            rows = flow.lines(page)
            selected = flow.match(rows,doc.paragraphs,index) if index else flow.match(rows,doc.paragraphs)
            if len(selected)>PARAGRAPH_LIMIT or sum(len(p.text) for p in selected)>CHARACTER_LIMIT:
                continue
            kind = example_kind(flow.structure(rows,selected,page=page))
        except ValueError:
            continue
        cases.setdefault(kind,[]).append((n,selected))
        if len(numbers)>6 and all(k in cases for k in ("entries","catalog","prose")):
            break
    result = {}
    for entries in cases.values():
        n, span = entries[0]
        result[n] = span
    if len(numbers)<=6:
        for entries in cases.values():
            result.update(entries)
    if not result:
        raise ValueError("원본과 대조할 수 있는 문단이 없습니다. 전송하지 않았습니다.")
    if kinds is not None:
        kinds.update((n, kind) for kind, entries in cases.items() for n, _ in entries if n in result)
    return dict(sorted(result.items()))


def select_profile(designs,n,kind):
    if n in designs:
        profile = designs[n]
        if profile.kind=="hold":
            raise ValueError(f"AI가 수동 확인을 권했습니다. {profile.check}")
        if profile.kind != kind:
            raise ValueError("AI가 판단한 지면 종류가 문단 대조 결과와 달라 보류했습니다.")
        return profile
    return next((p for p in designs.values() if p.kind==kind),None)
