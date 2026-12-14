"""Reflow a freshly built, validated HWPX before publishing the final file.

The writer records page ownership of its XML nodes in memory. We never use an
estimated HWPX page number or a previous export as evidence for a new run.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import re
from statistics import median
from types import SimpleNamespace

from . import pdf_reflow as flow, pdf_sheets
from .ai_document_edit import Document, _normalized, CHARACTER_LIMIT, PARAGRAPH_LIMIT
from .layout_sampling import example_kind
from .reflow_range import numbers_for

PROMPT = ("원본과 비슷하고 한글에서 편집하기 쉬운 문단과 서식을 설계해 주세요. "
          "제목, 본문, 주석의 위계와 단별 읽기 순서, 쪽수 정렬을 확인하세요.")
SHEET = {"columns", "contents", "index", "reading"}


def applicable(args):
    return (getattr(args, "layout", None) in ("flow", "auto")
            and (getattr(args, "preset", None) or "basic") == "basic"
            and not any(getattr(args, key, None) for key in
                        ("template", "structure", "mixed_line_recheck", "no_document_editing", "hwpx_original_text"))
            and getattr(args, "hwpx_source_typography", True)
            and getattr(args, "mode", None) != "vertical")


def validate_request(args):
    if not getattr(args, "hwpx_auto_layout", False) or not applicable(args):
        return "AI 설계는 편집용 기본 HWPX와 원본 글자 모양, 자동 정리를 함께 선택하세요."
    if not getattr(args, "hwpx_layout_ai", None) or not (getattr(args, "hwpx_layout_pages", "") or "").strip():
        return "AI 설계에 사용할 연결과 대표 쪽을 모두 지정하세요."
    if getattr(args, "split", 0) or getattr(args, "pdf_only", False):
        return "AI 설계는 문서 분할을 끄고 HWPX 한 파일로 출력할 때 사용할 수 있습니다."
    try:
        import pymupdf
        with pymupdf.open(args.pdf) as pdf:
            pages = numbers_for(args.hwpx_layout_pages, len(pdf))
            allowed = numbers_for(getattr(args, "pages", "") or "", len(pdf))
        if not 1 <= len(pages) <= 6 or not set(pages).issubset(allowed):
            return "대표 쪽은 출력할 PDF 범위 안에서 최대 6쪽까지 지정하세요."
    except (OSError, ValueError, RuntimeError) as exc:
        return f"AI 설계에 쓸 PDF 범위를 확인하세요. {exc}"
    return None


@dataclass
class Item:
    page: int
    selected: tuple
    kind: str
    groups: list
    rows: list


def _text(region):
    return region.get("title_text") or "".join(
        c["text"] for p in region.get("paragraphs", ()) for c in p.get("columns", ()))


def _ocr_lines(regions, page):
    # Prefer the current reading over sidecars belonging to another work dir.
    rows = []
    for reg in regions:
        if reg.get("reading_direction") not in ("가로", "가로(좌→우)") or reg.get("kind") in ("쪽번호", "머리말", "꼬리말"):
            continue
        text = _text(reg).strip()
        if not text or not _normalized(text) or not reg.get("bbox"):
            continue
        y, x, bottom, right = reg["bbox"]
        if (not 0 <= x < right <= 1000 or not 0 <= y < bottom <= 1000 or bottom-y > 115
                or (y>860 and text.isdigit())):
            continue
        rows.append((x*page.rect.width/1000, y*page.rect.height/1000, right*page.rect.width/1000,
                     (bottom-y)*page.rect.height/1000, text))
    return sorted(rows, key=lambda row: row[1])


def _span(doc, trace, members):
    # Existing headings with bookmarks delimit editable text. Never drop a
    # bookmark, memo, footnote, page break, embedded picture or a native table.
    rows = [doc.paragraphs[i] for i in members]
    while rows and not rows[0].editable:
        rows.pop(0)
    while rows and not rows[-1].editable:
        rows.pop()
    # A bookmarked heading can follow a short running title on the same
    # physical page. Preserve the prefix and classify the body after it.
    for i in range(min(3,len(rows)-1), 0, -1):
        row = rows[i]
        if (not row.editable and trace[row.id-1][1]=="heading"
                and all(len(p.text)<45 and p.text.strip() for p in rows[:i+1])):
            rows = rows[i+1:]
            break
    if not rows or rows[-1].id - rows[0].id + 1 != len(rows):
        raise ValueError("그림·표 또는 구역 경계 유지")
    if len(rows)>PARAGRAPH_LIMIT or sum(len(p.text) for p in rows)>CHARACTER_LIMIT:
        raise ValueError("큰 문단 구간 유지")
    for j, p in enumerate(rows):
        tag = trace[p.id-1]
        if not p.editable or tag[3] or tag[2] in ("각주", "소주", "주석"):
            raise ValueError("기존 주석·책갈피·목록 서식 유지")
        node = doc.archive.locations[p.id-1][1]
        if node.get("columnBreak")=="1" or j and node.get("pageBreak")=="1":
            raise ValueError("기존 단·쪽 나누기 유지")
    return tuple(rows)


def _prose(rows, selected, page):
    """Require text and geometry to agree before changing paragraph boundaries."""
    if len(rows) < 2:
        raise ValueError("대조 가능한 줄 부족")
    raw = _normalized("".join(p.text for p in selected))
    if len(raw) < 16:
        raise ValueError("짧은 표제 또는 단독 문구")
    # Skip a protected leading title or marginal line if absent in the body.
    def touches(row, at_end=False):
        key = _normalized(row[-1])
        edge = key[-16:] if at_end else key[:16]
        window = raw[-36:] if at_end else raw[:36]
        return edge in window or any(edge[j:j+6] in window for j in range(len(edge)-5))

    while rows and not touches(rows[0]) and len(rows[0][-1]) < 40:
        rows = rows[1:]
    while rows and not touches(rows[-1], True) and len(rows[-1][-1]) < 27:
        rows = rows[:-1]
    query = _normalized("".join(r[-1] for r in rows))
    if len(rows)<2 or not .88 <= len(query)/len(raw) <= 1.14:
        raise ValueError("쪽 본문과 OCR 문단 경계 불일치")
    # A different simplified or traditional glyph near the edge is common.
    # A matching interior anchor still has to reach each end of this page.
    def anchored(a, b):
        from difflib import SequenceMatcher
        match = SequenceMatcher(None,a[:22],b[:22],autojunk=False)
        return match.ratio()>=.72 and any(m.size>=5 and abs(m.a-m.b)<=3 for m in match.get_matching_blocks())
    if not (anchored(query, raw) and anchored(query[::-1], raw[::-1])):
        raise ValueError("쪽에 걸친 문단 유지")
    groups = flow.structure(rows, selected, page=page)
    kind = example_kind(groups)
    # Sparse, scattered chemical labels and forms are not prose.
    if kind == "prose":
        if (len(rows)>=6 and (median(len(_normalized(r[-1])) for r in rows) < 7 or
                sum(b[1]-a[1]<a[3]*.35 for a,b in zip(rows, rows[1:])) > len(rows)*.24)):
            raise ValueError("표·도해·짧은 항목의 배치 유지")
        if len(groups)>4 and sum(r in ("제목","서명","소제목") for r,t in groups)>len(groups)*.45:
            raise ValueError("제목·서명 구분 불확실")
        from .reading_prose import repair_fragments
        groups = repair_fragments(groups)
    return kind, groups, rows


def _item(page, record, selected, entries):
    from .reading_columns import reading_groups, _boxes, _split
    from .reading_lists import reading_list_groups
    regions = record["merged"]["regions"]
    raw = " ".join(p.text for p in selected)
    n = record["pdf_page"]
    is_index = len(re.findall(r"[\t⋯…·. ]+\s*\d{1,5}(?!\d)", raw)) >= 4
    paired = len(re.findall(r"[(（]\s*\d{1,5}\s*[)）]", raw)) >= 2
    if paired or is_index:
        for kind in (["contents", "index"] if paired else ["index"]):
            try:
                groups = pdf_sheets.resolve(kind, page, selected, True, record=record)
                return Item(n, selected, kind, groups, [])
            except ValueError:
                continue
    lists = reading_list_groups(regions, selected)
    if lists:
        kind = "index" if any("색인" in role for role, _ in lists) else "contents"
        return Item(n, selected, kind, lists, [])
    if entries and len(re.findall("[平寒溫温涼凉熱热]", raw))>=10:
        try:
            groups = pdf_sheets.resolve("columns", page, selected, False, record=record)
            return Item(n, selected, "columns", groups, [])
        except ValueError:
            pass
    groups = reading_groups(record, selected, page=page)
    if groups:
        return Item(n, selected, "reading", groups, [])
    if _split(_boxes(record, page)):
        raise ValueError("두 단의 읽는 순서 확인 필요")
    if paired and len(re.findall(r"[.·…⋯]{2,}",raw)) >= 3:
        raise ValueError("목차·참조 쪽수 대조 필요")
    if entries and ("『" in raw or "《" in raw):
        from .reading_citations import commentaries
        cells = [(reg["bbox"],_text(reg)) for reg in regions if reg.get("kind") in ("본문","제목")
                 and reg.get("bbox") and _normalized(_text(reg))]
        groups = commentaries(page, selected, cells)
        if groups:
            return Item(n, selected, "commentary", groups, [])
    printed = flow.lines(page, use_sidecar=False)
    error = "단 나누기와 줄 위치를 대조할 수 없음"
    for rows in [_ocr_lines(regions, page), printed]:
        if not rows:
            continue
        try:
            kind, groups, rows = _prose(rows, selected, page)
            if kind=="entries" and not entries:
                raise ValueError("항목 나누기 해제")
            return Item(n, selected, kind, groups, rows)
        except ValueError as exc:
            error = str(exc)
    raise ValueError(error)


def _design(original, items, records, args, stop, client, report):
    from . import subscriptions
    from .ai_layout_plan import propose
    provider = getattr(args, "hwpx_layout_ai", None)
    if not provider:
        return {}
    if not (getattr(args, "hwpx_layout_pages", "") or "").strip():
        raise ValueError("AI 설계에는 대표 쪽을 지정하세요.")
    numbers = numbers_for(args.hwpx_layout_pages, len(original))
    if not 1 <= len(numbers) <= 6:
        raise ValueError("대표 쪽은 최대 6쪽까지 지정하세요.")
    samples = {}
    for n in numbers:
        if n not in items:
            report["ai_notice"] = f"대표 {n}쪽을 대조하지 못해 외부 전송 없이 PC에서 정리했습니다."
            return {}
        merged = records[n]["merged"]
        # An HWPX paragraph can include the next sheet. Prompt numbering
        # and text come only from OCR regions on the confirmed PDF page.
        rows = [SimpleNamespace(id=i, text=_text(r).strip())
                for i,r in enumerate(merged["regions"],1)
                if r.get("kind") in ("본문", "제목", "설명문") and _text(r).strip()]
        if not any(_normalized(p.text) for p in rows) or merged.get("pdf_page", n) != n:
            report["ai_notice"] = f"대표 {n}쪽의 전송 범위가 불확실해 외부 전송 없이 PC에서 정리했습니다."
            return {}
        samples[n] = rows
    if stop():
        raise InterruptedError
    try:
        designs = propose(client if client is not None else subscriptions.client(provider),
                          "offline" if client is not None else subscriptions.model(provider),
                          original, samples, PROMPT, stop)
    except InterruptedError:
        raise
    except Exception as exc:
        report["ai_notice"] = f"AI 설계를 완료하지 못해 PC에서 정리했습니다. ({type(exc).__name__})"
        return {}
    report["ai_pages"] = numbers
    valid = {}
    for n,p in designs.items():
        kind = items[n].kind
        if (kind=="reading" and p.kind in ("columns", "prose")) or (kind=="commentary" and p.kind=="prose"):
            p = replace(p, kind=kind)
        if p.kind != kind:
            report["held"][str(n)] = "AI와 배치 대조 결과가 달라 기존 문단 유지"
            del items[n]
        else:
            valid[n] = p
    return valid


def _typeset(doc, item, profile, args):
    # Punctuation conversion (including book-specific rules) already ran on
    # the original blocks. Do not apply replacement rules a second time.
    if item.kind=="commentary":
        from .reading_citations import plan as citation_plan
        plan = citation_plan(doc,item.selected,item.groups,profile)
    elif item.kind in SHEET:
        plan = pdf_sheets.plan(doc, item.selected, item.kind, item.groups, profile,
                               punctuation=False)
    else:
        plan = flow.layout_plan(doc, item.selected, item.rows, item.groups, profile=profile,
                                punctuation=False)
    before = "".join(p.text for p in item.selected)
    rows = plan["edits"][0]["rows"]
    after = "".join(piece["text"] for row in rows for piece in row["pieces"])
    # A reflow never silently drops text. Contents may recover a printed
    # folio from an independently matched PDF row (validated in resolve).
    if item.kind == "contents":
        from .pdf_contents import contents_key
        # resolve already verifies every ID/title and the row-to-column
        # permutation before planning. Recheck the visible characters here.
        if Counter(contents_key(before, ignore_folios=True)) != Counter(contents_key(after, ignore_folios=True)) and (
                Counter(_normalized(before)) != Counter(_normalized(after))):
            raise ValueError("목차 항목 보존 검사 실패")
    elif Counter(_normalized(before)) != Counter(_normalized(after)):
        raise ValueError("본문 보존 검사 실패")
    if getattr(args, "no_page_breaks", False) or getattr(args, "display", None)=="simple":
        for row in rows:
            row["page_break"] = "keep" if row is rows[0] else "flow"
            row.pop("_sheet_end", None)
    if getattr(args, "no_bold", False):
        for row in rows:
            row.pop("_bold", None)
    if not getattr(args, "no_highlight", False):
        from .reading_marks import preserve_marks
        preserve_marks(doc, item.selected, plan)
    return plan


def _apply(staged, candidate, originals, trace, args, stop, log, client, report):
    import pymupdf
    from .hwpx_output_rules import HwpxOutputRules
    rules = HwpxOutputRules.from_args(args)
    doc = Document(staged)
    if len(trace) != len(doc.paragraphs):
        raise ValueError("작성 문단과 쪽 기록 불일치")
    owners = defaultdict(list)
    for i, tag in enumerate(trace):
        if tag:
            owners[tag[0]].append(i)
    records = {r["pdf_page"]:r for r in originals}
    items = {}
    held = report["held"]
    with pymupdf.open(args.pdf) as original:
        for i,(n,record) in enumerate(records.items(), 1):
            if stop():
                raise InterruptedError
            if i==1 or i%25==0 or i==len(records):
                log(f"한글 자동 정리 · 원본 대조 {i}/{len(records)}쪽")
            try:
                if (record.get("mode")=="vertical" or record.get("_output_repairs")
                        or record.get("source_row_layout")=="measured"):
                    raise ValueError("세로쓰기 또는 직접 교정한 배치 유지")
                if not owners.get(n):
                    raise ValueError("그림·표·빈 쪽 또는 연결 문단 유지")
                selected = _span(doc, trace, owners[n])
                item = _item(original[n-1], record, selected, rules.entry_paragraphs)
                if any(trace[p.id-1][4] for p in selected) and item.kind not in ("contents", "index"):
                    raise ValueError("기존 목록 배치 유지")
                items[n] = item
            except (ValueError, IndexError, TypeError, AttributeError, KeyError) as exc:
                held[str(n)] = str(exc)[:160] if isinstance(exc,ValueError) else "쪽 배치 확인 필요"
        profiles = _design(original, items, records, args, stop, client, report)
    from .reading_prose import book_profiles
    local = book_profiles(doc, items)
    changes, parts, shift = [], set(), 0
    for n,item in sorted(items.items(), key=lambda pair: pair[1].selected[0].id):
        if stop():
            raise InterruptedError
        style = profiles.get(n)
        if style is None:
            peers = [p for p in profiles.values() if p.kind == item.kind]
            if peers:
                style = replace(min(peers,key=lambda p:abs(p.page-n)), true_headings=())
        try:
            plan = _typeset(doc,item,style or local.get(n),args)
        except ValueError as exc:
            held[str(n)] = str(exc)[:160]
            continue
        if item.selected[0].id != owners[n][0] + 1:
            # A preceding protected heading on the same page stays with its body.
            plan["edits"][0]["rows"][0]["page_break"] = "keep"
        staged_changes, modified, shift = doc.stage([plan], shift)
        changes.extend(staged_changes)
        parts.update(modified)
        outputs = staged_changes[0].after
        report["pages"][str(n)] = dict(kind=item.kind, first=outputs[0].id, last=outputs[-1].id,
                                        ai_sample=style.page if style else None)
    if changes:
        doc.finish(changes,parts,candidate)
        report["paragraph_delta"] = shift
        report["page_breaks"] = sum(p.get("pageBreak")=="1"
                                    for key,root in doc.archive.roots.items() if key!=doc.header_name
                                    for p in root if p.tag==flow.HP+"p")


def format_staged(staged, originals, trace, args, verify, *, stop, log, client=None, art=None):
    """Leave the validated first pass intact on any optional formatting failure."""
    from ab_ocr.ocr import OCRCancelled
    report = {"pages":{}, "held":{}, "ai_pages":[]}
    candidate = staged.with_name("reflow-" + staged.name)
    try:
        if getattr(args,"hwpx_publication",False):
            from .publication import apply
            report["art"] = {str(n):text for n,text in (art or {}).items()}
            apply(staged,candidate,originals,trace,args,stop,log,client,report,art or {})
        else:
            _apply(staged, candidate, originals, trace, args, stop, log, client, report)
        if stop():
            raise InterruptedError
        if candidate.is_file():
            verify(candidate)
            if stop():
                raise InterruptedError
            candidate.replace(staged)
    except (InterruptedError, OCRCancelled) as exc:
        raise OCRCancelled("한글 자동 정리 중지") from exc
    except Exception as exc:
        report["pages"].clear()
        for key in ("running","publication","roles","joined","bookmarks","check","figures","figure_checks","repairs","proofed"):
            report.pop(key,None)
        report["paragraph_delta"] = 0
        report.pop("page_breaks", None)
        report["held"] = {str(r["pdf_page"]):"기본 편집본 유지" for r in originals}
        report["fallback"] = type(exc).__name__
        detail = "편집 정교화 결과가 검사를 통과하지 못해 저장을 중단합니다." if getattr(args,"_publication_dir",None) else "자동 정리 검증을 통과하지 못해 기본 편집본을 유지합니다."
        log(f"{detail} {type(exc).__name__} {str(exc)[:150]}")
    if report.get("ai_notice"):
        log(report["ai_notice"])
    total = len(report["pages"])
    designed = sum(v["ai_sample"] is not None for v in report["pages"].values())
    if report.get("repairs"):
        applied = sum(v.startswith("AI 대조") for v in report["repairs"].values())
        log(f"AI 자동 보완 · {applied}쪽 반영 · {len(report['repairs'])-applied}쪽 기존 배치 유지")
    log(f"HWPX 자동 정리 · {total}쪽 반영(AI 설계 {designed}쪽 포함) · 기본 편집 유지 {len(report['held'])}쪽")
    return report


def layout_report(name, report):
    """Offline guide from original page numbers to the final paragraph ordinals."""
    from html import escape

    labels = {"contents":"목차", "columns":"두 단 항목", "index":"색인", "catalog":"두 열 목록",
              "entries":"번호 본문과 주해", "prose":"본문", "commentary":"해설과 출전", "reading":"두 단 본문"}
    labels.update(title="표제지",art="표지·도판",credits="판권·명단",bibliography="서목",
                  volume="권 시작",chapter="장·서문",entries="항목·해설")
    pages, held = report["pages"], report["held"]
    labels.update(appendix="부록", references="참고문헌")
    summary = ""
    if spec := report.get("publication"):
        faces = " / ".join(dict.fromkeys(spec.get("fonts",{}).values()))
        summary = (f"<h2>편집 정교화</h2><p>본문 {escape(faces)} {spec['body']:g}pt · 줄 간격 {spec['line']}% · "
                   f"첫 줄 {spec['indent']}자 들여쓰기<br>장 제목 {spec['chapter']:g}pt · 항목명 {spec['item']:g}pt · "
                   f"책갈피 {report.get('bookmarks',0)}개 · 쪽 사이 문단 연결 {report.get('joined',0)}건</p>")
        repairs = report.get("repairs",{})
        summary += (f"<p>이어하기 {report.get('resumed',0)}쪽 · AI 보완 반영 "
                    f"{sum(v.startswith('AI 대조') for v in repairs.values())}쪽 · "
                    f"원본 그림 {sum(map(len,report.get('figures',{}).values()))}개</p>")
        if report.get('figure_checks'):
            listing = ", ".join(str(int(n)) for n in report['figure_checks'])
            summary += f"<p>그림 경계 확인이 필요한 PDF 쪽 {listing}</p>"
        if report.get("ai_pages"):
            summary += "<p>AI 대표 쪽에서 받은 서식 제안을 책 전체에 적용하고 각 쪽의 원문과 대조했습니다.</p>"
    for key, title in (("check","원본과 대조할 제목·차례"),("proofed","로컬 교정표를 적용한 목차 항목 번호"),("repairs","AI 자동 보완 결과"),("decisions","대표 쪽별 AI 설계"),("art","표지·도판으로 보존한 쪽의 OCR 문구"),
                       ("running","본문에서 분리한 인쇄 쪽수와 쪽머리")):
        if items := report.get(key):
            listing = "".join(f"<tr><td>{int(n)}쪽</td><td style='white-space:pre-wrap'>{escape(items[n])}</td></tr>"
                              for n in sorted(items,key=int))
            summary += f"<details><summary>{title} · {len(items)}쪽</summary><table>{listing}</table></details>"
    rows = []
    for n in sorted(pages, key=int):
        p = pages[n]
        ai = f"AI 대표 {p['ai_sample']}쪽" if p["ai_sample"] is not None else "PC"
        if report.get("repairs",{}).get(n,"").startswith("AI 대조"):
            ai = "AI 보완"
        rows.append(f"<tr><td>{int(n)}</td><td>{labels.get(p['kind'],'기타')}</td>"
                    f"<td>{p['first']}–{p['last']}</td><td>{ai}</td></tr>")
    holds = "".join(f"<tr><td>{int(n)}</td><td>{escape(held[n])}</td></tr>" for n in sorted(held,key=int))
    return f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>한글 자동 정리 결과</title>
<style>
body{{font:16px/1.65 'Malgun Gothic',sans-serif;color:#172641;max-width:880px;margin:36px auto;padding:0 18px}}
h1{{font-size:23px;overflow-wrap:anywhere}}strong{{color:#2344ac}}summary{{font-weight:bold;cursor:pointer}}
details{{margin-top:20px}}table{{width:100%;border-collapse:collapse;margin-top:10px}}
td,th{{text-align:left;padding:6px 12px;border-bottom:1px solid #dbe1ec}}
th{{background:#edf3ff;position:sticky;top:0}}td:first-child{{font-variant-numeric:tabular-nums;width:100px}}
</style><h1>{escape(name)}</h1>
<strong>자동 정리 {len(pages)}쪽 · 기본 편집 유지 {len(held)}쪽</strong>
<p>쪽 번호는 원본 PDF 기준입니다. 문단 번호는 저장한 파일을 연어OCR의 AI 문서 편집에서 열었을 때의 번호입니다.
한글에서 보이는 쪽 번호와 다를 수 있습니다. 그림과 표, 쪽에 걸친 문단 등은 기본 편집 상태로 남을 수 있습니다.
이 보고서는 글자 인식 정확도를 평가하지 않습니다.</p>
<p>{escape(report.get("ai_notice",""))}</p>{summary}
<details {"open" if held else ""}><summary>기본 편집을 유지한 쪽과 이유</summary>
<table><tr><th>PDF 쪽</th><th>이유</th></tr>{holds}</table></details>
<details open><summary>자동 정리를 적용한 쪽</summary>
<table><tr><th>PDF 쪽</th><th>유형</th><th>HWPX 문단</th><th>배치 설계</th></tr>{''.join(rows)}</table></details></html>"""
