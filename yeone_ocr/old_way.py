"""Pages read in the earlier way (whole paragraphs from an API, no places of the lines), read again in today's way.

The earlier record is set aside in readings/old-way/ first. It gives way only to a page the AI read to the end;
where no AI could, the earlier text comes back. Pages a person corrected are never read again."""
from __future__ import annotations

import json
from pathlib import Path

from .garbled import read_by_ai
from .state import free_name, write_atomic_with

FOLDER = "old-way"


def is_old_way(record) -> bool:
    return bool(isinstance(record, dict) and record.get("merged") and not record.get("local_first")
                and not record.get("pipeline") and record.get("reader") != "mock")


def old_way_pages(work_dir) -> list[int]:
    """Quickly, from the files alone: for the window, before a run."""
    from .gui_run_start import recorded_pages
    out, aside = [], set(waiting(work_dir))
    for number in recorded_pages(work_dir):
        if number in aside:
            out.append(number)
            continue
        try:
            data = (Path(work_dir) / "readings" / f"p{number:03d}.json").read_bytes()
        except OSError:
            continue
        if b'"merged"' in data and b'"local_first"' not in data and b'"pipeline"' not in data and b'"reader": "mock"' not in data:
            out.append(number)
    return out


def _content(reading):
    """What a person can change of a page: its text, and what each part of it is."""
    page = [getattr(reading, name) or "" for name in ("print_page", "running_header", "page_label", "page_note")]
    return page, [(r.kind, r.title_level, r.title_text or "", [(p.continues_from_previous, [c.text for c in p.columns]) for p in r.paragraphs],
                   [list(row.cells) for row in r.table_rows]) for r in reading.regions]


def _repaired(work) -> set:
    """Pages whose output a person restored against the original: bound to the text as it was."""
    try:
        pages = json.loads((work.dir / "output_repairs.json").read_text(encoding="utf-8-sig")).get("pages")
        return {int(p["pdf_page"] if isinstance(p, dict) else p) for p in pages}
    except FileNotFoundError:
        return set()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def corrected(work, number, record) -> bool:
    """Does the text hold a person's correction? When it cannot be told, yes."""
    if record.get("human_edits") or "원본 대조 완료(사람)" in work.statuses(number):
        return True
    if not record.get("pass1"):
        return True
    from .adjudicate import apply_adjudications
    from .cli import fill_page_marks, merge_passes
    from .schema import PageReading, RegionReread
    from .text_policy import record_fold_zh, record_text_policy
    try:
        again, _stats = merge_passes(PageReading.model_validate(record["pass1"]),
                                     {k: RegionReread.model_validate(v) for k, v in (record.get("pass2") or {}).items()},
                                     text_policy=record_text_policy(record), fold_zh=record_fold_zh(record))
        fill_page_marks(again)
        apply_adjudications(again, record.get("adjudications"))
        return _content(again) != _content(PageReading.model_validate(record["merged"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return True


def set_aside(work, pages) -> tuple[set[int], list[int]]:
    """(pages to read again, pages kept for the person's corrections)."""
    chosen, kept, repaired = set(), [], _repaired(work)
    for number in pages:
        record = work.load_record(number)
        if not is_old_way(record):
            continue
        if repaired is None or number in repaired or corrected(work, number, record):
            kept.append(number)
            continue
        folder = work.readings_dir / FOLDER
        folder.mkdir(exist_ok=True)
        data = work.record_path(number).read_bytes()
        write_atomic_with(folder / work.record_path(number).name, lambda path, data=data: Path(path).write_bytes(data))
        chosen.add(number)
    return chosen, kept


def waiting(work_dir) -> list[int]:
    """Pages set aside by a run that was cut off: their earlier text is still to come back."""
    return sorted(int(p.stem[1:]) for p in (Path(work_dir) / "readings" / FOLDER).glob("p*.json") if p.stem[1:].isdigit())


def _by_person(work, number, record) -> bool:
    if record.get("human_edits") or "원본 대조 완료(사람)" in work.statuses(number):
        return True
    path = (record.get("local_first") or {}).get("project_path")
    if not path or not Path(path).is_file():
        return False
    from .comparison import ComparisonProject
    from .local_first import _human_edited
    with ComparisonProject.load(path, lazy_pages=True).peek(number) as page:
        return _human_edited(page)


def settle(work) -> tuple[list[int], list[int]]:
    """After a run, and before anything is made of the records should one have been cut off:
    (pages now read in today's way, pages given back). Nothing a person did since is written over."""
    done, back = [], []
    for number in waiting(work.dir):
        path = work.readings_dir / FOLDER / work.record_path(number).name
        record = work.load_record(number)
        first = (record or {}).get("local_first") or {}
        if is_old_way(record):                                 # not reached; if it differs, it was corrected since
            if work.record_path(number).read_bytes() != path.read_bytes():
                _keep(work, path)
            else:
                path.unlink()
            back.append(number)
        elif record and (read_by_ai(record) or (first.get("review") or {}).get("status") == "blank-page" or _by_person(work, number, record)):
            _keep(work, path)
            done.append(number)
        else:
            work.backup_record(number)
            path.replace(work.record_path(number))
            back.append(number)
    return done, back


def _keep(work, path):
    previous = work.readings_dir / "prev"
    previous.mkdir(exist_ok=True)
    path.replace(free_name(previous / path.name))


def settle_quietly(work, log):
    """settle(), told in the log; what cannot be settled now stays set aside for the next time."""
    try:
        done, back = settle(work)
    except (OSError, ValueError) as exc:
        log(f"주의: 예전 기록을 정리하지 못했습니다({exc}). readings/old-way/ 에 남아 있으며 다음에 정리합니다.")
        return
    if done:
        log(f"  새 방식으로 바꿔 저장한 쪽 {len(done)}")
    if back:
        log(f"  AI가 끝까지 읽지 못한 {len(back)}쪽은 예전 기록을 그대로 씁니다. OCR을 다시 시작하면 이어서 바꿉니다.")
