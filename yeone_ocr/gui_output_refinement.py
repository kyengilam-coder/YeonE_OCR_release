"""Window: refine this book's HWPX output by talking to an AI (output_refinement)."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from . import output_refinement as refine

PLAN_LABELS = {"manual": "직접 주고받기 (웹 채팅에 붙여넣기)", "auto": "연결된 구독 자동 선택",
               "chatgpt": "ChatGPT 구독", "claude": "Claude 구독", "gemini": "Gemini 구독"}


class OutputRefinementDialog(tk.Toplevel):
    """Instruction → AI proposal → checked preview → next instruction. Saved to the book only on request."""

    def __init__(self, settings_dialog):
        super().__init__(settings_dialog)
        self.owner, self.app = settings_dialog, settings_dialog.app
        self.pdf, self.work_dir = settings_dialog.pdf, settings_dialog.work_dir
        self.session = None
        self.busy = False
        self.events = queue.Queue()
        self.title("AI와 출력 다듬기")
        self.geometry("820x720")
        self.pages = tk.StringVar(master=self)
        self.plan = tk.StringVar(master=self, value=PLAN_LABELS["manual"])
        self.status = tk.StringVar(master=self, value="대표 쪽으로 미리보기를 만든 뒤 지시를 주고받습니다. "
                                                      "이 책에 적용하기 전에는 책 설정이 바뀌지 않습니다.")
        self._build()
        self.after(150, self._poll)

    # ---------------------------------------------------------------- layout
    def _build(self):
        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="편집용·자동 정리 HWPX가 대상입니다. AI는 문서나 본문 글자를 직접 고치지 않고 "
                              "책 규칙과 출력 설정의 변경안을 냅니다. 프로그램이 검사한 뒤 미리보기를 다시 만듭니다.",
                  wraplength=780).pack(anchor="w")
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(8, 4))
        ttk.Label(row, text="대표 쪽(비우면 자동, 예 1-3, 20)").pack(side="left")
        ttk.Entry(row, textvariable=self.pages, width=18).pack(side="left", padx=6)
        self.start_button = ttk.Button(row, text="새로 시작", command=self.start)
        self.start_button.pack(side="left")
        self.resume_button = ttk.Button(row, text="지난 대화 이어가기", command=self.resume)
        self.resume_button.pack(side="left", padx=6)
        self.log = scrolledtext.ScrolledText(frame, height=22, wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True, pady=6)
        ttk.Label(frame, text="AI에게 할 지시").pack(anchor="w")
        self.instruction = tk.Text(frame, height=4, wrap="word")
        self.instruction.pack(fill="x")
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(6, 2))
        ttk.Label(row, text="AI").pack(side="left")
        ttk.Combobox(row, textvariable=self.plan, values=list(PLAN_LABELS.values()), state="readonly", width=34).pack(side="left", padx=6)
        self.send_button = ttk.Button(row, text="보내기", command=self.send)
        self.send_button.pack(side="left")
        self.paste_button = ttk.Button(row, text="AI 답 붙여넣어 적용", command=self.paste_answer)
        self.paste_button.pack(side="left", padx=6)
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=2)
        self.undo_button = ttk.Button(row, text="되돌리기", command=lambda: self._step(-1))
        self.undo_button.pack(side="left")
        self.redo_button = ttk.Button(row, text="다시 적용", command=lambda: self._step(1))
        self.redo_button.pack(side="left", padx=6)
        self.open_button = ttk.Button(row, text="미리보기 HWPX 열기", command=self.open_preview)
        self.open_button.pack(side="left")
        self.apply_button = ttk.Button(row, text="이 책에 적용", command=self.apply_to_book)
        self.apply_button.pack(side="right")
        ttk.Label(frame, textvariable=self.status, wraplength=780).pack(anchor="w", pady=(6, 0))
        self._refresh_buttons()

    def _refresh_buttons(self):
        ready = self.session is not None and not self.busy
        for button in (self.send_button, self.paste_button, self.open_button):
            button.configure(state="normal" if ready else "disabled")
        self.undo_button.configure(state="normal" if ready and self.session.data["current"] else "disabled")
        self.redo_button.configure(state="normal" if ready and self.session.data["current"] < len(self.session.turns) else "disabled")
        self.apply_button.configure(state="normal" if ready and self.session.data["current"] else "disabled")
        for button in (self.start_button, self.resume_button):
            button.configure(state="disabled" if self.busy else "normal")

    def _write(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---------------------------------------------------------------- background work
    def _run(self, message, work, done):
        if self.busy:
            return
        self.busy = True
        self.status.set(message)
        self._refresh_buttons()

        def worker():
            try:
                self.events.put(("done", done, work()))
            except Exception as exc:                       # shown to the user; the session file stays as it was
                self.events.put(("error", None, f"{type(exc).__name__}: {exc}" if not isinstance(exc, ValueError) else str(exc)))
        threading.Thread(target=worker, name="output-refinement", daemon=True).start()

    def _poll(self):
        try:
            while True:
                kind, done, value = self.events.get_nowait()
                self.busy = False
                if kind == "error":
                    self.status.set("실패: " + value)
                    self._write("⚠ " + value)
                else:
                    done(value)
                self._refresh_buttons()
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self._poll)

    # ---------------------------------------------------------------- settings from the book window
    def _settings(self):
        owner = self.owner
        values = dict(self.app._book_values())
        values.update(owner._hwpx_values())
        values.update(owner._conversion_values())
        values["hwpx_bookmarks"] = owner._bookmark_policy()
        return values

    def _base_options(self):
        return refine.strip_document_options(self.owner._preview_options())

    def _conversion_defaults(self):
        from .hwpx_output_rules import CONVERSION_RULES, conversion_enabled
        return {key: conversion_enabled(self.app, variable, {}) for key, (_, variable, _) in CONVERSION_RULES.items()}

    # ---------------------------------------------------------------- actions
    def start(self):
        from .rule_request import sample_pages
        from .pdfio import open_pdf
        try:
            with open_pdf(self.pdf) as doc:
                pages = sample_pages(self.pages.get(), len(doc)) if self.pages.get().strip() else []
        except ValueError as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
            return
        settings, options, defaults = self._settings(), self._base_options(), self._conversion_defaults()
        self._run("대표 쪽 미리보기를 만드는 중입니다.",
                  lambda: refine.Session.start(self.pdf, self.work_dir, settings, pages=pages,
                                               base_options=options, conversion_defaults=defaults),
                  self._started)

    def resume(self):
        found = refine.sessions(self.work_dir)
        if not found:
            messagebox.showinfo(self.title(), "이 책에 이어갈 대화가 없습니다.", parent=self)
            return
        try:
            self._started(refine.Session.load(found[0]), resumed=True)
        except (OSError, ValueError) as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
        self._refresh_buttons()

    def _started(self, session, resumed=False):
        self.session = session
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        for note in session.data.get("notes", []):
            self._write("ℹ " + note)
        preview = session.preview_path(0)
        lines = refine.structure_summary(preview) if preview and preview.is_file() else []
        self._write(f"시작 미리보기 · 대표 쪽 {', '.join(map(str, session.data['pages'])) or '자동'}\n" + "\n".join(lines[:40]))
        for turn in session.turns[:session.data["current"]]:
            self._show_turn(turn)
        self.status.set(("지난 대화를 이어갑니다. " if resumed else "") + "지시를 적고 보내거나, 요청문을 웹 채팅에 붙여넣으십시오.")

    def _instruction(self):
        text = self.instruction.get("1.0", "end").strip()
        if not text:
            messagebox.showinfo(self.title(), "AI에게 할 지시를 적으십시오.", parent=self)
        return text

    def send(self):
        instruction = self._instruction()
        if not instruction:
            return
        plan = next(key for key, label in PLAN_LABELS.items() if label == self.plan.get())
        if plan == "manual":
            text, images = self.session.request(instruction)
            self.clipboard_clear()
            self.clipboard_append(text)
            if images:
                from .gui import open_path
                open_path(images[0].parent)
            self._write(f"▶ 지시: {instruction}\n요청문을 클립보드에 복사했습니다. 웹 채팅에 붙여넣고, 열린 폴더의 원본 쪽 그림을 함께 첨부하십시오. "
                        "AI의 답 전체를 복사한 뒤 [AI 답 붙여넣어 적용]을 누르십시오.")
            self.status.set("AI 답을 기다리는 중입니다(직접 주고받기).")
            return
        self._write(f"▶ 지시: {instruction}")
        self._run("AI에게 보내고 미리보기를 다시 만드는 중입니다.",
                  lambda: refine.send_with_plan(self.session, instruction, plan), self._answered)

    def paste_answer(self):
        instruction = self._instruction()
        if not instruction:
            return
        try:
            answer = self.clipboard_get()
        except tk.TclError:
            messagebox.showinfo(self.title(), "클립보드에 AI 답이 없습니다.", parent=self)
            return
        self._run("AI 답을 검사하고 미리보기를 다시 만드는 중입니다.",
                  lambda: self.session.apply_answer(instruction, answer), self._answered)

    def _answered(self, turn):
        self.instruction.delete("1.0", "end")
        self._show_turn(turn)
        self.status.set("반영했습니다. 미리보기를 열어 확인하고 다음 지시를 하거나 되돌릴 수 있습니다.")

    def _show_turn(self, turn):
        self._write(refine.describe_turn(turn))

    def _step(self, direction):
        try:
            (self.session.undo if direction < 0 else self.session.redo)()
        except ValueError as exc:
            self.status.set(str(exc))
        else:
            current = self.session.data["current"]
            self._write(f"↺ 지금 상태: {current}번째 지시까지 반영" if current else "↺ 지금 상태: 시작 상태")
        self._refresh_buttons()

    def open_preview(self):
        from .gui import open_path
        path = self.session.preview_path()
        if path and path.is_file():
            open_path(path)

    def apply_to_book(self):
        if not messagebox.askyesno(self.title(), "지금 상태의 규칙과 출력 설정을 이 책에 저장할까요?\n"
                                                 "원시 OCR·교정문은 바뀌지 않고, 다음 HWPX 출력부터 적용됩니다.", parent=self):
            return
        try:
            self.session.apply_to_book(self.app._book.get("loaded") if isinstance(vars(self.app).get("_book"), dict) else None)
            self.app._load_book()
        except (OSError, ValueError) as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
            return
        self._write("✓ 이 책에 적용했습니다. 이 책 설정 창을 다시 열면 바뀐 값이 보입니다.")
        self.status.set("이 책에 적용했습니다. 전체 HWPX는 평소처럼 [HWPX로 출력]으로 만듭니다.")
