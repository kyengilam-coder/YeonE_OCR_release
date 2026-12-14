"""Restartable page analysis. Only local decisions are stored, never provider credentials."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3

from . import __version__


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                      default=str).encode()).hexdigest()


def validate_options(args):
    from .automatic_output import applicable
    from .reflow_range import numbers_for
    import pymupdf
    if not getattr(args,"hwpx_publication",False) or not applicable(args) or getattr(args,"split",0) or getattr(args,"pdf_only",False):
        return "이어하기·AI 자동 보완은 출판용 편집으로 한 파일을 출력할 때 사용할 수 있습니다."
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
        folder = getattr(args, "_publication_dir", None)
        if not folder:
            return
        from ab_ocr.ocr import stable_file_sha256
        self.cache = Path(folder)
        # A change to either side of a page boundary can affect its neighbours.
        # Hash the entire selection, including corrected and normalized text.
        options = {k:v for k,v in vars(args).items() if k.startswith(("hwpx_", "no_"))
                   and k not in ("hwpx_resume", "hwpx_repair_pages", "hwpx_repair_ai",
                                 "hwpx_layout_ai", "hwpx_layout_pages", "hwpx_design_instruction",
                                 "no_context_model")}
        from .publication_proof import load_proof
        source_sha = stable_file_sha256(args.pdf)
        self.proof = load_proof(self.cache.parent/"toc_proof.json", source_sha, log)
        self.key = digest([__version__, "publication-v2", source_sha, self.proof, options,
                           getattr(args, "display", None), getattr(args, "layout", None),
                           [[n, digest(r["merged"]), r.get("mode")] for n,r in records.items()],
                           [[tag, p.text, p.style, p.editable] for tag,p in zip(trace,doc.paragraphs)]])
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.cache/"pages.sqlite3", timeout=3)
            self.db.execute("CREATE TABLE IF NOT EXISTS decision "
                            "(book TEXT, page INTEGER, payload TEXT, hash TEXT, PRIMARY KEY(book,page))")
            # Only incomplete work resumes implicitly. A normal fresh export
            # after completion can still be requested with new design settings.
            meta = self._read(0)
            if not meta or (meta.get("done") and not self.resume) or getattr(args,"hwpx_layout_ai",None):
                with self.db:
                    self.db.execute("DELETE FROM decision WHERE book=?", (self.key,))
                meta = None
            if self.resume and not meta:
                log("일치하는 편집 기록이 없어 저장된 OCR로 다시 조립합니다.")
            elif meta:
                log("편집 이어하기 · 같은 원본과 서식의 완료 문단을 불러옵니다.")
            self.write(0, {"done":False})
        except (OSError, sqlite3.Error) as exc:
            self.disable(exc)

    def disable(self, exc):
        self.close()
        self.log(f"편집 진행 기록을 사용할 수 없어 이번에는 저장 없이 편집합니다. ({type(exc).__name__})")

    def _read(self, n):
        if self.db is None:
            return None
        try:
            row = self.db.execute("SELECT payload,hash FROM decision WHERE book=? AND page=?",
                                  (self.key, n)).fetchone()
            if row and digest([self.key, n, row[0]]) == row[1]:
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
        if data and data.get("design")==self.design and isinstance(data.get("groups"),list):
            return data

    def write(self, n, result):
        if self.db is None:
            return
        try:
            payload = json.dumps(result,ensure_ascii=False)
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO decision VALUES(?,?,?,?)",
                                (self.key,n,payload,digest([self.key,n,payload])))
        except (sqlite3.Error,TypeError,ValueError) as exc:
            self.disable(exc)

    def choose_design(self, generate, report):
        from .publication_design import Design
        cached = self._read(-1)
        if cached:
            try:
                data = cached["design"]
                data["pages"] = {int(n):dict(v,roles={int(i):role for i,role in v["roles"].items()})
                                 for n,v in data["pages"].items()}
                design = Design(**data)
                report["ai_pages"] = list(design.pages)
                report["decisions"] = {str(k):v["reason"] for k,v in design.pages.items()}
                return design
            except (KeyError,TypeError,ValueError,AttributeError):
                pass
        design = generate()
        if design.pages:
            self.write(-1, {"design":vars(design)})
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
