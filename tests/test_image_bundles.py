"""Exercise the image-workspace file contract on offline synthetic inputs."""
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from PIL import Image

from yeone_ocr import image_bundle, pdfio
from yeone_ocr.bundle_files import make_bundle


def _png(tmp_path, name, color):
    path = tmp_path / name
    Image.new("L", (48, 64), color).save(path)
    return path


def _make(sources, notify=lambda item: None):
    return make_bundle(sources, False, notify)[0]


def test_full_fingerprint_catches_an_edit_outside_all_three_legacy_samples(tmp_path):
    large = tmp_path / "large.bmp"
    inputs = [large, _png(tmp_path, "small.png", 123)]
    with Image.new("RGB", (2000, 2000), "white") as image:
        image.save(large)
        original = _make(inputs)
        before = large.stat().st_size
        image.paste("black", (0, 150, 2000, 300))
        image.save(large)
    assert large.stat().st_size == before > 8 << 20
    edited = _make(inputs)
    assert original != edited
    with pymupdf.open(edited) as new, pymupdf.open(original) as old:
        assert pdfio.page_image(new, 1)[0].getpixel((30, 180)) == (0, 0, 0)
        assert pdfio.page_image(old, 1)[0].getpixel((30, 180)) == (255, 255, 255)


def test_changed_pdf_kept_with_its_results_and_a_verified_sibling_is_reused(tmp_path):
    inputs = [_png(tmp_path, "one.png", 21), _png(tmp_path, "two.png", 56)]
    path = _make(inputs)
    saved = path.read_bytes()
    other = _make(inputs[::-1])
    path.write_bytes(other.read_bytes())
    changed = path.read_bytes()
    corrected = _make(inputs)
    assert corrected != path and corrected.read_bytes() == saved
    assert path.read_bytes() == changed
    assert _make(inputs) == corrected
    assert not list(tmp_path.glob("*.part"))


def test_loading_failure_or_changing_source_does_not_publish(tmp_path):
    inputs = [_png(tmp_path, "one.png", 72), _png(tmp_path, "two.png", 136)]

    def modify_while_building(item):
        if item[1:3] == ("prog", 1):
            inputs[0].write_bytes(b"changed")

    with pytest.raises(ValueError, match="변경"):
        _make(inputs, modify_while_building)
    assert set(tmp_path.iterdir()) == set(inputs)


def test_pdf_file_writes_do_not_serialize_the_whole_document_in_memory(tmp_path):
    inputs = [_png(tmp_path, "one.png", 72), _png(tmp_path, "two.png", 136)]
    with patch.object(pymupdf.Document, "tobytes", side_effect=AssertionError("full copy")):
        path = _make(inputs)
        output = tmp_path / "appended.pdf"
        image_bundle.save_sources_as_pdf([path, *inputs], output)
    with pymupdf.open(output) as doc:
        assert [pdfio.page_image(doc, i)[0].convert("L").getpixel((0, 0)) for i in (1, 2, 3, 4)] == [72, 136, 72, 136]


def test_file_write_failure_preserves_existing_destination(tmp_path):
    source = _png(tmp_path, "one.png", 72)
    target = tmp_path / "book.pdf"
    target.write_bytes(b"previous")

    def broken_save(doc, name, **options):
        Path(name).write_bytes(b"partial")
        raise OSError("synthetic write error")

    with patch.object(pymupdf.Document, "save", broken_save), pytest.raises(OSError):
        pdfio.save_images_as_pdf([source], target)
    assert target.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {target, source}
