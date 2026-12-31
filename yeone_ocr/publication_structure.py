"""Typeset the pages whose structure was measured on the page picture (page_structure)."""
from __future__ import annotations

import re

from .ai_document_edit import HP
from .page_entries import LABEL, tidy
from .page_structure import _entry, join_lines, letters
from .publication_styles import LEADERS, STARTS, SUBHEADS

BODY = {"본문", "계속", "작은 본문", "큰 본문", "원문", "번역문", "약성 개요"}


def groups_of(record, selected):
    """[(role, columns, joins, text)] with the text as the document's rules spelled it."""
    notes, texts = [n for n in record["_page_structure"]["groups"] if n[0] != "표"], [p.text.strip() for p in selected if p.text.strip()]
    if len(texts) != len(notes) or any(letters(t) != n[3] for t, n in zip(texts, notes)):
        texts = _cut(texts, [n[3] for n in notes], record)
    return [(role, columns, joins, text) for (role, columns, joins, _count), text in zip(notes, texts)]


def runs_of(doc, indices, record):
    """[(selected paragraphs, record)] of a page: its tables stay where they are, the text between them is typeset."""
    notes, parts = record["_page_structure"]["groups"], [[]]
    for note in notes:
        if note[0] == "표":
            parts.append([])
        else:
            parts[-1].append(note)
    parts = [p for p in parts if p]
    runs = []
    for i in indices:
        if runs and i == runs[-1][-1] + 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    if len(runs) != len(parts):
        raise ValueError("표 앞뒤의 문단 대응을 확인하지 못해 기본 편집을 유지")
    return [(tuple(doc.paragraphs[i] for i in run), {**record, "_page_structure": {**record["_page_structure"], "groups": part}})
            for run, part in zip(runs, parts)]


def _shown(record):
    """[letters] of the page's paragraphs with its doubts shown as one letter each."""
    from .blocks import simplify_marks
    return [letters(simplify_marks("".join(c["text"] for p in r["paragraphs"] for c in p["columns"]))[0])
            for r in (record.get("merged") or {}).get("regions") or () if str(r.get("id", "")).startswith("page-group-") and r.get("kind") != "머리말"]


def _cut(texts, counts, record=None):
    """The same letters in the same order, cut where the page's paragraphs end."""
    if sum(map(letters, texts)) != sum(counts) and record is not None:
        shown = _shown(record)
        if len(shown) == len(counts):
            counts = shown
        if len(texts) == len(counts) and all(abs(letters(t) - n) <= 2 + 0.1 * n for t, n in zip(texts, counts)):
            return texts                                  # a rule of the document changed a letter: the paragraphs are the same
    if sum(map(letters, texts)) != sum(counts):
        raise ValueError("쪽 짜임과 본문 글자 수가 달라 기본 편집을 유지")
    whole = "\n".join(texts)
    out, at = [], 0
    for k, count in enumerate(counts):
        end, seen = at, 0
        while end < len(whole) and seen < count:
            seen += whole[end].isalnum()
            end += 1
        if k == len(counts) - 1:
            end = len(whole)
        else:
            # closing marks belong to the paragraph before, opening ones to the next
            while end < len(whole) and not whole[end].isalnum() and whole[end] not in "\n『「《〈〔［[(（“‘□■◇◆○●◎":
                end += 1
        if 0 < end < len(whole) and whole[end - 1].isdigit() and whole[end].isdigit():
            raise ValueError("문단 경계가 숫자 가운데에 놓여 기본 편집을 유지")      # a page number would take the next entry's digits
        out.append(re.sub(r"\s*\n\s*", "", whole[at:end]).strip())
        at = end
    return out


def rows_of(styles, selected, groups, *, breaks, first, new_kind, edited=False):
    """The paragraphs of one page. ``new_kind``: the page before was of another kind (list, running text)."""
    from .publication import _CITE
    from .pdf_reflow import _bold_ref
    rows = []
    for i, (role, columns, joins, text) in enumerate(groups):
        if role in LEADERS:
            label, ref = _entry(text)
            text = label + "\t" + ref if ref else label
        elif role in SUBHEADS | STARTS:
            text = " ".join(text.split())
        if role not in LEADERS:
            text = re.sub(r"(?<=[.,;:?!])\s+(?=[)）\]」』”’])", "", text)      # (云寒, 非. )
        if role in BODY - {"약성 개요"} and joins and not edited:
            role = "계속"
        name = styles.get(role)
        opens = role in STARTS and (not i or groups[i - 1][0] not in STARTS) or not i and new_kind and not edited
        row = dict(base=selected[0].id, alignment="keep", style=name,
                   page_break="start" if breaks and opens and (i or not first) else "flow",
                   pieces=[dict(id=0, text=text)], _role=role, _flow=columns, _list=role[:2] in ("차례", "색인", "서목"), _joins=bool(joins))
        if role in LEADERS and "\t" in text:
            row["_leader"] = True
        if role in BODY and styles.option("본문", "bold") is not False and (m := _CITE.match(text)):
            row["_bold"] = (_bold_ref(styles.doc, name), [(0, m.end())])
        if role == "약성 개요":
            text = tidy(text)
            row["pieces"][0]["text"] = text
            row["_bold"] = (_bold_ref(styles.doc, name), [m.span() for m in LABEL.finditer(text)])
        rows.append(row)
    return dict(edits=[dict(start=selected[0].id, end=selected[-1].id, rows=rows)])


def join_pages(doc, plans, selected, rows, words=None):
    """The first paragraph of a page goes on from the last one of the page before.

    A page that holds nothing else becomes part of that page's plan: its rows end up empty."""
    if not plans or not rows or not rows[0].get("_joins") or rows[0]["page_break"] != "flow":
        return False
    plan = plans[-1][1]
    edit = plan["edits"][0]
    last = next((r for r in reversed(edit["rows"]) if r.get("_role") != "주석"), edit["rows"][-1])      # above the notes of that page
    if edit["end"] + 1 != selected[0].id or last.get("_role") not in BODY or "_flow" not in last:
        return False
    if any((last["_role"] == role) != (rows[0].get("_role") == role) for role in ("원문", "약성 개요")):
        return False
    if len(rows) < 2:
        if doc.paragraphs[edit["end"] - 1].section != selected[-1].section:
            return False
        edit["end"] = selected[-1].id
    piece = last["pieces"][0]
    piece["text"] = join_lines([piece["text"], rows.pop(0)["pieces"][0]["text"]], words)
    if last["_role"] == "약성 개요" and "_bold" in last:
        piece["text"] = tidy(piece["text"])
        last["_bold"] = (last["_bold"][0], [m.span() for m in LABEL.finditer(piece["text"])])
    return True


def apply_flow(doc):
    """Column controls where the number of columns changes; the text runs on through pages and columns."""
    flow = {id(node): count for node, count, _list in getattr(doc, "_flow", ())}
    lists = {id(node): is_list for node, _count, is_list in getattr(doc, "_flow", ())}
    if not flow:
        return
    from .pdf_sheets import GAP
    from .source_lists import _columns
    for name, root in doc.archive.roots.items():
        if name == doc.header_name:
            continue
        current = 1
        for node in root:
            if node.tag != HP + "p":
                continue
            wanted = flow.get(id(node))
            control = next(node.iter(HP + "colPr"), None)
            if wanted is None:
                if control is not None:
                    current = int(control.get("colCount") or 1)
                    continue
                wanted = 1
            if wanted != current:
                _columns(node, wanted, GAP)
                if wanted > 1 and lists.get(id(node)):       # both columns end together, so what follows stands right below
                    next(node.iter(HP + "colPr")).set("type", "BALANCED_NEWSPAPER")
                current = wanted

