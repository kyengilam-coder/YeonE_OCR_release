"""Document workspace widgets. No file access or OCR tasks in paint handlers."""

import tkinter as tk
from tkinter import ttk

from . import gui_art as art

# Line icons use the same 16-unit grid as the native toolbar assets.
_PATHS = {
    "read": [
        [(5, 2), (2, 2), (2, 5)],
        [(11, 2), (14, 2), (14, 5)],
        [(2, 11), (2, 14), (5, 14)],
        [(11, 14), (14, 14), (14, 11)],
        [(5, 5), (11, 5)],
        [(1, 8), (15, 8)],
        [(5, 11), (9, 11)],
    ],
    "image": [
        [(2, 2), (14, 2), (14, 14), (2, 14), (2, 2)],
        [(2, 11), (6, 7), (9, 10), (11, 8), (14, 11)],
        [(10, 5), (11, 5)],
    ],
    "collate": [[(3, 14), (3, 2), (13, 2), (13, 14), (8, 10.5), (3, 14)], [(6, 5.8), (10, 5.8)]],
    "docs": [
        [(3, 1.5), (9, 1.5), (13, 5.5), (13, 14.5), (3, 14.5), (3, 1.5)],
        [(9, 1.5), (9, 5.5), (13, 5.5)],
        [(6, 8.5), (10, 8.5)],
        [(6, 11.5), (9, 11.5)],
    ],
    "book": [
        [
            (8, 4),
            (5, 2.5),
            (1, 2.5),
            (1, 12),
            (5, 12),
            (8, 13.5),
            (11, 12),
            (15, 12),
            (15, 2.5),
            (11, 2.5),
            (8, 4),
            (8, 13.5),
        ]
    ],
    "auto": [[(2, 2), (10, 2)], [(2, 6), (7, 6)], [(2, 10), (5, 10)], [(7, 11), (10, 14), (15, 7)]],
    "ai": [
        [(6.5, 3), (8.2, 7.3), (12.5, 9), (8.2, 10.7), (6.5, 15), (4.8, 10.7), (0.5, 9), (4.8, 7.3), (6.5, 3)],
        [(12.5, 1), (12.5, 5)],
        [(10.5, 3), (14.5, 3)],
    ],
    "flow": [[(1, 9), (4, 9), (6, 3), (9, 13), (11, 7), (13, 9), (15, 9)]],
    "result": [[(8, 1), (8, 10)], [(4, 6), (8, 10), (12, 6)], [(2, 10), (2, 14), (14, 14), (14, 10)]],
}


def icon(app, name, color="SEAL", size=18):
    px = app.px(size)
    key = f"workspace_{name}_{color}_{px}"
    if key not in app._img:
        data = art._icon(px, app.colors[color], 1.35, _PATHS[name])
        app._img[key] = tk.PhotoImage(master=app, data=data)
    return app._img[key]


def navigation(app, name):
    return (
        icon(app, name, "NAV_MUTED", 16),
        "disabled",
        icon(app, name, "BAND", 16),
        "selected",
        icon(app, name, "GLOW", 16),
    )


def heading(app, parent, symbol, text):
    label = app._lab(parent, "  " + text, "SECTION", image=icon(app, symbol), compound="left")
    label.pack(side="left")
    return label


def build_welcome(app, parent):
    """Use the regular command/lock lifecycle for every quick action."""
    from .gui_scan_art import scan_art

    c, p = app.colors, app.px
    home = ttk.Frame(parent)
    hero = ttk.Frame(home, style="Welcome.TFrame", padding=(p(32), p(14), p(16), p(14)))
    hero.pack(fill="x")
    body = tk.Frame(hero, bg=c["HERO"], height=p(224), width=1)
    body.pack(fill="x")
    visual = tk.Label(body, bd=0, bg=c["HERO"], highlightthickness=0)
    visual.place(relx=1, rely=0.5, anchor="e")

    def render(event):
        # Keep the illustration out of the text even at the minimum width.
        if event.width < p(608):
            visual.place_forget()
        else:
            if "hero" not in app._img:
                app._img["hero"] = tk.PhotoImage(master=app, data=scan_art(p(224)))
                visual.configure(image=app._img["hero"])
            visual.place(relx=1, rely=0.5, anchor="e", width=min(event.width - p(374), p(336)))

    body.bind("<Configure>", render)
    intro = tk.Frame(body, bg=c["HERO"])
    intro.place(x=0, rely=0.5, anchor="w")
    app._lab(
        intro, "  PDF   /   문서 인식", "CAP_B", "GLOW", "HERO", image=icon(app, "read", "GLOW"), compound="left"
    ).pack(anchor="w")
    app._lab(intro, "스캔한 책을 편집 가능한 문서로", "TITLE", "NAV_INK", "HERO").pack(anchor="w", pady=(p(10), p(6)))
    app._lab(intro, "한자와 한글을 판독해 HWPX와 검색 가능한 PDF를 만듭니다.", "BODY", "NAV_MUTED", "HERO").pack(
        anchor="w"
    )
    action = tk.Frame(intro, bg=c["HERO"])
    action.pack(anchor="w", pady=(p(24), 0))
    app.b_welcome_pdf = app._btn(
        action, "  PDF 열기", app.choose_pdf, style="Welcome.TButton", image=icon(app, "docs", "NAV"), compound="left"
    )
    app.b_welcome_pdf.pack(side="left")
    app._lab(action, "Ctrl + O", "CAP", "NAV_MUTED", "HERO").pack(side="left", padx=p(14))

    app.b_quick_close = app._btn(action, "접기  ↑", lambda: quick_start(app), style="Nav.TButton")
    tiles = tk.Frame(home, bg=c["BG"])
    tiles.pack(fill="x", pady=(p(14), 0))
    app.workspace_shortcuts = []
    choices = [
        ("image", "이미지 OCR", "여러 장 묶기 · 캡처 붙여넣기", lambda: app._tab_buttons[2].invoke()),
        ("collate", "책갈피 OCR", "책갈피 단위로 대조하고 교정", lambda: app._tab_buttons[1].invoke()),
        ("ai", "AI 문서 편집", "원본과 비교하며 HWPX 편집", lambda: app.b_ai_editor.invoke()),
    ]
    for i, (name, label, hint, command) in enumerate(choices):
        tiles.columnconfigure(i, weight=1, uniform="quick")
        item = ttk.Frame(tiles, style="Card.TFrame", padding=p(14), cursor="hand2")
        item.grid(row=0, column=i, sticky="nsew", padx=(p(12) if i else 0, 0))
        title = tk.Frame(item, bg=c["PANEL"])
        title.pack(fill="x")
        button = app._btn(
            title,
            "  " + label,
            command,
            style="Toggle.TButton",
            image=icon(app, name, ("BLUE", "SEAL", "VIOLET")[i], 20),
            compound="left",
        )
        button.pack(side="left")
        app.workspace_shortcuts.append(button)
        arrow = app._lab(title, "›", "NUM", "MUTED")
        arrow.pack(side="right")
        caption = app._lab(item, hint, "CAP", "MUTED", wrap=True)
        caption.pack(fill="x", padx=p(4), pady=(p(5), 0))
        for part in (item, title, arrow, caption):
            part.bind("<Button-1>", lambda e, b=button: b.invoke())
        item.bind("<Enter>", lambda e, b=button: b.state(["active"]))
        item.bind("<Leave>", lambda e, b=button: b.state(["!active"]))
    return home


def quick_start(app):
    """Toggle shortcuts above the current book without clearing or reloading it."""
    if app.running or vars(app).get("_planning"):
        return "break"
    if app._selected_tab != 0:
        app.select_tab(0)
    app._quick_start = not app._quick_start and (bool(app.pdf()) or not app._simple())
    app._sync_book_card(0)
    app._canvas.yview_moveto(0)
    return "break"


def show_source(app, widgets, collapsed, welcome):
    role = "row" if collapsed else "welcome" if welcome else "card"
    extra = "welcome" in widgets and role == "card" and vars(app).get("_quick_start", False)
    if (role, extra) == widgets.get("visible"):
        return
    widgets.update(visible=(role, extra), collapsed=collapsed)
    for key in ("row", "card", "welcome"):
        if key in widgets:
            widgets[key].pack_forget()
    if extra:
        app.b_quick_close.pack(side="left")
        widgets["welcome"].pack(fill="x", pady=(0, app.px(14)))
    elif welcome:
        app.b_quick_close.pack_forget()
    widgets[role].pack(fill="x", pady=0)
    if "_host" in vars(app):
        app.after_idle(app._fit_host)


def metrics(app, parent):
    """Widgets for the selected range. Values come from the existing async page count."""
    p, c, label = app.px, app.colors, app._lab
    result = []
    for i, (name, tone) in enumerate((("대상", "NAV_INK"), ("판독 기록", "GLOW"), ("새로 읽을", "NAV_INK"))):
        if i:
            tk.Frame(parent, bg=c["NAV_LINE"], width=1).pack(side="left", fill="y", padx=p(16), pady=p(4))
        tile = tk.Frame(parent, bg=c["HERO"])
        tile.pack(side="left")
        label(tile, name, "CAP", "NAV_MUTED", "HERO").pack(anchor="w")
        line = tk.Frame(tile, bg=c["HERO"])
        line.pack(anchor="w")
        num = label(line, "—", "NUM", tone, "HERO")
        unit = label(line, "", "BODY", "NAV_MUTED", "HERO")
        num.pack(side="left")
        unit.pack(side="left", anchor="s", padx=(p(3), 0), pady=(0, p(3)))
        result.append((num, unit))
    return result


def update_coverage(app, widgets, values, show):
    """Range coverage is independent of the live task's progress."""
    ring = widgets.get("coverage")
    if ring is None:
        return
    total, seen, _ = values
    percentage = min(100, 100 * seen // total) if show and total and seen is not None else None
    if widgets.get("percent") == percentage:
        return
    widgets["percent"] = percentage
    ring.delete("all")
    if percentage is None:
        ring.pack_forget()
        return
    p, c = app.px, app.colors
    ring.pack(side="right", before=widgets["counts_box"], padx=(p(8), 0))
    bounds = (p(3), p(3), p(51), p(51))
    ring.create_oval(*bounds, width=p(4), outline="#416079")
    if percentage:
        ring.create_arc(
            *bounds, start=90, extent=-min(359.99, 3.6 * percentage), style="arc", outline=c["GLOW"], width=p(4)
        )
    ring.create_text(p(27), p(27), text=f"{percentage}%", fill=c["NAV_INK"], font=app.fonts["CAP_B"])


def build_defaults(app, parent):
    """Show the actual defaults on the start screen in place of unavailable file actions."""
    p, c = app.px, app.colors
    details = tk.Frame(parent, bg=c["PANEL"])
    details.columnconfigure(0, weight=1)
    app._default_rows = {}

    def jump(key):
        app.select_tab(3)
        app._set_pick(key)

    for i, (key, title) in enumerate((("read", "인식 방식"), ("ai", "AI 연결"), ("docs", "문서 만들기"))):
        line = tk.Frame(details, bg=c["PANEL"])
        line.grid(row=2 * i, column=0, sticky="ew", pady=(p(16) if i else 0, p(5)))
        heading(app, line, key, title)
        app._btn(line, "설정  ›", lambda k=key: jump(k), style="Link.TButton").pack(side="right")
        value = app._lab(details, "", "BODY", "MUTED", wrap=True)
        value.grid(row=2 * i + 1, column=0, sticky="ew")
        app._default_rows[key] = value
    return details


def expanded(app, name):
    """Keep a user's disclosure choices independent per tab and per density."""
    state = vars(app)
    simple = app._simple()
    key = (state.get("_selected_tab", 0), simple, name)
    default = not simple or (name == "progress" and app.running and app.winfo_height() >= app.px(860))    # a low window leaves the room to the page
    return state.get("_disclosures", {}).get(key, default)


def set_group(app, name, show):
    key = (app._selected_tab, app._simple(), name)
    vars(app).setdefault("_disclosures", {})[key] = show
    if name == "log":
        app._place_cards()
        target = app._log_card
    elif name == "progress":
        app._sync_progress()
        target = app._prog_card
    else:
        sync_tools(app)
        target = app._layout_extra if name == "layout" else app.b_open_review.master
    app.after_idle(app._fit_host)
    if show:
        app.after_idle(lambda: app._reveal(target))


def disclosure(app, parent, label, name):
    button = app._btn(
        parent, label, lambda: set_group(app, name, not expanded(app, name)),
        style="Toggle.TButton", lock=False,
    )
    button.caption = label
    return button


def _arrow(button, opened):
    button.configure(text=button.caption + ("  ▴" if opened else "  ▾"))


def open_log(app, index):
    if "b_log_toggle" in vars(app) and not expanded(app, "log"):
        set_group(app, "log", True)
    app.v_nb.set(index)
    app.nb.select(index)


def sync_log(app):
    show = expanded(app, "log")
    app.b_log_toggle.configure(text="접기  ▴" if show else "펼치기  ▾")
    if show and not app.nb.winfo_manager():
        app.nb.pack(fill="both", expand=True, pady=(app.px(4), 0))
    elif not show and app.nb.winfo_manager():
        app.nb.pack_forget()


def sync_progress(app, phase, workflow):
    if "b_progress_tools" not in vars(app):
        return
    # The empty view briefly outlines the workflow. Once loaded, the page map
    # remains interactive. The active task and all errors stay visible even folded.
    empty = phase == "empty"
    show = expanded(app, "progress")
    button = app.b_progress_tools
    _arrow(button, show)
    if empty:
        button.pack_forget()
    elif not button.winfo_manager():
        button.pack(side="right", before=app.l_pct, padx=(app.px(10), 0))
    (app._band.grid if workflow and (show or empty) else app._band.grid_remove)()
    (app._big_row.grid if show or phase in ("running", "done") else app._big_row.grid_remove)()


def sync_tools(app):
    """Leave primary results and any non-default output location visible."""
    images = app._active_input == 2
    show_edit = expanded(app, "layout")
    show_review = expanded(app, "review")
    _arrow(app.b_layout_tools, show_edit)
    _arrow(app.b_review_tools, show_review)
    if images:
        app._layout_row.pack_forget()
        app._layout_extra.pack_forget()
    else:
        if not app._layout_row.winfo_manager():
            app._layout_row.pack(fill="x", pady=(app.px(6), 0))
        if show_edit:
            app._layout_extra.pack(fill="x")
        else:
            app._layout_extra.pack_forget()
    for button in (app.b_open_result_editor, app.b_open_work, app.b_open_review, app.b_comparison):
        # Keep the result folder immediately accessible when partial export is reported.
        keep = button is app.b_open_work and (vars(app).get("_run_result") or {}).get("rc") == 5
        (button.grid if show_review or keep else button.grid_remove)()
    custom = app.v_result_version.get() != "기본 작업"
    selector = app.result_select.master
    (selector.grid if show_review or custom else selector.grid_remove)()


def image_menu(app, button):
    from .gui_document_actions import _show

    if app.running or app._planning or app._selected_tab != 2:
        return
    menu = tk.Menu(app, tearoff=False, font=app.fonts["BODY"])
    menu.add_command(label="이미지 붙여넣기", command=app.paste_screenshot, accelerator="Ctrl+Shift+V")
    menu.add_command(label="새 이미지로 교체…", command=app.choose_images)
    menu.add_command(label="원본 보기", command=app.open_source)
    menu.add_separator()
    menu.add_command(label="입력 비우기", command=app.clear_image_input)
    _show(app, menu, button)


def refresh_sidebar(app, empty, running):
    from .gui_hwpx_layout import Publication

    if empty:
        images = app._active_input == 2
        settings = Publication.read(app)
        values = app._default_rows
        labels = [app.v_ocr_strategy.get()]
        if app._local_first():
            labels.append(app.v_local_profile.get())
        values["read"].configure(text="  ·  ".join(labels))
        values["ai"].configure(text=app._ai_summary().removeprefix("AI: "))
        labels = [app.v_layout.get()]
        if not images and app.v_layout_active.get():
            labels.append(f"편집 정교화  ·  {settings.body:g} pt  /  {settings.line}%")
        values["docs"].configure(text="\n".join(labels))
        if images:
            app._hint_title.configure(text="  선택 인식", image=icon(app, "image"))
            app._hint_body.configure(text="미리보기에서 필요한 쪽만 선택하거나 순서를 바꾼 뒤 OCR을 시작하세요.")
        else:
            app._hint_title.configure(text="  이 책 설정", image=icon(app, "book"))
            app._hint_body.configure(text="PDF를 열면 판독 범위와 문단 서식을 책마다 따로 저장할 수 있습니다.")
    else:
        sync_tools(app)
    (app._stop_row.grid if running else app._stop_row.grid_remove)()
    if vars(app).get("_show_defaults") == empty:
        return
    app._show_defaults = empty
    if empty:
        for control in app._file_actions:
            control.grid_remove()
        app._defaults_panel.grid(row=0, column=0, sticky="ew")
        app._book_hint.grid(row=8, column=0, sticky="ew", pady=(app.px(16), 0))
    else:
        app._book_hint.grid_remove()
        app._defaults_panel.grid_remove()
        for control in app._file_actions:
            control.grid()


def place_exports(app):
    # Long mode names, including template restrictions, must stay visible.
    stacked = app.b_hwpx_export.cget("text") != "HWPX로 출력" or (
        app.running and vars(app).get("_running_cmd") == "run-pdf"
    )
    if vars(app).get("_exports_stacked") == stacked:
        return
    app._exports_stacked = stacked
    pad = app.px(4)
    if stacked:
        app.b_hwpx_export.grid_configure(columnspan=2, padx=0)
        app.b_run_pdf.grid_configure(row=1, column=0, columnspan=2, padx=0, pady=(pad, 0))
    else:
        app.b_hwpx_export.grid_configure(columnspan=1, padx=(0, pad))
        app.b_run_pdf.grid_configure(row=0, column=1, columnspan=1, padx=(pad, 0), pady=0)


def shortcuts(app):
    def open_file(_event):
        if not app.running and not vars(app).get("_planning"):
            if app._selected_tab == 2:
                app.choose_images(append=True)
            elif app._selected_tab == 1:
                app.pick_pdf2()
            else:
                app.b_welcome_pdf.invoke()
        return "break"

    app.bind("<Control-o>", open_file, add="+")

    def turn(by):
        def go(event):
            # Typing, lists and tables keep their own Page Up and Page Down.
            view = vars(app).get("_page_view")
            if vars(app).get("_page_shown") and event.widget.winfo_class() not in ("Text", "Treeview", "TCombobox", "TEntry", "Listbox"):
                view.step(by)
                return "break"
        return go
    app.bind("<Prior>", turn(-1), add="+")
    app.bind("<Next>", turn(1), add="+")
    app.bind("<F5>", lambda e: app.b_run.invoke() if vars(app).get("_selected_tab", 0) in (0, 2) else None, add="+")
    app.bind("<Alt-Home>", lambda e: quick_start(app), add="+")
    app.bind("<Alt-m>", lambda e: app._post_menu(), add="+")
    app.b_menu.bind("<Down>", lambda e: app._post_menu(), add="+")
