"""Analyze the selected PDF, preview its layout, and build both outputs."""
import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .gui_book_form import BookForm, section
from .rule_library import rules_dir
from .book_output import LAYOUT_LABELS, select_template
from .hwpx_output_rules import (CONVERSION_LABELS, CONVERSION_RULES, DEFAULTS as HWPX_DEFAULTS,
                                RULES as HWPX_OUTPUT_RULES, cli_flags, conversion_flags)

BOOKMARK_LABELS = {'headings': '제목마다 하나', 'none': '모두 빼기'}


class BookRuleDialog(tk.Toplevel):
    def __init__(self, app, pdf, work_dir, plan='auto'):
        super().__init__(app)
        self.app, self.pdf, self.work_dir = app, pdf, work_dir
        self.result = None
        self.busy = False
        self.stop = threading.Event()
        self.events = queue.Queue()
        self.pages = tk.StringVar(master=self)
        self.template = app.v_template
        self.reference = getattr(app, 'v_reference_hwpx', None) or tk.StringVar(master=self)
        self.layout = getattr(app, 'v_layout', None) or tk.StringVar(master=self, value=LAYOUT_LABELS['flow'])
        from .gui import AI_PLAN_LABELS, App, work_area
        self.plans = {**AI_PLAN_LABELS, '로컬만': '로컬만'}
        self.plan = tk.StringVar(master=self, value=self.plans.get(plan, self.plans['auto']))
        self.status = tk.StringVar(master=self)
        self.include_json = tk.BooleanVar(master=self)
        self.build_after_analysis = False
        self.companion = tk.BooleanVar(master=self, value=App._companion_pdf(app))
        review = vars(app).get('_book_source_review')
        self.source_review = tk.BooleanVar(master=self, value=True if review is None else review)
        self.bookmarks = tk.StringVar(master=self, value=BOOKMARK_LABELS.get(
            vars(app).get('_book_hwpx_bookmarks'), BOOKMARK_LABELS['headings']))
        self.preferred_pages = ()
        values = dict(getattr(app, '_hwpx_output_rules', {}))
        values.setdefault('hwpx_review_letters', True)
        if hasattr(app, 'v_hl'):
            values.setdefault('hwpx_review_colors', bool(app.v_hl.get()))
        self.hwpx_rules = {key: tk.BooleanVar(master=self, value=values.get(key, default))
                           for key, default in HWPX_DEFAULTS.items()}
        conversions = vars(app).get('_book_conversion_rules', {})
        self.conversion_rules = {key: tk.StringVar(master=self, value=CONVERSION_LABELS[conversions.get(key, 'default')])
                                 for key in CONVERSION_RULES}
        self.title('이 책 설정')
        self.transient(app)
        width, height = work_area(self)
        self.px = getattr(app, 'px', round)
        p = self.px
        self.geometry(f'{min(p(840), width - 36)}x{min(p(736), height - 76)}')
        self.minsize(min(p(650), width - 36), min(p(420), height - 76))
        self.protocol('WM_DELETE_WINDOW', self.close)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        navy = '#0D1930'
        header = tk.Frame(self, background=navy, padx=p(20), pady=p(11))
        header.grid(row=0, column=0, sticky='ew')
        icon = tk.Canvas(header, background=navy, width=p(32), height=p(35), highlightthickness=0)
        icon.pack(side='left', padx=(0, p(12)))
        icon.create_rectangle(p(3), p(2), p(28), p(32), fill='#D9F4ED', outline='')
        icon.create_rectangle(p(3), p(2), p(8), p(32), fill='#3FC5A7', outline='')
        for y, end in ((11, 24), (16, 24), (21, 20)):
            icon.create_line(p(12), p(y), p(end), p(y), fill='#007865', width=p(2))
        fonts = vars(app).get('fonts', {})
        tk.Label(header, text='이 책 설정', background=navy, foreground='#82DFC8',
                 font=fonts.get('CAP_B', 'TkDefaultFont'), anchor='w', padx=0, pady=0).pack(fill='x')
        tk.Label(header, text=Path(pdf).name, background=navy, foreground='white', anchor='w',
                 font=fonts.get('SECTION', 'TkHeadingFont'), padx=0, pady=0).pack(fill='x')

        self.nav = ttk.Frame(self, style='Panel.TFrame', padding=(p(12), 0))
        self.nav.grid(row=1, column=0, sticky='ew')
        self.current_tab = tk.IntVar(self, 0)
        tabs = self.tabs = ttk.Notebook(self, style='Hidden.TNotebook', takefocus=False)
        tabs.grid(row=2, column=0, sticky='nsew')
        tabs.bind('<<NotebookTabChanged>>', lambda event: self.current_tab.set(tabs.index('current')))
        self.basic = self._tab('판독·서식')
        materials = self._tab('책 자료')
        output = self._tab('양식·출력')
        hwpx_rules = self._tab('고급 편집')
        analysis = self._tab('원본 분석·만들기')
        self.form = BookForm(self, self.basic)
        self._materials(materials)
        self._output(output)
        self._hwpx_rules(hwpx_rules)
        self._analysis(analysis, output)
        message = ttk.Label(self, textvariable=self.status, wraplength=p(720), style='Status.TLabel')
        message.grid(row=3, column=0, sticky='ew', padx=p(20), pady=p(6))
        message.grid_remove()
        status_trace = self.status.trace_add('write', lambda *_: message.grid() if self.status.get() else message.grid_remove())
        footer = ttk.Frame(self, style='Panel.TFrame', padding=(p(18), p(12)))
        footer.grid(row=4, column=0, sticky='ew')
        self.save = ttk.Button(footer, text='이 책 설정 저장', command=self.save_selection, style='Accent.TButton')
        self.save.pack(side='right')
        self.sample = ttk.Button(footer, text='HWPX 미리보기', command=self.build_preview, style='Emph.TButton')
        self.sample.pack(side='right', padx=p(8))
        self.settings = ttk.Button(footer, text='저장 후 전체 설정 열기', command=self.open_settings, style='Link.TButton')
        self.settings.pack(side='left')

        self.traces = [(variable, variable.trace_add('write', self.invalidate_result))
                       for variable in (self.template, self.reference, self.pages, self.plan)]
        self.traces.append((self.status, status_trace))
        self.form.watch(self.traces)
        pdf_variable = app._input_vars[0]['pdf']
        self.traces.append((pdf_variable, pdf_variable.trace_add('write', self.book_changed)))
        self.poll_id = self.after(100, self.poll)

    def _tab(self, title):
        """Leave the Save button visible even on short screens and at high DPI."""
        outer = ttk.Frame(self.tabs)
        index = len(self.tabs.tabs())
        self.tabs.add(outer, text=title)
        tab = ttk.Radiobutton(self.nav, text=title, value=index, variable=self.current_tab,
                              command=lambda: self.tabs.select(index), style='SubTab.TRadiobutton',
                              cursor='hand2')
        tab.pack(side='left', padx=self.px(4))
        canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0, background='#F0F4F8')
        bar = ttk.Scrollbar(outer, command=canvas.yview, orient='vertical')
        canvas.configure(yscrollcommand=bar.set)
        outer.rowconfigure(0, weight=1)
        outer.columnconfigure(0, weight=1)
        canvas.grid(row=0, column=0, sticky='nsew')
        frame = ttk.Frame(canvas, padding=(self.px(16), self.px(12)))
        frame.tab = outer
        pane = canvas.create_window(0, 0, window=frame, anchor='nw')

        def resize(_event):
            height = max(frame.winfo_reqheight(), canvas.winfo_height())
            width = canvas.winfo_width()
            canvas.itemconfigure(pane, width=width, height=height)
            canvas.configure(scrollregion=(0, 0, width, height))
            if height > canvas.winfo_height():
                bar.grid(row=0, column=1, sticky='ns')
            else:
                bar.grid_remove()
                canvas.yview_moveto(0)

        def wheel(event):
            if not canvas.winfo_ismapped() or not bar.winfo_ismapped():
                return
            if isinstance(event.widget, (tk.Text, ttk.Combobox)):
                return
            if event.num == 4 or event.delta > 0:
                canvas.yview_scroll(-1, 'units')
            elif event.num == 5 or event.delta < 0:
                canvas.yview_scroll(1, 'units')

        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.bind(event, wheel, add='+')
        frame.bind('<Configure>', resize)
        canvas.bind('<Configure>', resize)
        return frame

    def _valid_form(self):
        try:
            self.form.validate()
            return True
        except ValueError as exc:
            self.tabs.select(0)
            messagebox.showerror(self.title(), str(exc), parent=self)
            return False

    def _materials(self, frame):
        source = section(frame, '원본 PDF')
        ttk.Label(source, text=self.pdf, style='Field.TLabel', wraplength=self.px(700)).pack(anchor='w')
        self.change_pdf = ttk.Button(source, text='다른 PDF 선택…', command=self.choose_pdf)
        self.change_pdf.pack(anchor='w', pady=(10, 0))

        reference = section(frame, '참고 OCR HWPX', '이 책의 이전 판독문이 있을 때 선택하세요.')
        self.reference_entry = ttk.Entry(reference, textvariable=self.reference)
        self.reference_entry.pack(side='left', fill='x', expand=True)
        self.reference_pick = ttk.Button(reference, text='고르기…', command=self.pick_reference)
        self.reference_pick.pack(side='right', padx=(8, 0))

        work = section(frame, '선택한 OCR 작업 폴더')
        ttk.Label(work, text=str(self.work_dir), style='Field.TLabel', wraplength=self.px(700)).pack(anchor='w')
        self.recheck = ttk.Button(work, text='기존 OCR 재검수·재판독…', command=self.open_recheck)
        self.recheck.pack(anchor='w', pady=(10, 0))

    def _output(self, frame):
        form = section(frame, '문서 양식')
        ttk.Label(form, text='HWPX 용도', style='Field.TLabel').pack(anchor='w')
        self.layout_box = ttk.Combobox(form, textvariable=self.form.layout, values=list(LAYOUT_LABELS.values()),
                                      state='readonly')
        self.layout_box.pack(fill='x', pady=(3, 10))
        ttk.Label(form, text='출력 양식 HWPX  ·  편집용 문서에 적용', style='Field.TLabel').pack(anchor='w')
        row = ttk.Frame(form, style='Panel.TFrame')
        row.pack(fill='x', pady=(3, 0))
        # Only a deliberate edit selects flow; restoring saved settings does not.
        def editing(reason, value):
            if reason == 'key' and value.strip():
                self.layout.set(LAYOUT_LABELS['flow'])
            return True
        self.template_entry = ttk.Entry(row, textvariable=self.template, validate='key',
                                        validatecommand=(self.register(editing), '%V', '%P'))
        self.template_entry.pack(side='left', fill='x', expand=True)
        self.pick = ttk.Button(row, text='고르기…', command=self.pick_template)
        self.pick.pack(side='right', padx=(6, 0))
        ttk.Label(form, text='양식을 비우면 원본의 용지와 문단 구조를 사용합니다.',
                  style='Hint.TLabel').pack(anchor='w', pady=(6, 0))
        output = section(frame, '함께 내보낼 항목')
        self.companion_check = ttk.Checkbutton(output, text='HWPX와 문자 PDF를 함께 만들기',
                                               variable=self.companion)
        self.companion_check.pack(anchor='w')
        row = ttk.Frame(output, style='Panel.TFrame')
        row.pack(fill='x', pady=(8, 0))
        ttk.Label(row, text='HWPX 책갈피', style='Field.TLabel').pack(side='left')
        self.bookmark_box = ttk.Combobox(row, textvariable=self.bookmarks, values=list(BOOKMARK_LABELS.values()),
                                        state='readonly', width=18)
        self.bookmark_box.pack(side='left', padx=8)
        conversion = section(frame, 'HWPX 글자 변환')
        conversion.columnconfigure((0, 1), weight=1, uniform='conversion')
        self.conversion_controls = []
        for index, (key, (label, _, _)) in enumerate(CONVERSION_RULES.items()):
            row, column = divmod(index, 2)
            cell = ttk.Frame(conversion, style='Panel.TFrame')
            cell.grid(row=row, column=column, sticky='ew', padx=(12 if column else 0, 0), pady=(0, 8))
            ttk.Label(cell, text=label, style='Field.TLabel').pack(anchor='w')
            control = ttk.Combobox(cell, textvariable=self.conversion_rules[key],
                                   values=tuple(CONVERSION_LABELS.values()), state='readonly', width=1)
            control.pack(fill='x', pady=(3, 0))
            self.conversion_controls.append(control)
        self.norm = ttk.Button(conversion, text='공통 자동 교정 규칙 열기…', command=self.open_normalization,
                               style='Link.TButton')
        self.norm.grid(row=(len(CONVERSION_RULES)+1)//2, column=0, columnspan=2, sticky='w')

    def _hwpx_rules(self, frame):
        rules = section(frame, '문단과 검수 표시', '항목은 이 PDF에서 확인한 표지에 따라 나눕니다.')
        self.hwpx_controls = []
        for key, (label, _) in HWPX_OUTPUT_RULES.items():
            check = ttk.Checkbutton(rules, text=label, variable=self.hwpx_rules[key])
            check.pack(anchor='w', pady=(0, 3))
            self.hwpx_controls.append(check)
        self.recommend_hwpx = ttk.Button(rules, text='추천값 선택', command=self._select_hwpx_recommendation)
        self.recommend_hwpx.pack(anchor='w', pady=(6, 0))

        structure = section(frame, '짜임 규칙과 스타일')
        if getattr(self.app, 'v_preset', None) is not None:
            ttk.Label(structure, textvariable=self.app.v_preset, style='Field.TLabel').pack(anchor='w', pady=(0, 6))
        ttk.Label(structure, text='책·권·장은 장 제목으로, 서문·절·목차는 절 제목으로 정리합니다. '
                                  '목차와 색인의 행과 열은 원본과 구조 분석 결과를 참고합니다.',
                  wraplength=self.px(630), style='Hint.TLabel').pack(anchor='w')
        row = ttk.Frame(structure, style='Panel.TFrame')
        row.pack(anchor='w', pady=(10, 0))
        self.rules = ttk.Button(row, text='책별 짜임 규칙 관리 ▾', command=self.choose_rule)
        self.rules.pack(side='left')
        self.styles = ttk.Button(row, text='양식 스타일 연결…', command=self.edit_styles)
        self.styles.pack(side='left', padx=(8, 0))
        refine = section(frame, 'AI와 출력 다듬기')
        ttk.Label(refine, text='대표 쪽을 미리 보면서 AI와 대화로 규칙과 출력 설정을 다듬습니다. '
                               '적용한 내용만 이 책에 저장합니다.',
                  wraplength=self.px(630), style='Hint.TLabel').pack(anchor='w')
        self.refine = ttk.Button(refine, text='AI와 출력 다듬기…', command=self.open_refinement)
        self.refine.pack(anchor='w', pady=(10, 0))

    def open_refinement(self):
        if self.busy or self.app.running:
            return
        from .gui_output_refinement import OutputRefinementDialog
        OutputRefinementDialog(self)

    def _select_hwpx_recommendation(self):
        for key, default in HWPX_DEFAULTS.items():
            self.hwpx_rules[key].set(default or key == 'hwpx_review_letters')
        self.status.set('추천 규칙을 선택했습니다. 미리보기로 확인하고 이 책 설정을 저장할 수 있습니다.')

    def _hwpx_values(self):
        return {key: variable.get() for key, variable in self.hwpx_rules.items()}

    def _conversion_values(self):
        choices = {label: key for key, label in CONVERSION_LABELS.items()}
        return {key: choices[variable.get()] for key, variable in self.conversion_rules.items()}

    def _preview_options(self):
        if 'v_hwpx_auto_layout' in vars(self.app):
            draft = {**self.form.values(), **self._hwpx_values(), **self._conversion_values(),
                     'hwpx_bookmarks': self._bookmark_policy()}
            return self.app._build_opts(draft=draft)
        rule_flags = {flag for _, flag in HWPX_OUTPUT_RULES.values()}
        rule_flags.update(flag for _, _, flag in CONVERSION_RULES.values())
        opts = [opt for opt in self.app._build_opts() if opt not in rule_flags and opt not in ('--source-review', '--no-highlight')]
        if '--hwpx-bookmarks' in opts:
            index = opts.index('--hwpx-bookmarks')
            del opts[index:index + 2]
        return (opts + cli_flags(self._hwpx_values()) + conversion_flags(self.app, self._conversion_values())
                + ['--hwpx-bookmarks', self._bookmark_policy()])

    def _bookmark_policy(self):
        return next((key for key, label in BOOKMARK_LABELS.items() if label == self.bookmarks.get()), 'headings')

    def _analysis(self, frame, output):
        analysis = section(frame, '원본 구조 분석')
        ttk.Label(analysis, text='PDF 전체의 제목과 문단, 목록, 주석을 분석하고 양식에 맞는 스타일을 찾습니다.',
                  style='Hint.TLabel', wraplength=self.px(640)).pack(anchor='w')
        ttk.Label(analysis, text='대표 쪽  ·  비우면 자동 선택  ·  최대 12쪽  ·  예시 1-3, 20',
                  style='Field.TLabel').pack(anchor='w', pady=(12, 3))
        self.page_entry = ttk.Entry(analysis, textvariable=self.pages)
        self.page_entry.pack(fill='x')

        row = ttk.Frame(analysis, style='Panel.TFrame')
        row.pack(fill='x', pady=(10, 4))
        ttk.Label(row, text='분석 방법', style='Field.TLabel').pack(side='left')
        self.plan_box = ttk.Combobox(row, textvariable=self.plan, state='readonly', width=1,
                                    values=tuple(self.plans.values()))
        self.plan_box.pack(side='left', fill='x', expand=True, padx=8)
        self.manual = ttk.Button(row, text='수동 검토 자료…', command=lambda: self.app.make_book_rule_manual())
        self.manual.pack(side='right')
        ttk.Label(analysis, text='AI 분석은 대표 쪽 이미지를 전송합니다. 전송하지 않으려면 ‘로컬만’을 선택하세요.',
                  wraplength=self.px(640), style='Hint.TLabel').pack(anchor='w')
        row = ttk.Frame(analysis, style='Panel.TFrame')
        row.pack(fill='x', pady=(12, 0))
        self.generate = ttk.Button(row, text='먼저 분석 결과 보기', command=self.start, style='Emph.TButton')
        self.generate.pack(side='left')
        self.cancel = ttk.Button(row, text='중지', state='disabled', command=self.cancel_generation)
        self.cancel.pack(side='left', padx=8)
        ttk.Button(row, text='출력 양식 고르기…', command=lambda: self.tabs.select(output.tab),
                   style='Link.TButton').pack(side='right')

        results = section(frame, '분석 결과')
        area = ttk.Frame(results, style='Panel.TFrame')
        area.pack(fill='both', expand=True)
        self.preview = tk.Text(area, wrap='word', height=7, width=1, state='disabled',
                               background='#F0F4F8', foreground='#0D1930', relief='flat',
                               font='TkTextFont', padx=10, pady=8, spacing3=3)
        self.preview.pack(side='left', fill='both', expand=True)
        scrollbar = ttk.Scrollbar(area, command=self.preview.yview)
        scrollbar.pack(side='right', fill='y')
        self.preview.configure(yscrollcommand=scrollbar.set)
        ttk.Checkbutton(results, text='규칙 JSON 보기', variable=self.include_json,
                        command=self.show_result).pack(anchor='w', pady=(6, 10))
        row = ttk.Frame(results, style='Panel.TFrame')
        row.pack(fill='x')
        self.apply = ttk.Button(row, text='이 책에 분석 결과 적용', state='disabled', command=self.apply_result)
        self.apply.pack(side='left')
        self.build_both = ttk.Button(row, text='분석하고 HWPX·문자 PDF 만들기', command=self.analyze_and_build,
                                     style='Accent.TButton')
        self.build_both.pack(side='right')
        self.show_result()

    def book_changed(self, *_):
        if self.app._input_vars[0]['pdf'].get().strip() != self.pdf:
            self.close()

    def open_settings(self):
        if self.save_selection():
            self.close()
            self.app.open_book_settings()

    def open_normalization(self):
        if self.save_selection():
            self.close()
            self.app.select_tab(3)
            self.app._set_pick('auto')
            card = self.app._set_sections['auto']['card']
            self.app.after_idle(lambda: self.app._reveal(card))

    def open_recheck(self):
        if self.save_selection():
            self.close()
            self.app.do_recheck()

    def invalidate_result(self, *_):
        if self.result is not None and not self.busy:
            self.result = None
            self.preferred_pages = ()
            self.show_result()
            self.apply.configure(state='disabled')
            self.status.set('자료 선택이 변경되었습니다. 현재 자료로 규칙을 다시 생성하십시오.')

    def pick_template(self):
        path = filedialog.askopenfilename(parent=self, title='출력 양식 HWPX', filetypes=[('HWPX', '*.hwpx')])
        if path:
            select_template(self.template, self.layout, path)

    def pick_reference(self):
        path = filedialog.askopenfilename(parent=self, title='같은 책의 참고 OCR HWPX', filetypes=[('HWPX', '*.hwpx')])
        if path:
            self.reference.set(path)

    def save_selection(self):
        if (self.busy or self.app.running or vars(self.app).get('_active_input', 0) != 0
                or self.app._input_vars[0]['pdf'].get().strip() != self.pdf):
            messagebox.showinfo(self.title(), '원래 PDF를 선택하고 진행 중인 작업이 끝난 뒤 저장하십시오.', parent=self)
            return False
        if not self._valid_form():
            return False
        try:
            template, reference = self.template.get().strip(), self.reference.get().strip()
            if template:
                from .rule_request import template_summary
                template_summary(template)
            if reference:
                from .reference_ocr import ReferenceOCR
                ReferenceOCR(reference)
        except Exception as exc:
            messagebox.showerror(self.title(), '선택한 책 자료를 읽을 수 없습니다: ' + str(exc), parent=self)
            return False
        if self.app.v_template.get() != template:
            self.app.v_template.set(template)
        reference_variable = getattr(self.app, 'v_reference_hwpx', None)
        if reference_variable is not None and reference_variable.get() != reference:
            reference_variable.set(reference)
        previous_form = None
        if 'v_hwpx_auto_layout' in vars(self.app):
            previous_form = self.app._book_values()
            self.app._apply_book(self.form.values())
        previous_rules = getattr(self.app, '_hwpx_output_rules', {})
        previous_conversion = vars(self.app).get('_book_conversion_rules', {})
        previous_pdf = vars(self.app).get('_book_textlayer_pdf')
        previous_review = vars(self.app).get('_book_source_review')
        previous_bookmarks = vars(self.app).get('_book_hwpx_bookmarks')
        self.app._hwpx_output_rules = self._hwpx_values()
        self.app._book_conversion_rules = self._conversion_values()
        self.app._book_textlayer_pdf = self.companion.get()
        self.app._book_source_review = self.source_review.get()
        self.app._book_hwpx_bookmarks = self._bookmark_policy()
        if self.app._save_book(create=True) is False:
            self.app._hwpx_output_rules = previous_rules
            self.app._book_conversion_rules = previous_conversion
            self.app._book_textlayer_pdf = previous_pdf
            self.app._book_source_review = previous_review
            self.app._book_hwpx_bookmarks = previous_bookmarks
            if previous_form is not None:
                self.app._apply_book(previous_form)
            self.status.set('책 설정을 저장하지 못했습니다. 진행 기록의 저장 경로·오류를 확인하십시오.')
            return False
        if previous_form is not None:
            self.app._sync_run_card()
        self.status.set('이 책의 판독과 편집 설정을 저장했습니다. 창을 닫고 OCR이나 HWPX 출력을 시작하세요.')
        return True

    def reload_selection(self):
        self.template.set(self.app.v_template.get().strip())

    def choose_rule(self):
        if self.app.running or self.app._input_vars[0]['pdf'].get().strip() != self.pdf:
            messagebox.showinfo(self.title(), '원래 PDF를 선택하고 작업이 끝난 뒤 규칙을 고르십시오.', parent=self)
            return
        self.app.book_rules_menu(self.rules, on_selected=self.reload_selection)

    def edit_styles(self):
        if self.save_selection():
            self.app.edit_book_styles()

    def choose_pdf(self):
        if self.save_selection():
            self.close()
            self.app.choose_pdf()
            self.app.make_book_rule()

    def set_busy(self, busy):
        self.busy = busy
        self.form.set_busy(busy)
        for button in (self.generate, self.build_both, self.pick, self.manual, self.page_entry, self.template_entry,
                       self.reference_entry, self.reference_pick, self.save, self.rules, self.styles,
                       self.change_pdf, self.settings, self.recheck, self.sample, self.refine, self.norm,
                       self.recommend_hwpx, self.companion_check, *self.hwpx_controls):
            button.configure(state='disabled' if busy else 'normal')
        self.plan_box.configure(state='disabled' if busy else 'readonly')
        for control in self.conversion_controls:
            control.configure(state='disabled' if busy else 'readonly')
        self.layout_box.configure(state='disabled' if busy else 'readonly')
        self.bookmark_box.configure(state='disabled' if busy else 'readonly')
        self.cancel.configure(state='normal' if busy else 'disabled')
        self.apply.configure(state='normal' if not busy and self.result else 'disabled')

    def build_preview(self):
        if self.busy or self.app.running or not self._valid_form():
            return
        from .book_output import preview_document
        options = self._preview_options()
        page_spec = self.form.pages.get().strip()
        draft = self.result
        self.stop.clear()
        self.set_busy(True)
        self.cancel.configure(state='disabled')
        self.status.set('대표 쪽으로 HWPX 미리보기를 만드는 중입니다.')
        def worker():
            try:
                path, origin, numbers = preview_document(self.pdf, self.work_dir, options, self.preferred_pages,
                                                         analysis=draft, page_spec=page_spec)
                if self.stop.is_set():
                    path.unlink(missing_ok=True)
                else:
                    self.events.put(('sample', (path, origin, numbers, options, page_spec)))
            except Exception as exc:
                self.events.put(('error', str(exc)))
        threading.Thread(target=worker, name='book-output-preview', daemon=True).start()

    def analyze_and_build(self):
        if self.busy:
            return
        if self.result:
            self.apply_result(build=True)
        else:
            self.start(build=True)

    def start(self, *, build=False):
        if self.busy:
            return
        if self.app.running or self.app._input_vars[0]['pdf'].get().strip() != self.pdf:
            messagebox.showinfo(self.title(), '원래 PDF를 선택하고 진행 중인 작업이 끝난 뒤 규칙을 생성하십시오.', parent=self)
            return
        if not self._valid_form():
            return
        from .rule_generation import generate_rule
        self.build_after_analysis = build
        self.result = None
        self.show_result()
        self.stop.clear()
        self.set_busy(True)
        pages, template = self.pages.get(), self.template.get().strip()
        plan = next((key for key, label in self.plans.items() if self.plan.get() in (key, label)), '로컬만')
        reference = self.reference.get().strip()
        self.analysis_selection = (template, reference, pages)
        gemini_model = self.app.cfg.get('gemini_subscription_model') or None
        self.status.set('원본 구조 분석을 준비하고 있습니다…')
        def worker():
            try:
                result = generate_rule(self.pdf, template, pages, self.work_dir, plan=plan,
                                       gemini_model=gemini_model, stop=self.stop.is_set,
                                       cache_dir=rules_dir() / 'analysis_cache',
                                       reference_hwpx=reference,
                                       progress=lambda message: self.events.put(('status', message)))
                self.events.put(('done', result))
            except Exception as exc:
                self.events.put(('error', str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'status':
                    self.status.set(value)
                elif kind == 'error':
                    self.build_after_analysis = False
                    self.set_busy(False)
                    self.status.set('생성 중단: ' + value)
                elif kind == 'sample':
                    from .gui import open_path
                    self.set_busy(False)
                    path, origin, numbers, options, page_spec = value
                    if self._preview_options() != options or self.form.pages.get().strip() != page_spec:
                        path.unlink(missing_ok=True)
                        self.status.set('출력 설정이 바뀌었습니다. 미리보기를 다시 여십시오.')
                        continue
                    self.status.set(f'{origin} · PDF {", ".join(map(str, numbers))}쪽 미리보기')
                    try:
                        open_path(path)
                    except OSError:
                        messagebox.showinfo(self.title(), f'미리보기 파일을 열 수 있는 앱을 선택하십시오.\n{path}', parent=self)
                elif kind == 'done':
                    if getattr(self, 'analysis_selection', None) not in (None, (
                            self.template.get().strip(), self.reference.get().strip(), self.pages.get())):
                        self.result = None
                        self.build_after_analysis = False
                        self.set_busy(False)
                        self.status.set('분석 도중 책 자료가 변경되었습니다. 현재 자료로 다시 생성하십시오.')
                        continue
                    if self.stop.is_set():
                        self.build_after_analysis = False
                        self.set_busy(False)
                        self.status.set('생성을 중지했습니다. 규칙은 적용하지 않았습니다.')
                        continue
                    self.result = value
                    kinds = value.get('type_pages', {})
                    samples = set(value['coverage']['selected_pages'])
                    self.preferred_pages = tuple(dict.fromkeys(next((n for n in kinds[role] if n in samples), kinds[role][0]) for role in
                        ('차례', '목차', '색인', '본문', '각주', '문헌 목록', '제목') if kinds.get(role)))
                    self.show_result()
                    self.status.set('분석 완료. 결과를 미리 보거나 이 책에 적용할 수 있습니다.')
                    self.set_busy(False)
                    if self.build_after_analysis:
                        self.build_after_analysis = False
                        if self.apply_result(build=True):
                            return
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.poll_id = self.after(100, self.poll)

    def show_result(self):
        self.preview.configure(state='normal')
        self.preview.delete('1.0', 'end')
        if self.result is not None:
            value = self.result
            coverage = value['coverage']
            if coverage.get('selection') == 'quick_layout':
                analyzed = coverage['analyzed_pages']
                scope = f"PDF {coverage['page_count']}쪽 로컬 검사 · AI 대표 {len(analyzed)}쪽 검토"
                if analyzed:
                    scope += '\nAI 검토 쪽 ' + ', '.join(map(str, analyzed))
            else:
                scope = f"PDF {coverage['page_count']}쪽 중 지정한 {len(coverage['selected_pages'])}쪽 검토"
            text = [scope,
                    value['summary'], '출력에 적용할 규칙', ', '.join(
                        label for key, label in (('entry', '항목 제목'), ('commentary', '주석'),
                        ('source', '출전'), ('emphasis', '굵기'), ('styles', '스타일 연결'),
                        ('citation', '인용'), ('headings', '제목 단계'), ('page_types', '쪽 유형과 원본 목록 배치')) if value['rule'].get(key)
                    ) or '기본 문단 규칙', '확인할 항목', '\n'.join(value['warnings']) or '없음']
            types = [f"{kind} · {len(numbers)}쪽 · PDF {', '.join(map(str, numbers[:8]))}"
                     + (' 외' if len(numbers) > 8 else '')
                     for kind, numbers in value.get('type_pages', {}).items() if numbers]
            if types:
                text.extend(['발견한 쪽 유형', '\n'.join(types)])
            rule = value['rule']
            if 'field_labels' in rule:
                text.extend(['문단을 나눌 항목 표지', ', '.join(rule['field_labels']) or '확인된 항목 표지 없음'])
            if paper := rule.get('paper'):
                text.append(f"원본 기준 용지 {paper['width']:g} × {paper['height']:g} mm")
            if styles := (rule.get('styles') or {}).get('paragraph'):
                text.extend(['양식 스타일 연결', '\n'.join(
                    f'{role} → {names[0]}' for role, names in styles.items())])
            if self.include_json.get():
                text.extend(['규칙 JSON', json.dumps(value['rule'], ensure_ascii=False, indent=2)])
            self.preview.insert('1.0', '\n\n'.join(text))
        else:
            self.preview.tag_configure('hint', foreground='#52647C')
            self.preview.insert('1.0', '‘먼저 분석 결과 보기’를 누르면 이곳에서 제목과 문단의 편집 방식을 확인할 수 있습니다.', 'hint')
        self.preview.configure(state='disabled')

    def cancel_generation(self):
        self.stop.set()
        self.status.set('중지 요청 중… 완료 전까지 규칙을 적용하지 않습니다.')
        self.cancel.configure(state='disabled')

    def apply_result(self, *, build=False):
        if self.busy or not self.result:
            return
        if self.app.running or self.app._input_vars[0]['pdf'].get().strip() != self.pdf:
            messagebox.showinfo(self.title(), '선택한 PDF가 바뀌었거나 OCR이 실행 중입니다. 원래 PDF를 선택하고 작업이 끝난 뒤 적용하십시오.', parent=self)
            return
        if not self._valid_form():
            return False
        result = self.result
        template = result['rule']['template']
        if template and not Path(template).is_file():
            messagebox.showerror(self.title(), '생성에 사용한 양식 파일이 없습니다. 양식을 다시 선택해 생성하십시오.', parent=self)
            return
        from .rule_generation import save_generated
        try:
            path = save_generated(result, rules_dir())
            if 'v_hwpx_auto_layout' in vars(self.app):
                self.app._apply_book(self.form.values())
            if build:
                from .gui import MODE_LABELS
                if self.app.use_book_rule(str(path), save=False) is False:
                    return False
                self.app._mode_vars[0].set(MODE_LABELS['auto'])
                self.app._book_textlayer_pdf = True
                self.app.v_bold.set(False)
            elif self.app.use_book_rule(str(path)) is False:
                return False
            self.app._hwpx_output_rules = self._hwpx_values()
            self.app._book_conversion_rules = self._conversion_values()
            self.app._book_source_review = self.source_review.get()
            self.app._book_hwpx_bookmarks = self._bookmark_policy()
            reference_variable = getattr(self.app, 'v_reference_hwpx', None)
            if reference_variable is not None:
                reference_variable.set(result['inputs'].get('reference_hwpx', ''))
            if (reference_variable is not None or build) and self.app._save_book(create=True) is False:
                raise OSError('이 책의 결과 폴더에 설정을 저장할 수 없습니다.')
            self.reload_selection()
        except (OSError, ValueError) as exc:
            messagebox.showerror(self.title(), '규칙 저장 실패: ' + str(exc), parent=self)
            return
        self.status.set('새 규칙을 저장하고 이 책에 적용했습니다: ' + path.name)
        self.result = None
        self.apply.configure(state='disabled')
        if build:
            if not result['coverage']['analyzed_pages']:
                self.app._append('책 형식은 로컬 분석 결과를 적용했습니다. AI 대표 쪽 확인은 분석 보고서를 참조하십시오.\n')
            self.close()
            self.app.do_run()
        return True

    def close(self):
        self.stop.set()
        self.after_cancel(self.poll_id)
        for variable, trace_id in self.traces:
            variable.trace_remove('write', trace_id)
        self.traces.clear()
        self.destroy()
