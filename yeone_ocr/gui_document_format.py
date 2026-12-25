"""One HWPX editor, opened for defaults, the selected PDF, or a book-settings draft."""
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from . import document_format as fmt
from .gui_hwpx_layout import enabled, pdf_selected


def _live_dialog(app):
    dialog = vars(app).get("_rule_generation_dialog")
    return dialog if dialog is not None and dialog.winfo_exists() else None


def open_common(app):
    return FormatEditor(app)


def open_book(app, *, owner=None):
    if not pdf_selected(app):
        return
    if owner is None:
        dialog = _live_dialog(app)
        if dialog is not None and dialog.pdf == app.pdf():
            owner = dialog
    if owner is not None and (owner.busy or owner.pdf != app.pdf()):
        messagebox.showinfo("문서 서식", "이 책의 PDF를 선택하고 작업이 끝난 뒤 여세요.", parent=owner)
        return
    return FormatEditor(app, source=app.pdf(), owner=owner)


def _persist(app, updates):
    from .gui import write_config
    previous = app.cfg.copy()
    app.cfg.update(updates)
    try:
        write_config(app)
    except OSError:
        app.cfg.clear()
        app.cfg.update(previous)
        raise


class FormatEditor(tk.Toplevel):
    def __init__(self, app, *, source=None, owner=None):
        from .gui import work_area
        from .gui_format_fields import FormatFields

        parent = owner or app
        super().__init__(parent)
        self.app, self.source, self.owner = app, source, owner
        self.transient(parent)
        self.title("이 책 문서 서식" if source else "공통 문서 서식")
        self._prior_grab = self.grab_current()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda event: self.close())
        px = app.px
        width, height = work_area(self)
        w, h = min(px(920), width - 36), min(px(644), height - 72)
        self.minsize(min(px(540), w), min(px(440), h))
        x = min(width - w - 8, max(8, parent.winfo_rootx() + (parent.winfo_width() - w) // 2))
        y = min(height - h - 44, max(8, parent.winfo_rooty() + (parent.winfo_height() - h) // 2))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        navy = "#0D1930"
        top = tk.Frame(self, bg=navy, padx=px(18), pady=px(11))
        top.grid(row=0, column=0, sticky="ew")
        tk.Label(top, image=app.icons["brand"], bg=navy, bd=0).pack(side="left", padx=(0, px(12)))
        tk.Label(top, text=self.title(), bg=navy, fg="#FFFFFF", font=app.fonts["SECTION"],
                 anchor="w", pady=0, padx=0).pack(fill="x")
        if source:
            detail = f"바꾼 항목만 이 책에 적용합니다. 나머지는 공통 서식을 따릅니다.   ·   {Path(source).name}"
        else:
            detail = "편집 정교화를 사용하는 PDF의 기본값입니다. 이 책 설정에서 직접 지정한 항목은 유지됩니다."
        tk.Label(top, text=detail, bg=navy, fg="#A1E5D7", font=app.fonts["CAP"],
                 anchor="w", pady=0, padx=0).pack(fill="x")

        self.presets = fmt.custom_presets(app.cfg)
        row = ttk.Frame(self, padding=(px(16), px(10)))
        row.grid(row=1, column=0, sticky="ew")
        row.columnconfigure(1, weight=1)
        ttk.Label(row, text="서식 불러오기").grid(row=0, column=0, padx=(0, px(10)))
        self.choice = ttk.Combobox(row, width=12, state="readonly", height=10)
        self.choice.grid(row=0, column=1, sticky="ew")
        self.choice.bind("<<ComboboxSelected>>", self.select_preset)
        ttk.Button(row, text="내 서식으로 저장…", command=self.save_preset).grid(row=0, column=2, padx=px(8))
        self.remove = ttk.Button(row, text="삭제", width=5, command=self.remove_preset)
        self.remove.grid(row=0, column=3)

        common = fmt.common(app.cfg)
        self.base = fmt.DEFAULTS | common if source else fmt.DEFAULTS
        if source:
            values = owner.form.typography.overrides() if owner else vars(app).get("_book_format", {})
        else:
            values = {k: v for k, v in common.items() if k not in fmt.LEGACY or v != fmt.DEFAULTS[k]}
        self.fields = FormatFields(self, px=px, changed=self.changed, inherited="공통" if source else "기본")
        self.fields.grid(row=2, column=0, sticky="nsew", padx=px(16))
        self.fields.set_values(values, self.base)

        actions = ttk.Frame(self, padding=(px(16), px(12)))
        actions.grid(row=3, column=0, sticky="ew")
        actions.columnconfigure(1, weight=1)
        self.reset_button = ttk.Button(actions, text="공통 서식 따르기" if source else "기본값 복원", command=self.reset)
        self.reset_button.grid(row=0, column=0)
        self.status = ttk.Label(actions, text="", width=1)
        self.status.grid(row=0, column=1, sticky="ew", padx=px(10))
        ttk.Button(actions, text="취소", command=self.close, width=7).grid(row=0, column=2, padx=(0, px(8)))
        action = "이 책 설정에 반영" if owner else "이 책에 저장" if source else "공통 서식 저장"
        self.save_button = ttk.Button(actions, text=action, style="Accent.TButton", command=self.save)
        self.save_button.grid(row=0, column=3)
        self.changed()
        self.grab_set()
        self.focus_set()

    def changed(self, name=""):
        self.choice.configure(values=(*fmt.PRESETS, *self.presets))
        self.remove.configure(state="normal" if name in self.presets else "disabled")
        self.choice.set(name or "서식 선택…")
        try:
            count = len(self.fields.get_values())
        except ValueError as exc:
            self.status.configure(text=str(exc), foreground="#9F4214")
            return
        if self.owner:
            message = "반영 후 ‘이 책 설정’에서 저장하세요."
        elif self.source and not enabled(self.app):
            message = "편집 정교화를 켜면 적용됩니다."
        elif self.source:
            message = f"이 책만 {count}개 지정" if count else "공통 서식 사용 중"
        else:
            message = "다음 HWPX 출력부터 적용됩니다."
        self.status.configure(text=message, foreground="#007865")

    def select_preset(self, event=None):
        name = self.choice.get()
        values = (fmt.PRESETS | self.presets).get(name)
        if values is not None:
            self.fields.set_values(values | self._title(), self.base)
            self.changed(name)

    def _store_presets(self, presets):
        try:
            _persist(self.app, {fmt.PRESET_KEY: presets})
        except OSError as exc:
            messagebox.showerror(self.title(), f"내 서식을 저장할 수 없습니다.\n{exc}", parent=self)
            return False
        self.presets = presets
        return True

    def save_preset(self):
        try:
            values = self.fields.get_values()
        except ValueError as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
            return
        name = simpledialog.askstring("내 서식으로 저장", "다른 책에도 불러올 서식 이름을 입력하세요.\n"
                                      "서식 목록에 바로 저장됩니다. 현재 문서에 적용하려면 별도로 저장하세요.", parent=self)
        if name is None:
            return
        name = name.strip()
        if not fmt.valid_name(name, 36) or name in fmt.PRESETS or name == "서식 선택…":
            messagebox.showerror(self.title(), "기본 서식 이름과 다른 이름을 1~36자로 입력하세요.", parent=self)
            return
        if name in self.presets and not messagebox.askyesno(
                self.title(), f"‘{name}’에 현재 서식을 덮어쓸까요?", parent=self):
            return
        if self.source:
            values = fmt.common(self.app.cfg) | values
            values.pop(fmt.TITLE, None)
        if self._store_presets(self.presets | {name: values}):
            self.changed(name)

    def remove_preset(self):
        name = self.choice.get()
        if name in self.presets and messagebox.askyesno(
                self.title(), f"내 서식에서 ‘{name}’을 삭제할까요?\n이미 적용한 책의 서식은 유지됩니다.", parent=self):
            if self._store_presets({k: v for k, v in self.presets.items() if k != name}):
                self.changed()

    def _title(self):
        """The title of this book is not a matter of format: it outlives a change of formats."""
        try:
            return {k: v for k, v in self.fields.get_values().items() if k == fmt.TITLE}
        except ValueError:
            return {}

    def reset(self):
        self.fields.set_values(self._title(), self.base)
        self.changed()

    def save(self):
        app, owner = self.app, self.owner
        try:
            values = self.fields.get_values()
            if not self.source:
                dialog = _live_dialog(app)
                _persist(app, fmt.common_settings(values))
                if dialog:
                    quick = dialog.form.typography
                    quick.set_overrides(quick.overrides())
            elif (not pdf_selected(app) or app.pdf() != self.source or app.running or
                  vars(app).get("_planning") or (owner and owner.busy)):
                raise ValueError("선택한 PDF가 바뀌었거나 작업 중입니다. 원래 PDF를 선택하고 작업이 끝난 뒤 저장하세요.")
            elif owner:
                owner.form.typography.set_overrides(values)
                owner.status.set("문서 서식을 반영했습니다. 이 책 설정을 저장하면 다음 출력에 적용됩니다.")
            else:
                previous = vars(app).get("_book_format", {})
                app._book_format = values
                if not app._save_book(create=True):
                    app._book_format = previous
                    raise OSError("이 책 서식을 저장하지 못했습니다. 작업 폴더를 확인하세요.")
        except (ValueError, OSError) as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
            return
        app._schedule_cards()
        self.close()

    def close(self):
        self.destroy()
        if self._prior_grab is not None and self._prior_grab.winfo_exists():
            self._prior_grab.grab_set()
