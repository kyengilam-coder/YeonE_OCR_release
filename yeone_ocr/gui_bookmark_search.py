"""Prepare title and reading keys on the index worker. Tk only filters existing rows."""
import contextlib

from .collate import reading, zh
from .collate.sections import normalize_name


def _sounds(text):
    return tuple(frozenset(reading.char_readings(ch)) for ch in reading.syllables(text))


def build_index(rows):
    return [
        tuple(
            (zh.compare_key(normalize_name(name)), _sounds(name))
            for name in dict.fromkeys((row["name"], row["pdf"], *row.get("aliases", ())))
            if name
        )
        for row in rows
    ]


def _contains(text, query):
    if not query:
        return False
    for i in range(len(text) - len(query) + 1):
        if not query[0].isdisjoint(text[i]) and all(
            not query[j].isdisjoint(text[i + j]) for j in range(1, len(query))
        ):
            return True
    return False


def matching(index, raw):
    key = zh.compare_key(normalize_name(raw))
    if not key:
        return range(len(index))
    sounds = _sounds(raw)
    return [
        i for i, names in enumerate(index)
        if any(key in title or _contains(phonetic, sounds) for title, phonetic in names)
    ]


def _cancel(app):
    pending = vars(app).pop("_bookmark_search_job", None)
    if pending is not None:
        app.after_cancel(pending)


def search(app):
    _cancel(app)
    # Keep a selection only if the same row is still visible in the same index.
    if app.ctable.selection():
        app._bookmark_selection = app.ctable.selection()[0]
        app.ctable.selection_remove(*app.ctable.selection())
    if len(app.collate_rows) < 250 or not app.v_find.get().strip():
        refresh(app, filtering=True)
    else:
        app._bookmark_search_job = app.after(140, lambda: refresh(app, filtering=True))


def refresh(app, *, filtering=False):
    from .gui import App

    _cancel(app)
    tree = app.ctable
    state = vars(app)
    rows = app.collate_rows
    selected = state.pop("_bookmark_selection", None)
    if filtering and tree.selection():
        selected = tree.selection()[0]
        tree.selection_remove(*tree.selection())
    if not filtering or state.get("_indexed_rows") is not rows:
        selected = None
        if state.get("_bookmark_ids"):
            tree.delete(*state["_bookmark_ids"])
        ids = []
        app._bookmark_ids = ids
        for k, r in enumerate(rows):
            pages = r.get("pages")
            shown = f"{pages[0]}–{pages[1]}" if pages and pages[0] != pages[1] else r["page"]
            values = (r["no"], r["lv"], "    " * (r["lv"] - 1) + r["name"], r.get("read", ""),
                      r["para"] + 1, r["pdf"], shown, r["how"])
            ids.append(tree.insert("", "end", iid=str(r["no"]), values=values,
                                   tags=("odd",) if k % 2 else ()))
        if state.get("_indexed_rows") is not rows:
            app._bookmark_keys = build_index(rows)
            app._indexed_rows = rows

    visible = [app._bookmark_ids[i] for i in matching(app._bookmark_keys, app.v_find.get().strip())]
    tree.set_children("", *visible)
    if selected in visible:
        tree.selection_set(selected)
        tree.see(selected)
    App._sync_collate_pick(app)
    empty = state.get("_ctable_empty")
    if empty is not None:
        if visible:
            empty.place_forget()
        else:
            empty.configure(text="찾는 구획이 없습니다 — 찾기 칸을 비우면 모두 나옵니다" if rows else
                            "구획 색인 전 — 색인하면 구획마다 한 줄씩 나옵니다(두 번 누르면 대조 편집)")
            empty.place(relx=0.5, rely=0.55, anchor="center")


def index_documents(outbox, pdf, hwpx, src, styles, signature, generation):
    try:
        from .collate import reading as _rd
        from .collate.pdf_outline import HOW_LABELS as _HOW
        from .collate.pdf_outline import fallback_page_bounds, section_page_range
        from .collate.run import index_both
        from .collate.sections import HwpxBook
        from .pdfio import open_pdf
        with open_pdf(pdf) as doc:
            book = HwpxBook(hwpx)
            with contextlib.closing(book.doc):
                anchors, pdf_anchors, matches = index_both(doc, book, src, styles)
                rows = []
                for i, (a, m) in enumerate(zip(anchors, matches)):
                    sec = book.section(anchors, i)
                    texts = [s.strip() for s in book.section_texts(sec) if s.strip()]
                    pages = section_page_range(sec, matches, len(doc)) if m.pdf else None
                    rows.append({"no": i + 1, "lv": a.level, "name": a.name, "content_name": a.content_name,
                                 "aliases": a.aliases, "read": _rd.reading(a.content_name),
                                 "para": a.para, "end": sec.end, "pdf": m.pdf.title if m.pdf else "",
                                 "page": m.pdf.page if m.pdf else "", "pages": pages, "range_verified": pages is not None,
                                 "search_bounds": fallback_page_bounds(matches, i, len(doc)) if pages is None else None,
                                 "snippet_start": " ".join(texts[:2])[:180], "snippet_end": " ".join(texts[-2:])[-180:],
                                 "how": _HOW.get(m.how, m.how) + (f" {m.score:.2f}" if m.how in ("fuzzy", "contains") else "")})
        kinds = {"bookmark": "책갈피", "heading": "제목 스타일", "pdf": "PDF 책갈피로 본문 검색"}
        basis = ", ".join(f"{kinds[k]} {n}" for k in ("bookmark", "heading", "pdf") if (n := sum(1 for a in anchors if a.kind == k)))
        matched = sum(1 for m in matches if m.pdf)
        msg = (f"HWPX 기준 {len(anchors)}개({basis}) · PDF 책갈피 {len(pdf_anchors)}개 · 짝 맞음 {matched}개" if anchors
               else f"구획 기준을 찾지 못했습니다(PDF 책갈피 {len(pdf_anchors)}개). 기준을 'PDF 책갈피 이름으로 HWPX 본문 검색'으로 바꿔 보거나, 한컴에서 제목 스타일·책갈피를 넣으십시오.")
        from .collate import reading as _rd2
        from .collate import zh as _zh
        lines = [f"\n▶ 구획 색인\n   {msg}"]
        if not _zh.available():
            lines.append("   ⚠ 간체·번체 변환 패키지(opencc)가 없어 PDF 책갈피(간체)와 HWPX 제목(번체)이 맞지 않습니다. [메뉴] → [도움말·업데이트] → [패키지 설치·점검] 뒤 프로그램을 다시 시작하십시오.")
        if not _rd2.available():
            lines.append("   ⚠ 독음 변환 패키지(hanja)가 없어 한글 발음으로 찾기가 되지 않습니다. 같은 방법으로 설치하십시오.")
        if pdf_anchors:
            lines.append("   PDF 책갈피 표본: " + " | ".join(f"{p.title}({p.page}쪽)" for p in pdf_anchors[:12]) + (" | …" if len(pdf_anchors) > 12 else ""))
            if anchors and matched == 0:
                lines.append("   HWPX 제목 표본: " + " | ".join(a.name[:20] for a in anchors[:12]))
            paired = {id(m.pdf) for m in matches}
            unmatched = [p for p in pdf_anchors if id(p) not in paired]
            if anchors and 0 < len(unmatched) < len(pdf_anchors):
                lines.append(f"   짝 못 찾은 PDF 책갈피 {len(unmatched)}개(앞 10개): " + " | ".join(p.title for p in unmatched[:10]))
        outbox.put(("log", "\n".join(lines) + "\n"))
        outbox.put(("sections", rows, msg, signature, generation, build_index(rows)))
    except Exception as e:  # noqa: BLE001 - report any indexing failure to Tk
        outbox.put(("sections", [], f"색인 실패: {e}", None, generation))
