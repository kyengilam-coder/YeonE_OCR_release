"""Drive the publication buttons and worker argument parser without starting Tk or a worker."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pymupdf
import pytest

from yeone_ocr import cli, gui, gui_hwpx_layout as layout
from yeone_ocr.state import INTERNAL_DIR


class Value:
    def __init__(self, parent=None, value=None):
        self.value = value

    def set(self, value):
        self.value = value

    def get(self):
        return self.value


def button(parent, text, command, **kwargs):
    settings = dict(text=text, state="normal")
    return SimpleNamespace(pack=Mock(), invoke=command, configure=settings.update, cget=settings.get)


@pytest.fixture
def app(tmp_path, monkeypatch):
    pdf = tmp_path / "원본.pdf"
    with pymupdf.open() as doc:
        for _ in range(10):
            doc.new_page()
        doc.save(pdf)
    work = tmp_path / INTERNAL_DIR
    (work / "readings").mkdir(parents=True)
    (work / "source.json").write_text("{}")
    for n in (1, 3, 4, 6, 7, 8, 9, 10):
        (work / "readings" / f"p{n:04d}.json").write_text("{}")
    app = SimpleNamespace(
        pdf=lambda: str(pdf), selected_result_work=lambda: work, running=False,
        cfg={}, colors={"PANEL":"white"}, px=int, buttons=[], _btn=button, b_hwpx_export=Mock(),
        _need_pdf=lambda: True, _prepare_env=lambda: True, mode_key=lambda: "horizontal",
        layout_key=lambda: "flow", preset_ref=lambda: "basic", v_template=Value(value=""),
        v_hwpx_auto_layout=Value(value=True), v_pages=Value(value="2-10"),
        _pages=lambda: gui.App._pages(app), start=Mock(), do_run=Mock(), _open_result=Mock(),
        winfo_screenwidth=lambda: 1200, actions={}, field=Value(value=""), messages=Mock(NO="no"))
    app._build_opts = lambda: ["--layout", "flow", "--preset", "basic", "--hwpx-publication",
                                "--source-review", "--textlayer-pdf"]
    app.field.pack = Mock()
    app.field.focus_set = Mock()
    app.field.delete = lambda *_: app.field.set("")
    app.field.insert = lambda _, spec: app.field.set(spec)
    app.messages.askyesno.return_value = False
    monkeypatch.setattr(layout, "messagebox", app.messages)
    monkeypatch.setattr(layout, "tk", SimpleNamespace(
        Frame=Mock(), Toplevel=Mock(), StringVar=Value, BooleanVar=Value))
    monkeypatch.setattr(layout, "ttk", SimpleNamespace(
        Checkbutton=Mock(), Frame=Mock(), Label=Mock(), Radiobutton=Mock(), Combobox=Mock(),
        Entry=lambda _: app.field, Button=lambda _, text, command: app.actions.setdefault(text, button(_, text, command))))
    monkeypatch.setattr(gui, "Tip", Mock())
    for target, names in ((gui.App, ("_result_editors_ready", "_corrections_ok")),
                          (gui, ("template_ok", "preset_ok"))):
        for name in names:
            monkeypatch.setattr(target, name, lambda *_: True)
    layout.add_controls(app, Mock())
    layout.sync_controls(app)
    return app


def dispatch(app):
    app.start.assert_called_once()
    argv, label = app.start.call_args.args
    assert argv[0] == "build" and "--reuse-records" in argv
    assert argv.count("--hwpx-resume") == argv.count("--no-context-model") == 1
    assert "--textlayer-pdf" not in argv and "--source-review" not in argv
    parsed = cli.build_parser().parse_args(argv)
    assert cli._check_document(parsed) is None
    assert parsed.hwpx_publication and parsed.hwpx_resume
    assert parsed.pages == app.v_pages.get() and Path(parsed.work) == app.selected_result_work()
    assert not parsed.hwpx_layout_ai and not parsed.hwpx_design_instruction
    return label, parsed


def test_buttons_and_quality_report(app, monkeypatch, tmp_path):
    controls = app.b_edit_resume, app.b_edit_repair, app.b_edit_quality
    assert [b.cget("text") for b in controls] == ["편집 이어하기", "AI 자동 보완…", "편집 결과"]
    assert all(b.cget("state") == "normal" for b in controls)
    app.running = True
    layout.sync_controls(app)
    assert all(b.cget("state") == "disabled" for b in controls)
    app.running = False
    app.mode_key = lambda: "vertical"
    layout.sync_controls(app)
    assert [b.cget("state") for b in controls] == ["normal", "disabled", "normal"]      # vertical books are edited too; only the AI design is for level print
    monkeypatch.setattr(gui.ResultNavigation, "_result_file", lambda *_: tmp_path / "결과.hwpx")
    app.b_edit_quality.invoke()
    app.messages.showinfo.assert_called_once()
    app._open_result.assert_not_called()
    report = tmp_path / "결과_quality.html"
    report.touch()
    app.b_edit_quality.invoke()
    app._open_result.assert_called_once_with(report)


@pytest.mark.parametrize("cached", [False, True])
def test_resume_reuses_ocr_without_authorizing_an_ai_request(app, cached):
    if cached:
        progress = app.selected_result_work() / "publication-progress"
        progress.mkdir()
        (progress / "pages.sqlite3").touch()
    else:
        app.b_edit_resume.invoke()
        assert app.messages.askyesno.call_args.kwargs["default"] == "no"
        app.start.assert_not_called()
        app.messages.askyesno.return_value = True
    app.b_edit_resume.invoke()
    label, args = dispatch(app)
    assert label == "편집 이어하기" and not args.hwpx_repair_ai and not args.hwpx_repair_pages
    assert app.messages.askyesno.call_count == (0 if cached else 2)


def test_resume_needs_readings(app, monkeypatch):
    monkeypatch.setattr(layout, "recorded_pages", lambda _: [])
    app.b_edit_resume.invoke()
    app.messages.showinfo.assert_called_once()
    app.messages.askyesno.assert_not_called()
    app.start.assert_not_called()


@pytest.mark.parametrize("bad", ["", " ", "0", "1", "2", "3,5", "3-6", "6-5", "6-", "6,,7", "11"])
def test_repair_cannot_extend_scope_or_use_missing_readings(app, bad):
    app.b_edit_repair.invoke()
    app.field.set(bad)
    app.actions["전송 범위 확인…"].invoke()
    app.messages.showerror.assert_called_once()
    app.messages.askyesno.assert_not_called()
    app.start.assert_not_called()
    app.do_run.assert_not_called()


def test_repair_consent_required_and_scoped_to_one_export(app):
    app.b_edit_repair.invoke()
    assert not app.field.get()
    app.actions["출력 범위 전체 입력"].invoke()
    assert app.field.get() == "3-4,6-10"
    # Declining a broad request must allow a narrower selection before retrying.
    submit = app.actions["전송 범위 확인…"].invoke
    submit()
    assert app.messages.askyesno.call_args.kwargs["default"] == "no"
    notice = app.messages.askyesno.call_args.args[1]
    for fragment in ("3-4,6-10", "7쪽", "이미지", "OCR", "영역 번호", "한 번", "ChatGPT"):
        assert fragment in notice
    app.start.assert_not_called()
    app.do_run.assert_not_called()
    app.field.set("7,3,7,6")
    app.messages.askyesno.return_value = True
    submit()
    assert app.messages.askyesno.call_count == 2
    assert "3,6-7" in app.messages.askyesno.call_args.args[1]
    label, args = dispatch(app)
    assert label == "AI 자동 보완" and args.hwpx_repair_ai == "chatgpt" and args.hwpx_repair_pages == "3,6-7"
    app.start.reset_mock()
    app.b_edit_resume.invoke()
    _, resumed = dispatch(app)
    assert not resumed.hwpx_repair_ai and not resumed.hwpx_repair_pages


def test_repair_refuses_a_split_export(app):
    app._build_opts = lambda: ["--split", "10"]
    app.b_edit_repair.invoke()
    app.messages.showerror.assert_called_once()
    app.messages.askyesno.assert_not_called()
    app.start.assert_not_called()


def test_full_scope_rejects_invalid_output_range(app):
    app.v_pages.set("3-x")
    app.b_edit_repair.invoke()
    app.actions["출력 범위 전체 입력"].invoke()
    app.messages.showerror.assert_called_once()
    assert not app.field.get()
    app.messages.askyesno.assert_not_called()
    app.start.assert_not_called()


def test_changed_document_cancels_pending_scope(app):
    app.b_edit_repair.invoke()
    app.field.set("3")
    app.pdf = lambda: "다른 원본.pdf"
    app.actions["전송 범위 확인…"].invoke()
    app.messages.askyesno.assert_not_called()
    app.start.assert_not_called()
    app.do_run.assert_not_called()


def test_start_from_local_ocr_only_for_confirmed_request(app, monkeypatch):
    monkeypatch.setattr(layout, "recorded_pages", lambda _: [])
    app.b_edit_repair.invoke()
    app.actions["출력 범위 전체 입력"].invoke()
    assert app.field.get() == "2-10"
    app.messages.askyesno.return_value = True
    app.actions["전송 범위 확인…"].invoke()
    app.start.assert_not_called()
    app.do_run.assert_called_once()
    request = app.do_run.call_args.kwargs["ai_layout"]
    assert request.repair and request.pages == "2-10" and not request.instruction
    assert "로컬 OCR" in app.messages.askyesno.call_args.args[1]


@pytest.mark.parametrize("options", [
    ["--hwpx-repair-ai", "chatgpt"],
    ["--hwpx-repair-pages", "3-4"],
    ["--hwpx-repair-ai", "claude", "--hwpx-repair-pages", "1,3"],
    ["--hwpx-resume", "--split", "5"],
])
def test_cli_also_rejects_incomplete_or_unsupported_requests(app, options):
    args = cli.build_parser().parse_args(["build", app.pdf(), *app._build_opts(), *app._pages(), *options])
    assert cli._check_document(args)
