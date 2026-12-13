"""Exercise each export with the same stored OCR and confirmed correction."""

from copy import deepcopy
import json
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf
import pytest

from ab_ocr.ocr import RecognitionResult
from yeone_ocr import cli, gui, state, textlayer
from yeone_ocr.comparison import ComparisonProject
from yeone_ocr.local_reading import reading_from_run
from yeone_ocr.output_recovery import digest
from yeone_ocr.state import Work


RAW = "판독 기록 玄黃"
CORRECTED = "확정 교정 天地"
EXPORTS = (("source", ".hwpx"), ("flow", ".hwpx"), ("textlayer", ".pdf"))
COMPLETION = {"문서 반영 완료", "파일 구조 검사 완료"}


def test_gui_uses_editable_layout_for_unspecified_settings_only():
    assert gui.DEFAULTS["layout"] == "flow" and gui.DEFAULTS["hwpx_auto_layout"]
    for settings, expected in (({"workers": 8}, "flow"), ({"layout": "source"}, "source"), ({"layout": "auto"}, "auto"),
                               ({"layout": "flow"}, "flow"), ({"layout": "page"}, "page")):
        assert gui.upgrade_config({**gui.DEFAULTS, **settings}, settings)["layout"] == expected
    assert cli.build_parser().parse_args(["build", "scan.pdf"]).layout == "page"


@pytest.fixture
def corrected_book(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "CANCEL", cli.threading.Event())
    source = tmp_path / "scan.pdf"
    with pymupdf.open() as original, pymupdf.open() as scan:
        page = original.new_page(width=300, height=200)
        page.insert_text((38, 84), "Scanned reading", fontsize=13)
        scan.new_page(width=300, height=200).insert_image(page.rect, pixmap=page.get_pixmap())
        scan.save(source)
    work = Work(str(source), str(tmp_path / "work"))
    project = ComparisonProject.open(source)
    raw = RecognitionResult(text=RAW, words=[{"text": RAW, "bbox": [37, 70, 130, 87],
                            "confidence": 99, "block": 1, "paragraph": 1, "line": 1}],
                            source_path=str(source), source_sha256=project.source_sha256,
                            page_number=1, image_width=300, image_height=200, engine_version="synthetic",
                            languages="kor+chi_tra", psm=6, duration_seconds=0, engine="tesseract").to_dict()
    project.add_result(raw)
    project.set_text(1, CORRECTED)
    comparison = work.dir / "confirmed.yeone-compare.json"
    project.save(comparison)
    reading = reading_from_run(raw, 1, "horizontal").model_dump()
    work.save_record(1, {"file": source.name, "pdf_page": 1, "mode": "horizontal_zh", "image_frame": "full-page",
                        "pass1": reading, "merged": reading, "crops": {},
                        "local_first": {"project_path": str(comparison), "source_sha256": project.source_sha256}})
    work.set_status(1, "1차 OCR 완료")
    originals = {path: path.read_bytes() for path in (source, comparison, work.record_path(1))}
    yield work, source
    assert {path: path.read_bytes() for path in originals} == originals


def export(work, source, mode, target, *flags):
    if mode == "textlayer":
        argv = ["textlayer", str(source), "--out", str(target)]
    else:
        argv = ["build", str(source), "--out", str(target.with_suffix("")), "--layout", mode,
                "--reuse-records", "--no-normalize", "--no-context", "--no-highlight"]
    args = cli.build_parser().parse_args([*argv, *flags])
    return args.fn(args, work)


def extract(path):
    if path.suffix == ".pdf":
        with pymupdf.open(path) as document:
            return " ".join(textlayer.own_text(document, 1))
    with ZipFile(path) as archive:
        section = ElementTree.fromstring(archive.read("Contents/section0.xml"))
        return "".join(node.text or "" for node in section.iter("{http://www.hancom.co.kr/hwpml/2011/paragraph}t"))


@pytest.mark.parametrize("mode,suffix", EXPORTS)
def test_export_uses_confirmed_correction(corrected_book, mode, suffix):
    work, source = corrected_book
    target = work.out_dir / f"export{suffix}"
    assert export(work, source, mode, target) == 0
    actual = "".join(extract(target).split())
    assert "".join(CORRECTED.split()) in actual
    assert "".join(RAW.split()) not in actual
    if mode != "textlayer":
        state_after = work.load_state()
        assert COMPLETION <= set(state_after["pages"]["1"]["statuses"])
        assert state_after["last_build"]["layout"] == mode
        assert state_after["last_build"]["outputs"] == [target.name]


@pytest.mark.parametrize("mode,suffix", EXPORTS)
def test_export_uses_image_verified_repairs_on_confirmed_text(corrected_book, mode, suffix):
    work, source = corrected_book
    before = work.records([1], repair=False)[0]
    project = ComparisonProject.load(before["local_first"]["project_path"], source_path=source)
    raw = project.page(1)["runs"][0]["raw"]
    confirmed = deepcopy(before["merged"])
    confirmed["regions"] = reading_from_run(raw, 1, "horizontal", text=CORRECTED).model_dump()["regions"]
    region = deepcopy(confirmed["regions"][0])
    verified = "원본 대조 乾坤"
    region["paragraphs"][0]["columns"][0]["text"] = verified
    repair = {"schema": 1, "source_sha256": project.source_sha256,
              "pages": [{"pdf_page": 1, "merged_sha256": digest(confirmed),
                         "changes": [{"region_ids": [region["id"]], "regions": [region],
                                      "evidence": {"method": "source-image-checked", "image_sha256": "a" * 64,
                                                   "note": "synthetic source review"}}]}]}
    manifest = work.dir / "output_repairs.json"
    manifest.write_text(json.dumps(repair, ensure_ascii=False), encoding="utf-8")
    target = work.out_dir / f"repaired{suffix}"
    assert export(work, source, mode, target) == 0
    assert "".join(verified.split()) in "".join(extract(target).split())
    assert json.loads(manifest.read_text(encoding="utf-8")) == repair


@pytest.mark.parametrize("mode,suffix", EXPORTS)
@pytest.mark.parametrize("failure", ["verification", "locked"])
def test_failed_export_preserves_previous_output_and_state(corrected_book, monkeypatch, mode, suffix, failure):
    work, source = corrected_book
    target = work.out_dir / f"export{suffix}"
    assert export(work, source, mode, target) == 0
    prior = {path: path.read_bytes() for path in work.out_dir.iterdir() if path.is_file()}
    # A failed export should neither replace earlier results nor mark the new attempt complete.
    work.set_status(1, "1차 OCR 완료", remove=list(COMPLETION))
    state_before = work.state_path.read_bytes()

    if failure == "locked":
        replace = state.os.replace

        def replace_locked_target(staged, destination):
            if Path(destination) == target:
                raise PermissionError("simulated locked target")
            return replace(staged, destination)

        monkeypatch.setattr(state.os, "replace", replace_locked_target)
    elif mode == "flow":
        monkeypatch.setattr(cli, "check_hwpx_file", lambda *a, **k: [{"level": "error", "rule": "simulated"}])
    elif mode == "source":
        monkeypatch.setattr(ZipFile, "testzip", lambda self: "simulated")
    else:
        monkeypatch.setattr(textlayer, "own_text", lambda *a: ["simulated mismatch"])

    assert export(work, source, mode, target) == 1
    assert {path: path.read_bytes() for path in work.out_dir.iterdir()} == prior
    assert work.state_path.read_bytes() == state_before


def test_source_layout_companion_cannot_replace_input_pdf(corrected_book):
    work, source = corrected_book
    target = source.with_suffix(".hwpx")
    before = work.state_path.read_bytes()
    assert export(work, source, "source", target, "--textlayer-pdf") == 1
    assert not target.exists()
    assert work.state_path.read_bytes() == before
