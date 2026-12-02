"""AI-guided HWPX output refinement: proposals are checked, previewed, undoable and saved only on request."""
import json
from pathlib import Path
from zipfile import ZipFile

import pymupdf
import pytest

from yeone_ocr import output_refinement as refine
from yeone_ocr.state import load_book_settings, save_book_settings

HEAD = '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"><hh:styles>' \
       '<hh:style id="0" name="바탕글"/><hh:style id="1" name="제목-장"/></hh:styles></hh:head>'


def fake_hwpx(path, paragraphs):
    body = "".join(f'<hp:p styleIDRef="{style}"{" pageBreak=\"1\"" if brk else ""}><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>'
                   for style, brk, text in paragraphs)
    with ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", HEAD)
        archive.writestr("Contents/section0.xml",
                         f'<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
                         f'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">{body}</hs:sec>')


class FakeWriter:
    """Builds a tiny HWPX from the rule given on the option list (chapter headings become 제목-장)."""
    def __init__(self, tmp_path, text="卷一 天地玄黃"):
        self.tmp, self.text, self.calls = tmp_path, text, []

    def __call__(self, pdf, work_dir, options, preferred):
        self.calls.append(list(options))
        rule = json.loads(Path(options[options.index("--preset") + 1]).read_text(encoding="utf-8")) \
            if "--preset" in options else {}
        chapters = (rule.get("headings") or {}).get("chapter", [])
        title, body = self.text.split(" ", 1)
        out = self.tmp / f"built-{len(self.calls)}.hwpx"
        fake_hwpx(out, [("1" if title in chapters else "0", "--hwpx-no-front-pages" not in options, title), ("0", False, body)])
        return out, "저장된 OCR", [1]


@pytest.fixture
def book(tmp_path):
    pdf = tmp_path / "책.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((30, 60), "卷一", fontname="china-t", fontsize=18)
    page.insert_text((30, 100), "天地玄黃", fontname="china-t", fontsize=12)
    doc.save(pdf)
    doc.close()
    work = tmp_path / "책_YeonE_OCR" / "작업자료"
    work.mkdir(parents=True)
    rule = tmp_path / "rule.json"
    rule.write_text(json.dumps({"schema": 1, "id": "mine", "label": "내 책"}), encoding="utf-8")
    return pdf, work, rule


def test_answer_parsing_accepts_chat_text_and_rejects_unsafe_changes():
    answer = refine.parse_answer('네, 이렇게 바꾸겠습니다.\n```json\n{"summary": "장 제목", '
                                 '"rule_patch": {"headings": {"chapter": ["卷一"]}}, "settings": {"hwpx_front_pages": false}}\n```')
    assert answer["rule_patch"] == {"headings": {"chapter": ["卷一"]}}
    assert answer["settings"] == {"hwpx_front_pages": False}
    encoded = refine.parse_answer(json.dumps({"summary": "", "rule_patch_json": "{}", "settings_json": "{}",
                                              "warnings": [], "questions": ["?"], "text_requests": []}))
    assert encoded["questions"] == ["?"]
    for bad in ('{"summary": "", "rule_patch": {"template": "x.hwpx"}}',          # program-owned rule field
                '{"summary": "", "settings": {"template": "x.hwpx"}}',            # path settings are not the AI's
                '{"summary": "", "settings": {"layout": "page"}}',                 # comparison layout is not a target
                '{"summary": "", "run": "rm -rf"}', "아무 JSON 없음"):
        with pytest.raises(refine.RefinementError):
            refine.parse_answer(bad)


def test_merge_patch_follows_json_merge_patch():
    rule = {"schema": 1, "headings": {"chapter": ["a"], "section": ["b"]}, "citation": {"mode": "separate"}}
    merged = refine.merge_patch(rule, {"headings": {"section": None, "chapter": ["c"]}, "citation": None})
    assert merged == {"schema": 1, "headings": {"chapter": ["c"]}}
    assert rule["headings"]["section"] == ["b"]                       # the input is not changed


def test_turns_preview_check_text_undo_and_apply_only_on_request(book, tmp_path):
    pdf, work, rule_file = book
    loaded = save_book_settings(work, {"layout": "flow", "preset": str(rule_file), "hwpx_front_pages": True}, create=True)
    writer = FakeWriter(tmp_path)
    session = refine.Session.start(pdf, work, loaded, build=writer)
    text, images = session.request("卷 제목을 장 제목으로 해 주세요")
    assert "卷 제목을 장 제목으로" in text and "현재 책 규칙 JSON" in text and images     # page image to attach
    turn = session.apply_answer("卷 제목을 장 제목으로", json.dumps(
        {"summary": "卷一을 장 제목으로", "rule_patch": {"headings": {"chapter": ["卷一"]}}}), build=writer)
    assert turn["text_check"]["same"]
    assert any("[제목-장] 卷一" in line for line in turn["structure_diff"])
    assert "--preset" in writer.calls[-1] and "--layout" in writer.calls[-1]
    assert load_book_settings(work)["preset"] == str(rule_file)       # nothing saved to the book yet

    second = session.apply_answer("내지 새 쪽 끄기", '{"summary": "끔", "settings": {"hwpx_front_pages": false}}', build=writer)
    assert "--hwpx-no-front-pages" in writer.calls[-1] and second["n"] == 2
    assert session.undo() == 1
    assert session.state()[1]["hwpx_front_pages"] is True
    reopened = refine.Session.load(session.folder)                      # the conversation survives a restart
    assert reopened.data["current"] == 1 and len(reopened.turns) == 2

    saved = reopened.apply_to_book(loaded)
    applied = Path(saved["preset"])
    assert applied.parent.name == "book_files" and json.loads(applied.read_text(encoding="utf-8"))["headings"] == {"chapter": ["卷一"]}
    assert load_book_settings(work)["hwpx_front_pages"] is True        # the undone turn was not applied
    assert (work / "book_files" / "rule.json").is_file()               # the book keeps its own copy


def test_text_changes_are_reported(book, tmp_path):
    pdf, work, rule_file = book
    writer = FakeWriter(tmp_path)
    session = refine.Session.start(pdf, work, {"layout": "flow", "preset": str(rule_file)}, build=writer)
    writer.text = "卷一 天地玄黄"                                          # a character changed in the output
    turn = session.apply_answer("변환", '{"summary": "번체", "settings": {"hwpx_convert_traditional": "off"}}', build=writer)
    assert not turn["text_check"]["same"] and turn["text_check"]["expected"]
    writer.text = "卷一 天地"
    turn = session.apply_answer("제목", '{"summary": "제목", "rule_patch": {"headings": {"chapter": ["卷一"]}}}', build=writer)
    assert turn["text_check"]["removed"] == 2 and not turn["text_check"]["expected"]


def test_changed_source_stops_the_session(book, tmp_path):
    pdf, work, rule_file = book
    session = refine.Session.start(pdf, work, {"layout": "flow", "preset": str(rule_file)}, preview=False)
    with pymupdf.open(pdf) as doc:
        doc.new_page()
        doc.saveIncr()
    with pytest.raises(refine.RefinementError):
        session.apply_answer("x", '{"summary": ""}', build=FakeWriter(tmp_path))


def test_answer_through_a_connected_client(book, tmp_path):
    pdf, work, rule_file = book
    session = refine.Session.start(pdf, work, {"layout": "flow", "preset": str(rule_file)}, build=FakeWriter(tmp_path))
    sent = {}

    class Client:
        def request(self, *, model_name, system, prompt, images, schema):
            sent.update(system=system, prompt=prompt, images=images, schema=schema)
            return json.dumps({"summary": "장", "rule_patch_json": '{"headings": {"chapter": ["卷一"]}}', "settings_json": "{}",
                               "warnings": [], "questions": [], "text_requests": ["3쪽 天을 夭로"]})
    turn = session.send("卷 제목", Client(), "test-model", build=FakeWriter(tmp_path))
    assert sent["schema"] is refine.ANSWER_SCHEMA and len(sent["images"]) == 1 and "untrusted" in sent["system"]
    assert turn["source"] == "ai:test-model" and turn["text_requests"] == ["3쪽 天을 夭로"]


def test_real_preview_writer_builds_each_turn(book):
    pdf, work, rule_file = book
    session = refine.Session.start(pdf, work, {"layout": "flow", "preset": str(rule_file)}, pages=[1])
    turn = session.apply_answer("장 제목", '{"summary": "장", "rule_patch": {"headings": {"chapter": ["卷一"]}}}')
    preview = session.preview_path()
    assert preview.is_file() and preview.suffix == ".hwpx"
    assert any("卷一" in line for line in refine.structure_summary(preview))
    assert turn["text_check"]["same"]


def test_window_options_lose_only_what_the_session_sets():
    options = ["--mode", "horizontal_zh", "--layout", "flow", "--preset", "a.json", "--template", "t.hwpx",
               "--no-bold", "--hwpx-no-front-pages", "--no-traditional", "--hwpx-bookmarks", "none", "--pages", "1-3"]
    assert refine.strip_document_options(options) == ["--mode", "horizontal_zh", "--pages", "1-3"]
    built = refine.output_options({"layout": "flow", "template": "t.hwpx", "bold_split": False, "hwpx_front_pages": False,
                                   "hwpx_convert_traditional": "default"}, Path("r.json"), ["--mode", "horizontal_zh"],
                                  {"hwpx_convert_traditional": False})
    assert built[:2] == ["--mode", "horizontal_zh"] and "--no-traditional" in built and "--no-bold" in built
    assert built[built.index("--preset") + 1] == "r.json" and "--hwpx-no-front-pages" in built


def test_sending_needs_a_connected_plan_and_never_falls_back_to_a_paid_key(book, tmp_path, monkeypatch):
    from yeone_ocr import subscriptions
    pdf, work, rule_file = book
    session = refine.Session.start(pdf, work, {"layout": "flow", "preset": str(rule_file)}, build=FakeWriter(tmp_path))
    monkeypatch.setattr(subscriptions, "pick", lambda plan: (None, "로그인된 구독 없음"))
    with pytest.raises(refine.RefinementError, match="직접 주고받기"):
        refine.send_with_plan(session, "卷 제목", "auto")
    made = {}

    class Plan:
        def __init__(self, plan, **kwargs):
            made.update(plan=plan, **kwargs)
    monkeypatch.setattr(subscriptions, "pick", lambda plan: ("claude", ""))
    monkeypatch.setattr(subscriptions, "Session", Plan)
    monkeypatch.setattr(subscriptions, "model", lambda plan: "plan-model")
    monkeypatch.setattr(refine.Session, "send", lambda self, instruction, client, model: (instruction, model))
    assert refine.send_with_plan(session, "卷 제목", "claude") == ("卷 제목", "plan-model")
    assert made["plan"] == "claude" and made["api"] is None


def test_command_line_round_trip_with_the_real_writer(book, tmp_path, capsys):
    from yeone_ocr import cli
    pdf, work, rule_file = book
    run = lambda *args: cli.main(["refine", *args[:1], str(pdf), *args[1:], "--work", str(work)])
    assert run("status") == 2                                            # nothing started yet
    assert run("start", "--preset", str(rule_file), "--pages", "1") == 0
    assert run("request", "卷 제목을 장 제목으로", "--out", str(tmp_path / "요청문.txt")) == 0
    assert "卷 제목을 장 제목으로" in (tmp_path / "요청문.txt").read_text(encoding="utf-8")
    answer = tmp_path / "답.json"
    answer.write_text('AI 답입니다.\n```json\n{"summary": "장 제목", "rule_patch": {"headings": {"chapter": ["卷一"]}}}\n```',
                      encoding="utf-8")
    assert run("apply", "--answer", str(answer)) == 0                   # the instruction of the last request
    session = refine.Session.load(refine.sessions(work)[0])
    assert session.turns[0]["instruction"] == "卷 제목을 장 제목으로" and session.preview_path().is_file()
    assert run("undo") == 0 and run("commit") == 2                       # nothing left to apply after undo
    assert run("redo") == 0 and run("commit") == 0
    saved = load_book_settings(work)
    assert json.loads(Path(saved["preset"]).read_text(encoding="utf-8"))["headings"] == {"chapter": ["卷一"]}
    assert run("apply", "--answer", str(answer)) == 2                    # no pending instruction any more
