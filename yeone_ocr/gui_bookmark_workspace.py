"""Bookmark comparison workspace. Indexing and correction stay in the existing app commands."""

import tkinter as tk
from pathlib import Path
from tkinter import ttk

from . import gui_workspace as workspace
from .collate.labels import ANCHOR_SOURCES, MEMO_MODES, POLICIES


def _card(app, parent):
    p = app.px
    card = ttk.Frame(parent, style="Card.TFrame", padding=(p(18), p(16)))
    body = tk.Frame(card, bg=app.colors["PANEL"])
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    return card, body


def _strip(app, body, row, gap=0):
    frame = tk.Frame(body, bg=app.colors["PANEL"])
    frame.grid(row=row, column=0, sticky="ew", pady=(app.px(gap), 0))
    return frame


def _disclosure(app, parent, title, body, *, update=None):
    """Maintain separate compact and detailed choices, including when this tab is hidden."""
    choices = vars(app).setdefault("_disclosures", {})

    def key():
        return (1, app._simple(), title)

    def expanded():
        return choices.get(key(), not app._simple())

    def sync(*_):
        show = expanded()
        button.configure(text=title + ("  ▴" if show else "  ▾"))
        if update:
            update(app, show)
        else:
            (body.grid if show else body.grid_remove)()

    def toggle():
        choices[key()] = not expanded()
        sync()
        if expanded():
            app.after_idle(lambda: app._reveal(body))

    button = app._btn(parent, title, toggle, style="Toggle.TButton", lock=False)
    app.v_detail.trace_add("write", sync)
    sync()
    return button


def build_tab(app, tab):
    app.v_hwpx = tk.StringVar(app, value=app.cfg.get("hwpx", ""))
    app.v_pdf2 = tk.StringVar(app, value=app.cfg.get("collate_pdf", ""))
    app.v_find = tk.StringVar(app)
    app.v_policy = tk.StringVar(app, value=POLICIES.get(app.cfg.get("collate_policy"), POLICIES["sure"]))
    app.v_cmemo = tk.StringVar(app, value=MEMO_MODES.get(app.cfg.get("collate_memo"), MEMO_MODES["none"]))
    app.v_hstyles = tk.StringVar(app, value=app.cfg.get("heading_styles", ""))
    app.v_asrc = tk.StringVar(app, value=ANCHOR_SOURCES.get(app.cfg.get("anchor_source"), ANCHOR_SOURCES["auto"]))
    app.v_cforce = tk.BooleanVar(app, value=False)
    app.v_cstat = tk.StringVar(app)
    app.v_cselection = tk.StringVar(app)
    app.v_csnippet = tk.StringVar(app)
    app.collate_rows = []
    app._collate_generation = 0
    app._collate_index_signature = None
    cols = app._collate_cols = {"tab": tab, "left": ttk.Frame(tab), "right": ttk.Frame(tab)}
    cols["doc"] = _documents(app, tab)
    cols["sections"] = _sections(app, tab)
    cols["run"] = ttk.Frame(tab)
    cols["prog"] = app._build_collate_progress(tab)

    def changed(*_):
        app._invalidate_collate_index()
        if app.v_find.get():
            app.v_find.set("")

    for variable in (app.v_pdf2, app.v_hwpx, app.v_hstyles, app.v_asrc):
        variable.trace_add("write", changed)
    app._input_vars[0]["pdf"].trace_add("write", lambda *_: changed() if not app.v_pdf2.get().strip() else None)
    app.v_cstat.trace_add("write", lambda *_: _sync_documents(app))
    app.v_cselection.trace_add("write", lambda *_: _sync_selection(app))
    app._sync_collate_pick()
    _sync_documents(app)


def _path_entry(app, parent, variable):
    """Keep file names readable and edit the real path on focus, including by keyboard."""
    from .gui import Tip

    name = tk.StringVar(parent)
    entry = ttk.Entry(parent, textvariable=name, width=12, state="readonly")
    tip = Tip(entry, "", app)
    app._lock_entries.append(entry)

    def refresh(*_):
        path = variable.get().strip()
        name.set(Path(path).name if path else "")
        tip.text = path

    def edit(_):
        entry.configure(textvariable=variable)
        entry.state(["!readonly"])
        entry.xview_moveto(1)

    def finish(_):
        entry.configure(textvariable=name)
        entry.state(["readonly"])
        entry.xview_moveto(0)

    variable.trace_add("write", refresh)
    entry.bind("<FocusIn>", edit)
    entry.bind("<FocusOut>", finish)
    entry.bind("<Return>", lambda _: app.focus_set())
    refresh()
    return entry


def _documents(app, tab):
    p, c = app.px, app.colors
    card, body = _card(app, tab)
    band = ttk.Frame(body, style="Welcome.TFrame", padding=(p(16), p(11)))
    band.grid(row=0, column=0, sticky="ew")
    app._lab(
        band,
        "  책갈피 대조",
        "SECTION",
        "NAV_INK",
        "HERO",
        image=workspace.icon(app, "collate", "GLOW"),
        compound="left",
    ).pack(side="left")
    steps = tk.Frame(band, bg=c["HERO"])
    steps.pack(side="right")
    app._bookmark_steps = []
    for i, name in enumerate(("문서 선택", "책갈피 분석", "구획 대조")):
        if i:
            app._lab(steps, "›", "BODY", "NAV_MUTED", "HERO").pack(side="left", padx=p(10))
        label = app._lab(steps, f"0{i + 1}  {name}", "CAP_B", "NAV_MUTED", "HERO")
        label.pack(side="left")
        app._bookmark_steps.append(label)

    pair = _strip(app, body, 1, 10)
    pair.columnconfigure(1, weight=1)
    rows = (
        ("원본 PDF", app.v_pdf2, "PDF 고르기…", app.pick_pdf2, "비우면 일반 OCR에 열린 원본 PDF를 사용합니다."),
        ("교정할 HWPX", app.v_hwpx, "HWPX 고르기…", app.pick_hwpx, "원본은 보존하고 별도 교정본에 저장합니다."),
    )
    for i, (label, var, caption, command, tip) in enumerate(rows):
        gap = (p(6) if i else 0, 0)
        app._lab(pair, label, "BODY_B").grid(row=i, column=0, sticky="w", padx=(0, p(16)), pady=gap)
        entry = _path_entry(app, pair, var)
        entry.grid(row=i, column=1, sticky="ew", pady=gap)
        app._btn(pair, caption, command, tip=tip).grid(row=i, column=2, sticky="ew", padx=(p(8), 0), pady=gap)

    actions = _strip(app, body, 2, 10)
    app.b_cindex = app._btn(
        actions,
        "구획 색인",
        app.do_collate_index,
        style="Ink.TButton",
        tip="HWPX의 책갈피와 제목을 PDF 책갈피에 맞춥니다. AI를 호출하지 않습니다.",
    )
    app.b_cindex.pack(side="left", padx=(0, p(12)))
    options = _strip(app, body, 3, 10)
    options.columnconfigure(1, weight=1)
    app.b_collate_criteria = _disclosure(app, actions, "분석 기준", options)
    app.b_collate_criteria.pack(side="right")
    app.l_collate_source = app._lab(actions, "", "CAP", "MUTED", wrap=True)
    app.l_collate_source.pack(side="left", fill="x", expand=True, padx=(0, p(8)))
    app._lab(options, "구획 기준", "BODY", "MUTED").grid(row=0, column=0, sticky="w", padx=(0, p(16)))
    source = ttk.Combobox(
        options, textvariable=app.v_asrc, values=list(ANCHOR_SOURCES.values()), state="readonly", width=1
    )
    source.grid(row=0, column=1, columnspan=2, sticky="ew")
    app._lab(options, "제목 스타일", "BODY", "MUTED").grid(
        row=1, column=0, sticky="w", padx=(0, p(16)), pady=(p(6), 0)
    )
    styles = ttk.Entry(options, textvariable=app.v_hstyles, width=1)
    styles.grid(row=1, column=1, sticky="ew", pady=(p(6), 0))
    app._lock_entries.extend((source, styles))
    app._btn(options, "스타일 고르기…", app.pick_styles).grid(row=1, column=2, padx=(p(8), 0), pady=(p(6), 0))
    app._lab(
        options,
        "비우면 이름에 ‘제목’이 든 스타일을 씁니다. 여러 개는 큰 단위부터 쉼표로 구분하세요.",
        "CAP",
        "MUTED",
        wrap=True,
    ).grid(row=2, column=1, columnspan=2, sticky="ew", pady=(p(5), 0))
    return card


def _sync_documents(app):
    """Only reflect the effective PDF. Never copy the fallback path into the override."""
    pdf = app.pdf2()
    hwpx = app.v_hwpx.get().strip()
    pair = bool(pdf and hwpx)
    indexed = bool(app.collate_rows)
    stage = 2 if indexed else int(pair)
    for i, label in enumerate(app._bookmark_steps):
        label.configure(fg=app.colors["GLOW" if i == stage else "NAV_MUTED"])
    if not pdf:
        hint = "원본 PDF와 교정할 HWPX를 선택하세요." if not hwpx else "대조할 원본 PDF를 선택하세요."
    elif not app.v_pdf2.get().strip():
        name = Path(pdf).name
        hint = "일반 OCR 원본 사용  ·  " + (name if len(name) <= 45 else "…" + name[-44:])
    elif not hwpx:
        hint = "교정할 HWPX를 선택하세요."
    elif app.anchor_source() != "auto":
        hint = app.v_asrc.get()
    else:
        hint = "두 문서의 책갈피와 제목을 자동으로 연결합니다."
    app.l_collate_source.configure(text=hint)
    status = app.v_cstat.get()
    indexing = status == "색인 중…"
    if status.startswith("문서·구획 기준이 바뀌었습니다"):
        status = ""
    if not status:
        status = "구획 색인을 누르면 대응하는 PDF 쪽과 HWPX 문단을 확인할 수 있습니다."
    app.l_collate_status.configure(text=status)
    for part in app._collate_indexed:
        (part.grid if indexed else part.grid_remove)()
    search = app._bookmark_search
    if indexed and not search.winfo_manager():
        search.pack(side="right")
    elif not indexed:
        search.pack_forget()
    _sync_actions(app, pair and not indexing)
    app._schedule_cards()


def _sync_actions(app, can_index):
    locked = app.running or vars(app).get("_planning")
    state = "normal" if can_index and not locked else "disabled"
    app.b_cindex.configure(state=state)
    if "b_capply" in vars(app):
        app.b_capply.configure(state=state)
        has_book = bool(app.v_hwpx.get().strip())
        app.b_copen.configure(state="normal" if has_book else "disabled")
        app.b_cclean.configure(state="normal" if has_book and not locked else "disabled")


def _sections(app, tab):
    p, c = app.px, app.colors
    card, body = _card(app, tab)
    head = _strip(app, body, 0)
    workspace.heading(app, head, "book", "구획 대조")
    search = tk.Frame(head, bg=c["PANEL"])
    app._lab(search, "한자·독음 찾기", "CAP", "MUTED").pack(side="left", padx=(0, p(8)))
    entry = ttk.Entry(search, textvariable=app.v_find, width=18)
    entry.pack(side="right")
    entry.bind("<Escape>", lambda _: app.v_find.set(""))
    from .gui_bookmark_search import search as filter_sections
    app.v_find.trace_add("write", lambda *_: filter_sections(app))
    app.l_collate_status = app._lab(body, "", "CAP", "MUTED", wrap=True)
    app.l_collate_status.grid(row=1, column=0, sticky="ew", pady=(p(8), 0))
    table = _strip(app, body, 2, 8)
    table.configure(bg=c["LINE"], padx=1, pady=1)
    columns = (
        ("no", "번호", 52),
        ("lv", "단계", 44),
        ("name", "HWPX 책갈피·제목", 188),
        ("read", "독음", 84),
        ("para", "문단", 58),
        ("pdf", "PDF 책갈피", 162),
        ("page", "PDF 쪽", 84),
        ("how", "연결", 98),
    )
    tree = app.ctable = ttk.Treeview(
        table, columns=[k for k, _, _ in columns], show="headings", height=6, selectmode="browse"
    )
    for key, title, size in columns:
        flexible = key in ("name", "pdf", "read")
        tree.heading(key, text=title)
        tree.column(
            key, width=p(size), minwidth=p(min(size, 70)), anchor="w" if flexible else "center", stretch=flexible
        )
    tree.tag_configure("odd", background=c["STRIPE"])
    vertical = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
    horizontal = ttk.Scrollbar(table, orient="horizontal", command=tree.xview)

    def adjust(a, b):
        horizontal.set(a, b)
        if float(a) <= 0 and float(b) >= 1:
            horizontal.grid_remove()
        else:
            horizontal.grid()

    tree.configure(yscrollcommand=vertical.set, xscrollcommand=adjust)
    table.columnconfigure(0, weight=1)
    table.rowconfigure(0, weight=1)
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    tree.grid(row=0, column=0, sticky="nsew")
    app._ctable_empty = app._lab(tree, "", "CAP", "MUTED", "FIELD")
    app.l_cselection = app._lab(body, "", "BODY_B", wrap=True, textvariable=app.v_cselection)
    app.l_cselection.grid(row=3, column=0, sticky="ew", pady=(p(8), 0))
    app.l_csnippet = app._lab(body, "", "CAP", "MUTED", wrap=True, textvariable=app.v_csnippet)
    app.l_csnippet.grid(row=4, column=0, sticky="ew", pady=(p(4), 0))
    actions = _strip(app, body, 5, 10)
    edit = app._btn(
        actions,
        "나란히 대조·편집",
        app.open_collate_editor,
        style="Ink.TButton",
        lock=False,
        tip="PDF와 교정문을 나란히 놓고 편집합니다. 변경 내용을 확인한 뒤 기존 교정본에 저장합니다.",
    )
    edit.pack(side="left")
    app.b_cdetails = _disclosure(app, actions, "구획 상세", app.l_csnippet, update=_set_details)
    app.b_cdetails.pack(side="left", padx=p(10))
    fix = app._btn(
        actions,
        "선택 구획 교정",
        lambda: app.do_collate(apply=True),
        tip="선택 구획을 대조해 교정본에 저장합니다. 다시 누르면 재실행합니다.",
    )
    fix.pack(side="right")
    check = app._btn(
        actions,
        "대조만 실행",
        lambda: app.do_collate(apply=False),
        tip="교정본을 바꾸지 않고 대조 보고를 만듭니다. 판독과 자형 확인에 AI 호출 비용이 들 수 있습니다.",
    )
    check.pack(side="right", padx=(0, p(6)))
    app._cedit_btns = [edit]
    app._cview_btns = []
    app._csec_btns = (check, fix)
    app._collate_indexed = (table, app.l_cselection, actions)
    tree.bind("<<TreeviewSelect>>", lambda _: app._sync_collate_pick())
    tree.bind("<Double-1>", lambda e: edit.invoke() if tree.identify_row(e.y) else None)
    tree.bind("<Return>", lambda _: edit.invoke())
    app._bookmark_search = search
    return card


def _set_details(app, expanded):
    app._bookmark_details = expanded
    tree = app.ctable
    tree.configure(displaycolumns="#all" if expanded else ("no", "name", "pdf", "page", "how"))
    # Treeview retains the widths stretched by the previous, shorter column list.
    # Let Tk redistribute the available space so the PDF range stays in view.
    for key, width in (("name", 160), ("pdf", 135), ("read", 80)):
        tree.column(key, width=app.px(width))
    tree.xview_moveto(0)
    _sync_selection(app)


def _sync_selection(app):
    if app._bookmark_details and app.ctable.selection():
        app.l_csnippet.grid()
    else:
        app.l_csnippet.grid_remove()
    _sync_actions(app, bool(app.pdf2() and app.v_hwpx.get().strip() and app.v_cstat.get() != "색인 중…"))


def _open_options(app):
    app.select_tab(3)
    app._set_pick("collate")
    if not app.v_collate_set.get():
        app.toggle_collate_settings()
    app.after_idle(lambda: app._reveal(app._set_sections["collate"]["card"]))


def build_run(app, parent):
    p = app.px
    card, body = _card(app, parent)
    head = _strip(app, body, 0)
    workspace.heading(app, head, "auto", "교정 실행")
    app._btn(head, "교정 설정  ›", lambda: _open_options(app), style="Link.TButton", lock=False).pack(side="right")
    app.l_crun_summary = app._lab(body, "", "BODY_B", wrap=True)
    app.l_crun_summary.grid(row=1, column=0, sticky="ew", pady=(p(8), 0))
    app.l_crun_opts = app._lab(body, "", "CAP", "MUTED", wrap=True)
    app.l_crun_opts.grid(row=2, column=0, sticky="ew", pady=(p(3), 0))
    app.b_capply = app._btn(
        body,
        "▶  HWPX 전체 교정",
        app.do_collate_all,
        style="Seal.TButton",
        tip="모든 구획을 차례로 대조해 교정본 한 권에 반영하고 요약을 만듭니다. 구획 색인은 자동으로 진행합니다.",
    )
    app.b_capply.grid(row=3, column=0, sticky="ew", pady=(p(12), 0))
    app.b_stop2 = app._btn(
        body,
        "■  중지",
        app.do_stop,
        state="disabled",
        lock=False,
        style="Stop.TButton",
        tip="진행 중인 구획까지 마치고 멈춥니다. 고친 내용은 교정본에 남습니다.",
    )
    app.b_stop2.grid(row=4, column=0, sticky="ew", pady=(p(6), 0))
    app.b_stop2.grid_remove()
    app.t_crun_status = app._rich_line(body)  # _sync_collate_progress reserves row 5
    app._lab(body, "대조와 교정 중 AI 판독 비용이 들 수 있습니다.", "CAP", "MUTED", wrap=True).grid(
        row=6, column=0, sticky="ew", pady=(p(8), 0)
    )
    tk.Frame(body, bg=app.colors["LINE"], height=max(1, p(1))).grid(
        row=7, column=0, sticky="ew", pady=(p(15), p(11))
    )
    results = _strip(app, body, 8)
    workspace.heading(app, results, "result", "결과·검수")
    opens = _strip(app, body, 9, 10)
    opens.columnconfigure((0, 1), weight=1, uniform="results")
    whole = app.b_copen = app._btn(
        opens,
        "전체 교정본 열기",
        app.open_collated,
        lock=False,
        padding=(p(6), p(4)),
        tip="고친 HWPX를 엽니다. 교정 중에는 읽기용 사본을 엽니다.",
    )
    whole.grid(row=0, column=0, sticky="ew", padx=(0, p(3)))
    report = app._btn(
        opens,
        "이 구획 결과 보기",
        app.open_collate_report,
        lock=False,
        padding=(p(6), p(4)),
        tip="선택한 구획의 원래 글자, 누락·삽입 제안과 근거를 확인합니다.",
    )
    report.grid(row=0, column=1, sticky="ew", padx=(p(3), 0))
    more = _strip(app, body, 10, 6)
    more.columnconfigure(0, weight=1)
    app.b_collate_tools = _disclosure(app, results, "관리 도구", more)
    app.b_collate_tools.pack(side="right")
    section = app._btn(
        more,
        "한글에서 이 구획 보기 (사본)",
        app.open_collate_hwpx_section,
        lock=False,
        tip="선택한 제목에 커서를 맞춘 별도 사본을 엽니다.",
    )
    section.grid(row=0, column=0, sticky="ew")
    app.b_cclean = app._btn(
        more,
        "기존 앱 메모 정리",
        app.clean_collate_memos,
        tip="백업을 남기고 연어OCR이 만든 메모만 정리합니다. 본문, 색상, 직접 단 메모를 보존합니다.",
    )
    app.b_cclean.grid(row=1, column=0, sticky="ew", pady=(p(6), 0))
    app._lab(body, "원본을 보존하고 교정본에 변경을 누적합니다.", "CAP", "MUTED", wrap=True).grid(
        row=11, column=0, sticky="ew", pady=(p(9), 0)
    )
    app._cview_btns.extend((report, section))
    app._sync_collate_pick()
    return card


def build_progress(app, parent):
    p = app.px
    card, body = _card(app, parent)
    head = _strip(app, body, 0)
    workspace.heading(app, head, "flow", "작업 현황")
    app.l_cpill = ttk.Label(head, text="준비됨", style="Pillidle.TLabel")
    app.l_cpill.pack(side="left", padx=(p(10), 0))
    app.l_cpct = app._lab(head, "전체 0%", "BODY_B")
    app.l_cpct.pack(side="right", padx=(p(10), 0))
    app.progress2 = ttk.Progressbar(
        head, style="Panel.Bar.Horizontal.TProgressbar", mode="determinate", maximum=1000, value=0
    )
    app.progress2.pack(side="left", fill="x", expand=True, padx=(p(12), 0))
    stats = _strip(app, body, 1, 8)
    app.l_cline = app._lab(stats, "", "BODY_B")
    app.l_cline.pack(side="left")
    app.l_ctime = app._lab(stats, "", "CAP", "MUTED", wrap=True)
    app.l_ctime.configure(anchor="e", justify="right")
    app.l_ctime.pack(side="left", fill="x", expand=True, padx=(p(8), 0))
    return card
