"""Local and AI-assisted page matching over an explicitly selected PDF range."""
from __future__ import annotations

from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import re

from . import pdf_reflow as flow, pdf_sheets
from .layout_sampling import map_sections, samples_for, select_profile, example_kind
from .ai_document_edit import PARAGRAPH_LIMIT, CHARACTER_LIMIT, _normalized, script_fold
from .pdf_entries import join_continuation
from .pdfio import parse_pages


@dataclass
class Page:
    numbers: tuple
    selected: tuple
    rows: list
    groups: list
    special: str = ''
    profile: object = None

    def can_fit(self):
        return (len(self.selected) <= PARAGRAPH_LIMIT and
                sum(len(p.text) for p in self.selected) <= CHARACTER_LIMIT)


def _pair(prev, current, doc):
    if prev.special or current.special or prev.profile != current.profile:
        return None
    if (current.numbers[0] != prev.numbers[-1]+1 or
            prev.selected[-1].id+1 != current.selected[0].id or
            prev.selected[-1].section != current.selected[0].section or
            doc.archive.locations[current.selected[0].id-1][1].get("pageBreak") == "1"):
        return None
    groups = join_continuation(prev.groups, current.groups)
    if groups:
        pair = Page(prev.numbers+current.numbers, prev.selected+current.selected,
                    prev.rows+current.rows, groups, profile=prev.profile)
        if pair.can_fit():
            return pair
    return None


def _crossing(doc, original, n, index):
    """Support re-editing a paragraph already joined across a printed page edge.

    Match the two selected pages together, then require a continuous, unique
    text anchor across their seam. A virtual slice exists only during analysis.
    The complete HWPX paragraph is replaced exactly once.
    """
    first, second = original[n-1], original[n]
    one, two = flow.lines(first), flow.lines(second)
    if not one or not two:
        raise ValueError
    rows = one + two
    selected = flow.match(rows, doc.paragraphs, index)
    one = rows[:-len(two)]
    left = "".join(_normalized(r[-1]) for r in one)
    right = "".join(_normalized(r[-1]) for r in two)
    if min(len(left),len(right)) < 20:
        raise ValueError
    raw = "".join(p.text for p in selected)
    text = _normalized(raw)
    query = left + right
    if len(raw)>CHARACTER_LIMIT or len(selected)>PARAGRAPH_LIMIT:
        raise ValueError
    matches = SequenceMatcher(None, query, text, autojunk=False).get_matching_blocks()
    anchor = next((b for b in matches if b.a+3 <= len(left) <= b.a+b.size-3
                   and text.count(query[b.a:b.a+b.size])==1), None)
    if anchor is None:
        raise ValueError
    k = anchor.b+len(left)-anchor.a
    offsets = [i for i,c in enumerate(script_fold(raw)) if c.isalnum()]
    if not 0 < k < len(offsets):
        raise ValueError
    cut = offsets[k]
    if not raw[cut-1].isalnum() or not raw[cut].isalnum():
        raise ValueError
    for i, p in enumerate(selected):
        if 0 < cut < len(p.text):
            a = selected[:i] + (replace(p, text=p.text[:cut]),)
            b = (replace(p, text=p.text[cut:]),) + selected[i+1:]
            left_groups = flow.structure(one, a, page=first)
            right_groups = flow.structure(two, b, page=second)
            if not join_continuation(left_groups, right_groups):
                raise ValueError
            return selected, rows, [(n, left_groups), (n+1, right_groups)]
        cut -= len(p.text)
    raise ValueError


def numbers_for(spec, count):
    if not spec.strip():
        return list(range(1, count+1))
    for token in spec.replace("–","-").split(","):
        if not re.fullmatch(r"\s*\d+\s*(?:-\s*\d+\s*)?", token):
            raise ValueError("PDF 쪽을 186-188 또는 186,188처럼 입력하세요.")
        limits = [int(t) for t in token.split("-")]
        if not 1 <= limits[0] <= limits[-1] <= count:
            raise ValueError(f"PDF 쪽은 1~{count} 범위에서 지정하세요.")
    return list(parse_pages(spec.replace("–","-"), count))


def prepare(doc, original, spec, scope, options, ai, confirm, stop, progress, on_batch, design=None, preflight=False, design_pages=""):
    numbers = numbers_for(spec, len(original))
    examples = numbers_for(design_pages, len(original)) if design_pages.strip() else []
    if examples and (len(examples) > 6 or not set(examples).issubset(numbers)):
        raise ValueError("대표 쪽은 편집 범위 안에서 최대 6쪽까지 지정하세요.")
    multi = len(numbers)>1
    if stop and stop():
        raise InterruptedError("원본 맞춤을 중지했습니다.")
    progress("HWPX 본문을 대조할 색인을 만들고 있습니다.")
    index = flow.BookIndex(doc.paragraphs) if multi else None
    changes, warnings, parts = [], [], set()
    skipped = shift = done = last_id = planned = 0
    pending = None
    explanations = []

    def check():
        if stop and stop():
            raise InterruptedError("원본 맞춤을 중지했습니다.")

    special = map_sections(doc, original, numbers, stop)
    designs = {}
    if design and (preflight or special or examples):
        progress("목차와 본문, 색인의 편집 범위를 대조하고 대표 쪽을 고릅니다.")
        kinds = {}
        samples = samples_for(doc, original, examples or numbers, special, index, check, kinds)
        if examples and set(examples) != set(samples):
            missing = ", ".join(str(n) for n in examples if n not in samples)
            raise ValueError(f"대표 쪽 {missing}의 문단을 대조할 수 없어 전송하지 않았습니다.")
        details = "\n".join(f"PDF {n}쪽 · HWPX {ps[0].id}–{ps[-1].id}번 문단" for n,ps in samples.items())
        if not confirm or not confirm("AI 편집 설계", details):
            raise ValueError("AI 설계를 취소했습니다. 전송하지 않았습니다.")
        check()
        progress("AI가 원본의 읽기 순서와 문단 배치, 글자 크기를 설계하고 있습니다.")
        designs = design(original, samples)
        check()

        # A disputed sample must not determine the style of other pages.
        for n, profile in tuple(designs.items()):
            kind = kinds[n]
            if profile.kind not in (kind, "hold"):
                designs[n] = replace(profile, kind="hold", check="AI와 문단 대조 결과의 지면 종류가 다릅니다.")
        explanations.extend(p.describe() + "\n" for p in designs.values())
        ai = None
    elif multi and ai:
        scope_label = spec.strip() or "전체"
        if not confirm or not confirm(f"PDF {scope_label} ({len(numbers)}쪽)",
                                      "지정한 쪽별 이미지와 대응하는 HWPX 문단 초안 및 역할을 보냅니다."):
            raise ValueError("여러 쪽의 AI 편집을 취소했습니다. 전송하지 않았습니다.")

    def apply(item):
        nonlocal shift, done, planned
        check()
        if item.special:
            plan = pdf_sheets.plan(doc,item.selected,item.special,item.groups,item.profile,**options)
        else:
            plan = flow.layout_plan(doc,item.selected,item.rows,item.groups,profile=item.profile,**options)
        staged, modified, shift = doc.stage([plan], shift)
        staged = tuple(replace(c, source_pages=item.numbers) for c in staged)
        changes.extend(staged)
        parts.update(modified)
        warnings.extend(plan["warnings"])
        done += len(item.numbers)
        if item.profile:
            planned += len(item.numbers)
        if on_batch:
            on_batch(staged)

    processed_through = 0
    for position, n in enumerate(numbers, 1):
        if n <= processed_through:
            continue
        check()
        progress(f"{position}/{len(numbers)} · PDF {n}쪽 본문 대조 중 · 반영 {done}쪽 · 보류 {skipped}쪽")
        page = original[n-1]
        try:
            if n in special:
                kind,matched = special[n]
                rows = []
                groups = pdf_sheets.resolve(kind,page,matched,not options.get("original_text",False))
                segments = [(n,groups)]
            else:
                rows = flow.lines(page)
                try:
                    matched = (flow.match(rows, doc.paragraphs, index) if multi
                               else flow.match(rows, doc.paragraphs))
                except ValueError as original_error:
                    if not (position < len(numbers) and numbers[position]==n+1 and n+1 not in special):
                        raise
                    try:
                        matched, rows, segments = _crossing(doc, original, n, index)
                    except ValueError:
                        raise original_error from None
                else:
                    segments = [(n, flow.structure(rows, matched, page=page))]
                kind = example_kind(segments[0][1])
            if matched[0].id <= last_id:
                raise ValueError("앞에서 확인한 본문과 겹치거나 순서가 다릅니다.")
            if any(doc.archive.locations[p.id-1][1].get(attr) == "1"
                   for p in matched[1:] for attr in ("pageBreak", "columnBreak")):
                raise ValueError("본문 안에 기존 쪽 나눔이 있습니다.")
            item = Page(tuple(number for number, _ in segments), matched, rows, segments[0][1],
                        kind if n in special else "", select_profile(designs,n,kind))
            if item.profile and item.profile.page != n:
                item.profile = replace(item.profile, true_headings=())
            if not item.can_fit():
                raise ValueError("한 쪽의 문단이 너무 많습니다.")
        except ValueError as exc:
            if not multi:
                raise
            warnings.append(f"PDF {n}쪽 · 원문 유지 · {exc}")
            skipped += 1
            continue
        check()
        if ai:
            span = f"{matched[0].id}-{matched[-1].id}"
            if not multi and matched != scope:
                if not confirm or not confirm(span, matched[0].text[:40]):
                    raise ValueError(f"PDF {n}쪽은 HWPX {span}번 문단과 대응합니다. 전송하지 않았습니다.")
            for i,(number, groups) in enumerate(segments):
                progress(f"PDF {number}쪽 · 문단 {span}의 배치와 역할을 AI로 확인합니다.")
                check()
                try:
                    refined, explanation = ai(original[number-1], groups)
                except flow.UnverifiedLayout as exc:
                    warnings.append(f"PDF {number}쪽 · {exc}")
                    explanations.append(f"PDF {number}쪽 · 로컬 배치 적용")
                    continue
                segments[i] = (number, refined)
                if explanation:
                    explanations.append(f"PDF {number}쪽 · {explanation}")
        item.groups = segments[0][1]
        if len(segments)==2:
            following = segments[1][1]
            item.groups = join_continuation(item.groups, following) or item.groups + following
        processed_through = item.numbers[-1]
        last_id = matched[-1].id
        if pending:
            merged = _pair(pending, item, doc)
            if merged:
                pending = merged
                continue
            apply(pending)
        pending = item
    if pending:
        apply(pending)
    if not changes:
        raise ValueError("대응이 확인된 쪽이 없습니다. 원문을 유지했습니다.\n" + "\n".join(warnings[:3]))
    if designs:
        explanations.insert(0, f"AI가 본 대표 쪽 {len(designs)}쪽 · AI 설계 반영 {planned}쪽 · "
                               f"PC에서만 정리 {done-planned}쪽\n")
        if not options.get("source_typography", True):
            explanations.insert(1, "책 설정에서 원본 글자 모양을 꺼서 AI의 글자 크기 제안은 적용하지 않았습니다.\n")
    summary = (f"PDF {done}쪽 분량 · 한글 문단 {sum(len(c.after) for c in changes)}개 · "
               f"원문 유지 {skipped}쪽" + (" · AI 설계" if designs else " · AI 편집" if ai else " · 로컬 처리"))
    return changes, parts, warnings, skipped, "\n".join([summary, *explanations])
