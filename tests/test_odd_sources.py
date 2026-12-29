"""Originals out of the ordinary: broken, locked or empty files, a folder of pictures, very large pages, long names."""
import io
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
import pymupdf
import pytest

from ab_ocr import ocr
from yeone_ocr import cli, comparison_storage, local_first, output_names
from yeone_ocr.comparison import ComparisonProject
from yeone_ocr.result_versions import latest_document
from yeone_ocr.state import Work
from yeone_ocr.pdfio import UnreadablePDF, open_pdf, parse_pages, rebuilt


def _pdf(path, pages=2, size=(595, 842), **save):
    with pymupdf.open() as doc:
        for number in range(pages):
            doc.new_page(width=size[0], height=size[1]).insert_text((60, 90), f"PAGE {number + 1}")
        doc.save(path, **save)
    return path


def test_a_file_that_is_no_readable_pdf_is_explained_without_a_traceback(tmp_path, capsys):
    (tmp_path / "빈.pdf").write_bytes(b"")
    (tmp_path / "글.pdf").write_text("PDF가 아니다", encoding="utf-8")
    _pdf(tmp_path / "암호.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="a", user_pw="b")
    for name, words in (("빈.pdf", "0바이트"), ("글.pdf", "PDF로 읽을 수 없는"), ("암호.pdf", "암호가 걸린")):
        with pytest.raises(UnreadablePDF, match=words):
            open_pdf(str(tmp_path / name))
        assert cli.main(["run", "--work", str(tmp_path / "w"), str(tmp_path / name)]) == 2
        assert f"오류: " in (said := capsys.readouterr().out) and words in said


def test_a_pdf_cut_short_is_copied_into_one_that_can_be_saved(tmp_path):
    whole = _pdf(tmp_path / "a.pdf", 3).read_bytes()
    (tmp_path / "b.pdf").write_bytes(whole[:whole.rindex(b"xref")])
    with open_pdf(str(tmp_path / "b.pdf")) as doc:
        assert doc.is_repaired
        clean, lost = rebuilt(doc)
        assert lost == []
        assert [page.get_text().strip() for page in clean] == [page.get_text().strip() for page in doc]
        assert not pymupdf.open("pdf", clean.tobytes()).is_repaired


def test_a_damaged_pdf_keeps_its_bookmarks_and_its_size(tmp_path):
    picture = io.BytesIO(); Image.effect_noise((400, 400), 90).save(picture, "PNG")
    with pymupdf.open() as doc:
        xref = 0
        for _ in range(12):
            page = doc.new_page(); xref = page.insert_image(page.rect, stream=picture.getvalue() if not xref else None, xref=xref)
        doc.set_toc([[1, "첫 장", 1], [1, "둘째 장", 7]])
        data = doc.tobytes()
    with pymupdf.open("pdf", data[:data.rindex(b"startxref")]) as doc:
        assert doc.is_repaired
        clean, lost = rebuilt(doc)
        assert not lost and [row[1] for row in clean.get_toc()] == ["첫 장", "둘째 장"]
        assert len(clean.tobytes(garbage=3)) < 1.5 * len(data)


def test_a_book_of_many_objects_is_saved_in_seconds(tmp_path):
    from yeone_ocr.textlayer import searchable_pdf
    with pymupdf.open() as doc:
        doc.new_page()
        for number in range(6000):
            doc.update_object(xref := doc.get_new_xref(), f"<</Kept {number}>>")
            doc.xref_set_key(doc[0].xref, f"K{number}", f"{xref} 0 R")
        doc.save(tmp_path / "many.pdf")
    with pymupdf.open(tmp_path / "many.pdf") as doc, patch.object(pymupdf.Document, "save", autospec=True, side_effect=pymupdf.Document.save) as save:
        from yeone_ocr.schema import PageReading
        searchable_pdf(doc, [1], lambda n: (PageReading(pdf_page=1), Image.new("L", (300, 400)), (0, 0, 595, 842), False), tmp_path / "out.pdf")
        assert save.call_args.kwargs["garbage"] == 2 and (tmp_path / "out.pdf").is_file()


def test_lines_without_a_place_still_make_a_page_searchable(tmp_path):
    from yeone_ocr.schema import PageReading
    from yeone_ocr.textlayer import _check_line_collisions, _spread, plan_page
    import numpy as np
    for vertical in (False, True):
        page = PageReading.model_validate({"pdf_page": 1, "regions": [
            {"id": f"line-{n}", "k": "본문", "bbox": [0, 0, 1000, 1000], "dir": "세로" if vertical else "가로",
             "paras": [{"cols": [{"n": 1, "t": "天地玄黃宇宙洪荒"}]}]} for n in range(18)]})
        lines = plan_page(_spread(page, vertical), np.zeros((800, 600), bool), (0, 0, 600, 800), None, vertical)
        _check_line_collisions(lines, 1)
        assert len(lines) == 18


def test_a_folder_of_pictures_is_made_into_a_document_through_its_pdf(tmp_path):
    folder = tmp_path / "그림"; folder.mkdir()
    for number in (1, 2):
        Image.new("RGB", (300, 400), "white").save(folder / f"{number}.png")
    work, args, seen = SimpleNamespace(dir=tmp_path / "w", pdf_path=str(folder)), SimpleNamespace(pdf=str(folder), work=None), []
    work.dir.mkdir()
    (work.dir / "source.json").write_text('{"sha256": "abc"}', encoding="utf-8")

    @cli._from_folder
    def build(args, work=None, doc=None):
        with pymupdf.open(args.pdf) as again:
            seen.append((Path(args.pdf).name, len(again), Path(args.pdf).read_bytes() == (work.dir / "local-input" / "abc.pdf").read_bytes()))
        return 0
    with open_pdf(str(folder)) as doc:
        assert build(args, work, doc) == 0
    assert seen == [("그림.pdf", 2, True)] and args.pdf == str(folder)


def test_corrections_of_a_folder_are_found_again(tmp_path):
    source = _pdf(tmp_path / "s.pdf")
    project = ComparisonProject.open(source)
    project.save(tmp_path / "p.yeone-compare.json")
    (tmp_path / "그림").mkdir()
    assert Path(ComparisonProject.load(tmp_path / "p.yeone-compare.json", source_path=tmp_path / "그림").source_path) == source


def test_a_very_large_page_is_read_at_a_scale_that_fits(tmp_path):
    details = {}
    size = ocr._render_uncached(_pdf(tmp_path / "big.pdf", 1, (9000, 9000)), tmp_path / "big.png", 1, 300, details=details)
    assert size[0] * size[1] <= ocr.MAX_PIXELS and details["requested_dpi"] == 300 and details["render_dpi"] < 300
    picture = io.BytesIO(); Image.new("L", (2480, 3508), 255).save(picture, "PNG")
    for name, drawn in (("scan", False), ("drawn", True)):   # one point for each pixel of the scan; the same under drawn letters
        with pymupdf.open() as doc:
            page = doc.new_page(width=2480, height=3508); page.insert_image(page.rect, stream=picture.getvalue())
            if drawn:
                page.insert_text((60, 90), "small print")
            doc.save(tmp_path / f"{name}.pdf")
        size = ocr._render_uncached(tmp_path / f"{name}.pdf", tmp_path / f"{name}.png", 1, 300)
        assert (max(size) <= 3510) != drawn and size[0] * size[1] <= ocr.MAX_PIXELS
    # what could be rendered before is rendered the same: readings made of it keep their places
    assert ocr._render_uncached(_pdf(tmp_path / "a2.pdf", 1, (1240, 1754)), tmp_path / "a2.png", 1, 300)[0] in (5166, 5167)
    details = {}                                              # an ordinary page is made as before
    assert ocr._render_uncached(_pdf(tmp_path / "a4.pdf", 1), tmp_path / "a4.png", 1, 300, details=details) == (2480, 3509)
    assert details["render_dpi"] == 300 and "requested_dpi" not in details


def test_long_names_are_cut_to_what_the_system_can_save(tmp_path):
    long = "긴이름" * 60
    for windows in (False, True):
        with patch.object(output_names, "_limited", lambda: windows):
            folder = output_names.result_folder(Path("/책") / (long + ".pdf"))
            stem = output_names.book_stem(folder / "out", long + ".pdf")
            assert folder.name.endswith("_YeonE_OCR") and stem.startswith("긴이름") and stem != long
            size = (lambda name: len(name)) if windows else (lambda name: len(name.encode()))      # Windows counts characters
            assert size(folder.name) <= 255 and size((stem + " - 261228_101010_normalization.json")) <= 255
            if windows:
                assert len(str(folder / "out" / stem)) + output_names.ROOM <= output_names.FULL_PATH
            assert output_names.result_folder(Path("/책/짧은 책.pdf")).name == "짧은 책_YeonE_OCR"
            work = tmp_path / f"w{windows}"; (work / "out").mkdir(parents=True)
            assert re.fullmatch(output_names.names_pattern(long), stem)
            if windows:
                continue                                     # Linux itself cannot save as many bytes
            made = work / "out" / (stem + " - 261228_101010.hwpx"); made.write_bytes(b"x")
            assert latest_document(tmp_path / (long + ".pdf"), work, ".hwpx") == made       # the app finds what was saved
            assert output_names.latest_document_path(work / "out", long + ".pdf", ".hwpx") == made
    assert output_names.short_name(long + "가", 60) != output_names.short_name(long + "나", 60)
    moved = "옮긴책" * 15                                      # cut under a long path, then moved to a short one with its book
    cut = tmp_path / (output_names.short_name(moved, 40) + "_YeonE_OCR"); cut.mkdir()
    assert output_names.result_folder(tmp_path / (moved + ".pdf")) == cut
    kept = tmp_path / ("책" * 40 + "_YeonE_OCR"); kept.mkdir()     # a folder already there under its whole name stays in use
    with patch.object(output_names, "_limited", lambda: True), patch.object(output_names, "FULL_PATH", len(str(tmp_path)) + 140):
        assert output_names.result_folder(tmp_path / ("책" * 40 + ".pdf")) == kept


def test_the_document_after_quick_correction_needs_no_api_key(tmp_path):
    from yeone_ocr import gui_quick_review
    started, asked = [], []
    (tmp_path / "readings").mkdir(); (tmp_path / "source.json").write_text("{}", encoding="utf-8")
    (tmp_path / "readings" / "p001.json").write_text("{}", encoding="utf-8")
    app = SimpleNamespace(running=False, _need_pdf=lambda: True, pdf=lambda: "책.pdf", _pages=lambda: [], _build_opts=lambda: ["--layout", "flow"],
                          _prepare_env=lambda: asked.append(app._env_need_key) or True, start=lambda argv, label, **kw: started.append(argv))
    with patch("yeone_ocr.gui.App._result_editors_ready", return_value=True), patch("yeone_ocr.gui.App._corrections_ok", return_value=True), \
            patch("yeone_ocr.gui.template_ok", return_value=True), patch("yeone_ocr.gui.preset_ok", return_value=True):
        gui_quick_review._make_document(app, tmp_path)
    assert asked == [False]
    assert started == [["build", "책.pdf", "--work", str(tmp_path), "--reuse-records", "--layout", "flow", "--no-context-model"]]


def test_a_pdf_that_can_be_searched_already_is_still_saved(tmp_path):
    from yeone_ocr.textlayer import searchable_pdf
    source = _pdf(tmp_path / "a.pdf", 1)
    record = {"pdf_page": 1, "regions": [{"kind": "본문", "bbox": [90, 90, 110, 300], "reading_direction": "가로",
                                          "paragraphs": [{"columns": [{"col_from_right": 1, "text": "PAGE 1"}]}]}]}
    with pymupdf.open(source) as doc:
        result = searchable_pdf(doc, [1], lambda n: (Image.new("RGB", (595, 842), "white"), record["regions"]), tmp_path / "b.pdf",
                                save_already_searchable=True)
    assert (tmp_path / "b.pdf").is_file(), result


def test_a_page_the_only_engine_read_nothing_on_is_not_an_error(monkeypatch):
    from yeone_ocr import automatic_ocr, local_first
    from yeone_ocr.comparison import NoEngineLeft
    first = {"completed": ["tesseract"], "skipped": [], "errors": {}, "selection": {}}

    def read(project, number, **options):
        if "tesseract" in (options.get("exclude") or ()):
            raise NoEngineLeft("선택한 문서 종류를 읽을 로컬 엔진이 없습니다.")
        return first
    monkeypatch.setattr(automatic_ocr, "run_automatic_page", read)
    monkeypatch.setattr(local_first, "_engine_options", lambda args, pool, quick, skip=(): {"exclude": tuple(skip)})
    args = SimpleNamespace(local_profile="mixed", mode="horizontal_zh", dpi=300, force=False)
    outcome = local_first._recognize_page(SimpleNamespace(dirty=False), 1, args, None, SimpleNamespace(maybe=None), old=None,
                                          quick=True, fast=None, vote=False)
    assert outcome is first


@pytest.mark.parametrize("damage", [lambda data: b"", lambda data: data[:len(data) // 2], lambda data: bytes(len(data))])
def test_a_damaged_engine_file_is_kept_beside_and_the_book_goes_on(tmp_path, damage):
    from yeone_ocr import local_first
    source = tmp_path / "book.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(source)
    work = Work(source, tmp_path / "w")
    (work.dir / "readings").mkdir(parents=True, exist_ok=True)
    (work.dir / "readings" / "p001.json").write_text("{}", encoding="utf-8")
    path = Path(local_first._project(source, work).project_path)
    broken = damage(path.read_bytes())
    path.write_bytes(broken)
    assert local_first._project(source, work).page_count == 1
    kept, = path.parent.glob("손상-*")
    assert (kept / path.name).read_bytes() == broken and (kept / "readings" / "p001.json").is_file()
    assert local_first._project(source, work).page_count == 1 and len(list(path.parent.glob("손상-*"))) == 1


def test_a_full_disk_and_a_stop_while_the_script_is_looked_at_are_told_not_thrown(tmp_path, monkeypatch, capsys):
    import errno
    from ab_ocr.ocr import OCRCancelled
    source = tmp_path / "book.pdf"
    source.write_bytes(b"x")
    for fault, code, told in ((OSError(errno.ENOSPC, "No space left on device", "a.png"), 2, "저장 공간이 모자라"),
                              (PermissionError(errno.EACCES, "denied", "a.hwpx"), 2, "권한이 없습니다"),
                              (OCRCancelled("인식을 취소했습니다."), 130, "중지")):
        monkeypatch.setattr(cli, "cmd_build", lambda args, fault=fault: (_ for _ in ()).throw(fault), raising=True)
        assert cli.main(["build", str(source)]) == code
        assert told in capsys.readouterr().out
    monkeypatch.setattr(cli, "cmd_build", lambda args: (_ for _ in ()).throw(FileNotFoundError(errno.ENOENT, "gone", "a")))
    with pytest.raises(FileNotFoundError):
        cli.main(["build", str(source)])


@pytest.mark.parametrize("calls,touched,whole", [(13, False, True), (12, False, False), (100, True, False)])
def test_a_page_with_too_many_doubts_is_left_for_one_whole_reading(tmp_path, monkeypatch, calls, touched, whole):
    from yeone_ocr import local_first
    record = {"pdf_page": 1, "pipeline": local_first.POLICY, "merged": {"regions": []},
              "local_first": {"review": {"whole_page": True}} if calls > local_first.WHOLE_PAGE_CALLS else {"review": {}}}
    monkeypatch.setattr(local_first, "_book_records", lambda work, count: [record])
    monkeypatch.setattr(local_first, "_untouched", lambda *a: not touched)
    lines = []
    found = local_first._pages_to_repair(None, None, [1], 1, SimpleNamespace(log=lines.append))
    assert found == ([1] if whole else []) and bool(lines) is whole


def test_a_picture_under_a_pdf_name_is_refused_not_a_crash(tmp_path):
    source = tmp_path / "사진.pdf"
    Image.new("RGB", (90, 120), "white").save(source, "JPEG")
    with pytest.raises(UnreadablePDF, match="내용이 PDF가 아닙니다"):
        open_pdf(str(source))


def test_a_book_named_from_the_current_folder_is_found(tmp_path, monkeypatch):
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(tmp_path / "book.pdf")
    (tmp_path / "w").mkdir()
    ComparisonProject.open(tmp_path / "book.pdf").save(tmp_path / "w" / "a.yeone-compare.json")
    monkeypatch.chdir(tmp_path)
    assert ComparisonProject.load("w/a.yeone-compare.json", source_path="book.pdf").source_path == (tmp_path / "book.pdf").resolve()


def test_original_layout_of_a_book_found_to_be_vertical_still_gives_a_document(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_check_document", lambda args: seen.append(args.layout) or "멈춤")
    args = SimpleNamespace(layout="source", mode="vertical", pdf="b.pdf", work=None)
    assert cli.cmd_build.__wrapped__.__wrapped__(args) == 2
    assert seen == ["page"] and args.layout == "source"


@pytest.mark.parametrize("margin", [4, 40, 150])
def test_print_filling_a_coarse_page_is_not_wiped_out(tmp_path, margin):
    page = np.full((1100, 900), 215.0)
    for row in range(margin, 1100 - margin - 30, 48):
        for column in range(margin, 900 - margin - 26, 32):
            page[row:row + 4, column:column + 26] = page[row + 13:row + 17, column:column + 26] = page[row:row + 30, column + 11:column + 15] = 50
    print_ = page < 100
    page += np.random.default_rng(1).normal(0, 12, page.shape)
    image = tmp_path / "p.png"
    Image.fromarray(page.clip(0, 255).astype("uint8")).convert("RGB").save(image)
    assert ocr._calm(image, {})
    calm = np.asarray(Image.open(image).convert("L"))
    assert (calm[print_] < 160).mean() > 0.9


@pytest.mark.parametrize("name,data", [("없음.png", b"no picture"), ("빈.jpg", b""), ("잘림.png", None), ("잘림.jpg", None)])
def test_a_damaged_picture_is_named(tmp_path, name, data):
    if data is None:
        buffer = io.BytesIO()
        Image.effect_noise((300, 300), 40).save(buffer, "PNG" if name.endswith("png") else "JPEG")
        data = buffer.getvalue()[:len(buffer.getvalue()) // 2]
    (tmp_path / name).write_bytes(data)
    with pytest.raises(UnreadablePDF, match=re.escape(name)):
        open_pdf(str(tmp_path / name))
    assert cli.main(["run", str(tmp_path / name), "--work", str(tmp_path / "w")]) == 2
    (tmp_path / "빈 폴더").mkdir()
    with pytest.raises(UnreadablePDF, match="이미지가 없습니다"):
        open_pdf(str(tmp_path / "빈 폴더"))


def test_page_ranges_as_people_write_them():
    assert parse_pages("1~3, 5쪽，7", 9) == [1, 2, 3, 5, 7]
    assert parse_pages("2 – 4", 9) == [2, 3, 4] and parse_pages("8-", 9) == [8, 9] and parse_pages("", 2) == [1, 2]
    for wrong in ("abc", "1-2-3", "-"):
        with pytest.raises(UnreadablePDF, match="쪽 범위"):
            parse_pages(wrong, 9)


def test_a_damaged_page_of_a_long_book_is_found_and_the_finished_texts_stay(tmp_path):
    with pymupdf.open() as doc:
        for _ in range(70):
            doc.new_page(width=90, height=90)
        doc.save(tmp_path / "b.pdf")
    work = Work(str(tmp_path / "b.pdf"), str(tmp_path / "w"))
    work.ensure_source(300)
    project = local_first._project(tmp_path / "b.pdf", work)
    assert not local_first._broken_project(project.project_path)
    for number, status in ((1, "reviewed"), (2, "pending")):
        merged = {"regions": [{"text": "고친 글"}]}
        work.save_record(number, {"pdf_page": number, "pipeline": local_first.POLICY, "merged": merged,
                                  "derived_reading_sha256": local_first._digest(merged), "local_first": {"edited": False, "review": {"status": status}}})
    with closing(sqlite3.connect(project.project_path)) as database:
        database.execute("INSERT INTO pages VALUES (3, zeroblob(40), 40, 'x')")
        database.commit()
    assert local_first._broken_project(project.project_path)
    again = local_first._project(tmp_path / "b.pdf", work)
    assert not local_first._broken_project(again.project_path) and len(list((tmp_path / "w" / "comparison").glob("손상-*"))) == 1
    assert local_first._protected_record(work, 1, work.load_record(1)) and not local_first._protected_record(work, 2, work.load_record(2))


def test_a_file_on_a_network_drive_has_a_uri_sqlite_takes(tmp_path):
    class Share:
        def __init__(self, path): pass
        def as_uri(self): return "file://server/share/a%20b"
    with patch.object(comparison_storage, "Path", Share):
        assert comparison_storage.file_uri("x") == "file:////server/share/a%20b"
    assert comparison_storage.file_uri(tmp_path / "a b") == (tmp_path / "a b").as_uri()


def test_a_record_with_places_outside_the_page_keeps_its_text(tmp_path):
    import json
    from yeone_ocr.state import Work
    work = Work(tmp_path)
    work.readings_dir.mkdir(parents=True, exist_ok=True)
    region = lambda box, kind="본문": {"id": "a", "kind": kind, "bbox": box, "paragraphs": [{"columns": [{"col_from_right": 0, "text": "산은 높다."}]}]}
    boxes = [[0, 0, 0, 0], [-1, -20, 1200, 300], None, ["x", 0, 1, 1], [5, 5, 9, 9]]
    record = {"pdf_page": 1, "merged": {"pdf_page": 1, "regions": [region(b) for b in boxes] + [region([1, 1, 2, 2], "주석")]}}
    work.record_path(1).write_text(json.dumps(record), encoding="utf-8")
    from yeone_ocr.schema import PageReading
    page = PageReading.model_validate(work.load_record(1)["merged"])
    assert [r.paragraphs[0].columns[0].text for r in page.regions] == ["산은 높다."] * 6
    assert page.regions[1].bbox == [0, 0, 1000, 300] and page.regions[4].bbox == [5, 5, 9, 9]
    table = {"id": "", "kind": "표", "bbox": [1, 1, 2, 2], "paragraphs": None, "table_rows": [{"cells": ["인삼", "12"]}]}
    title = {"id": "t", "kind": "장제목", "bbox": [1, 1, 2, 2], "title_text": "제1장 산"}
    merged = {"pdf_page": 3, "regions": [table, "?", title]}
    work.record_path(3).write_text(json.dumps({"pdf_page": 3, "merged": merged, "pipeline": local_first.POLICY, "derived_reading_sha256": local_first._digest(merged)}), encoding="utf-8")
    kept = work.load_record(3)
    assert [r["kind"] for r in kept["merged"]["regions"]] == ["단순표", "제목"] and not local_first._protected_record(work, 3, kept)
    work.record_path(3).unlink()
    work.record_path(2).write_text(json.dumps({"pdf_page": 2, "merged": {"pdf_page": 2, "regions": ["?"]}}), encoding="utf-8")
    assert work.load_record(2) is None and [r["pdf_page"] for r in work.records()] == [1]      # set aside, to be read again


def test_a_full_drive_is_told_in_plain_words_whoever_was_writing():
    from yeone_ocr.cli import disk_trouble
    told = disk_trouble(pymupdf.mupdf.FzErrorSystem("code=2: cannot fwrite: No space left on device"))
    assert "저장 공간" in told and "저장 공간" in disk_trouble(OSError(27, "File too large"))
    assert "같은 이름의 파일" in disk_trouble(FileExistsError(17, "File exists", "/a/out"))
    assert disk_trouble(pymupdf.mupdf.FzErrorFormat("code=7: no objects found")) is None and disk_trouble(ValueError("x")) is None
