"""Incremental OCR progress, interrupted checkpoints and review cache invariants."""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from yeone_ocr import local_first, state
from yeone_ocr.state import Work, read_status_snapshot
from yeone_ocr.status_journal import CHECKPOINT, FILENAME

READ = "1차 OCR 완료"
NEED = "판독 확인 필요"
HUMAN = "원본 대조 완료(사람)"


@pytest.fixture
def work(tmp_path):
    w = Work(str(tmp_path / "sample.pdf"), tmp_path / "work")
    w.ensure_pages(range(1, 100), 99)
    return w


def test_one_sync_per_page_and_bounded_checkpoints(work):
    saves = []
    publish = state.write_atomic
    with patch.object(state, "write_atomic", lambda p, data: saves.append(p) or publish(p, data)), work.status_batch():
        for n in range(1, CHECKPOINT + 3):
            work.set_statuses(n, [READ, NEED])
            work.set_status(n, READ)
        assert len(saves) == 1
        assert read_status_snapshot(work.dir)["pages"][str(CHECKPOINT + 2)]["statuses"] == [READ, NEED]
        assert work.statuses(CHECKPOINT + 2) == [READ, NEED]
    assert saves == [work.state_path, work.state_path]
    assert not (work.dir / FILENAME).exists()
    assert work.load_state()["pages"][str(CHECKPOINT + 2)]["statuses"] == [READ, NEED]


def test_cancellation_consolidates_completed_work(work):
    with pytest.raises(KeyboardInterrupt), work.status_batch():
        work.set_status(1, READ)
        raise KeyboardInterrupt
    assert json.loads(work.state_path.read_text("utf8"))["pages"]["1"]["statuses"] == [READ]
    assert not (work.dir / FILENAME).exists()


def test_failed_checkpoint_torn_tail_and_fresh_reader(work):
    with pytest.raises(OSError), patch.object(state, "write_atomic", side_effect=OSError("disk full")), work.status_batch():
        work.set_status(1, READ)
        work.set_status(2, NEED)
    path = work.dir / FILENAME
    with path.open("ab") as f:
        f.write(b'["torn",4,')
    assert state.page_marks(work.dir, [1, 2]) == {1: "remain", 2: "fail"}
    other = Work(work.pdf_path, work.dir, initialize=False)
    assert other.statuses(1) == [READ]
    assert other.statuses(2) == [NEED]
    with other.status_batch():
        other.set_status(3, READ)
    assert not path.exists()
    assert list(work.dir.glob(FILENAME + ".broken*"))
    assert work.statuses(3) == [READ]
    assert work.statuses(1) == [READ]


def test_checkpoint_applied_before_log_cleanup_respects_manual_removal(work):
    path = work.dir / FILENAME
    with work.status_batch():
        work.set_statuses(1, [READ, NEED])
        pending = path.read_bytes()
        work.set_status(1, HUMAN, remove=[NEED], note="직접 확인")
        # Crash between atomic state replacement and removal of the now-applied batch.
        path.write_bytes(pending)
        assert work.statuses(1) == [READ, HUMAN]
        work.set_status(2, READ)
    page = work.load_state()["pages"]["1"]
    assert page["statuses"] == [READ, HUMAN]
    assert page["notes"] == ["직접 확인"]


def test_workers_and_separate_work_instances_keep_manual_marks(work):
    second = Work(work.pdf_path, work.dir, initialize=False)
    with work.status_batch(), second.status_batch():
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda n: work.set_status(n, READ), range(1, 41)))
            list(pool.map(lambda n: second.set_status(n, NEED), range(1, 41)))
        second.set_status(5, HUMAN, note="검수", remove=[NEED])
        work.set_status(5, "영역 분류 완료")
    assert all(work.statuses(n) == [READ, NEED] for n in range(1, 41) if n != 5)
    assert work.statuses(5) == [READ, HUMAN, "영역 분류 완료"]
    assert work.load_state()["pages"]["5"]["notes"] == ["검수"]


def test_other_process_exits_without_checkpoint(work):
    with work.status_batch():
        work.set_status(1, READ)
        child = subprocess.run([sys.executable, "-B", "-c", """
from yeone_ocr.state import Work
import os, sys
w = Work('sample.pdf', sys.argv[1], initialize=False)
with w.status_batch():
    assert w.statuses(1) == ['1차 OCR 완료']
    w.set_status(2, '1차 OCR 완료')
    os._exit(44)
""", str(work.dir)], timeout=30, check=False, cwd=Path(__file__).resolve().parents[1])
        assert child.returncode == 44
        assert work.statuses(2) == [READ]
        work.set_status(3, NEED)
    assert work.statuses(2) == [READ]
    assert work.statuses(3) == [NEED]


def test_changed_input_archives_uncheckpointed_flags(tmp_path):
    path = tmp_path / "source.png"
    Image.new("RGB", (30, 30), "white").save(path)
    work = Work(str(path), tmp_path / "w")
    work.ensure_pages([1])
    with pytest.raises(OSError), patch.object(state, "write_atomic", side_effect=OSError("disk full")), work.status_batch():
        work.set_status(1, READ)
    Image.new("RGB", (30, 30), "black").save(path)
    work.ensure_source()
    assert work.statuses(1) == ["미처리"]
    archive, = (work.dir / "archives").iterdir()
    assert read_status_snapshot(archive)["pages"]["1"]["statuses"] == [READ]


def test_contrast_off_invalidates_preview_and_reuses_plain(work, tmp_path):
    from ab_ocr import ocr
    source = tmp_path / "gray.png"
    img = Image.new("RGB", (40, 30), (120, 120, 120))
    ImageDraw.Draw(img).rectangle([5, 5, 20, 20], fill=(140, 140, 140))
    img.save(source)
    project = SimpleNamespace(source_path=source, source_sha256=ocr.stable_file_sha256(source))

    def save(mode, *, render=True):
        args = SimpleNamespace(local_enhance=mode, dpi=300)
        with ocr.input_enhancement(None if mode == "none" else mode):
            local_first._save_record(project, 1, args, work, 0, {}, render=render)
        with Image.open(work.page_image_path(1)) as page:
            return page.convert("L").getextrema()

    def record(*_):
        return {"merged": {"uncertain": []}, "local_first": {"ai_proposals": []}}

    with patch.object(local_first, "_record", record), patch.object(ocr, "render_page_png", wraps=ocr.render_page_png) as render:
        assert save("contrast") == (0, 255)
        assert save("none") == (120, 140)
        assert save("none", render=False) == (120, 140)
        assert save("none") == (120, 140)
        assert render.call_count == 2
        os.utime(work.page_image_path(1), (1234567890, 1234567890))
        assert save("none") == (120, 140)
        assert render.call_count == 3
