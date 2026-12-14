"""Section boundaries, running bibliography entries and safe, local AI repair."""
import re
from .automatic_output import Item, _item
from .publication_toc import resolve_toc

APPENDIX = re.compile(r"^[‘'“]?\s*(?:[\[［【〔（(]?\s*(?:附[錄录]?|부록)\s*[一二三四五六七八九十\d甲乙丙丁A-Z]+\s*[\]］】〕）)]|(?:附[錄录]|부록)(?:\s|$|[一二三四五六七八九十\d]))")
SUBTITLE = re.compile(r"^(?:說明|説明|说明|해설|설명|概說|概述|解說)$")
FIG = re.compile(r"^(?:圖|图|그림)\s*\d{1,5}")
REF = re.compile(r"^\s*(\d{1,4})[.．、]\s*(?=\D)")
YEAR = re.compile(r"(?:1[89]|20)\d{2}")
ERRORS = (ValueError, IndexError, TypeError, AttributeError, KeyError, RuntimeError)


def _labels(groups):
    result = []
    appendix = False
    for role, text in groups:
        flat = "".join(text.split())
        if len(flat) <= 55 and APPENDIX.match(flat) and not re.search(r"\(\d+\)$",flat):
            role, appendix = "부록 제목", True
        elif appendix and SUBTITLE.fullmatch(flat):
            role = "부록 소제목"
        elif role in ("장제목", "권제목", "분류", "항목", "부록 제목") and FIG.match(text):
            role = "그림 설명"
        result.append((role,text))
    return result


def _references(groups):
    # Keep a citation as a single editable, hanging paragraph. A year by
    # itself, a numbered list or a table of contents is insufficient.
    starts = [(i,int(m[1])) for i,(_,t) in enumerate(groups) if (m:=REF.match(t))]
    if (len(starts)<3 or sum(bool(YEAR.search(t)) for _,t in groups)<len(starts)*.65
            or any(a+1!=b for (_,a),(_,b) in zip(starts, starts[1:]))):
        return groups
    result = list(groups[:starts[0][0]])
    for i,(start,_) in enumerate(starts):
        end = starts[i+1][0] if i+1<len(starts) else len(groups)
        text = groups[start][1]
        for role,tail in groups[start+1:end]:
            if role not in ("계속","본문","참고문헌") or len(text)+len(tail)>400:
                return groups
            text += (" " if text.endswith((",", ".", ";", ":")) else "") + tail
        text = re.sub(r"^(\d{1,4}[.．、])\s*",r"\1 ",text)
        result.append(("참고문헌",text))
    return result


def _issues(groups):
    if any(r in ("그림 설명","부록 제목","부록 소제목","참고문헌") for r,_ in groups):
        return "참고문헌" if any(r=="참고문헌" for r,_ in groups) else "그림 설명과 제목"
    if any(r in ("장제목","권제목") and (len(t)>35 or t.count(",")>=2) for r,t in groups):
        return "본문과 제목 구분 확인"
    return ""


def _volume_art(selected, record):
    """_select has already excluded every control except our own generated heading bookmarks."""
    from .publication_body import _VOLUME, _NOTE
    from .publication_figures import caption_groups
    if not selected or any("\t" in p.text for p in selected):
        return
    if not any(not p.editable and _VOLUME.search(p.text.strip()) for p in selected):
        return
    rows = []
    for p in selected:
        label = p.text.strip()
        if not p.editable and _VOLUME.search(label):
            role = "권제목"
        elif _NOTE.match(label):
            role = "주석"
        elif not p.editable and len(label)<=24:
            role = "분류"
        else:
            role = "본문"
        rows.append((role,label))
    rows = caption_groups(rows,record)
    if any(role=="그림 설명" for role,_ in rows):
        return rows


def decide(page, selected, record, classified, rules, allow_list, provider, client, stop, log, *, records=None, bodies=None,
           generated_headings=False):
    from .publication import _commentary, _literal, _passages
    from .publication_figures import caption_groups, caption_only
    from .publication_references import bibliography

    warnings = []
    try:
        toc = resolve_toc(page,record,selected,warnings=warnings,all_records=records,bodies=bodies)
    except ERRORS:
        toc = None
    if toc:
        return dict(kind="contents",groups=toc,warnings=warnings)
    reason = ""
    groups = None
    marginal = ""
    try:
        citation = None
        references = None if allow_list else bibliography(record,selected)
        if not references and rules.entry_paragraphs and (not classified or classified[0] in ("entries","prose")):
            citation = _commentary(page,record,selected)
        if references:
            kind, groups = "references",references
        elif citation:
            kind, groups = "commentary",citation
        elif classified:
            kind, groups = classified
        else:
            item = _item(page,record,selected,rules.entry_paragraphs)
            kind, groups = item.kind,item.groups
            with_art = kind=="entries" and any(r=="그림 설명" for r,_ in caption_groups(groups,record))
            if kind!="prose" and not with_art:
                if allow_list and kind not in ("contents","index","bibliography"):
                    raise ValueError("기존 목록 유지")
                return dict(kind=kind,groups=groups,legacy=True,rows=item.rows)
            aliases={"제목":"장제목","소제목":"분류","이어지는 본문":"계속","편자":"저자","난외주":"주석"}
            if with_art:
                aliases.update({"약물":"항목","주해":"주석"})
            groups=[("본문" if r=="약물" and len(t)>25 else aliases.get(r,r),t) for r,t in groups]
        if allow_list and kind not in ("contents","index","bibliography"):
            raise ValueError("기존 목록 유지")
        if not citation:
            groups, marginal = _literal(selected,groups)
        if kind in ("contents","index","bibliography"):
            return dict(kind=kind,groups=groups,marginal=marginal)
        if kind in ("entries","volume"):
            groups=list(_passages(groups))
    except ERRORS as exc:
        reason = str(exc)[:155] if isinstance(exc,ValueError) else "원본 배치 확인 필요"
        if allow_list or "두 단" in reason or "색인" in reason:
            raise
        groups=caption_only(selected,record)
        if not groups and generated_headings:
            groups=_volume_art(selected,record)
        if not groups and any(word in reason for word in ("목록","목차","표·")):
            raise
        kind="prose"
        if groups:
            groups,marginal=_literal(selected,groups)
    if groups:
        groups = _labels(caption_groups(groups,record))
        if kind!="references":
            groups = _references(groups)
    reason = reason or _issues(groups or [])
    repair = ""
    if provider and reason:
        from .publication_repair import request_repair
        if stop():
            raise InterruptedError
        log(f"AI 자동 보완 · PDF {record['pdf_page']}쪽 · {reason}")
        try:
            proposal = request_repair(page,record,selected,reason,provider,stop,client,log)
            if stop():
                raise InterruptedError
            if proposal:
                revised, note = _literal(selected,proposal)
                revised = _references(_labels(caption_groups(revised,record)))
                # Explicit local evidence takes precedence over a missed label.
                for role in ("그림 설명","부록 제목","부록 소제목","참고문헌"):
                    if sum(r==role for r,_ in revised)<sum(r==role for r,_ in groups or []):
                        raise ValueError("확인한 편집 구조가 누락됨")
                groups,marginal = revised,note
                repair="AI 대조 완료" if groups==proposal else "AI 대조 후 서식 적용"
            else:
                repair="대응 확인 불가 · PC 결과 유지"
        except InterruptedError:
            raise
        except Exception as exc:
            if stop():
                raise InterruptedError from exc
            repair=f"AI 제안 보류 · PC 결과 유지 ({type(exc).__name__})"
    if not groups:
        raise ValueError(f"{reason} · {repair}" if repair else reason)
    if any(role=="부록 제목" for role,_ in groups):
        kind="appendix"
    elif any(role=="참고문헌" for role,_ in groups):
        kind="references"
    return dict(kind=kind,groups=groups,marginal=marginal,repair=repair,
                partial=reason if reason and not classified and "경계" in reason else "")


def materialize(decision,doc,sel,styles,args,first,prior_art,breaks,rules):
    from .publication import _row_plan
    from .automatic_output import _typeset
    kind,groups=decision["kind"],decision["groups"]
    if decision.get("legacy"):
        item=Item(0,sel,kind,groups,decision["rows"])
        return _typeset(doc,item,None,args)
    front = kind in ("prose","chapter","title","credits","contents")
    split = breaks and (rules.front_pages or not front or prior_art)
    return _row_plan(styles,sel,groups,split,first,prior_art)
