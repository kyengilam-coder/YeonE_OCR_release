"""Durable page-status additions between atomic whole-book checkpoints.

OCR only appends automatic flags. Notes, human decisions and removals are
checkpointed immediately. The caller holds the work folder's writer lock.
"""
from __future__ import annotations

import json
import os
import uuid
import zlib
from pathlib import Path

FILENAME = "page-status.jsonl"
CHECKPOINT = 64
APPLIED = "_status_checkpoint"


def _stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def merge_flags(state, number, flags, updated):
    page = state.setdefault("pages", {}).setdefault(str(number), {"statuses": [], "notes": []})
    statuses = [s for s in page["statuses"] if s != "미처리"]
    page["statuses"] = list(dict.fromkeys([*statuses, *flags]))
    page["updated"] = updated


def replay(state, path):
    """Replay complete checksummed entries. A torn append never hides earlier pages."""
    from .state import HUMAN_ONLY, STATUSES
    allowed = set(STATUSES) - HUMAN_ONLY - {"미처리"}
    batch = None
    count = 0
    damaged = False
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, 0, False
    for row in data.split(b"\n"):
        if not row:
            continue
        try:
            body, check = row.rsplit(b"\t", 1)
            if str(zlib.crc32(body)).encode() != check:
                raise ValueError
            token, page, flags, updated = json.loads(body)
            if (not isinstance(token, str) or not token or type(page) is not int or page < 1
                    or not isinstance(flags, list) or not flags or not set(flags) <= allowed
                    or not isinstance(updated, str)):
                raise ValueError
            if token == state.get(APPLIED):  # snapshot installed before log removal
                continue
            if batch is not None and batch != token:
                raise ValueError
        except (TypeError, ValueError, RecursionError):
            damaged = True
            continue
        batch = token
        merge_flags(state, page, flags, updated)
        count += 1
    return batch, count, damaged


def read_status_snapshot(work_dir):
    """Read-only view for the GUI and evaluation. Never repairs or creates files."""
    folder = Path(work_dir)
    path = folder / "state.json"
    for _ in range(3):
        before = _stamp(path)
        state = json.loads(path.read_text(encoding="utf-8-sig"))
        replay(state, folder / FILENAME)
        if before == _stamp(path):
            return state
    raise OSError("쪽 상태를 저장하고 있습니다. 잠시 후 다시 확인하세요.")


class StatusJournal:
    def __init__(self, state_path):
        self.snapshot = state_path
        self.path = state_path.with_name(FILENAME)
        self.invalidate()

    def invalidate(self):
        self.state = None
        self.version = None
        self.batch = None
        self.count = 0
        self.damaged = False

    def _version(self):
        return _stamp(self.snapshot), _stamp(self.path)

    def current(self, load_base):
        """Re-read after a checkpoint or another Work/process changing either file."""
        if self.state is None or self.version != self._version():
            state = load_base()
            self.batch, self.count, self.damaged = replay(state, self.path)
            self.state = state
            self.version = self._version()
        return self.state

    def append(self, number, flags, updated):
        # An interrupted cleanup may leave the already committed batch behind.
        # Drop its rows before starting the next batch so a second crash cannot
        # reintroduce flags a human has already cleared.
        mode = "ab" if self.batch or self.damaged else "wb"
        if self.path.is_symlink():
            raise ValueError("쪽 상태 기록에 바로 가기 파일을 사용할 수 없습니다.")
        if not self.batch:
            self.batch = uuid.uuid4().hex
        data = json.dumps((self.batch, number, flags, updated), ensure_ascii=False,
                          separators=(",", ":")).encode()
        # A leading newline isolates a torn final row from subsequent updates.
        row = b"\n" + data + b"\t" + str(zlib.crc32(data)).encode() + b"\n"
        try:
            with self.path.open(mode, buffering=0) as stream:
                if stream.write(row) != len(row):
                    raise OSError("쪽 상태를 끝까지 저장하지 못했습니다.")
                os.fsync(stream.fileno())
        except BaseException:
            self.invalidate()
            raise
        merge_flags(self.state, number, flags, updated)
        self.count += 1
        self.version = self._version()

    def checkpoint(self, state, publish, warn):
        """Keep the log until the replacement state file has been installed."""
        from .state import free_name
        if self.batch:
            state = {**state, APPLIED: self.batch}
        publish(self.snapshot, json.dumps(state, ensure_ascii=False, indent=1))
        try:
            if self.damaged:
                saved = free_name(self.path.with_name(FILENAME + ".broken"))
                os.replace(self.path, saved)
                warn(f"주의: 손상된 쪽 상태 기록은 {saved.name}에 보관하고 온전한 변경만 반영했습니다.")
            elif self.version and self.version[1] is not None:
                self.path.unlink(missing_ok=True)
        except PermissionError:
            # Windows can temporarily block cleanup while a reader holds the file.
            warn("쪽 상태는 저장했습니다. 임시 진행 기록은 다음 저장 때 정리합니다.")
        finally:
            self.invalidate()
