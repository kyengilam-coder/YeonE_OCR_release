"""Local recognition followed by bounded, selective AI review.

The comparison project owns immutable local readings and AI proposals. Standard
Work records are derived views for the existing document/PDF/review builders.
Signed-in subscriptions can also read whole pages and automatically apply checked
changes. No legacy third-pass reader or document context model is invoked.
"""
from __future__ import annotations

from .garbled import read_by_ai
from .local_options import FAST_STRATEGIES
from .old_way import settle_quietly

from contextlib import ExitStack
import contextlib
import copy
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import time
import uuid

from . import __version__
from .state import Work, write_atomic

POLICY = "local-first-selective-review-v1"


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _source(work, doc):
    """Image folders have a stable, private PDF snapshot for local adapters."""
    source = Path(work.pdf_path).expanduser().resolve()
    if source.is_file():
        return source
    manifest = json.loads((work.dir / "source.json").read_text(encoding="utf-8"))
    folder = work.dir / "local-input"
    folder.mkdir(exist_ok=True)
    snapshot = folder / (manifest["sha256"] + ".pdf")
    if not snapshot.exists():
        write_atomic(snapshot, doc.tobytes())
    return snapshot.resolve()


def _broken_project(path):
    """Whether the file itself is damaged (a power cut, a full disk): not one of another book, and not one in use."""
    import sqlite3
    from contextlib import closing
    from . import comparison_storage
    from .comparison import _unpack
    try:
        with path.open("rb") as stream:
            head = stream.read(16)
        if head != comparison_storage.MAGIC:
            try:
                return not isinstance(json.loads(_unpack(path.read_bytes()).decode("utf-8-sig")), dict)
            except ValueError:
                return True
    except OSError:
        return False
    try:
        with closing(sqlite3.connect(comparison_storage.file_uri(path) + "?mode=ro", uri=True)) as database:
            if database.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                return True
            for row in database.execute("SELECT payload, raw_size, digest FROM pages"):
                try:
                    comparison_storage._decode_page(*row)
                except ValueError:                          # sound as a database, but a page in it is not what was written
                    return True
            return False
    except sqlite3.OperationalError:
        return False
    except sqlite3.DatabaseError:
        return True


def _set_aside(path, work):
    """Nothing is thrown away: the damaged file and the records of the pages, a person's corrections in them, are kept beside."""
    from . import cli
    kept = path.with_name("손상-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4])
    kept.mkdir()
    for part in (path, *(path.with_name(path.name + end) for end in ("-wal", "-shm", "-journal"))):
        if part.exists():
            os.replace(part, kept / part.name)
    pages = 0
    if (work.dir / "readings").is_dir():
        shutil.copytree(work.dir / "readings", kept / "readings")
        # The record of a page has its text, a person's corrections in it. The new file knows of none of
        # them: reading the page again would put the engines' text in their place.
        for file in sorted((work.dir / "readings").glob("p*.json")):
            number = re.fullmatch(r"p(\d+)", file.stem)
            record = work.load_record(int(number[1])) if number else None
            first = (record or {}).get("local_first") or {}
            # An unfinished page is read on, unless it has a person's text (or was written before that was noted).
            if (record or {}).get("merged") and ((first.get("review") or {}).get("status") in RESUME_DONE
                                                  or first.get("edited", True)):
                first["kept_as_read"] = True
                work.save_record(int(number[1]), record)
                pages += 1
    cli.log("주의: 엔진 판독을 모아 둔 파일이 손상되어 새로 만듭니다. " + (f"이미 읽은 {pages}쪽은 저장된 글을 그대로 씁니다. " if pages else "") +
            "비교·교정에서 고친 뒤 다시 읽거나 이어 읽지 않은 글은 빠졌을 수 있으니 확인하세요. "
            f"손상된 파일과 그때까지의 쪽 기록은 보관했습니다: {kept}")


def _project(source, work, *, lazy_pages=False):
    from ab_ocr.ocr import stable_file_sha256
    from .comparison import ComparisonProject
    path = work.dir / "comparison" / ("local-first-" + stable_file_sha256(source)[:24] + ".yeone-compare.json")
    if path.exists():
        try:
            return ComparisonProject.load(path, source_path=source, paged=True, lazy_pages=lazy_pages)
        except ValueError:
            if not _broken_project(path):
                raise
            _set_aside(path, work)
    project = ComparisonProject.open(source)
    project._paged_checkpoints = True
    path.parent.mkdir(parents=True, exist_ok=True)
    project.save(path)
    return project


def _preserve_storage_failure(work, project, error, log):
    """Best effort only: a full/unavailable work drive must not hide the fault."""
    import os
    import tempfile
    import uuid
    stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
    detail = {'project': str(project.project_path) if project else None,
              'error': str(error), 'detail': getattr(error, 'storage_detail', {}),
              'stopped_new_requests': True}
    folders = [work.dir / 'storage-diagnostics'] if work is not None else []
    folders.append(Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'YeonE_OCR' / 'recovery')
    for folder in folders:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            diagnostic = folder / (stamp + '.json')
            write_atomic(diagnostic, json.dumps(detail, ensure_ascii=False, indent=2))
            if project is not None:
                recovery = folder / (stamp + '.recovery.yeone-compare.json')
                project.save_recovery(recovery)
                detail['recovery'] = str(recovery)
            write_atomic(folder / (stamp + '.json'), json.dumps(detail, ensure_ascii=False, indent=2))
            log(f'  저장소 진단·복구 자료: {folder / stamp}')
            return
        except Exception as exc:
            detail['recovery_error_type'] = type(exc).__name__
            detail['recovery_error'] = str(exc)
            try:
                write_atomic(folder / (stamp + '.json'), json.dumps(detail, ensure_ascii=False, indent=2))
            except Exception:
                pass
    log('  복구 자료를 저장할 수 없습니다. 기존 프로젝트와 AI 응답 캐시는 그대로 보존합니다.')


class _Checkpoint:
    """Mid-page project saves, spaced out once a save itself becomes slow.

    The whole project is rewritten on every save, so on a long book a save
    after each engine costs more than the engine result it protects. Cheap
    saves stay immediate; slow ones are at most CHECKPOINT_SECONDS apart.
    The page-end save is unconditional, so at most one page of engine
    output can be lost to a crash.
    """
    SLOW_SAVE_SECONDS, CHECKPOINT_SECONDS = 0.5, 30.0

    def __init__(self, project, clock=time.monotonic):
        self.project, self.clock = project, clock
        self.last_cost, self.last_at = 0.0, None

    def save(self):
        started = self.clock()
        from .comparison import ComparisonError
        from .comparison_storage import ProjectStorageError,storage_failure
        try:self.project.save()
        except ProjectStorageError:
            from . import cli
            cli.CANCEL.set()
            raise
        except (ComparisonError,OSError) as exc:
            from . import cli
            cli.CANCEL.set()
            raise storage_failure(self.project.project_path,exc) from exc
        self.last_at = self.clock()
        self.last_cost = self.last_at - started

    def maybe(self, _value=None):
        if (self.last_at is None or self.last_cost < self.SLOW_SAVE_SECONDS
                or self.clock() - self.last_at >= self.CHECKPOINT_SECONDS):
            self.save()


def _protected_record(work, number, old):
    if not old:
        return False
    if old.get("pipeline") != POLICY:
        return True
    if "원본 대조 완료(사람)" in work.statuses(number) or (old.get("local_first") or {}).get("kept_as_read"):
        return True
    return old.get("derived_reading_sha256") != _digest(old.get("merged"))


def _selected(project, number):
    with project.peek(number) as page:            # copy the baseline run only, not the whole page
        return copy.deepcopy(next((r for r in page["runs"] if r["id"] == page["baseline_run_id"]), None))


def _review_summary(project, number):
    with project.peek(number) as page:
        reviews = copy.deepcopy(page["ai_reviews"])
    views = project.ai_proposals(number, include_decided=True)
    return [{k: item.get(k) for k in ("id", "review_id", "before", "after", "reason", "uncertain",
                                     "decision", "stale", "blocked_reason")} for item in views], reviews


GRADE_RANK = {"green": 1, "blue": 2, "red": 3}


def _local_grades(project, number, run, current, witness=None, marks=()):
    """Per-character check grades for a local-first page (text coordinates of ``current``).

    red   = engines disagree on the glyphs (not whitespace only), an unknown
            glyph remains, or a pending AI review proposes a different reading
    blue  = the selected engine's own confidence is below its routing threshold
    green = the text differs from the selected engine's reading (an accepted
            candidate, AI proposal or human edit)
    With ``witness`` (an existing PDF text layer, --local-textlayer-witness),
    glyphs it reads differently are blue too.
    Stronger grades win. Spans that no longer map onto the current text are
    left unpainted rather than guessed.
    """
    import difflib
    from .collate.zh import script_only, script_pair
    from .comparison import ComparisonError
    from .comparison_ai import LOW_CONFIDENCE_THRESHOLDS, _word_spans
    from .ocr_disagreement import unsupported_disagreement
    raw = run["raw"]
    base = raw["text"]
    grade = [None] * len(current)

    def paint(start, end, kind):
        if start == end:                       # an insertion point: paint the neighbouring glyph
            start, end = (start, start + 1) if start < len(current) else (start - 1, start)
        for i in range(max(0, start), min(len(current), end)):
            if not current[i].isspace() and GRADE_RANK[kind] > GRADE_RANK.get(grade[i], 0):
                grade[i] = kind

    def mapped(start, end, origin=base):
        try:
            return project._mapped_span(origin, current, start, end)
        except ComparisonError:
            return None

    if base != current:
        for tag, a0, a1, b0, b1 in difflib.SequenceMatcher(None, base, current, autojunk=False).get_opcodes():
            if tag == "replace" and a1 - a0 == b1 - b0:
                for k in range(b1 - b0):        # the same glyph in the other script (会→會) is not an edit to check
                    if not script_pair(base[a0 + k], current[b0 + k]):
                        paint(b0 + k, b0 + k + 1, "green")
            elif tag != "equal":
                paint(b0, b1, "green")
    threshold = LOW_CONFIDENCE_THRESHOLDS.get(run["engine"])
    if threshold is not None:
        for start, end, word in _word_spans(raw):
            confidence = word.get("confidence")
            if type(confidence) in (int, float) and confidence < threshold:
                for i in range(start, end):            # per glyph: an edited glyph is green, its neighbours stay blue
                    span = mapped(i, i + 1)
                    if span:
                        paint(*span, "blue")
    if witness:
        from .local_options import witness_spans
        for start, end in witness_spans(current, witness):
            paint(start, end, "blue")
    for start, end, kind in marks:                 # AI page reading: kept differences (blue / red)
        paint(start, end, kind)
    page = project.page(number)
    for suggestion in page.get("suggestions", []):
        if (suggestion.get("decision") == "pending" and suggestion.get("kind") != "whitespace"
                and not script_only(suggestion.get("candidates", {}).values())):
            start, end = suggestion["start"], suggestion["end"]
            if unsupported_disagreement(base[start:end], suggestion.get("candidates", {})):
                continue
            values = list(suggestion.get("candidates", {}).values())
            from .punctuation_review import cosmetic_comma_offsets
            cosmetic=cosmetic_comma_offsets(base[start:end],values)
            if values and end > start and all(len(v) == end - start for v in values):
                # Adjacent differences are one suggestion: paint only the glyphs some engine really reads
                # otherwise, not the neighbours that differ only in script (會議爲 / 会议為 → 爲 alone).
                for k in range(end - start):
                    if k in cosmetic:continue
                    glyphs = {v[k] for v in values}
                    first = next(iter(glyphs))
                    if len(glyphs) > 1 and not all(g == first or script_pair(g, first) for g in glyphs):
                        span = mapped(start + k, start + k + 1)
                        if span:
                            paint(*span, "red")
                continue
            span = mapped(start, end)
            if span:
                if cosmetic:
                    for offset in range(start,end):
                        if offset-start not in cosmetic:
                            part=mapped(offset,offset+1)
                            if part:paint(*part,'red')
                else:paint(*span, "red")
    for proposal in project.ai_proposals(number):
        if proposal.get("stale") or proposal.get("superseded"):
            continue
        review = next((r for r in page.get("ai_reviews", []) if r["id"] == proposal["review_id"]), None)
        snapshot = (review or {}).get("request", {}).get("snapshot_text")
        span = mapped(proposal["start"], proposal["end"], snapshot) if isinstance(snapshot, str) else None
        if span:
            paint(*span, "red")
    for i, char in enumerate(current):
        if char in "\ufffd\u25a1":
            paint(i, i + 1, "red")
    out, offset = [], 0
    for index, line in enumerate(current.split("\n")):
        i = 0
        while i < len(line):
            kind = grade[offset + i]
            j = i + 1
            while j < len(line) and grade[offset + j] == kind:
                j += 1
            if kind:
                out.append({"region_id": f"local-line-{index + 1}", "para": 0, "start": i, "end": j, "grade": kind})
            i = j
        offset += len(line) + 1
    return out


# Review states a page can be left in when nothing more is to be done for it under the same conditions.
RESUME_DONE = {"no-api-needed", "reviewed", "needs-local-review", "blank-page"}
REVIEW_OFF_REASON = "AI 검증 꺼짐"          # pending only because the review is switched off: done when it stays off


def _human_review_only(review):
    """No automatic request remains; unresolved positions also require human review.

    New engine results or changed reading conditions still invalidate resume reuse.
    """
    review = review or {}
    outcome = review.get('outcome') or {}
    return (review.get('status') == 'needs-local-review'
            and not review.get('engine_errors') and not review.get('deferred_calls')
            and not outcome.get('failed') and not outcome.get('cancelled'))


def _resume_key(args, run_id, text, options):
    """What a finished page depends on besides the engine readings (those are compared engine by engine
    in run_automatic_page): reading conditions, the baseline reading, the page text (human and accepted
    AI corrections) and the AI settings. Same key and a finished review: the page needs no work."""
    fields = {"policy": POLICY, "mode": args.mode, "profile": getattr(args, "local_profile", None),
              "dpi": getattr(args, "dpi", None), "run": run_id, "text": _digest(text),
              "review": bool(getattr(args, "local_ai_review", True)), "ai_page": getattr(args, "local_ai_page", "off") or "off",
              "accept": bool(getattr(args, "local_ai_accept", False)), "tile": getattr(args, "local_ai_detail_tile", 0) or 0,
              "batch": getattr(args, "local_ai_batch", 1) or 1, "columns": bool(getattr(args, "local_columns", True)),
              "forms": _korean_forms(args), "offset": getattr(args, "print_offset", None),
              "enhance": getattr(args, "local_enhance", "none"), "options": options or None}
    if fields["ai_page"] == "prefer" and getattr(args, "local_ai_double", False):
        fields["double"] = True                  # a page read once, by an earlier version, is read again when it is run again
        if _economy(args):
            from .ai_economy import ECONOMY_VERSION
            fields["level"] = ECONOMY_VERSION
    return _digest(fields)


def _finished_keys(args, run_id, text, options):
    """Keys that say a page is finished. Economy reading takes over a page read twice, or by an earlier version:
    reading it once more would cost a request and could only replace a text at least as good."""
    from copy import copy
    keys = [_resume_key(args, run_id, text, options)]
    if _economy(args):
        for level, double in (("precise", True), ("precise", False)):
            other = copy(args)
            other.local_ai_level, other.local_ai_double = level, double
            keys.append(_resume_key(other, run_id, text, options))
    if getattr(args, "no_korean_forms", False) and getattr(args, "local_korean_forms", True):
        other = copy(args)                       # up to 1.2.84 the key did not follow the window's switch
        other.no_korean_forms = False
        keys += _finished_keys(other, run_id, text, options)
    return keys


def _economy(args) -> bool:
    """One reading a page by a model chosen for the page (ai_economy), instead of two readings and a check."""
    return (getattr(args, "local_ai_level", None) == "economy" and bool(getattr(args, "local_ai_double", False))
            and (getattr(args, "local_ai_page", "off") or "off") in ("auto", "prefer"))


def _prefer_measured_plan(args, cli):
    """Page reading was measured best with one plan: use that plan when it is signed in, and do not hand pages
    to the others (they made ten times the mistakes on these books). A plan the user named stays the first choice."""
    from . import subscriptions
    from .claude_subscription import auth_mode
    auth = auth_mode(getattr(args, "local_ai_auth", None))
    page = getattr(args, "local_ai_page", "off") or "off"
    # No page reading (the fast strategy, or only the pending checks): the plan answers the doubtful spans alone.
    spans = getattr(args, "local_review_only", False) or (page == "off" and getattr(args, "local_ai_review", True))
    if spans:
        fits = auth != "api"
    else:
        fits = (auth != "api" and page in ("auto", "prefer") and getattr(args, "local_ai_double", False)
                and getattr(args, "local_ai_level", None) in ("economy", "precise"))
    if (not fits or subscriptions.plan_choice(getattr(args, "local_ai_plan", None)) not in ("auto", "claude")
            or not subscriptions.status("claude")["usable"]):
        return
    args.local_ai_plan = "claude"
    if getattr(args, "local_ai_split", False):
        args.local_ai_split = False
        cli.log(("  AI 의심 구간 검증: 시험한 책에서 가장 정확했던 Claude 구독이 먼저 맡습니다(다른 구독에 쪽을 나눠 보내지 않음). "
                 if spans else
                 "  AI 쪽 판독: 시험한 책에서 가장 정확했던 Claude 구독으로 읽습니다(다른 구독에 쪽을 나눠 보내지 않음). ") +
                "바꾸려면 구독 선택에서 다른 구독을 직접 고르세요.")


LIMIT_CHOICES = ("provisional", "wait", "other")
MAX_LIMIT_WAIT = 6 * 3600.0          # a five-hour limit is waited for in the same run; a weekly one is not
WITNESS_ENGINE = "tesseract"      # the engine beside an economy reading: the only one it was measured with
MAX_LIMIT_ROUNDS = 12


def _limit_policy(args) -> str:
    """What to do with pages while the Claude plan is at its limit: read them provisionally with the other plans,
    leave them until it opens, or (as before) let another plan finish them."""
    value = getattr(args, "local_ai_limit", None) or "other"
    from . import subscriptions
    double = bool(getattr(args, "local_ai_double", False)) and (getattr(args, "local_ai_page", "off") or "off") in ("auto", "prefer")
    named = subscriptions.plan_choice(getattr(args, "local_ai_plan", None))
    return value if value in LIMIT_CHOICES and double and named == "claude" \
        and not getattr(args, "local_review_only", False) and not getattr(args, "defer_recheck_hwpx", False) else "other"


class _Provisional:
    """The other signed-in plans, connected only when the first page needs them."""

    def __init__(self, args, cli):
        import threading
        self.args, self.cli, self._lock, self._sessions = args, cli, threading.Lock(), None

    def clients(self):
        from . import subscriptions
        with self._lock:
            if self._sessions is None:
                self._sessions = []
                for plan in subscriptions.order("auto"):
                    if plan == "claude" or not subscriptions.status(plan)["usable"]:
                        continue
                    chosen = getattr(self.args, "local_gemini_model", None) if plan == "gemini" else None
                    if plan == "gemini" and not chosen:
                        from .gemini_quota import inventory, page_model
                        chosen = page_model(inventory()["models"])
                    session = subscriptions.Session(plan, plan, alone=True, gemini_model=chosen, log=self.cli.log,
                                                    should_stop=self.cli.CANCEL.is_set)
                    self._sessions.append((subscriptions.NAMES[plan], session, chosen or subscriptions.model(plan, None)))
        return [item for item in self._sessions if item[1].available]


def _wait_for_limit(pages, cli, *, clock=time.time) -> bool:
    """Wait until the Claude plan opens again; False when that is too far away, unknown, or the run is stopped."""
    from . import subscriptions
    left = subscriptions.rest_left("claude")
    if left is None:                                      # already open again, or out for a reason waiting does not cure
        if "claude" not in subscriptions.exhausted():
            return not cli.CANCEL.is_set()
        cli.log(f"Claude 구독을 쓸 수 없어 {pages}쪽이 남았습니다. 설정에서 로그인 상태를 확인한 뒤 다시 실행하면 그 쪽만 읽습니다.")
        return False
    end = clock() + left
    at = time.strftime("%m월 %d일 %H:%M", time.localtime(end))
    if left > MAX_LIMIT_WAIT:
        cli.log(f"Claude 구독은 {at}쯤 다시 열립니다. 그 뒤 다시 실행하면 남은 {pages}쪽만 Claude로 읽습니다.")
        return False
    cli.log(f"⏳ 문서는 만들어 두었습니다. Claude 구독이 {at}쯤 다시 열리면 {pages}쪽을 자동으로 읽어 문서를 새로 만듭니다. "
            "지금 문서를 고치거나 끝내려면 [중지]를 누르세요(남은 쪽은 다음 실행에서 이어 읽음).")
    told = clock()
    while (now := clock()) < end:
        if cli.CANCEL.wait(min(5.0, max(0.01, end - now))):
            return False
        if clock() - told >= 1800:
            told = clock()
            cli.log(f"  Claude 구독을 기다리는 중 — {at}쯤 이어서 읽습니다.")
    return not cli.CANCEL.is_set()


def provisional_page(record) -> bool:
    """Another plan read this page only until the Claude plan opens again."""
    return bool((((record or {}).get("local_first") or {}).get("ai_page") or {}).get("provisional"))


def _resume_done(old, args, key, review_enabled):
    """The record of an earlier run says this page is finished under the same conditions (same key)."""
    first = (old or {}).get("local_first") or {}
    status = (first.get("review") or {}).get("status")
    if review_enabled and not _human_review_only(first.get('review')) and (status == "needs-local-review" or
                           (first.get("review") or {}).get("unlocalized_targets")):
        return False  # Re-plan unresolved geometry using saved readings, without re-recognition.
    if first.get("resume_key") != key:
        return False
    review_off = not review_enabled and (status == "local-complete" or (
        status == "pending" and (first.get("review") or {}).get("reason") == REVIEW_OFF_REASON))
    if status not in RESUME_DONE and not review_off:
        return False                                    # pending, failed, cancelled, or stopped before the review
    if provisional_page(old) and status != "needs-local-review":
        return False                                    # read by another plan at the limit: the measured one reads it again
    if (first.get("ai_page") or {}).get("single_reading"):
        return False                                    # one of its two readings failed: try that one again
    mode = getattr(args, "local_ai_page", "off") or "off"
    return mode == "off" or ("ai_page" in first and not (first.get("ai_page") or {}).get("empty"))


def _response_usage(tokens):
    """Public usage of one stored response; never retain arbitrary provider fields."""
    result = {"calls": 1, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0}
    if not isinstance(tokens, dict):
        return result
    for key, aliases in (("prompt_tokens", ("input_tokens", "prompt_token_count", "prompt_tokens")),
                         ("output_tokens", ("output_tokens", "candidates_token_count")),
                         ("thinking_tokens", ("thoughts_token_count", "thinking_tokens"))):
        for name in aliases:
            value = tokens.get(name)
            if type(value) in (int, float) and value >= 0 and (type(value) is int or math.isfinite(value)):
                result[key] = value
                break
    return result


def _korean_forms(args) -> bool:
    """The window has one switch (한국 표준 한자체, --no-korean-forms); switched off, the page record keeps the print too."""
    return bool(getattr(args, "local_korean_forms", True)) and not getattr(args, "no_korean_forms", False)


def _human_edited(page) -> bool:
    """The page text holds a person's decision: an edit of theirs still in force, or one of the run's own
    edits (actor "auto") they undid."""
    active, undone = [], False
    for edit in page.get("edits") or ():
        if edit.get("kind") != "undo":
            active.append(edit)
            undone = False
        elif active:
            undone = active.pop().get("actor") == "auto"
    return undone or any(edit.get("actor") != "auto" for edit in active) or (
        page.get("corrected_text") is not None and not page.get("edits"))


def _person_text(page) -> bool:
    """The whole page text is a person's choice. Without a corrected text that is so only when they took back
    the AI's page text; taking back one small automatic edit says nothing about the rest of the page."""
    if page.get("corrected_text") is not None:
        return _human_edited(page)
    active, last = [], None
    for edit in page.get("edits") or ():
        if edit.get("kind") != "undo":
            active.append(edit)
            last = None
        elif active:
            last = active.pop()
    return bool(last) and last.get("reason") == "ai-page"


def _checked_page(project, number, page_ai) -> bool:
    if not page_ai or not page_ai.get("verified") or page_ai.get("mode", "prefer") != "prefer":
        return False
    with project.peek(number) as page:
        return not _human_edited(page)


def _record(project, number, args, work, started, review, extras=None):
    from .local_reading import reading_from_run
    extras = extras or {}
    run = _selected(project, number)
    if run is None:
        raise ValueError("로컬 기준 판독이 없습니다.")
    direction = "horizontal" if args.mode == "horizontal_zh" else "vertical"
    raw = run["raw"]
    first = reading_from_run(raw, number, direction)
    current = project.text(number)
    marks, ai_page_summary = [], None
    page_ai = extras.get("ai_page")
    checked = _checked_page(project, number, page_ai)
    if checked:
        # Two independent AI readings agree and their doubtful glyphs were compared with the print: this
        # is the document text, also on a page the local engine could hardly read.
        from .ai_check import compose
        current, red, ai_page_summary = compose(raw["text"], page_ai)
        ai_page_summary.update({k: page_ai[k] for k in ("mode", "model", "uncertain", "cached", "checks", "check_failure",
                                                        "economy", "quality", "provisional", "textless", "by_api")
                                if k in page_ai})
    elif page_ai and page_ai.get("text"):
        from .ai_page import merge
        with project.peek(number) as page:
            edited = _person_text(page)                     # a person decided this text: the AI only marks where it differs
        text, red, blue, ai_page_summary = merge(current, page_ai["text"], "witness" if edited else page_ai.get("mode", "prefer"),
                                                 uncertain=page_ai.get("uncertain") or ())
        ai_page_summary.update({k: page_ai[k] for k in ("mode", "model", "uncertain", "cached", "single_reading") if k in page_ai})
        if ai_page_summary["used"]:
            current = text
            marks = [(a, b, "red") for a, b in red] + [(a, b, "blue") for a, b in blue]
        elif page_ai.get('mode','prefer')=='prefer':
            page=project.page(number)
            if page.get('corrected_text') is None and not any(page.get(k) for k in ('edits','decisions','ai_decisions')):
                from .catalog_recovery import recover_catalog
                recovery=recover_catalog(page_ai,[r['raw']['text'] for r in page['runs']])
                if recovery:
                    current,red,evidence=recovery
                    marks=[(a,b,'red') for a,b in red]
                    ai_page_summary.update(used=True,catalog_recovery=evidence)
    merged = reading_from_run(raw, number, direction, text=current, spread=checked)
    from .local_options import mark_folios
    mark_folios(merged)                                     # a printed page number is not body text
    if getattr(args, "local_profile", None) == "mixed" and _korean_forms(args):
        from .korean_forms import apply_to_reading
        apply_to_reading(merged)                            # 説→說, 真→眞 … (KS X 1001); document only, same offsets
    if extras.get("columns") and direction == "horizontal" and not checked:
        from .local_options import column_order
        merged.regions = column_order(merged.regions)       # document order only; the project text keeps engine order
    offset = getattr(args, "print_offset", None)
    if offset is not None:
        merged.print_page = first.print_page = str(number + offset)
    proposals, reviews = _review_summary(project, number)
    if checked and page_ai.get("textless") and raw["text"].strip():
        from .schema import Uncertain
        merged.uncertain.append(Uncertain(context="AI가 글자가 없는 쪽으로 읽어 로컬 엔진의 글을 넣지 않았습니다. 글자가 있는 쪽이면 쪽 보기의 "
                                          "「다시 읽기…」로 다시 읽으세요: " + raw["text"].strip()[:60]))
    if checked and ai_page_summary["engine_only"]:
        from .schema import Uncertain
        merged.uncertain.append(Uncertain(context="로컬 엔진에만 있는 글이 있습니다. 빠진 글인지 원본과 대조하세요: "
                                          + " / ".join(t[:60] for t in ai_page_summary["engine_only"][:5])))
    if checked and red:
        from .schema import Uncertain
        merged.uncertain.append(Uncertain(context=(
            f"AI가 확신하지 못한 곳과 로컬 엔진이 비슷한 글자·용량·부정사를 다르게 읽은 곳 {len(red)}곳을 빨강으로 표시했습니다." if page_ai.get("economy") else
            f"AI 판독끼리 다르거나 인쇄가 흐려 확인이 필요한 곳 {len(red)}곳을 빨강으로 표시했습니다.")))
    if checked and page_ai.get("provisional"):
        from .schema import Uncertain
        merged.uncertain.append(Uncertain(context="Claude 구독 한도 때문에 다른 구독으로 임시로 읽은 쪽입니다. 오류가 더 많으니 "
                                          "다시 실행해 Claude로 읽은 뒤 교정하세요."))
    if checked and page_ai.get("engine_unused"):
        from .schema import Uncertain
        merged.uncertain.append(Uncertain(context="로컬 엔진이 이 쪽을 크게 다르게 읽어 모양이 비슷한 글자의 대조를 하지 못했습니다. "
                                          "표시가 적어도 원본과 한 번 대조하세요."))
    if not checked and (review.get("targets") or review.get("unlocalized_targets")):
        from .schema import Uncertain
        merged.uncertain.append(Uncertain(context="로컬 인식 의심 구간의 AI 검증·수정 제안을 비교·교정 창에서 확인하세요."))
    # Usage belongs to the stored responses, not to this execution's bill. Rebuild
    # totals each time: a reused page cache contributes its original response once.
    usage = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0}
    for item in reviews:
        meta = item.get("metadata", {})
        for key, value in _response_usage(meta.get("usage", {})).items():
            usage[key] += value
    if page_ai is not None:
        # A completed response still consumed a call when empty or rejected by
        # the merge's similarity guard. Cache hits are identified separately.
        page_usage = {**_response_usage(page_ai.get("usage", {})), "calls": page_ai.get("calls", 1)}
        if ai_page_summary is None:
            # Accounting for an empty response must not change the old resume
            # decision: an empty page transcription was not considered done.
            ai_page_summary = {"used": False, "empty": True,
                               **{k: page_ai[k] for k in ("mode", "model", "cached") if k in page_ai}}
        ai_page_summary["usage"] = page_usage
        for key, value in page_usage.items():
            usage[key] += value
    merged_data = merged.model_dump()
    try:
        if checked:
            from .ai_check import grades
            local_grades = grades(current, red)
        else:
            local_grades = _local_grades(project, number, run, current, witness=extras.get("witness"), marks=marks)
    except Exception:
        local_grades = []                                    # grades are display only; never lose the reading for them
    if not checked and page_ai and ai_page_summary and ai_page_summary.get('used') and page_ai.get('mode','prefer')=='prefer':
        page=project.page(number)
        if page.get('corrected_text') is None and not any(page.get(k) for k in ('edits','decisions','ai_decisions')):
            from .ai_priority import confirmed_positions,supported_grades
            confirmed=confirmed_positions(current,page_ai['text'],red=red)
            # Explicit selective review proposals remain red even when a page
            # reader otherwise agrees with the selected engine.
            for proposal in project.ai_proposals(number):
                proposal_review=next((r for r in page.get('ai_reviews',[]) if r['id']==proposal['review_id']),{})
                snapshot=(proposal_review.get('request') or {}).get('snapshot_text')
                if isinstance(snapshot,str):
                    try:a,b=project._mapped_span(snapshot,current,proposal['start'],proposal['end'])
                    except Exception:continue
                    confirmed.difference_update(range(a,b))
            local_grades=supported_grades(local_grades,current,confirmed)
    return {"file": Path(args.pdf).name, "pdf_page": number, "version": __version__,
            "pipeline": POLICY, "reader": "local", "model": run["engine"], "mode": args.mode,
            "image_frame": "full-page", "image_source": "로컬 OCR 전체 쪽 렌더링", "upscale": 1,
            "read_at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.perf_counter() - started, 2),
            "pass1": first.model_dump(), "pass2": {}, "merged": merged_data,
            "derived_reading_sha256": _digest(merged_data), "usage": usage, "verify": [],
            "coverage_notes": ["로컬 줄 좌표를 사용합니다. 제목·도판·다단 구조는 원본과 대조하세요."],
            "textlayer_diff": {}, "merge_stats": {}, "timings": {}, "crops": {}, "local_grades": local_grades,
            "local_first": {"project_path": str(project.project_path), "source_sha256": project.source_sha256,
                            "baseline_run_id": run["id"], "profile": args.local_profile,
                            "edited": _human_edited(project.page(number)),
                            "review": copy.deepcopy(review), "ai_proposals": proposals,
                            **({"ai_page": ai_page_summary} if ai_page_summary else {}),
                            **({"options": copy.deepcopy(extras["options"])} if extras.get("options") else {}),
                            "resume_key": _resume_key(args, run["id"], project.text(number), extras.get("options"))}}


def _blank_record(project, number, args, work, started):
    """A page with (almost) no ink, read by no engine (--local-skip-blank)."""
    from .schema import PageReading
    reading = PageReading(pdf_page=number, page_note="빈 쪽으로 판정해 로컬 OCR을 건너뛰었습니다(--local-skip-blank). 글자가 있으면 이 옵션 없이 다시 인식하세요.")
    offset = getattr(args, "print_offset", None)
    if offset is not None:
        reading.print_page = str(number + offset)
    data = reading.model_dump()
    return {"file": Path(args.pdf).name, "pdf_page": number, "version": __version__,
            "pipeline": POLICY, "reader": "local", "model": "blank-page", "mode": args.mode,
            "image_frame": "full-page", "image_source": "로컬 OCR 전체 쪽 렌더링", "upscale": 1,
            "read_at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.perf_counter() - started, 2),
            "pass1": copy.deepcopy(data), "pass2": {}, "merged": data, "derived_reading_sha256": _digest(data),
            "usage": {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0}, "verify": [],
            "coverage_notes": ["빈 쪽 판정: 어두운 화소가 거의 없어 엔진을 실행하지 않았습니다."],
            "textlayer_diff": {}, "merge_stats": {}, "timings": {}, "crops": {}, "local_grades": [],
            "local_first": {"project_path": str(project.project_path), "source_sha256": project.source_sha256,
                            "baseline_run_id": None, "profile": args.local_profile, "blank_page": True,
                            "review": {"status": "blank-page", "targets": 0, "calls": 0}, "ai_proposals": []}}


_VOLATILE_RECORD_FIELDS = ("read_at", "seconds")


def _backup_once(work, number, existing, record, extras):
    """Copy the record found on disk to readings/prev/ once per page per run.

    A page is saved several times while it is processed (before the AI review, while
    reviewing, after it). Those intermediate saves are this run's own output, so only
    the record that was there before the page started is worth keeping, and not even
    that when it differs from the new one only by its timestamps."""
    if extras is not None:
        if extras.get("_backed_up"):
            return
        extras["_backed_up"] = True
    if existing is None:
        return
    def stable(value):
        value = {k: v for k, v in value.items() if k not in _VOLATILE_RECORD_FIELDS}
        first = dict(value.get("local_first") or {})
        first.pop("revalidated_at", None)
        first.pop("preview", None)
        return {**value, "local_first": first}
    if stable(existing) != stable(record):
        work.backup_record(number)


def _preview_stamp(project, number, args, path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return {"renderer": 1, "source": project.source_sha256, "page": number, "dpi": args.dpi,
            "enhance": getattr(args, "local_enhance", None) or "none",
            "size": info.st_size, "mtime_ns": info.st_mtime_ns}


def _save_record(project, number, args, work, started, review, *, render=True, extras=None):
    if getattr(args, 'local_review_only', False):
        record = work.load_record(number)
        if not record or not record.get('local_first'):
            raise ValueError('미완료 검증에는 저장된 로컬 OCR 기록이 필요합니다.')
        record = copy.deepcopy(record)
        record['local_first']['review'] = copy.deepcopy(review)
        proposals, reviews = _review_summary(project, number)
        record['local_first']['ai_proposals'] = proposals
        usage = {'calls': 0, 'prompt_tokens': 0, 'output_tokens': 0, 'thinking_tokens': 0}
        for item in reviews:
            for key, value in _response_usage(item.get('metadata', {}).get('usage', {})).items():
                usage[key] += value
        for key, value in (record['local_first'].get('ai_page') or {}).get('usage', {}).items():
            if key in usage:
                usage[key] += value
        record['usage'] = usage
        record['local_first']['revalidated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        _backup_once(work, number, work.load_record(number), record, extras)
        work.save_record(number, record)
        return
    from ab_ocr.ocr import remember_render, render_page_png
    from . import cli
    from .state import write_atomic_with
    existing = work.load_record(number)
    # The preview must use the same pixels and frame as local recognition.
    path = work.page_image_path(number)
    previous = ((existing or {}).get("local_first") or {}).get("preview")
    if render and (not previous or _preview_stamp(project, number, args, path) != previous):
        # The rendered PNG is copied as it is (no decode and re-encode of the same pixels).
        rendered = {}
        write_atomic_with(work.page_image_path(number),
                          lambda target: rendered.update(render_page_png(project.source_path, number, args.dpi, target,
                                                                         should_stop=cli.CANCEL.is_set)))
        if rendered.get("exact"):
            # The AI stage of this page may run many pages later: it copies this file, not a new render.
            remember_render(project.source_path, number, args.dpi, work.page_image_path(number),
                            rendered["size"], rendered["details"])
        write_atomic(work.pages_dir / f"p{number:03d}.src.txt", "로컬 OCR 전체 쪽 렌더링")
    record = _record(project, number, args, work, started, review, extras)
    preview = _preview_stamp(project, number, args, path) if render else previous
    if preview:
        record["local_first"]["preview"] = preview
    _backup_once(work, number, existing, record, extras)
    work.save_record(number, record)
    flags = ["1차 OCR 완료"]
    if record["merged"]["uncertain"] or record["local_first"]["ai_proposals"]:
        flags.append("판독 확인 필요")
    work.set_statuses(number, flags)
    return record


def _accept_ai(project, number) -> dict:
    """(--local-ai-accept, also a subscription default) apply applicable, certain proposals.
    Recorded like a manual acceptance (reversible); for measuring what the review changes.
    Proposals the safety checks hold (no engine or image support, uncertain) are counted, not applied."""
    from .comparison import ComparisonError
    accepted, held = 0, 0
    for proposal in project.ai_proposals(number):
        if not proposal.get("applicable") or proposal.get("uncertain"):
            held += 1
            continue
        try:
            project.accept_ai_proposal(number, proposal["review_id"], proposal["id"], actor="auto")
        except ComparisonError:
            held += 1
            continue
        accepted += 1
    if accepted:
        project.save()
    return {"accepted": accepted, "held": held}


# How a page's review status reads in the log; the record keeps the status values themselves.
REVIEW_STATUS_LABELS = {"local-complete": "로컬 인식만(AI 검증 안 함)", "blank-page": "빈 쪽",
                        "no-api-needed": "AI 검증 필요 없음", "needs-local-review": "사람 확인 필요(미확정 제안·위치 미확인)",
                        "pending": "AI 검증 보류", "reviewing": "AI 검증 중", "reviewed": "AI 검증 끝",
                        "failed": "AI 검증 일부 실패", "cancelled": "중지"}


SUBSCRIPTION_DEFAULTS = {"local_ai_page": "prefer", "local_ai_accept": True, "local_ai_detail_tile": 1024, "local_ai_batch": 4}
PLAIN_DEFAULTS = {"local_ai_page": "off", "local_ai_accept": False, "local_ai_detail_tile": 0, "local_ai_batch": 1}


def _resolve_ai_defaults(args, cli):
    """Default (2026-11, chosen after the vertical measurements): when a signed-in plan (Claude Code,
    Codex CLI for ChatGPT or Gemini CLI: subscriptions.pick) is usable, read each page with Claude as well (--local-ai-page prefer), review the
    suspicious spans through it with detail tiles, four spans a call, and apply its certain, checked
    proposals. Without it, the earlier defaults. Options given explicitly always win.
    Returns the values the options were resolved to, for the option record."""
    from . import subscriptions
    from .claude_subscription import auth_mode
    plan = None
    page_ai = getattr(args, 'local_ai_page', 'auto')
    needs_ai = getattr(args, 'local_ai_review', True) or page_ai != 'off'
    if needs_ai and (page_ai in (None, 'auto') or any(
            getattr(args, name, None) is None for name in SUBSCRIPTION_DEFAULTS)):
        if auth_mode(getattr(args, "local_ai_auth", None)) != "api":
            plan = subscriptions.pick(getattr(args, "local_ai_plan", None))[0]
            if plan is None and page_ai != 'off' and _api_fallback(args) is not None:
                plan = "api"
    use = plan is not None
    chosen = SUBSCRIPTION_DEFAULTS if use else PLAIN_DEFAULTS
    for name, value in chosen.items():
        current = getattr(args, name, None)
        if current is None or current == "auto":
            setattr(args, name, value)
    if use and getattr(args, "local_ai_auth", None) in (None, "auto"):
        args.local_ai_auth = "subscription"
    if use and plan != "api":
        cli.log(f"  {subscriptions.NAMES[plan]} 구독에 로그인되어 있어 AI 판독을 함께 합니다(쪽 판독 + 의심 구간 검증, "
                "구독 사용량에서 차감). 끄려면 --local-ai-page off --local-ai-auth api")
    return {name.removeprefix("local_"): value for name, value in chosen.items()}


def _by_hand(session, args):
    """What the person can choose while it runs, or chose earlier in this run (read again in a later round)."""
    from . import api_chain, cli
    if session.api is None:
        session.spare = api_chain.from_args(args, cli, by_hand=True)
    session.keep_choice()


def _api_fallback(args):
    """The API keys a run goes on to when no signed-in plan is left (--local-ai-api-fallback), or None."""
    from . import cli
    from .api_chain import from_args
    return from_args(args, cli)


def _ai_page_reader(args, project, work, cli, session=None, api=None):
    """(Trial, --local-ai-page) a function number -> AI page reading for extras, or None.
    Through a signed-in plan's CLI (subscriptions) only; failures leave the engine reading alone."""
    mode = getattr(args, "local_ai_page", "off") or "off"
    if mode == "off":
        return None
    from . import subscriptions
    from .claude_subscription import RequestRejected, SubscriptionError
    if session is None:
        plan, reason = subscriptions.pick(getattr(args, "local_ai_plan", None))
        if not plan and api is None:
            cli.log("  AI 쪽 판독을 하지 않습니다: " + (reason or "구독 계정 연결을 확인하세요."))
            return None
        alone = plan == "claude" and _limit_policy(args) != "other"
        session = subscriptions.Session(plan or None, getattr(args, "local_ai_plan", None), api=None if alone else api, gemini_model=getattr(args, "local_gemini_model", None), log=cli.log,
                                        should_stop=cli.CANCEL.is_set, alone=alone)
        _by_hand(session, args)
        subscriptions.activate(session)
    double = mode == "prefer" and bool(getattr(args, "local_ai_double", False))
    plan = session.plan
    others = _Provisional(args, cli) if session.alone and _limit_policy(args) == "provisional" else None
    economy = double and _economy(args) and plan == "claude"
    client = session                     # moves to the next plan, then the API key, when a plan runs out
    model = subscriptions.model(plan or "claude", None)
    if plan == "gemini" and session.gemini_model:
        model = session.gemini_model
    direction = "horizontal" if args.mode == "horizontal_zh" else "vertical"
    import os
    # Readings are keyed by page image, model and prompt; a shared folder (measurement sets) reuses them.
    cache = Path(os.environ.get("YEONE_OCR_AI_PAGE_CACHE") or work.dir / "ai-page")
    cli.log(f"  AI 쪽 판독({mode}): {session.describe()} · "
            + ("절약 읽기(쪽마다 한 번)" if economy else f"모델 {model}")
            + " · 같은 조건의 저장 판독 우선 사용 · 없을 때 새 요청")
    if economy and not getattr(args, "local_all_engines", False):
        cli.log("  절약 읽기에서는 로컬 엔진 글이 대조용이라, 처음 읽는 쪽은 빠른 Tesseract 하나만 씁니다"
                "(없으면 설치된 엔진 모두 · 늘 모두 쓰려면 --local-all-engines)")

    def read(number):
        from ab_ocr.ocr import render_page
        from .ai_page import read_page
        from .comparison_ai import AIReviewCancelled
        if session.local or not session.available and others is None:
            return None
        def count_request():
            with cli.LOG_LOCK:
                cli.LOCAL_PAGE_CALLS += 1
            cli.log(f'  {number}쪽: 저장 판독 없음 — AI 쪽 판독 새 요청({"임시 판독" if others is not None and session.plan is None else session.short()})')
        def retry_invalid():
            if session.plan is None or cli.CANCEL.is_set():
                return False
            cli.log(f'  {number}쪽: AI 쪽 판독 응답 형식 오류 — 구독으로 1회 다시 요청')
            return True
        try:
            with render_page(project.source_path, number, args.dpi, should_stop=cli.CANCEL.is_set) as image:
                asked = dict(direction=direction, profile=args.local_profile, client=client, model=model,
                             cache_dir=cache, on_request=count_request, retry_invalid=retry_invalid)
                raw = (_selected(project, number) or {}).get("raw")
                result = None
                say = lambda text: cli.log(f"  {number}쪽: {text}")

                def provisional():
                    from .ai_economy import read_provisional
                    clients = others.clients() if others is not None else []
                    return read_provisional(image, raw=raw, clients=clients, log=say,
                                            **{k: v for k, v in asked.items() if k not in ("model", "client")}) if clients else None

                def measured():
                    found = None
                    if session.available and session.plan is None and session.api is not None:
                        from .ai_economy import read_by_api
                        from .api_chain import MODEL_NAME
                        return read_by_api(image, raw=raw, log=say, **{**asked, "model": MODEL_NAME})
                    if economy and session.plan == "claude":     # it may have moved to another plan meanwhile
                        from .ai_economy import read_economy
                        found = read_economy(image, raw=raw, log=say, should_stop=cli.CANCEL.is_set,
                                             pen=bool(getattr(args, "local_ai_pen", False)), **{k: v for k, v in asked.items() if k != "model"})
                    if found is not None:
                        return found
                    if session.plan is None:
                        return None
                    if double:
                        from .ai_check import read_checked
                        from .ai_economy import READER, SECOND
                        ours = session.plan == "claude" and model == READER[0]     # the economy level's reading is reused
                        return read_checked(image, raw=raw, should_stop=cli.CANCEL.is_set, log=say,
                                            **(dict(effort=READER[1], second=SECOND) if ours else {}), **asked)
                    return read_page(image, **asked)
                if others is None or session.plan is not None:
                    try:
                        result = measured()
                    except (SubscriptionError, TimeoutError) as exc:
                        if session.local:
                            return None                   # switched to the local engines while it waited
                        if others is None or isinstance(exc, RequestRejected) or cli.CANCEL.is_set():
                            raise
                        say(f"Claude 구독이 답하지 못해 다른 구독으로 임시로 읽습니다 — {str(exc)[:160]}")
                if result is None:
                    result = provisional()
                    if result is None:
                        return None
        except AIReviewCancelled:
            return None
        except (SubscriptionError, TimeoutError, ValueError, OSError) as exc:
            cli.log(f"  {number}쪽: AI 쪽 판독 실패 — {exc} (엔진 판독만 씀)")
            return None
        cli.log(f"  {number}쪽: AI 쪽 판독 {len(result['text'])}자"
                + (" (저장된 판독)" if result.get("cached") else f"({'임시 판독' if others is not None and session.plan is None else session.short()})")
                + (f" · {result['cache_warning']}" if result.get("cache_warning") else ""))
        if result.get("provisional"):
            cli.log(f"  {number}쪽: 임시 판독({' · '.join(result['provisional'])}) · 확인 필요 {len(result['open'])}곳 — Claude 구독이 다시 열리면 새로 읽습니다")
        elif result.get("textless"):
            cli.log(f"  {number}쪽: 글자가 없는 쪽(그림·빈 쪽)으로 읽었습니다")
        elif result.get("by_api"):
            cli.log(f"  {number}쪽: 한 번 읽기 · 모델 {result['model']} · 확인 필요 {len(result['open'])}곳")
        elif result.get("economy"):
            cli.log(f"  {number}쪽: 절약 읽기 · " + ("흐린 쪽 — 표시를 꼼꼼히 확인하세요" if result["quality"]["hard"] else "밑줄·필기가 있는 쪽" if result.get("pen") else "깨끗한 쪽")
                    + (f" · 다르게 읽힌 {len(result['checks'])}곳 확대 재확인 · 고침 {sum(1 for c in result['checks'] if c['applied'])}" if result.get("checks") else "")
                    + f" · 모델 {result['model']} · 요청 {result['calls']}회 · 확인 필요 {len(result['open'])}곳")
        elif double:
            checks = result.get("checks", ())
            cli.log(f"  {number}쪽: " + (
                f"따로 읽은 두 판독 일치 {result['agreement'] * 100:.1f}% · 확대 재확인 {len(checks)}곳 · "
                f"고침 {sum(1 for c in checks if c['applied'])} · 확인 필요 {len(result.get('open', ()))}곳"
                if result.get("verified") else "한 번만 읽혀 엔진 판독과 구간 검증으로 진행(다시 실행하면 두 번째 판독을 이어 함)"
                if result.get("single_reading") else "두 판독이 쪽 전체로는 맞지 않아 엔진 판독과 구간 검증으로 진행"))
        return {**result, "mode": mode}
    read.double, read.session, read.economy = double, session, economy
    return read


class _Side:
    """A call on its own thread (the AI page reading beside the review); result() waits for it."""

    def __init__(self, function, *args):
        import threading
        self._value = self._error = None
        self._thread = threading.Thread(target=self._run, args=(function, args), daemon=True, name="ai-page")
        self._thread.start()

    def _run(self, function, args):
        try:
            self._value = function(*args)
        except BaseException as exc:                 # handed to the caller of result()
            self._error = exc

    def result(self):
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._value


AI_PAGES, MAX_AI_PAGES = 8, 8            # pages one account reads at a time: the default and the most


class _AiWorkers:
    """The AI part of pages (ai_stage) on worker threads, so the engines read on without waiting for an
    answer: pages wait in one queue, in page order, and every connection takes --local-ai-pages pages
    at a time. With --local-ai-split every signed-in plan has its own connection (session); otherwise
    the run's one connection. A page is answered by one connection only (its review stays consistent).
    Records keep the run's provider and model settings, so a page sent to another plan next time
    resumes the same plan of batches; the actual plan and model are in each review's metadata."""

    def __init__(self, crews, stage, failed_page, log, *, rotate=True, should_stop=lambda: False, on_start=None,
                 on_done=None, watch_chatgpt=False):
        import collections
        import threading
        self.crews, self.stage, self.failed_page, self.log = crews, stage, failed_page, log
        self.should_stop, self.on_start, self.on_done = should_stop, on_start, on_done
        self.stopped = False
        self._queue, self._closed = collections.deque(), False
        self._cond = threading.Condition()
        self._threads = []
        self._quota_stop = threading.Event()
        self._quota_thread = None
        self._rotate = rotate
        # First, second and third get three, two and one turns per
        # cycle. Interleave turns so all available plans start early.
        self._schedule = [index for size in range(len(crews), 0, -1) for index in range(size)] if rotate else list(range(len(crews)))
        self._next_slot = 0
        for index, crew in enumerate(crews):
            crew["index"] = index
            crew["idle"] = max(1, int(crew.get("pages") or 1))          # workers of this connection without a page
        for crew in crews:
            for index in range(crew["idle"]):
                thread = threading.Thread(target=self._work, args=(crew,), daemon=True, name=f"ai-{crew['plan']}-{index + 1}")
                thread.start()
                self._threads.append(thread)
        if watch_chatgpt:
            from . import subscriptions
            self._quota_thread = threading.Thread(
                target=subscriptions.watch_chatgpt_quota,
                args=(self._quota_stop, self._chatgpt_recovered, self.should_stop),
                daemon=True, name="chatgpt-quota",
            )
            self._quota_thread.start()

    def _chatgpt_recovered(self):
        self.log("  ChatGPT 사용량 한도 회복 확인 — 다음 쪽 배정에 다시 참여합니다.")
        with self._cond:
            self._cond.notify_all()

    @classmethod
    def start(cls, args, session, api, project, work, cli, stage, failed_page, review_enabled, *, api_parallel=False, **hooks):
        if not review_enabled:
            return None
        per = min(MAX_AI_PAGES, max(1, int(getattr(args, "local_ai_pages", AI_PAGES) or 1)))
        from .automatic_ocr import memory_status
        memory = memory_status() or {}
        free = min(memory.get("available_physical_mb", 1 << 20), memory.get("available_commit_mb", 1 << 20))

        def fitted(accounts):                           # each page runs a program of its own, beside the engines
            room = max(1, int(free - 3000) // 500 // accounts) if free >= 5000 else 2 if accounts == 1 else 1
            if per > room:
                cli.log(f"  메모리 여유가 적어 AI가 함께 맡는 쪽을 {'계정마다 ' if accounts > 1 else ''}{room}쪽으로 줄입니다.")
            return min(per, room)
        if session is None:
            if not api_parallel:
                return None
            per = fitted(1)
            cli.log(f"  로컬 OCR과 선택 구간 API 검증을 병행합니다. API 검증은 {per}쪽씩 진행합니다.")
            return cls([{"plan": "api", "session": None, "reader": None, "pages": per}], stage,
                       failed_page, cli.log, should_stop=cli.CANCEL.is_set, **hooks)
        from . import subscriptions
        plans = [session.plan] if session.plan else []
        if getattr(args, "local_ai_split", False):
            plans += [plan for plan in subscriptions.order(getattr(args, "local_ai_plan", None))
                      if plan != session.plan and plan not in subscriptions.exhausted()
                      and subscriptions.status(plan)["usable"]]
        if not plans:                                    # no plan from the start: the API keys alone
            per = fitted(1)
            cli.log(f"  AI 판독·검증: {session.describe()} · {per}쪽씩 함께 맡습니다.")
            reader = None if getattr(args, 'local_review_only', False) else _ai_page_reader(args, project, work, cli, session, api)
            return cls([{"plan": "api", "session": session, "reader": reader, "pages": per}], stage, failed_page, cli.log,
                       should_stop=cli.CANCEL.is_set, **hooks)
        per = fitted(len(plans))
        crews = []
        for plan in plans:
            plan_session = session if plan == session.plan else subscriptions.Session(
                plan, plan, api=api, gemini_model=getattr(args, "local_gemini_model", None), log=cli.log, record_provider=session.record_provider, should_stop=cli.CANCEL.is_set)
            plan_session.local, plan_session.spare = session.local, session.spare
            reader = None if getattr(args, 'local_review_only', False) else _ai_page_reader(args, project, work, cli, plan_session, api)
            crews.append({"plan": plan, "session": plan_session, "reader": reader, "pages": per})
        subscriptions.activate(session, [crew["session"] for crew in crews])     # the window shows every connection
        names = " · ".join(subscriptions.NAMES[p] for p in plans)
        rotate = subscriptions.plan_choice(getattr(args, "local_ai_plan", None)) == "auto"
        if len(plans) > 1:
            distribution = ("빈자리 있는 계정끼리 우선순위 비중 " + ":".join(map(str, range(len(plans),0,-1)))
                            if rotate else "직접 고른 계정 우선")
            cli.log(f"  쪽 나눠 보내기: {names} 구독 · {distribution} · 계정마다 {per}쪽씩 함께")
        else:
            if getattr(args, "local_ai_split", False):
                cli.log("  쪽 나눠 보내기: 로그인된 구독 계정이 하나뿐이라 한 계정으로 진행합니다.")
            cli.log(f"  AI 판독·검증: {names} 구독이 {per}쪽씩 함께 맡습니다.")
        cli.log("  엔진은 AI의 답을 기다리지 않고 다음 쪽을 계속 읽고, 엔진을 마친 쪽은 차례대로 AI 판독·검증을 받습니다.")
        return cls(crews, stage, failed_page, cli.log, rotate=rotate, should_stop=cli.CANCEL.is_set,
                   watch_chatgpt=True, **hooks)

    def waiting(self) -> int:
        with self._cond:
            return len(self._queue)

    def submit(self, number, started, review, extras, saved=False):
        with self._cond:
            self._queue.append((number, started, review, extras, saved))
            self._cond.notify_all()

    def _take_slot(self, crew):
        """Return the next usable slot for this worker, under the queue lock."""
        usable = [other["session"] is None or other["session"].ready_for_page(split=len(self.crews) > 1)
                  for other in self.crews]
        if not any(usable):
            return self._next_slot                  # record pending work when no account can answer
        for step in range(len(self._schedule)):
            slot = (self._next_slot + step) % len(self._schedule)
            index = self._schedule[slot]
            if usable[index] and self.crews[index]["idle"] > 0:
                return slot if index == crew["index"] else None
        return None

    def _work(self, crew):
        while True:
            with self._cond:
                while True:
                    if self.stopped or self.should_stop():
                        self.stopped = True
                        return
                    if self._queue:
                        slot = self._take_slot(crew)
                        if slot is not None:
                            break
                    elif self._closed:
                        return
                    self._cond.wait(2.0)
                job = self._queue.popleft()
                crew["idle"] -= 1
                if self._rotate:
                    self._next_slot = (slot + 1) % len(self._schedule)
                self._cond.notify_all()              # the next connection in order may take the page after this one
            try:
                if self.stopped or self.should_stop():
                    self.stopped = True              # [중지]: pages still waiting keep their engine reading
                else:
                    self._run(crew, job)
            finally:
                with self._cond:
                    crew["idle"] += 1
                    self._cond.notify_all()

    def _run(self, crew, job):
        number = job[0]
        from ab_ocr.ocr import OCRCancelled
        from .comparison_ai import AIReviewCancelled
        if self.on_start is not None:
            self.on_start(number)
        try:
            if crew["session"] is not None:
                crew["session"].prepare_page(split=len(self.crews) > 1)
            if len(self.crews) > 1 and crew["session"].available:
                self.log(f"  {number}쪽: AI 담당 계정 · {crew['session'].short()}")
            number, started, review, extras, saved = job
            if self.stage(number, started, review, extras, crew["session"], crew["reader"], saved) == 130:
                self.stopped = True
            elif self.on_done is not None:
                self.on_done(number)
        except (OCRCancelled, AIReviewCancelled, KeyboardInterrupt):
            self.stopped = True
        except Exception as exc:                     # the page's own failure, as the inline loop reports it
            self.failed_page(number, exc)

    def abort(self):
        """Hand no more queued pages to the AI (an interrupted or failed run). Pages already being
        answered finish; the waiting ones keep their engine reading for the next run."""
        with self._cond:
            self.stopped = True
            self._cond.notify_all()

    def finish(self):
        """Wait for every page handed in; 130 when the run was stopped."""
        if self.should_stop():
            self._quota_stop.set()
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        for thread in self._threads:
            thread.join()
        self._quota_stop.set()
        if self._quota_thread is not None:
            self._quota_thread.join()
        return 130 if self.stopped else None


def _review_allowance(planned, settings, cap, used, reserved):
    """Called under the tally lock. Zero cap is subscription-only and unbounded."""
    return min(planned, settings.max_calls,
               settings.max_total_output_tokens // settings.max_output_tokens,
               max(0, cap - used - reserved) if cap else settings.max_calls)


def _memory_pressure():
    from .automatic_ocr import memory_status
    status = memory_status() or {}
    return (status.get('available_commit_mb', 4096) < 1024
            or status.get('available_physical_mb', 4096) < 256)


def _settings(args, remaining):
    from .comparison_ai import AISettings
    from .providers import default_model
    remaining = remaining or 100  # zero means no run-wide subscription cap; windows stay bounded
    return AISettings(args.reader, getattr(args, "model", None) or default_model(args.reader),
                      max_calls=max(1, min(100, remaining)), max_output_tokens=4096,     # per page plan
                      max_total_output_tokens=max(1, min(100, remaining)) * 4096)


def read_ahead_enabled() -> bool:
    return os.environ.get("YEONE_OCR_READ_AHEAD", "1").strip().lower() not in ("0", "false", "no", "off")


def _engine_options(args, pool, quick, skip):
    if pool is None:
        return {}
    from .automatic_ocr import gpu_engines_enabled, memory_status
    from .engine_pool import engine_parallelism, pages_at_once
    from .read_ahead import PAGE_ENGINES

    resident = pool.resident()
    requested = getattr(args, 'local_engine_parallel', 0) or 0
    excluded = set(getattr(args, 'local_exclude_engines', None) or ()) | set(skip)
    if quick:                                       # else its saved readings of finished pages would be dropped too
        excluded.update(pool.failed_gpu_engines())
    easyocr = getattr(args, 'local_easyocr', None)
    if not (args.mode != 'horizontal_zh' if easyocr is None else easyocr):
        excluded.add('easyocr')
    gpu = getattr(args, 'local_gpu_engines', None)
    ahead = getattr(pool, 'ahead', None)

    def parallel(engines):
        memory = memory_status()
        count = engine_parallelism(engines, requested, resident=resident, memory=memory)
        if ahead is not None:
            ahead.workers = count
            ahead.lanes = pages_at_once(requested, memory=memory) if set(engines) <= PAGE_ENGINES else 1
        return count
    options = {"recognizer": pool.recognize if ahead is None else ahead.recognize, "resident": resident,
               "gpu_engines": gpu_engines_enabled() if gpu is None else bool(gpu),
               "parallel": parallel}
    if excluded:
        options['exclude'] = tuple(sorted(excluded))
    enhancement = getattr(args, 'local_enhance', 'none')
    if enhancement not in (None, 'none'):
        options['input_enhancement'] = enhancement
    return options


def _witness_engine(project, number, args, old, reader):
    """The one engine to run on a page Claude reads by the economy level, or None for every installed engine.

    There the engine's text is no longer the document's: it only says where the AI may be wrong, and every accuracy
    figure of that level was measured with Tesseract alone. A page other engines have read keeps them all, so its
    recorded reading stays the same."""
    with project.peek(number) as page:
        engines = {run["engine"] for run in page["runs"]}
    if engines - {WITNESS_ENGINE}:
        return None
    if getattr(args, "local_all_engines", False) or getattr(args, "local_ai_level", None) != "economy":
        return None
    first = (old or {}).get("local_first") or {}
    read = "checks" in (first.get("ai_page") or {})       # the AI's text is the document's (_record keeps it only then)
    if engines and first and not getattr(args, "force", False):
        if read:
            return WITNESS_ENGINE                  # already read this way: nothing to add, signed in or not
        if (first.get("review") or {}).get("status") in RESUME_DONE:
            return None                            # finished with the engine's own text: it deserves the best engine
    if not getattr(reader, "economy", False) or reader.session.plan != "claude":
        return None
    return WITNESS_ENGINE


def _recognize_page(project, number, args, pool, saver, *, old, quick, fast, vote, witness=None):
    from . import cli
    from .automatic_ocr import run_automatic_page
    from .comparison import NoEngineLeft
    from .local_options import FastPlan, apply_votes

    def read(only=None, skip=()):
        return run_automatic_page(project, number, profile=args.local_profile,
                                  direction='horizontal' if args.mode == 'horizontal_zh' else 'vertical',
                                  dpi=args.dpi, engine_root=getattr(args, 'local_engine_root', None),
                                  force=getattr(args, 'force', False), should_stop=cli.CANCEL.is_set,
                                  on_result=saver.maybe,
                                  on_recognition=lambda: cli.page_event(number, 'reocr' if old else 'ocr'),
                                  **_engine_options(args, pool, quick, skip),
                                  **({'quick': True} if quick else {}), **({'only': only} if only else {}))

    if witness is not None:
        outcome = read((witness,))
        if outcome.get('cancelled') or (outcome.get('selection') or {}).get('selected_engine'):
            if getattr(pool, 'ahead', None) is not None and not outcome.get('cancelled'):
                pool.ahead.page_read()
            if project.dirty:
                saver.save()
            return outcome
        cli.log(f"  {number}쪽: 대조용 엔진({witness})이 글을 읽지 못해 다른 로컬 엔진으로도 읽습니다.")
    only = fast.engines() if fast is not None else None
    outcome = read(only)
    if quick and not outcome.get('cancelled') and not (outcome.get('selection') or {}).get('selected_engine'):
        tried = set(outcome.get('errors', ())) | set(outcome.get('completed', ())) | set(outcome.get('skipped', ()))
        tried.discard('automatic')
        if tried:
            cli.log(f"  {number}쪽: {', '.join(sorted(tried))} 판독이 비어 다른 로컬 엔진으로 다시 읽습니다.")
            try:
                outcome = read(skip=tried)
            except NoEngineLeft:                       # a picture or a page nearly empty, on a PC with one engine: it stays as read
                pass
    if getattr(pool, 'ahead', None) is not None and not outcome.get('cancelled'):
        pool.ahead.page_read()
    if only and not outcome.get('cancelled') and FastPlan.needs_fallback(outcome.get('selection')):
        cli.log(f"  {number}쪽: 줄인 엔진({', '.join(only)})의 점수가 낮아 모든 엔진으로 다시 읽음")
        only = None
        outcome = read()
    if fast is not None and not outcome.get('cancelled'):
        fast.observe(outcome.get('selection'), narrowed=bool(only))
        if fast.seen == fast.sample and not only and fast.engines():
            cli.log(f"  표본 {fast.sample}쪽 뒤로는 {', '.join(fast.engines())} 엔진만 먼저 읽습니다(--local-engine-plan fast)")
    if vote and not outcome.get('cancelled'):
        voted = apply_votes(project, number)
        if voted:
            cli.log(f"  {number}쪽: 엔진 다수결로 {voted}곳 채택(초록, 비교·교정 창에서 되돌릴 수 있음)")
    if project.dirty:              # a page whose engine readings were all reused changed nothing to save
        saver.save()
    return outcome


def _current_baseline(project, number, args, outcome, log):
    from .comparison import ComparisonError, _run_complete, _run_profile

    with project.peek(number) as page:                      # copy the baseline run and a few flags, not the page
        selected = copy.deepcopy(next((run for run in page['runs'] if run['id'] == page['baseline_run_id']), None))
        page = {key: copy.deepcopy(page.get(key)) for key in ('corrected_text', 'edits', 'reviewed', 'baseline_choice')}
    successful = set(outcome.get('completed', [])) | set(outcome.get('skipped', []))
    expected = (args.local_profile, 'horizontal' if args.mode == 'horizontal_zh' else 'vertical')
    # A completed baseline anchoring manual work can remain when its engine is disabled.
    kept = (selected is not None and selected['engine'] not in successful and _run_complete(selected)
            and (page['corrected_text'] is not None or page['edits'] or page['reviewed']
                 or page.get('baseline_choice') == 'manual'))
    if selected is None:
        reason = '기준 판독이 없음'
    elif selected['engine'] not in successful and not kept:
        reason = f"기준 판독 엔진 {selected['engine']}이 이번에 돌지 않았고 고친 내용으로 고정된 판독도 아님"
    elif (profile := _run_profile(selected)) != expected:
        reason = f"기준 판독({selected['engine']})의 문서 종류·방향 {'/'.join(map(str, profile))} ≠ 이번 {'/'.join(expected)}"
    elif (dpi := selected.get('request', {}).get('dpi')) != args.dpi:
        reason = f"기준 판독({selected['engine']})의 해상도 {dpi} ≠ 이번 {args.dpi}"
    else:
        if kept:
            log(f"  {number}쪽: 기준 판독은 고친 내용을 지키려고 고정한 {selected['engine']} 판독"
                '(이번에 돌지 않은 엔진 — 저장된 판독을 그대로 씀)')
        return selected
    ran = ', '.join(sorted(successful)) or '없음'
    raise ComparisonError(f'이번 조건에서 성공한 로컬 기준 판독이 없습니다({reason} · 이번에 읽은 엔진: {ran}). '
                          '이전 판독은 보존했습니다.')


def _finish_local_run(args, work, doc, project, pool, pages, layout_lines, summary):
    from . import cli

    with work.state_writer():
        state = work.load_state()
        state['local_first_last_run'] = summary
        work.save_state(state)
    completed = [number for number in pages if work.record_path(number).is_file()]
    if not work.source_matches(args.dpi):
        cli.log('원본이 변경되어 문서 출력을 중단했습니다. 완료 기록은 보존했습니다.')
        return 2
    failed = summary['failed_pages']
    if not completed:
        return 3 if failed else 2
    calls, cap = summary['calls'], summary['cap']
    review_rc = 3 if failed else 4 if summary['incomplete_review_pages'] else 0
    if getattr(args, 'local_review_only', False):
        cli.log(f'미완료 검증 끝: 구간 검증 {calls}회 · 상한 {cap or "없음"} · 기존 OCR·교정문·출력 문서 보존')
        return review_rc
    if getattr(args, "_repair", None) is not None:
        args._repair.update(work=work, failed=set(failed))
        found = _pages_to_repair(work, project, completed, len(doc), cli)
        if found:
            args._repair["pages"] = found       # read again by the AI first; that round makes the documents
            return review_rc
    # Local review owns the model budget, so document assembly stays offline.
    build_args = copy.copy(args)
    build_args.no_context_model = True
    if layout_lines:
        build_args._source_layout_lines = layout_lines
    if getattr(args, 'pdf_only', False):
        rc = cli.make_textlayer(build_args, work, completed)
    elif getattr(args, 'defer_recheck_hwpx', False):
        rc = 0
    else:
        rc = cli.cmd_build(build_args, work, doc)
    cli.cmd_review(build_args, work, doc)
    cli.cmd_report(build_args, work, doc)
    cli.log(f"끝: 로컬 우선 인식 · 이번 실행 구간 검증 {calls}회 · 상한 {cap or '없음'} · 비교 프로젝트 {project.project_path}")
    cli.log('AI 수정 제안은 비교·교정 창에서 채택·기각합니다. 원시 판독과 사람 교정은 보존됩니다.')
    return rc or review_rc


def _book_records(work, count):
    return [r for n in range(1, count + 1) if work.record_path(n).is_file() and (r := work.load_record(n))]


WHOLE_PAGE_CALLS = 12          # a page asked about in more requests than this is read whole instead: one to three requests


def _untouched(project, work, number, record=None):
    """Nobody has corrected the page: another reading may take the place of its text."""
    if record is None and work.record_path(number).is_file():
        record = work.load_record(number)
    with project.peek(number) as page:
        return not _human_edited(page) and not (record and _protected_record(work, number, record))


def _pages_to_repair(work, project, completed, count, cli):
    """Pages of a fast run that came out as noise, or that wait for the measured plan, and nobody has corrected."""
    from .garbled import MOST, garbled_pages, spans, unsettled
    records = _book_records(work, count)
    by_page = {r["pdf_page"]: r for r in records}

    def untouched(number):
        return _untouched(project, work, number, by_page[number])
    waiting = [n for n in completed if n in by_page and unsettled(by_page[n]) and untouched(n)]
    many = [n for n in completed if n in by_page and not read_by_ai(by_page[n]) and untouched(n)
            and ((by_page[n].get("local_first") or {}).get("review") or {}).get("whole_page")]
    found = [n for n in garbled_pages(records, set(completed)) if n not in many and untouched(n)]
    if many:
        cli.log(f"▶ 의심 구간이 많은 {len(many)}쪽({spans(many)}쪽)은 AI가 쪽 전체를 원본 그림에서 읽습니다(구간마다 묻는 것보다 요청이 적습니다). "
                "문서는 그다음에 만듭니다.")
    if found and len(records) > 9 and len(found) > MOST * len(records):
        cli.log(f"주의: 판독이 깨진 쪽이 {len(found)}쪽으로 너무 많아 AI가 다시 읽지 않습니다. "
                "설정 → 읽는 방법을 「AI 계정으로 읽기」로 바꾸고 이어서 할 때를 「남은 쪽 OCR + 보류 검증」으로 두어 책 전체를 다시 읽으세요.")
        return sorted({*waiting, *many})
    if found:
        cli.log(f"▶ 판독이 깨진 {len(found)}쪽({spans(found)}쪽)은 AI가 원본 그림에서 다시 읽습니다(구독 사용량에서 쪽마다 요청 한 번쯤). "
                "문서는 그다음에 만듭니다.")
    if waiting:
        cli.log(f"▶ 임시로 읽었거나 확인을 마치지 못한 {len(waiting)}쪽({spans(waiting)}쪽)도 이어서 읽습니다.")
    return sorted({*found, *waiting, *many})


def _still_garbled(work, count, pages, cli):
    """After the second round: pages the AI could not read either are left for a person, and said to be."""
    from .garbled import garbled_pages, spans
    left = garbled_pages(_book_records(work, count), set(pages))
    for number in left:
        record = work.load_record(number)
        review = record["local_first"].setdefault("review", {})
        review.update(status="pending", reason="판독이 깨진 쪽을 AI도 읽지 못함 — 원본과 대조해 직접 고치세요")
        work.save_record(number, record)
    if left:
        cli.log(f"주의: {spans(left)}쪽은 AI도 읽지 못해 깨진 글이 그대로 있습니다. 원본과 대조해 비교·교정에서 고치세요. "
                "AI가 잠시 답하지 못한 것이면 다시 실행할 때 이 쪽만 다시 읽습니다.")
    return left


def _plan_ready(args):
    """Is a signed-in plan there to read whole pages with?"""
    from . import subscriptions
    from .claude_subscription import auth_mode
    return auth_mode(getattr(args, "local_ai_auth", None)) != "api" and subscriptions.pick(getattr(args, "local_ai_plan", None))[0] is not None


def command(args, *, work=None, doc=None):
    """Run. In the fast way with the AI's help, pages that came out as noise are then read whole by the AI."""
    from . import cli
    from . import subscriptions
    args._api_held = []                         # copied with the arguments into every round
    subscriptions.chosen(None)
    if (getattr(args, "ocr_strategy", None) != "local-fast-review" or getattr(args, "local_review_only", False)
            or not getattr(args, "local_ai_review", True) or not _plan_ready(args)):
        return _command_with_engines(args, work=work, doc=doc)
    again = copy.copy(args)
    repair = args._repair = {"pages": [], "failed": set(), "work": None}         # shared by every round
    rc = _command_with_engines(args, work=work, doc=doc)
    if not repair["pages"] or rc not in (0, 3, 4):
        return rc
    if cli.CANCEL.is_set():
        return 130                              # stopped between the two: no document was made yet
    cli.progress("again", 0, 0)
    again.ocr_strategy, again.local_ai_page, again.local_ai_accept, again.local_skip_blank = "local-first", "auto", None, False
    again.force, again.local_resume, again._only_pages = False, "unfinished", set(repair["pages"])
    second = _command_with_engines(again, work=work, doc=doc)
    if second not in (0, 3, 4) or cli.CANCEL.is_set():
        return second
    from .pdfio import open_pdf
    done = repair["work"]
    with (contextlib.nullcontext(doc) if doc is not None else open_pdf(args.pdf)) as book:
        left = _still_garbled(done, len(book), repair["pages"], cli)
    if any(not done.record_path(n).is_file() for n in repair["failed"]):
        return 3                                # a page that failed in the first round and was not read in the second
    return second or (4 if left else 0)


def _command_with_engines(args, *, work=None, doc=None):
    """Run; then, for pages one engine read for an AI reading that never came, run the other engines too: without
    the AI their text is the document's."""
    from . import cli
    args._thin_pages = thin = set()                 # shared by every round: a page leaves it once the AI has read it
    before = copy.copy(args)
    rc = _command_rounds(args, work=work, doc=doc)
    if not thin or rc not in (0, 3, 4) or cli.CANCEL.is_set() or getattr(args, "local_review_only", False):
        return rc
    cli.log(f"▶ AI가 읽지 못한 {len(thin)}쪽은 엔진 글이 문서에 들어가므로 나머지 로컬 엔진으로도 읽습니다.")
    cli.progress("again", 0, 0)
    before.force, before.local_resume, before.local_all_engines, before._only_pages = False, "unfinished", True, set(thin)
    return _run_command(before, work=work, doc=doc)


def _command_rounds(args, *, work=None, doc=None):
    """Run once; while pages are left only because the Claude plan reached its limit, wait and read those."""
    from . import cli
    before, waiting = copy.copy(args), None
    for round_ in range(MAX_LIMIT_ROUNDS):
        rc = _run_command(args, work=work, doc=doc)
        left = getattr(args, "_limited_pages", None) or set()
        if not left or rc not in (0, 3, 4) or cli.CANCEL.is_set() or left == waiting or round_ + 1 == MAX_LIMIT_ROUNDS \
                or not _wait_for_limit(len(left), cli):
            return rc
        waiting = left
        cli.log("▶ Claude 구독이 다시 열려 남은 쪽을 이어서 읽습니다.")
        cli.progress("again", 0, 0)
        args = copy.copy(before)
        args.force, args.local_resume, args._only_pages = False, "unfinished", left     # the other pages stay as recorded
    return rc


def _set_old_way_aside(args, work, pages, fast, log):
    """The pages of the earlier way this run reads again (--old-records reread); the others are told of."""
    from .old_way import is_old_way, set_aside
    settle_quietly(work, log)                       # of a run that was cut off
    if getattr(args, "local_review_only", False) or getattr(args, "force", False):
        return set()
    if getattr(args, "old_records", "keep") != "reread" or fast or getattr(args, "local_ai_page", "off") != "prefer":
        count = sum(is_old_way(work.load_record(n)) for n in pages)
        if count:
            why = ("쓸 수 있는 AI 계정이 없어 새 방식으로 바꾸지 못했습니다. 설정 → AI 계정에서 로그인을 확인하세요."
                   if getattr(args, "old_records", "keep") == "reread" and not fast
                   else "「AI 계정으로 읽기」로 OCR을 시작해 [예]를 고르면 새 방식으로 다시 읽어 저장합니다.")
            log(f"주의: {count}쪽은 예전 방식으로 읽은 기록이라 그대로 둡니다. {why}")
        return set()
    chosen, kept = set_aside(work, pages)
    if chosen:
        log(f"예전 방식으로 읽은 {len(chosen)}쪽을 새 방식으로 다시 읽어 저장합니다. 예전 기록은 readings/prev/ 에 남깁니다.")
    if kept:
        log(f"  직접 고친 것으로 보이는 {len(kept)}쪽({', '.join(map(str, kept[:12]))}{' …' if len(kept) > 12 else ''})은 예전 기록을 그대로 둡니다.")
    return chosen


def _run_command(args, *, work=None, doc=None):
    from ab_ocr.ocr import render_cache
    from . import cli
    from .engine_pool import EnginePool
    # One page is rendered for every engine, the preview and the review crops;
    # engine workers stay loaded across pages.
    from ab_ocr.ocr import input_enhancement
    from ab_ocr.local_engines import easyocr_runtime, fast_horizontal_ocr, line_verification
    # "두 단 조판" off: Tesseract reads across the columns as well, for a book whose pages are taken for two columns.
    os.environ["YEONE_OCR_SPLIT_COLUMNS"] = "1" if getattr(args, "local_columns", True) else "0"
    enhancement = getattr(args, "local_enhance", "none")
    enhancement = None if enhancement in (None, "none") else enhancement
    verify = getattr(args, "local_line_verification", False)
    fast = getattr(args, "ocr_strategy", None) in FAST_STRATEGIES and not getattr(args, "local_review_only", False)
    # Pages wait for the AI while the engines read on: keep their renders for the AI stage too
    # (3 for the engines plus about two per AI page slot) instead of rasterizing them again.
    ai_pages = max(1, min(MAX_AI_PAGES, int(getattr(args, "local_ai_pages", AI_PAGES) or AI_PAGES)))
    with render_cache(pages=3 + 2 * ai_pages), input_enhancement(enhancement), line_verification(verify), fast_horizontal_ocr(fast and not verify), \
            easyocr_runtime(getattr(args, "local_easyocr_threads", 2) or 2, getattr(args, "local_easyocr_batch", 1) or 1), \
            EnginePool(should_stop=cli.CANCEL.is_set, log=cli.log) as pool, ExitStack() as writes:
        return _command(args, work=work, doc=doc, pool=pool, writes=writes)


def _command(args, *, work=None, doc=None, pool=None, writes=None):
    from . import cli
    from .comparison import ComparisonError
    from .comparison_storage import ProjectStorageError
    from .comparison_ai import AIReviewError, AIReviewCancelled, ReviewPolicy, prepare_plan, run_plan
    from .pdfio import open_pdf, parse_pages
    from .readers import environment_key, split_keys
    from ab_ocr.ocr import OCRError, OCRCancelled

    pdf_only = getattr(args, "pdf_only", False)
    bad = None if pdf_only else cli._check_document(args)
    if bad:
        cli.log(bad)
        return 2
    from . import subscriptions
    # Plan limits may have reset since the last run. Before the defaults are chosen: a plan still noted as out
    # of use would switch AI page reading off for this whole run.
    subscriptions.reset_exhausted()
    _prefer_measured_plan(args, cli)
    resolved = _resolve_ai_defaults(args, cli)
    cap = getattr(args, "local_ai_max_calls", 20)
    if type(cap) is not int or not 1 <= cap <= 100:
        cli.log("의심 구간 API 호출 상한은 1~100이어야 합니다.")
        return 2
    command_cap = getattr(args, "max_calls", 0)
    cap = min(cap, command_cap) if command_cap else cap
    if getattr(args, "local_ai_auth", None) == "subscription":
        cap = getattr(args, "local_ai_subscription_calls", 0)
        if type(cap) is not int or cap < 0:
            cli.log("구독 구간 검증 상한은 0(자체 상한 없음) 이상의 정수여야 합니다.")
            return 2
    owned_doc = doc is None
    doc = doc or open_pdf(args.pdf)
    split = None
    project = None
    storage_fault=[]
    try:
        work = work or Work(args.pdf, getattr(args, "work", None))
        work.ensure_source(args.dpi)
        pages = parse_pages(getattr(args, "pages", None), len(doc))
        if not pages:
            cli.log(f"오류: 고른 쪽({args.pages})이 이 책에 없습니다. 이 책은 {len(doc)}쪽까지 있습니다.")
            return 2
        work.ensure_pages(pages, len(doc))
        cli.resolve_mode(args, doc, work)
        source = _source(work, doc)
        # Hangul read by the Chinese-only models becomes look-alike Han (口·是·日) or vanishes, and every
        # HWPX built from those readings carries it. Correct the document kind before any engine runs.
        from .script_detection import ensure_profile
        ensure_profile(args, doc, work, pages, source=source, log=cli.log, lock=cli.DOC_LOCK,
                       should_stop=cli.CANCEL.is_set)
        fast_mode = getattr(args, "ocr_strategy", None) in FAST_STRATEGIES and not getattr(args, "local_review_only", False)
        quick = fast_mode and args.mode == "horizontal_zh" and args.local_profile != "mixed"
        collect_layout = fast_mode and not pdf_only and not getattr(args, "no_document_editing", False) and Path(args.pdf).suffix.lower() == ".pdf"
        layout_lines = {}
        if collect_layout:
            from .source_typography import source_line_blocks
            cli.log("  판독과 함께 원본 줄 위치·글자 크기를 수집합니다. HWPX는 전체 판독과 배치 정리가 끝난 뒤 만듭니다.")
        if quick and pool is not None:
            pool.max_requests = 64
        if getattr(args, "print_offset", None) is None:
            state = work.load_state()
            args.print_offset = state.get("print_offset")
            if args.print_offset is None:
                args.print_offset = cli.detect_print_offset(doc)
        resume = getattr(args, "local_resume", "unfinished") or "unfinished"
        project = _project(source, work, lazy_pages=resume == "continue" and not getattr(args, "local_review_only", False))
        with work.state_writer():
            state = work.load_state()
            state["local_first_project"] = str(project.project_path)
            work.save_state(state)
        upgraded = _set_old_way_aside(args, work, pages, fast_mode, cli.log)
        if writes is not None:
            writes.enter_context(work.status_batch())
        cli.log(f"▶ 로컬 우선 인식: {len(pages)}쪽 · 의심 구간 검증 상한 {str(cap) + '회' if cap else '없음(서비스 한도 적용)'} · "
                f"쪽 AI 판독 {getattr(args, 'local_ai_page', 'off')} · "
                f"검증 제안 자동 반영 {'켬' if getattr(args, 'local_ai_accept', False) else '끔'}")
        review_enabled = bool(getattr(args, "local_ai_review", True))
        # One snapshot of the confusion ledger for the whole run: every page's plan sees the same
        # learned characters, and this run's corrections join the ledger only when it ends.
        from .confusion_memory import load_for_review
        learned = load_for_review(cli.log) if getattr(args, "local_learned_confusions", True) else None
        if learned is not None:
            cli.log(f"  엔진 혼동 장부: 이 엔진들이 자주 틀린 글자 {sum(r.risky for r in learned.rows)}개를 신뢰도와 상관없이 검증에 보탭니다")
        from . import subscriptions
        api = _api_fallback(args)
        if api is not None and _limit_policy(args) == "other":
            cli.log(f"  읽는 순서: 구독 계정(Claude → ChatGPT → Gemini) → API({api.names()} · 이번 실행 최대 {api.calls}회, 요금 청구) → 로컬 엔진")
        keys = split_keys(args.reader, environment_key(args.reader)) if review_enabled else []
        key = keys[0] if keys else ""
        session = None
        if review_enabled:
            # A signed-in plan's own CLI (personal plan, no API charge): Claude Code, Codex CLI or Gemini CLI.
            from .claude_subscription import auth_mode
            requested = getattr(args, "local_ai_auth", None)
            plan, note = subscriptions.choose(requested, args.reader, key, getattr(args, "local_ai_plan", None))
            if plan:
                chosen = getattr(args, "model", None) or ""
                args.reader = subscriptions.PROVIDERS[plan]
                args.model = subscriptions.model(plan, chosen if subscriptions.accepts_model(plan, chosen) else None)
                if plan == "gemini" and getattr(args, "local_gemini_model", None):
                    args.model = args.local_gemini_model
                key = subscriptions.KEYS[plan]
                alone = plan == "claude" and _limit_policy(args) != "other"       # waits for Claude: buys nothing meanwhile
                session = subscriptions.Session(plan, getattr(args, "local_ai_plan", None), api=None if alone else api, gemini_model=getattr(args, "local_gemini_model", None), log=cli.log,
                                                should_stop=cli.CANCEL.is_set, alone=alone)
                _by_hand(session, args)
                subscriptions.activate(session)     # the window's [다음 구독으로 넘기기] switches this connection
            elif auth_mode(requested) == "subscription":
                if api is not None:         # no usable plan: straight to the API keys, recorded as the first plan's work
                    args.reader, args.model = subscriptions.PROVIDERS["claude"], subscriptions.model("claude", None)
                    key = subscriptions.KEYS["claude"]
                    session = subscriptions.Session(None, getattr(args, "local_ai_plan", None), api=api, log=cli.log, should_stop=cli.CANCEL.is_set)
                    _by_hand(session, args)
                    subscriptions.activate(session)
                    note = (note + " → " if note else "") + f"API({api.names()})로 읽습니다."
                else:
                    key = ""
            if note:
                cli.log("  " + note + (f" · 모델 {args.model}" if plan else ""))
        failed, incomplete = [], []
        limited = args._limited_pages = set()
        only = getattr(args, "_only_pages", None)       # a later round of command(): the pages the limit left
        import threading
        tally, tally_lock = {"calls": 0, "reserved": 0}, threading.Lock()  # Shared by the AI workers.
        cli.LOCAL_API_CALLS = 0
        cli.LOCAL_PAGE_CALLS = 0
        summaries = {}
        saver = _Checkpoint(project)
        from .local_options import FastPlan, is_blank
        defaults = {"engine_plan": ("local_engine_plan", "all"), "vote": ("local_vote", False),
                    "columns": ("local_columns", True), "textlayer_witness": ("local_textlayer_witness", False),
                    "skip_blank": ("local_skip_blank", False), "enhance": ("local_enhance", "none"),
                    "ai_batch": ("local_ai_batch", 1), "line_verification": ("local_line_verification", False),
                    "exclude_engines": ("local_exclude_engines", []), "easyocr": ("local_easyocr", None),
                    "easyocr_threads": ("local_easyocr_threads", 2),
                    "easyocr_batch": ("local_easyocr_batch", 1), "ai_accept": ("local_ai_accept", False),
                    "ai_detail_tile": ("local_ai_detail_tile", 0), "korean_forms": ("local_korean_forms", True),
                    "ai_page": ("local_ai_page", "off")}
        options = {}
        for option, (name, default) in defaults.items():
            default = resolved.get(option, default)                 # automatic choices are not trial options
            value = getattr(args, name, default)
            if value is not None and (type(value), value) != (type(default), default):
                options[option] = value
        if options:
            cli.log("  선택 옵션(측정 전 시험 기능): " + ", ".join(f"{k}={v}" for k, v in options.items()))
        fast = FastPlan() if not quick and options.get("engine_plan") == "fast" else None

        def witness_text(number):
            from .pdfio import text_layer
            try:
                with cli.DOC_LOCK:
                    return text_layer(doc, number).plain()
            except Exception:
                return None

        witnessed = set()                              # pages only the witness engine read
        if not hasattr(args, "_thin_pages"):
            args._thin_pages = set()
        reference_ocr = None
        if getattr(args, 'local_reference_hwpx', None):
            from .reference_ocr import ReferenceOCR
            reference_ocr = ReferenceOCR(args.local_reference_hwpx)
            cli.log(f'  참고 OCR: {reference_ocr.path.name} · 문단 대응 후 읽기 문맥으로만 사용 · 원본 이미지 검증 유지')
        page_reader = None if getattr(args, 'local_review_only', False) else _ai_page_reader(args, project, work, cli, session, api)
        def ai_stage(number, started, review, extras, stage_session, stage_reader, saved=False):
            """The AI part of one page after the engines: checkpoint, AI page reading beside the review
            (review plan, review, accepted proposals), record. Inline, or on a worker of a signed-in plan
            (_AiWorkers) while the engines read on. Returns 130 when stopped."""
            cli.page_event(number, 'ai-review')
            cli.log(f"  {number}쪽: AI 판독·미완료 검증 점검(완료 응답은 재사용)")
            # Checkpoint local output BEFORE preparing or sending any API call.
            if not saved:
                _save_record(project, number, args, work, started, review, extras=extras)
            # The page reading and the review do not depend on each other (they meet in the record): both go out now.
            reading = _Side(stage_reader, number) if stage_reader is not None else None
            try:
                stopped = None
                if reading is not None and getattr(stage_reader, "double", False):
                    # Read twice first: on a page where the two readings agree, every doubtful glyph has been
                    # looked at already and the span review (often dozens of calls) has nothing to add.
                    extras["ai_page"] = reading.result()
                    if _checked_page(project, number, extras["ai_page"]):
                        from .ai_check import compose
                        stopped = False
                        raw = (_selected(project, number) or {}).get("raw") or {}
                        if project.set_page_reading(number, compose(raw.get("text") or "", extras["ai_page"])[0]):
                            project.save()               # the editor starts from the text the document gets
                        failed = extras["ai_page"].get("check_failure")
                        if extras["ai_page"].get("provisional"):
                            review.update(status="pending", reason="Claude 구독이 답하지 못해(한도·로그인·일시 오류) 다른 구독으로 임시로 읽음 — 다시 실행하면 이 쪽만 Claude로 읽음")
                            incomplete.append(number)
                        elif failed:
                            review.update(status="pending", reason=f"두 판독은 일치하지만 글자 재확인을 마치지 못함 — {failed}")
                            incomplete.append(number)
                            cli.log(f"  {number}쪽: 글자 재확인 보류 — 다시 실행하면 저장된 두 판독으로 재확인만 이어 합니다")
                        else:
                            review.update(status="reviewed", reason=(
                                "AI가 두 번 모두 글자가 없는 쪽(그림·빈 쪽)으로 읽음" if extras["ai_page"].get("textless") else
                                "절약 읽기: AI가 한 번 읽음. 확신하지 못한 글자와 로컬 엔진이 비슷한 글자·용량·부정사를 다르게 읽은 곳을 표시함"
                                if extras["ai_page"].get("economy") else
                                "AI가 따로 두 번 읽은 판독이 일치하고 다른 글자를 확대해 재확인함"))
                    elif number in witnessed and not (extras["ai_page"] or {}).get("verified"):
                        # The document would get the witness engine's text: the other engines read the page first
                        # (command), and only the best reading's doubtful spans are worth asking about.
                        stopped = False
                        args._thin_pages.add(number)
                        review.update(status="pending", reason="AI가 쪽을 읽지 못해 다른 로컬 엔진으로 다시 읽을 쪽")
                        incomplete.append(number)
                if stopped is None:
                    stopped = review_stage(number, started, review, extras, stage_session)
            except BaseException:
                if number in witnessed:
                    args._thin_pages.add(number)
                if reading is not None:
                    try:
                        extras["ai_page"] = reading.result()
                    except Exception:
                        pass                    # the review's own failure is the one to report
                raise
            if reading is not None:
                extras["ai_page"] = reading.result()
            if stopped or cli.CANCEL.is_set():
                return 130
            if not work.source_matches(args.dpi):
                raise ComparisonError("처리 중 원본이 변경되어 출력 기록을 갱신하지 않았습니다.")
            _save_record(project, number, args, work, started, review, render=False, extras=extras)
            summaries[str(number)] = review
            if (extras.get("ai_page") or {}).get("verified"):
                args._thin_pages.discard(number)
            reader_session = getattr(stage_reader, "session", None)
            if (reader_session is not None and reader_session.alone
                    and (review.get("status") not in RESUME_DONE or not extras.get("ai_page"))
                    and ((extras.get("ai_page") or {}).get("provisional") or subscriptions.rest_left("claude") is not None)):
                limited.add(number)                     # left for the measured plan, whose limit opens again
            from .state import review_page_mark
            cli.page_event(number, review_page_mark(review))
            cli.log(f"  {number}쪽: {REVIEW_STATUS_LABELS.get(review['status'], review['status'])} · "
                    f"로컬 엔진 {(_selected(project, number) or {}).get('engine', '')}")
            return None

        def memory_stop():
            if not _memory_pressure():
                return False
            cli.log('메모리 여유 부족으로 안전 중지: 저장된 체크포인트를 보존하고 새 OCR·AI 요청을 멈춥니다.')
            cli.CANCEL.set()
            return True

        def review_stage(number, started, review, extras, stage_session):
            """The review of one page's suspicious spans. True when stopped."""
            if memory_stop():
                return True
            settings = _settings(args, cap)
            try:
                plan = prepare_plan(project, [number], ReviewPolicy(selective=True, batch_size=getattr(args, "local_ai_batch", 1) or 1,
                                                                    detail_tile=getattr(args, "local_ai_detail_tile", 0) or 0),
                                    settings=settings,
                                    should_stop=cli.CANCEL.is_set, confusions=learned,
                                    page_context_fallback=bool(getattr(args, 'local_review_only', False)),
                                    target_limit=2000 if getattr(args, 'local_review_only', False) else None,
                                    auto_split_targets=True, reference_ocr=reference_ocr)
            except AIReviewError as exc:
                review.update(status="pending", error=str(exc))
                if review_enabled:
                    cli.log(f"  {number}쪽: AI 검증 보류 — {exc}")
                if review_enabled:
                    incomplete.append(number)
            else:
                review.update(copy.deepcopy(plan.summary))
                plan_path = work.dir / "local-first-review" / f"p{number:03d}-{plan.fingerprint[:24]}.json"
                plan_path.parent.mkdir(exist_ok=True)
                write_atomic(plan_path, json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
                review["plan_path"] = str(plan_path)
                unresolved = bool(plan.summary.get("unlocalized_targets"))
                # Engines that failed on this page leave fewer readings to compare: a page that then has
                # nothing to send is not "checked", it is unchecked evidence (Codex review, 1.2.17).
                weakened = bool(review.get("engine_errors")) and review.get("single_reading")
                if plan.summary["calls"] == 0:
                    review["status"] = "needs-local-review" if unresolved or weakened else "no-api-needed"
                    if weakened:
                        review["reason"] = "엔진 실패로 남은 판독이 하나뿐이고 의심 구간도 찾지 못함"
                    if (unresolved or weakened) and review_enabled:
                        incomplete.append(number)
                elif (getattr(args, "_repair", None) is not None and review_enabled and stage_session is not None
                        and stage_session.available and plan.summary["calls"] > WHOLE_PAGE_CALLS and _untouched(project, work, number)):
                    review.update(status="pending", whole_page=True, reason="의심 구간이 많아 쪽 전체를 AI가 다시 읽음")
                    cli.log(f"  {number}쪽: 의심 구간 {plan.summary['targets']}개(요청 {plan.summary['calls']}회)는 하나씩 묻지 않고, "
                            "뒤에 쪽 전체를 AI가 한 번 읽습니다.")
                    incomplete.append(number)
                elif not review_enabled or not key or (
                        stage_session is not None and not stage_session.available):
                    review["status"] = "pending"
                    review["reason"] = (REVIEW_OFF_REASON if not review_enabled else "API 키 없음" if not key else
                                        stage_session.stop_reason() if stage_session is not None and not stage_session.available
                                        else "이번 실행 호출 상한 도달")
                    if review_enabled:
                        cli.log(f"  {number}쪽: AI 검증 보류 — {review['reason']} (이 쪽 {plan.summary['calls']}회 필요)")
                    if review_enabled:
                        incomplete.append(number)
                else:
                    from .comparison_ai import review_window
                    with tally_lock:
                        used, reserved = tally['calls'], tally['reserved']
                        allowance = _review_allowance(plan.summary['calls'], settings, cap, used, reserved)
                        tally['reserved'] += allowance
                    if not allowance:
                        reason = (f"구간 검증 호출 상한 {cap}회 도달 "
                                  f"(완료 {used}회 · 진행 예약 {reserved}회; 쪽 판독 별도)")
                        review.update(status='pending', reason=reason)
                        incomplete.append(number)
                        cli.log(f'  {number}쪽: AI 검증 보류 — {reason} · 남은 묶음은 보존합니다.')
                        return False
                    checkpoints = [0]
                    def checkpoint(_value):
                        checkpoints[0] += 1
                        cli.LOCAL_API_CALLS = tally["calls"] + checkpoints[0]
                        saver.save()
                    result = None
                    try:
                        plan = review_window(plan, allowance)
                        deferred = plan.summary.get('deferred_calls', 0)
                        if plan.summary.get('automatic_partitions'):
                            cli.log(f"  {number}쪽: 검증 대상 {plan.summary['targets']}개를 {plan.summary['automatic_partitions']}개 구간으로 자동 분할 · 요청당 최대 {plan.policy.batch_size}개")
                        cli.log(f"  {number}쪽: 의심 구간 {plan.summary['targets']}개 · "
                                + (f"AI 호출 최대 {plan.summary['calls']}회({stage_session.short()})" if stage_session is not None
                                   else f"API 최대 {plan.summary['calls']}회"))
                        review["status"] = "reviewing"
                        _save_record(project, number, args, work, started, review, render=False, extras=extras)
                        result = run_plan(project, plan, api_key=key, should_stop=cli.CANCEL.is_set, on_result=checkpoint,
                                          client_factory=(lambda _settings, _key: stage_session) if stage_session is not None else None,
                                          parallel=(getattr(args, "local_ai_parallel", 3) or 1) if stage_session is not None else 1,
                                          cancel_requests=True)
                    finally:
                        with tally_lock:
                            tally['reserved'] -= allowance
                            tally['calls'] += result['calls'] if result is not None else checkpoints[0]
                    if getattr(args, "local_ai_accept", False) and not getattr(args, 'local_review_only', False) and not deferred:
                        review["ai_accept"] = _accept_ai(project, number)
                        cli.log(f"  {number}쪽: AI 제안 반영 {review['ai_accept']['accepted']}개 · 보류 {review['ai_accept']['held']}개")
                    cli.LOCAL_API_CALLS = tally["calls"]
                    pending_proposals = sum(p.get('decision') == 'pending' and not p.get('stale')
                                            for p in project.ai_proposals(number))
                    review.update(status="failed" if result["failed"] else "needs-local-review" if unresolved or pending_proposals else "reviewed",
                                  pending_proposals=pending_proposals, outcome=result)
                    review.pop('deferred_calls', None)
                    if deferred:
                        review.update(status='pending', reason='다음 구간 검증 묶음 대기', deferred_calls=deferred)
                    if result["failed"] or unresolved or pending_proposals:
                        incomplete.append(number)
                    saver.save()
                    if result["cancelled"]:
                        review["status"] = "cancelled"
                        _save_record(project, number, args, work, started, review, render=False, extras=extras)
                        return True
                    if deferred and not result['failed']:
                        _save_record(project, number, args, work, started, review, render=False, extras=extras)
                        return review_stage(number, started, review, extras, stage_session)
            return False

        finished = [0]
        def page_finished(_number=None):
            """The progress bar counts pages that are finished (their AI part too), not pages the engines have read."""
            with tally_lock:
                finished[0] += 1
                count = finished[0]
            cli.progress("read", count, len(pages))

        def page_failed(number, exc):
            from .comparison_storage import ProjectStorageError
            cause=exc;seen=set()
            while cause is not None and id(cause) not in seen:
                seen.add(id(cause))
                if isinstance(cause,ProjectStorageError):
                    if not storage_fault:storage_fault.append(cause)
                    cli.CANCEL.set()
                    cli.log('  저장소 오류로 안전 중지: 다음 쪽 판독·새 AI 호출을 보내지 않습니다.')
                    break
                cause=cause.__cause__ or cause.__context__
            failed.append(number)
            cli.page_event(number, "fail")
            told = cli.disk_trouble(exc) if isinstance(exc, OSError) else None
            cli.log(f"  {number}쪽 오류: {told or exc}")
            page_finished()

        split = _AiWorkers.start(args, session, api, project, work, cli, ai_stage, page_failed, review_enabled,
                                 api_parallel=fast_mode and bool(key), on_done=page_finished)
        if resume != "unfinished":
            cli.log("  이어서 할 때: " + {"continue": "앞선 쪽은 점검하지 않고 바로 이어갑니다",
                                         "all": "앞선 쪽을 모두 다시 점검한 뒤 이어갑니다"}.get(resume, resume))
        engine_read = 0
        engine_seconds, began = [], time.perf_counter()     # of the pages an engine read in this run
        not_blank = set()                        # looked at while reading ahead
        if pool is not None and not getattr(args, 'local_review_only', False) and read_ahead_enabled():
            from .read_ahead import ReadAhead

            def unread(number):
                """Only a page the engines will certainly read: no record, no saved reading, not blank."""
                if work.load_record(number):
                    return False
                with project.peek(number) as page:
                    if page["runs"]:
                        return False
                if options.get("skip_blank"):
                    from ab_ocr.ocr import render_page
                    with render_page(project.source_path, number, args.dpi, should_stop=cli.CANCEL.is_set) as image:
                        if is_blank(image):
                            return False
                    not_blank.add(number)
                return True

            pool.ahead = ReadAhead(pool.recognize, pages, unread, stopped=cli.CANCEL.is_set)
        for index, number in enumerate(pages, 1):
            memory_stop()
            if cli.CANCEL.is_set():
                return 3 if storage_fault else 130
            if collect_layout:
                with cli.DOC_LOCK:
                    layout_lines[number] = source_line_blocks(doc[number - 1])
            page_resume = resume if only is None or number in only else "continue"
            started = time.perf_counter()
            extras = {"columns": bool(getattr(args, "local_columns", True)), "options": options or None,
                      "witness": witness_text(number) if options.get("textlayer_witness") else None}
            old = work.load_record(number)
            if fast_mode and old and read_by_ai(old):
                page_resume = "continue"        # the fast way has nothing better than the AI's reading of the whole page
            if resume != 'continue' and ((old or {}).get('local_first', {}).get('review') or {}).get('status') == 'completed':
                cli.log(f'  {number}쪽: 이전 버전의 검증 상태 재확인 — 저장된 응답 재사용 · 교정 이력 보존')
            if getattr(args, 'local_review_only', False):
                # This mode never calls recognition, page transcription or
                # auto-accept; even derived AI-merged output remains untouched.
                first = (old or {}).get('local_first') or {}
                done = first.get('review') or {}
                if provisional_page(old) and not _human_review_only(done):
                    cli.log(f'  {number}쪽: 임시 판독 — 일반 실행에서 Claude로 다시 읽을 쪽이라 검증하지 않음')
                if not first or _human_review_only(done) or provisional_page(old) or (done.get('status') in {'reviewed', 'no-api-needed', 'blank-page'}
                                 and not done.get('unlocalized_targets')):
                    if _human_review_only(done):
                        incomplete.append(number)
                        cli.page_event(number, 'review_pending')
                        cli.log(f'  {number}쪽: 사람 검수 대기 — 자동 검증 재실행 안 함 · 기존 기록 보존')
                    elif not first or provisional_page(old):
                        incomplete.append(number)
                    summaries[str(number)] = done
                    page_finished()
                    continue
                if first.get('source_sha256') != project.source_sha256:
                    raise ComparisonError('저장된 판독과 원본이 달라 재검증하지 않았습니다.')
                review = copy.deepcopy(done)
                review['status'] = 'pending'
                if split is not None:
                    cli.page_event(number, 'queued')
                    split.submit(number, started, review, extras, False)
                else:
                    if ai_stage(number, started, review, extras, session, None) == 130:
                        return 130
                    page_finished()
                continue
            if number not in upgraded and _protected_record(work, number, old) and not getattr(args, "force", False):
                cli.log(f"  {number}쪽: 기존 판독·사람 교정 보존(다시 인식하려면 강제 재판독)")
                cli.page_event(number, "record")
                page_finished()
                continue
            if (page_resume == "continue" and old and old.get("pipeline") == POLICY and old.get("local_first")
                    and not getattr(args, "force", False)):
                # 바로 이어가기: an earlier page is left as recorded, unchecked (its pending review too).
                done = old["local_first"].get("review") or {}
                summaries[str(number)] = done
                if review_enabled and (done.get("status") not in RESUME_DONE or done.get('status') == 'needs-local-review'):
                    incomplete.append(number)
                from .state import review_page_mark
                cli.page_event(number, review_page_mark(done, success='record'))
                cli.log(f"  {number}쪽: 앞선 기록 그대로 — 바로 이어가기(점검 안 함) · "
                        f"{REVIEW_STATUS_LABELS.get(done.get('status'), done.get('status') or '')}")
                page_finished()
                continue
            if provisional_page(old) and not getattr(args, "force", False):
                with project.peek(number) as page:
                    corrected = _human_edited(page)
                if corrected:
                    # Reading it again could not be told from the person's text: theirs stays, and so do the marks.
                    done = old["local_first"].setdefault("review", {})
                    if done.get("status") != "needs-local-review":
                        done.update(status="needs-local-review", reason="임시 판독을 사람이 고쳐서 Claude로 다시 읽지 않음 — 표시된 곳을 확인하세요")
                        work.save_record(number, old)
                    summaries[str(number)] = done
                    incomplete.append(number)
                    cli.page_event(number, "review_pending")
                    cli.log(f"  {number}쪽: 임시 판독을 사람이 고친 쪽 — 다시 읽지 않고 그대로 둡니다(새로 읽으려면 「기록 있는 쪽도 다시 판독」)")
                    page_finished()
                    continue
            cli.page_event(number, "checking" if old else "ocr")
            cli.log(f"  {number}쪽: " + ("저장 기록·처리 조건 확인" if old else "새 쪽 OCR 시작"))
            review = {"status": "local-complete", "targets": 0, "calls": 0}
            try:
                if not work.source_matches(args.dpi):
                    raise ComparisonError("처리 중 원본이 변경되었습니다. 다시 열어주세요.")
                # A page read before keeps its reading; only one taken for blank earlier is looked at again.
                if options.get("skip_blank") and number not in not_blank and (not old or ((old.get("local_first") or {}).get("review") or {}).get("status") == "blank-page"):
                    from ab_ocr.ocr import render_page
                    with render_page(project.source_path, number, args.dpi, should_stop=cli.CANCEL.is_set) as image:
                        blank = is_blank(image)
                        if blank:
                            cli._save_png_atomic(image, work.page_image_path(number))
                    if blank:
                        write_atomic(work.pages_dir / f"p{number:03d}.src.txt", "로컬 OCR 전체 쪽 렌더링")
                        if work.load_record(number):
                            work.backup_record(number)
                        work.save_record(number, _blank_record(project, number, args, work, started))
                        work.set_status(number, "1차 OCR 완료")
                        summaries[str(number)] = {"status": "blank-page", "targets": 0, "calls": 0}
                        cli.page_event(number, "done")
                        cli.log(f"  {number}쪽: 빈 쪽 — 엔진 건너뜀")
                        page_finished()
                        continue

                witnessed.discard(number)
                witness = None if quick or fast is not None else _witness_engine(project, number, args, old, page_reader)
                outcome = _recognize_page(project, number, args, pool, saver, old=old,
                                          quick=quick, fast=fast, vote=options.get('vote'), witness=witness)
                if outcome.get("completed"):
                    with project.peek(number) as page:
                        engine_seconds.append(sum(run["raw"].get("duration_seconds") or 0 for run in page["runs"]
                                                  if run["engine"] in outcome["completed"]))
                if witness and outcome.get("left_out") and set(outcome.get("completed") or ()) | set(outcome.get("skipped") or ()) == {witness}:
                    witnessed.add(number)                  # other engines could read it too
                if outcome.get("cancelled"):
                    return 130
                errors = {engine: str(message) for engine, message in (outcome.get("errors") or {}).items()}
                if errors:
                    # Reported, not hidden: the page goes on with the engines that did read it.
                    review["engine_errors"] = errors
                    review["single_reading"] = len([r for r in (outcome.get("selection") or {}).get("scores", [])
                                                    if r.get("characters") and r.get("score", 0) > 0]) <= 1
                    cli.log(f"  {number}쪽: 엔진 실패 — " + " · ".join(f"{engine}: {message[:120]}" for engine, message in errors.items())
                            + " (남은 엔진의 판독으로 계속)")
                selected = _current_baseline(project, number, args, outcome, cli.log)
                # A page finished under the same conditions (no engine ran again, same key, review done):
                # nothing to crop, plan, read or write again.
                if (resume == "unfinished" and old and not getattr(args, "force", False) and not outcome.get("completed")
                        and not review.get("engine_errors")      # a failure this time is judged again, not copied
                        and any(_resume_done(old, args, key, review_enabled)
                                for key in _finished_keys(args, selected["id"], project.text(number), options))):
                    done = old["local_first"]["review"]
                    summaries[str(number)] = done
                    if review_enabled and (done.get("status") == "needs-local-review" or done.get("unlocalized_targets")):
                        incomplete.append(number)
                    from .state import review_page_mark
                    cli.page_event(number, review_page_mark(done, success='record'))
                    cli.log(f"  {number}쪽: " + ("사람 검수 대기 — 자동 검증 재실행 안 함 · 기존 기록 보존" if _human_review_only(done)
                            else f"끝난 쪽 — 같은 조건이라 건너뜀 · {REVIEW_STATUS_LABELS.get(done.get('status'), done.get('status'))}"))
                    page_finished()
                    continue
                if split is not None:
                    # The engines' reading is on disk before the page waits for its AI turn.
                    _save_record(project, number, args, work, started, review, extras=extras)
                    cli.page_event(number, "queued")
                    split.submit(number, started, review, extras, True)
                    engine_read += 1
                    if engine_read % 10 == 0:
                        cli.log(f"  엔진 판독 {index}/{len(pages)}쪽째 · AI 차례를 기다리는 쪽 {split.waiting()}")
                elif ai_stage(number, started, review, extras, session, page_reader) == 130:
                    return 130
                else:
                    page_finished()
            except KeyboardInterrupt:
                cli.CANCEL.set()                 # queued AI pages and requests in flight stop too
                return 130
            except (OCRCancelled, AIReviewCancelled):
                return 130
            except (OCRError, ComparisonError, AIReviewError, OSError, ValueError) as exc:
                page_failed(number, exc)
        if pool is not None:
            # Engine reading is over: release resident workers and the PC-wide GPU lease
            # instead of holding them through the AI queue and the document build.
            pool.close()
        if split is not None:
            if split.waiting():
                cli.log(f"  엔진 판독을 모두 마쳤습니다. AI 판독·검증을 기다리는 쪽 {split.waiting()} — 끝날 때까지 이어갑니다"
                        "([중지]를 누르면 끝난 쪽까지 저장하고, 남은 쪽은 다음 실행에서 이어 검증).")
            if split.finish() == 130:
                return 3 if storage_fault else 130
        settle_quietly(work, cli.log)
        summary = {"calls": tally["calls"], "cap": cap, "failed_pages": failed,
                   "incomplete_review_pages": incomplete, "pages": summaries}
        if engine_seconds:
            took, count = time.perf_counter() - began, len(engine_seconds)
            cli.log(f"  속도: 새로 읽은 {count}쪽 · {took / 60:.1f}분 · 쪽당 {took / count:.1f}초"
                    f"(그중 로컬 엔진이 읽은 시간 쪽당 {sum(engine_seconds) / count:.1f}초 · 문서 만들기 제외)")
        return _finish_local_run(args, work, doc, project, pool, pages, layout_lines, summary)
    except ProjectStorageError as exc:
        storage_fault.append(exc)
        cli.CANCEL.set()
        cli.log(str(exc))
        return 3
    except KeyboardInterrupt:
        cli.CANCEL.set()                             # Ctrl+C while the AI answers or the document is built
        return 130
    except BaseException:
        if split is not None:
            split.abort()                        # do not keep answering queued pages for a failed run
        raise
    finally:
        if split is not None:
            split.finish()                                   # pages in flight on the plans' workers (they stop at [중지])
        if project is not None:
            settle_quietly(work, cli.log)
        if storage_fault:
            _preserve_storage_failure(work, project, storage_fault[0], cli.log)
        if project is not None and not storage_fault and not cli.CANCEL.is_set():
            from .confusion_memory import harvest_quietly
            harvested = harvest_quietly(project, cli.log)
            if harvested and harvested["pairs"]:
                cli.log(f"  엔진 혼동 장부 갱신: 확인한 {harvested['pages']}쪽 · 엔진 판독과 확정 글이 다른 자리 {harvested['pairs']}곳")
            # Line images with their confirmed text, for fine-tuning a local engine later (kept on this PC).
            from .glyph_samples import collect_quietly
            collect_quietly(project, cli.log, should_stop=cli.CANCEL.is_set)
        from . import subscriptions
        subscriptions.deactivate()
        if owned_doc:
            doc.close()
