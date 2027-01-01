"""Restartable page analysis. Only local decisions are stored, never provider credentials."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3

from . import __version__

# Newest first. Revisit when the stored page decisions change schema.
_COMPATIBLE = {"1.2.83": ("1.2.82",), "1.2.84": ("1.2.83", "1.2.82"),
               "1.2.85": ("1.2.84", "1.2.83", "1.2.82"),
               "1.2.86": ("1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.87": ("1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.88": ("1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.89": ("1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.90": ("1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.91": ("1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.96": ("1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.97": ("1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.108": ("1.2.107", "1.2.106", "1.2.105", "1.2.104", "1.2.103", "1.2.102", "1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.107": ("1.2.106", "1.2.105", "1.2.104", "1.2.103", "1.2.102", "1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.106": ("1.2.105", "1.2.104", "1.2.103", "1.2.102", "1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.105": ("1.2.104", "1.2.103", "1.2.102", "1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.104": ("1.2.103", "1.2.102", "1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.103": ("1.2.102", "1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.102": ("1.2.101", "1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.101": ("1.2.100", "1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.100": ("1.2.99", "1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.99": ("1.2.98", "1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.98": ("1.2.97", "1.2.96", "1.2.95", "1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.95": ("1.2.94", "1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.94": ("1.2.93", "1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.93": ("1.2.92", "1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82"),
               "1.2.92": ("1.2.91", "1.2.90", "1.2.89", "1.2.88", "1.2.87", "1.2.86", "1.2.85", "1.2.84", "1.2.83", "1.2.82")}


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                      default=str).encode()).hexdigest()


def _local_disk(folder):
    """WAL needs local shared memory. Never opt in on mapped or unknown drives."""
    if os.name != "nt":
        return False
    import ctypes
    try:
        root = folder.resolve(strict=True).anchor
        return bool(root and not root.startswith("\\\\") and
                    ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3)  # DRIVE_FIXED
    except (OSError, AttributeError, RuntimeError):
        return False


def validate_options(args):
    from .automatic_output import applicable
    from .reflow_range import numbers_for
    import pymupdf
    if not getattr(args,"hwpx_publication",False) or not applicable(args) or getattr(args,"split",0) or getattr(args,"pdf_only",False):
        return "편집 이어하기와 AI 자동 보완을 사용하려면 편집 정교화를 켜고 HWPX 한 파일로 출력하세요."
    provider = getattr(args,"hwpx_repair_ai",None)
    spec = getattr(args,"hwpx_repair_pages","").strip()
    if not provider and not spec:
        return None
    if not provider or not spec:
        return "AI 자동 보완에 사용할 연결과 전송할 PDF 쪽을 모두 지정하세요."
    try:
        with pymupdf.open(args.pdf) as pdf:
            selected = numbers_for(spec,len(pdf))
            if not set(selected).issubset(numbers_for(getattr(args,"pages","") or "",len(pdf))):
                return "AI 자동 보완 범위는 출력할 쪽 안에서 지정하세요."
    except (ValueError,RuntimeError,OSError) as exc:
        return f"AI 자동 보완 범위를 확인하세요. {exc}"
    return None


class Progress:
    """A transaction per page survives a killed worker, including during final composition."""

    def __init__(self, args, records, doc, trace, log):
        self.db = None
        self.cache = None
        self.log = log
        self.hits = 0
        self.proof = {}
        self.resume = bool(getattr(args, "hwpx_resume", False))
        self.previous = self.continuing = False
        self.notice = ""
        provider = getattr(args, "hwpx_layout_ai", None)
        # Only a digest is stored. Never put the user's prompt in the checkpoint.
        self.request_id = digest([provider, getattr(args, "hwpx_layout_pages", ""),
                                  getattr(args, "hwpx_design_instruction", "")]) if provider else None
        folder = getattr(args, "_publication_dir", None)
        if not folder:
            return
        from ab_ocr.ocr import stable_file_sha256
        self.cache = Path(folder)
        # A change to either side of a page boundary can affect its neighbours.
        # Hash the entire selection, including corrected and normalized text.
        # The new document format is local to composition. Reapply it even on a
        # cache hit, without sending a page back to AI for a change of typeface.
        options = {k:v for k,v in vars(args).items() if k.startswith(("hwpx_", "no_"))
                   and k not in ("hwpx_document_format", "hwpx_resume", "hwpx_repair_pages", "hwpx_repair_ai",
                                 "hwpx_layout_ai", "hwpx_layout_pages", "hwpx_design_instruction",
                                 "no_context_model")}
        from .publication_proof import load_proof
        source_sha = stable_file_sha256(args.pdf)
        self.proof = load_proof(self.cache.parent/"toc_proof.json", source_sha, log)
        inputs = ["publication-v2", source_sha, self.proof, options,
                  getattr(args, "display", None), getattr(args, "layout", None),
                  [[n, digest(r["merged"]), r.get("mode")] for n,r in records.items()],
                  [[tag, p.text, p.style, p.editable] for tag,p in zip(trace,doc.paragraphs)]]
        self.key = digest([__version__, *inputs])
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.cache/"pages.sqlite3", timeout=3)
            self.db.execute("CREATE TABLE IF NOT EXISTS decision "
                            "(book TEXT, page INTEGER, payload TEXT, hash TEXT, PRIMARY KEY(book,page))")
            # Only incomplete work resumes implicitly. A normal fresh export
            # after completion can still be requested with new design settings.
            meta = self._read(0)
            if self.db is None:  # _read disabled an unusable database.
                return
            if _local_disk(self.cache):
                try:
                    self.db.execute("PRAGMA synchronous=FULL")
                    self.db.execute("PRAGMA journal_mode=WAL").fetchone()
                except sqlite3.Error:
                    # Optional accelerator. A busy file may keep its original journal.
                    pass
            if (meta is None and __version__ in _COMPATIBLE and not self.request_id
                    and self.db.execute("SELECT 1 FROM decision LIMIT 1").fetchone()
                    and not self.db.execute("SELECT 1 FROM decision WHERE book=? LIMIT 1", (self.key,)).fetchone()):
                for version in _COMPATIBLE[__version__]:
                    previous_key = digest([version, *inputs])
                    if self.db.execute("SELECT 1 FROM decision WHERE book=? LIMIT 1", (previous_key,)).fetchone():
                        # Do not revive stale work if a newer matching book exists.
                        meta = self._import_compatible(previous_key, version)
                        if self.db is None:
                            return
                        break
            self.previous = bool(meta)
            self.continuing = self.previous and (not meta.get("done") or self.resume)
            if self.resume and not self.previous:
                log("일치하는 편집 기록이 없어 저장된 OCR로 다시 조립합니다.")
        except (OSError, sqlite3.Error) as exc:
            self.disable(exc)

    def disable(self, exc):
        self.close()
        self.notice = f"진행 기록을 사용할 수 없어 이번에는 이어하기 기록 없이 HWPX를 만듭니다. ({type(exc).__name__})"
        self.log(self.notice)

    def _import_compatible(self, previous_key, version):
        """Import only versions that share the publication-v2 layout rules.

        Require all source, OCR, style and paragraph hashes to match. Leave the
        old key intact so an existing installation can still resume its work.
        """
        meta = self._read(0, previous_key)
        if not meta or type(meta.get("done")) is not bool or (meta["done"] and not self.resume):
            return None
        with self.db:
            rows = self.db.execute("SELECT page,payload,hash FROM decision WHERE book=?", (previous_key,))
            for n, payload, signature in rows:
                if digest([previous_key, n, payload]) == signature:
                    self.db.execute("INSERT OR IGNORE INTO decision(book,page,payload,hash) VALUES(?,?,?,?)",
                                    (self.key, n, payload, digest([self.key, n, payload])))
        self.log(f"편집 이어하기 · 같은 원본과 서식의 {version} 진행 기록을 복사했습니다.")
        return meta

    def _read(self, n, key=None):
        if self.db is None:
            return None
        key = key or self.key
        try:
            row = self.db.execute("SELECT payload,hash FROM decision WHERE book=? AND page=?",
                                  (key, n)).fetchone()
            if row and digest([key, n, row[0]]) == row[1]:
                data = json.loads(row[0])
                if isinstance(data,dict):
                    return data
        except sqlite3.Error as exc:
            self.disable(exc)
        except (ValueError, RecursionError, TypeError):
            pass
        return None

    def read(self, n):
        data = self._read(n)
        if (data and data.get("design") == self.design and isinstance(data.get("groups"), list)
                and isinstance(data.get("repair", ""), str)):
            return data

    def _put(self, n, result):
        payload = json.dumps(result, ensure_ascii=False)
        self.db.execute("INSERT OR REPLACE INTO decision(book,page,payload,hash) VALUES(?,?,?,?)",
                        (self.key, n, payload, digest([self.key, n, payload])))

    def write(self, n, result):
        if self.db is None:
            return
        try:
            with self.db:
                self._put(n, result)
        except (sqlite3.Error,TypeError,ValueError) as exc:
            self.disable(exc)

    def _begin(self, design):
        """Do not discard a previous design before its replacement is available."""
        if self.db is None:
            return
        try:
            with self.db:
                if not self.continuing:
                    self.db.execute("DELETE FROM decision WHERE book=?", (self.key,))
                    if design.pages:
                        self._put(-1, {"design": vars(design), "request": self.request_id})
                self._put(0, {"done": False})
        except (sqlite3.Error, TypeError, ValueError) as exc:
            self.disable(exc)

    def choose_design(self, generate, report):
        from .publication_design import Design
        cached = self._read(-1) if self.continuing else None
        design = None
        if cached and (not self.request_id or self.request_id == cached.get("request")):
            try:
                data = cached["design"]
                data["pages"] = {int(n):dict(v,roles={int(i):role for i,role in v["roles"].items()})
                                 for n,v in data["pages"].items()}
                design = Design(**data)
                decisions = {str(k):v["reason"] for k,v in design.pages.items()}
            except (KeyError,TypeError,ValueError,AttributeError):
                design = None
        if design is not None:
            report["ai_pages"] = list(design.pages)
            report["decisions"] = decisions
            report["design_source"] = "cached"
            report["ai_notice"] = "이전 AI 편집 설계를 사용했습니다. 대표 쪽은 다시 전송하지 않았습니다."
        else:
            # A cancelled request must leave the previous checkpoint untouched.
            design = generate()
            report["design_source"] = "ai" if design.pages else "local"
            if self.request_id:
                self.continuing = False
                if not design.pages and self.previous:
                    self.close()
                    self.notice = "이전 편집 기록을 보존하기 위해 이번 기본 서식의 진행 기록은 저장하지 않습니다."
                    self.log(self.notice)
            elif self.resume or self.continuing:
                report["ai_notice"] = "재사용할 AI 편집 설계가 없어 이 책의 기본 서식을 사용했습니다."
        if self.continuing and self.db is not None:
            self.log("편집 이어하기 · 같은 원본과 서식의 완료 문단을 불러옵니다.")
        self._begin(design)
        return design

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None


def finish(args, report):
    """Only mark completion after the new HWPX has replaced the temporary file."""
    record = getattr(args,"_publication_progress",None)
    if record:
        try:
            if not report.get("fallback"):
                record.write(0, {"done":True})
        finally:
            record.close()
            args._publication_progress = None
