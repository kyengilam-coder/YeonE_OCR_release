"""작업 폴더와 쪽별 상태·판독 기록. '완료'는 실제 수행한 범위에만 붙는다(지침 33)."""
from __future__ import annotations
import hashlib, json, os, shutil, time, threading
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from . import document_format
from .file_lock import exclusive_file_lock
from .status_journal import CHECKPOINT, FILENAME, StatusJournal, read_status_snapshot, replay
from .hwpx_output_rules import CONVERSION_LABELS, CONVERSION_RULES, RULES as HWPX_OUTPUT_RULES

STATUSES = ["미처리", "영역 분류 완료", "1차 OCR 완료", "2차 독립 판독 비교 완료", "판독 확인 필요",
            "이미지 보존 확인 완료", "문서 반영 완료", "파일 구조 검사 완료", "원본 대조 완료(사람)"]
HUMAN_ONLY = {"원본 대조 완료(사람)"}   # 프로그램이 스스로 붙이지 않는 상태

WARN = lambda msg: print(msg, flush=True)      # 깨진 파일을 치웠을 때의 한 줄 알림('주의:'). 창 프로그램은 stdout 을 모으므로 그대로 보인다

BOOK_SETTINGS = "book_settings.json"           # 결과 폴더의 책별 설정(창이 읽고 쓴다 — 명령줄은 읽지 않고 창이 늘 선택지로 넘긴다). 원본이 바뀌어 보관할 때도 그대로 둔다
BOOK_KEYS = {"layout": ("page", "flow", "source", "auto"), "template": str, "reference_hwpx": str, "yu_policy": ('classical','post1900','vernacular'), "preset": str, "bold_split": bool, "pages": str, "print_offset": str,
             "mode": ("auto", "vertical", "horizontal_zh"), "textlayer_pdf": bool,
             "source_review": bool, "hwpx_bookmarks": ("headings", "none")}
BODY_POINTS = tuple(n / 2 for n in range(18, 31))
LINE_PERCENT = tuple(range(140, 201))
BOOK_OCR = ("local_profile", "local_columns", "local_line_verification")
BOOK_DOCUMENT = ("join_pages", "page_breaks", "docx")
BOOK_KEYS.update(hwpx_document_format=dict, hwpx_auto_layout=bool, hwpx_editor_ai=bool, hwpx_body_pt=BODY_POINTS, hwpx_line_percent=LINE_PERCENT,
                 hwpx_publication_review_colors=bool,
                 local_profile=("default", "traditional", "simplified", "mixed"))
BOOK_KEYS.update(dict.fromkeys((*BOOK_OCR[1:], *BOOK_DOCUMENT), ("default", "on", "off")))
BOOK_KEYS.update(dict.fromkeys(HWPX_OUTPUT_RULES, bool))
BOOK_KEYS["glyph_rules"] = str          # this book's printed forms (glyph_rules.py)
BOOK_KEYS.update(dict.fromkeys(CONVERSION_RULES, tuple(CONVERSION_LABELS)))
LAST_COST = "last_cost.json"                   # 결과 폴더의 마지막 실행 전 비용 어림(창의 장부 — 실행을 고른 뒤에만 쓴다). 결과물이 아니라 원본이 바뀌어 보관할 때도 그대로 둔다


# ---- 결과 폴더의 짜임 ----
# 사람이 여는 것은 맨 위에 셋뿐: out/(문서) · review.html(검수 화면) · report.md(보고). 판독 기록·쪽 이미지·비교 프로젝트 같은 작업 자료는
# 모두 INTERNAL_DIR 한 폴더 안에 둔다. 작업 폴더(Work.dir — 명령의 --work)의 이름이 INTERNAL_DIR 이면 그 부모가 결과 폴더이고,
# 아니면(명령줄의 work/<이름> · 이전 판이 만든 폴더) 작업 폴더가 곧 결과 폴더다 — 그 안의 짜임은 두 경우 모두 같다.
INTERNAL_DIR = "작업자료"
PUBLIC_NAMES = ("out", "review.html", "report.md")
_WORK_MARKS = ("state.json", "source.json", "readings", "pages", "textlayer", "comparison", "collate", BOOK_SETTINGS, LAST_COST)


def public_root(work_dir) -> Path:
    """작업 폴더의 결과 폴더(사람이 여는 out · review.html · report.md 가 놓이는 곳)."""
    d = Path(work_dir)
    return d.parent if d.name == INTERNAL_DIR else d


def has_flat_work(root) -> bool:
    """이전 판처럼 작업 자료가 결과 폴더 맨 위에 펼쳐져 있는가(판독 기록·상태 파일 등이 하나라도 있음)."""
    root = Path(root)
    return any((root / name).exists() for name in _WORK_MARKS)


def work_dir_in(root) -> Path:
    """결과 폴더(root)의 작업 폴더. 이미 작업자료/ 가 있으면 그곳, 이전 판의 자료가 맨 위에 펼쳐져 있으면 그 자리 그대로(옮기지 않는다 —
    판독 기록은 다시 사려면 돈이 든다), 새 폴더면 작업자료/."""
    root = Path(root)
    inner = root / INTERNAL_DIR
    if inner.is_dir() or not has_flat_work(root):
        return inner
    return root


def tidy_result_dir(root) -> dict:
    """이전 판이 결과 폴더 맨 위에 펼쳐 둔 작업 자료를 작업자료/ 로 옮긴다(같은 폴더 안의 이름 바꾸기 — 복사하지 않는다). out · review.html ·
    report.md 는 그대로 둔다. 옮기지 못한 것이 하나라도 있으면 옮긴 것을 모두 되돌리고 OSError 를 낸다(반쯤 옮긴 폴더를 남기지 않는다).
    돌려주는 값 {"moved": [이름…], "work": 작업 폴더}. 이미 정리된 폴더·빈 폴더는 아무것도 옮기지 않는다."""
    root = Path(root)
    inner = root / INTERNAL_DIR
    if inner.exists() and (inner.is_symlink() or not inner.is_dir()):
        raise ValueError("작업자료 자리에 폴더가 아닌 것이 있습니다")
    if inner.is_dir() or not has_flat_work(root):
        return {"moved": [], "work": inner}
    entries = [e for e in sorted(root.iterdir()) if e.name not in PUBLIC_NAMES and e.name != INTERNAL_DIR]
    if any(e.is_symlink() for e in entries):
        raise ValueError("바로 가기(링크)가 있는 결과 폴더는 옮기지 않습니다")
    staging = free_name(root / (INTERNAL_DIR + ".옮기는중"))
    staging.mkdir()
    moved = []
    try:
        for entry in entries:
            os.replace(entry, staging / entry.name)
            moved.append(entry)
        os.replace(staging, inner)                       # 다 옮긴 뒤에야 작업자료/ 가 생긴다 — 그전까지는 work_dir_in 이 이전 자리를 본다
    except OSError:
        for entry in reversed(moved):
            try:
                os.replace(staging / entry.name, entry)
            except OSError:
                pass
        try:
            staging.rmdir()
        except OSError:
            pass
        raise
    _repoint_state(inner, root)
    return {"moved": [e.name for e in moved], "work": inner}


def _repoint_state(inner: Path, root: Path) -> None:
    """state.json 에 적어 둔 비교 프로젝트의 절대 경로를 옮긴 자리로 고친다(창이 그 경로로 프로젝트를 연다). 못 고쳐도 판독에는 지장이 없다."""
    path = inner / "state.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8-sig"))
        old = state.get("local_first_project") if isinstance(state, dict) else None
        if not isinstance(old, str):
            return
        rel = os.path.relpath(old, root)
        if rel.startswith("..") or os.path.isabs(rel) or not (inner / rel).is_file():
            return
        state["local_first_project"] = str(inner / rel)
        write_atomic(path, json.dumps(state, ensure_ascii=False, indent=1))
    except (OSError, ValueError):
        pass


def _tmp_path(path: Path) -> Path:
    """같은 폴더의 숨긴 임시 이름(스레드마다 다르게). 이름이 '.' 으로 시작해 p*.json 같은 찾기에 걸리지 않는다."""
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def write_atomic_with(path: Path, writer) -> None:
    """writer(임시 경로) 로 다 쓴 뒤 os.replace 로 바꿔 넣는다(Windows·POSIX 모두 원자적) — 도중에 죽어도 쓰다 만 파일이 남지 않는다."""
    path = Path(path); tmp = _tmp_path(path)
    try:
        writer(tmp)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:
                # Windows에서 다른 스레드/검수 화면/백신이 파일을 읽는 짧은 동안
                # 삭제 공유가 거부될 수 있다. 완성된 임시파일의 rename만 다시 시도한다.
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 4:
                    raise
                time.sleep(0.01 * (2 ** attempt))
    finally:
        if tmp.exists():
            try: tmp.unlink()
            except OSError: pass


def write_atomic(path: Path, data: str | bytes) -> None:
    """Small records and state files: the new bytes reach the disk before the name moves to them, so a
    power cut leaves either the old or the new file, never an empty one."""
    binary = isinstance(data, bytes)

    def write(target):
        # Text keeps the platform's line endings exactly as Path.write_text wrote them before.
        with (open(target, "wb") if binary else open(target, "w", encoding="utf-8")) as stream:
            stream.write(data)
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass                                   # file systems without fsync still get the atomic rename
    write_atomic_with(path, write)


def free_name(path: Path) -> Path:
    """path 가 비어 있으면 그대로, 있으면 확장자 앞에 시각을 붙인 새 이름(pNNN.20261011-153000.json, 같은 초면 -2, -3 …) — 앞서 남긴 사본을 덮지 않게."""
    path = Path(path)
    if not path.exists():
        return path
    ts = time.strftime("%Y%m%d-%H%M%S"); k = 1
    while True:
        q = path.with_name(f"{path.stem}.{ts}{'' if k == 1 else f'-{k}'}{path.suffix}")
        if not q.exists():
            return q
        k += 1


def _book_ok(shape, v) -> bool:
    if shape is LINE_PERCENT and type(v) is not int:
        return False
    return v in shape if isinstance(shape, tuple) else type(v) is shape          # type 으로 본다: bool 은 int 의 하위 꼴, 1 이 True 로 들어오지 않게


def _read_book_file(path: Path, warn=None) -> dict:
    """book_settings.json 을 검사 전 그대로. 없으면 {}. 쓰다 만 JSON·맨 위가 {…} 가 아니면 .broken(free_name) 으로 옮기고 한 줄 알림, {}.
    읽기 오류(권한·네트워크 폴더)는 그대로 올린다 — 못 읽은 파일을 빈 것으로 보고 덮어쓰지 않게."""
    try:
        text = path.read_text(encoding="utf-8-sig")                                  # -sig: 메모장이 붙인 BOM 도 받는다
    except FileNotFoundError:
        return {}
    try:
        got = json.loads(text)
        if isinstance(got, dict):
            return got
    except ValueError:
        pass
    bad = free_name(path.with_name(BOOK_SETTINGS + ".broken"))                       # 앞서 치운 것은 덮지 않는다
    try: os.replace(path, bad)
    except OSError: pass
    (warn or WARN)(f"주의: 책별 설정 {path} 이(가) 깨져 있어(쓰다 만 JSON) {bad.name} 으로 옮겼습니다. 이 책은 지금 창의 문서 설정을 씁니다(저장하면 새로 남김).")
    return {}


BOOK_FILES_DIR = "book_files"         # 책 설정이 가리키는 규칙·양식 파일의 사본(결과 폴더를 옮겨도 설정이 끊기지 않게)
BOOK_FILE_COPIES = {"preset": "rule.json", "template": "template.hwpx", "reference_hwpx": "reference.hwpx"}


def _book_file(key, value) -> Path | None:
    """설정 값이 가리키는 실제 파일(내장 규칙 이름·빈 값은 None)."""
    if not isinstance(value, str) or not value.strip():
        return None
    if key == "preset" and not (value.lower().endswith(".json") or "/" in value or "\\" in value):
        return None                                                          # 내장 규칙 id(basic·kaibao …)
    return Path(value)


def _keep_book_files(d: Path, values: dict) -> None:
    """설정이 가리키는 규칙 JSON·양식·참고 HWPX를 결과 폴더의 book_files/ 에 복사해 둔다(내용이 같으면 그대로)."""
    for key, name in BOOK_FILE_COPIES.items():
        source = _book_file(key, values.get(key))
        if source is None or not source.is_file():
            continue
        target = d / BOOK_FILES_DIR / name
        try:
            if target.resolve() == source.resolve():
                continue
            data = source.read_bytes()
            if target.is_file() and target.read_bytes() == data:
                continue
            target.parent.mkdir(exist_ok=True)
            write_atomic_with(target, lambda t, data=data: Path(t).write_bytes(data))
        except OSError:
            pass                                                             # 사본은 보조 장치: 원래 파일과 설정은 그대로 쓴다


def load_book_settings(work_dir, *, warn=None) -> dict:
    """결과 폴더의 책별 설정 {열쇠: 값} — 없으면 {}. 꼴이 틀린 값·모르는 열쇠는 빼고 준다(파일은 그대로).
    쓰다 만 JSON 이면 book_settings.json.broken(free_name) 으로 옮기고 WARN 한 줄, {}. 폴더를 만들지 않는다(고르기·미리 보기에서 불러도 된다).
    규칙·양식 파일이 원래 자리에 없으면(다른 PC·폴더를 옮김) 저장할 때 남긴 결과 폴더의 사본을 쓴다."""
    values = clean_book_values(_read_book_file(Path(work_dir) / BOOK_SETTINGS, warn))
    for key, name in BOOK_FILE_COPIES.items():
        source = _book_file(key, values.get(key))
        copy = Path(work_dir) / BOOK_FILES_DIR / name
        if source is not None and not source.is_file() and copy.is_file():
            values[key] = str(copy.resolve())
            (warn or WARN)(f"알림: 책 설정의 {Path(source).name} 이(가) 원래 자리에 없어 결과 폴더의 사본({BOOK_FILES_DIR}/{name})을 씁니다.")
    return values


def clean_book_values(raw: dict) -> dict:
    """책별 값 가운데 아는 열쇠·맞는 꼴만(파일에서 읽은 것·창이 기억해 둔 것 모두)."""
    if not isinstance(raw, dict):
        return {}
    out = {k: v for k, v in raw.items() if k in BOOK_KEYS and _book_ok(BOOK_KEYS[k], v)}
    if document_format.KEY in out:
        out[document_format.KEY] = document_format.book(out)
    return out


def save_book_settings(work_dir, new: dict, loaded: dict | None = None, *, create: bool = False, warn=None) -> dict | None:
    """파일을 새로 읽어 new 가운데 loaded(이 창이 읽었거나 마지막으로 쓴 값)와 다른 열쇠와 파일에 없는 열쇠만 얹고 원자적으로 쓴다(write_atomic).
    다른 창이 그 사이 바꾼 다른 열쇠·모르는 열쇠는 그대로(gui.merge_config 와 같은 규칙). 결과 폴더가 없으면 create 일 때만 만든다(아니면 None — 고르기만 해서는
    폴더가 생기지 않게). 돌려주는 값: 쓴 뒤 파일의 BOOK_KEYS 값들."""
    d = Path(work_dir)
    if not d.is_dir():
        if not create:
            return None
        d.mkdir(parents=True, exist_ok=True)
    path = d / BOOK_SETTINGS; loaded = loaded or {}
    disk = _read_book_file(path, warn)
    base = {k: v for k, v in disk.items() if k not in ("schema_version", "saved_by", "updated")}
    out = dict(base)
    has_format = isinstance(new.get(document_format.KEY), dict)
    if has_format:
        # A reset removes the old flat copies too. Preserve independent edits made in another window.
        prior, current = document_format.book(loaded), document_format.book(new)
        merged = document_format.book(disk)
        for name, value in current.items():
            if name not in prior or value != prior[name] or document_format.KEY not in disk and name not in merged:
                merged[name] = value
        for name in prior.keys() - current.keys():
            if merged.get(name) == prior[name]:
                merged.pop(name, None)
        for legacy in document_format.LEGACY.values():
            out.pop(legacy, None)
        out.update(document_format.book_settings(merged))
    for k, shape in BOOK_KEYS.items():
        if has_format and (k == document_format.KEY or k in document_format.LEGACY.values()):
            continue
        if k in new and _book_ok(shape, new[k]) and (k not in disk or not _book_ok(shape, disk[k]) or new[k] != loaded.get(k)):   # 꼴이 틀린 값은 읽을 때 빠지므로 창의 값이 쓰인 것
            out[k] = new[k]
    _keep_book_files(d, out)
    if out != base:                                          # 바뀐 것이 없으면 쓰지 않는다(책을 바꿀 때마다 시각만 바뀌는 쓰기를 하지 않게)
        from . import __version__
        write_atomic(path, json.dumps({"schema_version": 1, "saved_by": __version__, "updated": time.strftime("%Y-%m-%d %H:%M:%S"), **out},
                                      ensure_ascii=False, indent=1))
    return clean_book_values(out)


def target_pages(pdf: str, pages: str = "") -> list[int]:
    """대상 쪽 번호(1부터) — 이미지 묶음은 판독할 때와 같은 기준으로 프레임을 센다. 쪽 범위를 읽지 못하면 ValueError."""
    from .pdfio import image_frame_count, image_sources, parse_pages
    src = Path(pdf)
    images = image_sources(src)
    if images:
        from PIL import Image
        n = 0
        for path in images:
            with Image.open(path) as image:
                n += image_frame_count(image)
    elif src.is_dir():
        raise ValueError(f"폴더에 이미지가 없습니다: {src}")
    else:
        import pymupdf
        with pymupdf.open(str(src)) as doc:
            n = len(doc)
    return list(parse_pages((pages or "").strip() or None, n))


def review_page_mark(review, success='done'):
    review = review or {}
    engine = bool(review.get('engine_errors'))
    pending = review.get('status') in ('pending', 'failed', 'cancelled', 'reviewing', 'needs-local-review')
    return 'engine_and_review' if engine and pending else 'engine_issue' if engine else 'review_pending' if pending else success


def page_marks(work, pages: list[int], force: bool = False, *, have=None, cancelled=None) -> dict[int, str]:
    """쪽 띠(실행 전)의 칸 상태 {쪽: 'record'|'fail'|'remain'}: 판독 기록(readings/p###.json)이 있으면 record(다시 판독이면 remain),
    기록이 없고 상태에 '판독 확인 필요'가 있으면 fail(cmd_read 의 두 갈래 — '판독 실패(다시 시도 가능)'·'판독 중 예외' — 모두 기록 없이 이 상태만 남김),
    그 밖에는 remain. 읽기만 하고 폴더·파일을 만들지 않는다."""
    w = Path(work)
    rd = w / "readings"
    if have is None:
        have = {int(p.stem[1:]) for p in rd.glob("p*.json") if p.stem[1:].isdigit()} if rd.is_dir() else set()
    try:
        st = read_status_snapshot(w).get("pages", {})
    except (OSError, ValueError, AttributeError):
        st = {}
    out = {}
    for n in pages:
        if cancelled is not None and cancelled():
            break
        if n in have:
            out[n] = "remain" if force else "record"
            if not force:
                try:
                    data = json.loads((rd / f'p{n:03d}.json').read_text(encoding='utf-8'))
                    out[n] = review_page_mark((data.get('local_first') or {}).get('review'), success='record')
                except (OSError, ValueError, AttributeError):
                    pass
        elif "판독 확인 필요" in ((st.get(str(n)) or {}).get("statuses") or []):
            out[n] = "fail"
        else:
            out[n] = "remain"
    return out


def book_counts(pdf: str, work, pages: str = "", force: bool = False) -> dict:
    """책 카드의 수치 {target: 대상 쪽 수, records: 그 가운데 판독 기록이 있는 쪽, to_read: 새로 읽을 쪽(다시 판독이면 대상 전부)}.
    쪽 수는 원본만 센다(이미지 파일은 1쪽, 이미지 폴더는 이미지 수, PDF 는 pymupdf — 이미지를 PDF 로 만들지 않아 빠르다).
    기록은 readings/p###.json 이 있는지만 본다(읽지 않음 — 수백 쪽도 금방). 원본이 바뀌어 옮겨질 기록까지 맞게 세는 것은 비용 어림(costplan)이다.
    폴더·파일을 만들지 않는다. 쪽 범위를 읽지 못하면 ValueError."""
    target = target_pages(pdf, pages)
    rd = Path(work) / "readings"
    have = {int(p.stem[1:]) for p in rd.glob("p*.json") if p.stem[1:].isdigit()} if rd.is_dir() else set()
    records = sum(1 for k in target if k in have)
    return {"target": len(target), "records": records, "to_read": len(target) if force else len(target) - records}


def default_work_dir(pdf_path: str) -> Path:
    """--work 가 없을 때의 결과 폴더. 창의 work_dir_for 와 같은 규칙: PDF 는 work/<이름>, 이미지는 work/<이름>_<확장자>,
    이미지 폴더는 work/<폴더>_이미지(같은 이름끼리 판독 기록이 섞이지 않게)."""
    p = Path(pdf_path)
    name = p.absolute().name + "_이미지" if p.is_dir() else (f"{p.stem}_{p.suffix.lower().lstrip('.')}" if p.suffix.lower() not in ("", ".pdf") else p.stem)
    from .output_names import short_name
    from .runtime import is_frozen, user_work_path
    if is_frozen():
        whole, short = user_work_path(name, p), user_work_path(short_name(name, 60), p)
    else:
        whole, short = Path("work") / name, Path("work") / short_name(name, 120)
    try:
        return whole if whole.is_dir() else short             # records made under the whole name stay in use
    except OSError:
        return short


def legacy_work_dir(pdf_path: str) -> Path | None:
    """0.6.4 전 판이 이미지·이미지 폴더에 쓰던 결과 폴더 work/<이름>(확장자·'_이미지' 없이). 새 기본 폴더는 아직 없는데 그 옛 폴더에
    이 입력의 기록(state.json 의 file 이름이 같음)이 있을 때만 돌려준다. 저절로 옮겨 쓰지는 않는다(사용자가 --work 로 고르게)."""
    p = Path(pdf_path); new = default_work_dir(pdf_path); old = Path("work") / p.stem
    if not (p.stem and old != new and not new.exists() and (old / "state.json").is_file()):
        return None
    try:
        f = json.loads((old / "state.json").read_text(encoding="utf-8")).get("file")
    except (OSError, ValueError, AttributeError):
        f = None
    return old if f in (None, p.name) else None                       # 같은 이름의 PDF 결과(work/<이름>)는 가리키지 않는다


_MENDED = set()


def _mended(rec, name):
    """A record whose regions stand outside the page or have an unknown kind, with those put right: its text is whole.
    One that cannot be used at all raises ValueError, as an unfinished file does."""
    merged = rec.get("merged") if isinstance(rec, dict) else None
    if not isinstance(merged, dict) or not isinstance(merged.get("regions"), list):
        return rec
    from .schema import KINDS, PageReading
    try:
        PageReading.model_validate(merged)
        return rec
    except ValueError:
        pass
    import copy
    merged = copy.deepcopy(merged)
    whole = len(merged["regions"])
    merged["regions"] = [region for region in merged["regions"] if isinstance(region, dict)]
    if whole and not merged["regions"]:
        raise ValueError("영역 기록이 아님")
    for k, region in enumerate(merged["regions"]):
        for field in ("paragraphs", "paras", "table_rows", "rows"):
            if field in region and region[field] is None:
                region[field] = []
        if not str(region.get("id") or "").strip():
            region["id"] = f"mended-{k + 1}"
        box = region.get("bbox")
        try:
            y0, x0, y1, x1 = (max(0, min(1000, int(v))) for v in box)
            region["bbox"] = [y0, x0, y1, x1] if y0 != y1 and x0 != x1 else [0, 0, 1000, 1000]
        except (TypeError, ValueError, OverflowError):
            region["bbox"] = [0, 0, 1000, 1000]
        if region.get("kind", region.get("k")) not in KINDS:
            region.pop("k", None)                             # a kind under which all it holds is set
            region["kind"] = "단순표" if region.get("table_rows") or region.get("rows") else (
                "제목" if (region.get("title_text") or region.get("title")) and not (region.get("paragraphs") or region.get("paras")) else "본문")
    try:
        PageReading.model_validate(merged)
    except ValueError:                                       # something else: left to those who read it
        return rec
    import hashlib
    digest = lambda value: hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()      # local_first._digest
    untouched = rec.get("derived_reading_sha256") == digest(rec["merged"])
    rec = {**rec, "merged": merged}
    if untouched:                                            # mended here, not by a person
        rec["derived_reading_sha256"] = digest(merged)
    if name not in _MENDED:
        _MENDED.add(name)
        WARN(f"주의: 판독 기록 {name} 의 글자 위치나 종류가 잘못 적혀 있어 바로잡아 씁니다." + (f" 알아볼 수 없는 영역 {lost}개는 뺐습니다. 원본과 대조하세요." if (lost := whole - len(merged["regions"])) else " 글은 그대로입니다."))
    return rec


class Work:
    _lock = threading.RLock()      # 여러 쪽을 동시에 판독할 때 state.json 읽기-고치기-쓰기가 겹치지 않게

    def __init__(self, pdf_path: str, work_dir: str | None = None, *, initialize: bool = True):
        self.pdf_path = Path(pdf_path)
        self.dir = Path(work_dir) if work_dir else default_work_dir(pdf_path)
        self.pages_dir = self.dir / "pages"
        self.textlayer_dir = self.dir / "textlayer"
        self.readings_dir = self.dir / "readings"
        self.crops_dir = self.dir / "crops"
        self.public = public_root(self.dir)             # 결과 폴더: out · review.html · report.md (작업 폴더가 작업자료/ 면 그 부모)
        self.out_dir = self.public / "out"
        self.review_path = self.public / "review.html"
        self.report_path = self.public / "report.md"
        self.state_path = self.dir / "state.json"
        self._journal = StatusJournal(self.state_path)
        self._batch_depth = 0
        self._writing_state = False
        self._page_locks: dict[int, threading.RLock] = {}
        if not initialize:                              # 비용 미리보기: 폴더·원본 지문을 새로 쓰지 않는다
            return
        for d in (self.pages_dir, self.textlayer_dir, self.readings_dir, self.crops_dir, self.out_dir):
            d.mkdir(parents=True, exist_ok=True)
        # 새 작업만 원본 지문을 등록한다. 조회용 Work 생성으로 기존 자료를 옮기지 않는다. 창이 실행 직전에 남긴 책별 설정만 있는 폴더도 새 작업이다
        entries = [d for d in self.dir.iterdir() if d.name not in (BOOK_SETTINGS, LAST_COST, BOOK_FILES_DIR, ".locks")]
        if not entries or all(d.is_dir() and not any(d.iterdir()) for d in entries):
            self.ensure_source()

    def page_lock(self, page: int):
        """동일 쪽의 준비·판독이 Windows에서 열린 캐시 파일을 교체하지 않도록 한다."""
        with self._lock:
            return self._page_locks.setdefault(page, threading.RLock())

    def _source_state(self, dpi: int | None = None) -> tuple[dict, dict, bool]:
        """조회와 실제 처리에 같은 원본·DPI 비교 규칙을 쓴다. 파일은 읽기만 한다."""
        previous = {}
        try:
            previous = json.loads((self.dir / "source.json").read_text(encoding="utf-8"))
            if not isinstance(previous, dict):
                previous = {}
        except (ValueError, OSError):
            pass
        from .pdfio import image_sources
        from ab_ocr.ocr import stable_file_sha256
        sources = image_sources(self.pdf_path) if self.pdf_path.is_dir() else [self.pdf_path]
        digest = hashlib.sha256()
        for src in sources:
            digest.update(src.name.encode("utf-8") + b"\0")
            digest.update(bytes.fromhex(stable_file_sha256(src)))
        current = {"sha256": digest.hexdigest(), "path": str(self.pdf_path.resolve()),
                   "image_pipeline": 2, "dpi": int(dpi) if dpi is not None else previous.get("dpi")}
        same = previous.get("sha256") == current["sha256"] and previous.get("image_pipeline") == current["image_pipeline"]
        # Legacy digests include the filename; verify renamed files with the
        # recorded basename and the current bytes, never with the path alone.
        if not same and self.pdf_path.is_file() and previous.get("image_pipeline") == current["image_pipeline"]:
            old_name = PureWindowsPath(str(previous.get("path", ""))).name
            if old_name:
                old_digest = hashlib.sha256(old_name.encode("utf-8") + b"\0"
                                            + bytes.fromhex(stable_file_sha256(self.pdf_path)))
                same = old_digest.hexdigest() == previous.get("sha256")
        if dpi is not None and previous.get("dpi") is not None:
            same = same and previous["dpi"] == current["dpi"]
        return previous, current, same

    def source_matches(self, dpi: int | None = None) -> bool:
        """기존 기록을 이번 입력에 재사용할 수 있는지 읽기만 하여 확인한다. 옛 기록은 옮기지 않는다."""
        if not self.pdf_path.exists():
            return False
        with self._lock:
            return self._source_state(dpi)[2]

    def ensure_source(self, dpi: int | None = None, *, expected_sha256: str | None = None) -> None:
        """원본 내용과 영상 설정이 같은 작업만 재사용한다. 옛 결과는 삭제하지 않고 archives/에 보관한다."""
        if not self.pdf_path.exists():
            return                                      # 기록만 다루는 평가·시험은 원본이 없을 수 있다
        with self.state_writer():
            manifest_path = self.dir / "source.json"
            previous, current, same = self._source_state(dpi)
            if expected_sha256 is not None and current["sha256"] != expected_sha256:
                raise ValueError("판독 결과에 연결된 원본과 현재 원본이 다릅니다.")
            names = ("pages", "textlayer", "readings", "crops", "out", "collate", "eval", "state.json", FILENAME,
                     "review.html", "report.md", "confusion.json", "context.json", "source.json")
            where = lambda n: (self.public if n in PUBLIC_NAMES else self.dir) / n    # 문서·검수 화면·보고는 결과 폴더에
            populated = any(where(n).is_file() or
                            (where(n).is_dir() and any(where(n).iterdir())) for n in names)
            if not same and populated:
                if expected_sha256 is not None:
                    raise ValueError("기존 작업 자료의 원본을 검증할 수 없습니다.")
                root = self.dir.resolve()
                archive_root = root / "archives"
                if archive_root.is_symlink() or archive_root.resolve() != archive_root:
                    raise ValueError("잘못된 이전 결과 보관 경로")
                sources_to_move = [(self.public.resolve() if name in PUBLIC_NAMES else root) / name for name in names if where(name).exists()]
                allowed = {root, self.public.resolve()}
                if any(src.resolve().parent not in allowed or src.is_symlink() for src in sources_to_move):
                    raise ValueError("작업 폴더 밖의 결과는 옮기지 않습니다")
                archive = free_name(archive_root / ("input-" + time.strftime("%Y%m%d-%H%M%S")))
                archive.mkdir(parents=True)
                moved = []
                try:
                    for src in sources_to_move:
                        os.replace(src, archive / src.name)
                        moved.append(src)
                except OSError:
                    for src in reversed(moved):
                        os.replace(archive / src.name, src)
                    raise
                WARN(f"주의: 원본·영상 설정이 바뀌었거나 이전 결과의 원본을 검증할 수 없어 {archive} 에 보관했습니다. 새로 처리합니다."
                     + (f" 책별 설정({BOOK_SETTINGS})은 그대로 둡니다." if (root / BOOK_SETTINGS).is_file() else ""))   # 원본을 바꿔 넣어도 양식·짜임 규칙을 잃지 않게(names 에 없음)
            for d in (self.pages_dir, self.textlayer_dir, self.readings_dir, self.crops_dir, self.out_dir):
                d.mkdir(parents=True, exist_ok=True)
            if previous != current:
                write_atomic(manifest_path, json.dumps(current, ensure_ascii=False, indent=1))

    # ---- 상태 ----
    @contextmanager
    def state_writer(self):
        """Serialize the whole read/modify/write across workers and GUI instances."""
        with self._lock:
            if self._writing_state:
                yield
                return
            with exclusive_file_lock(self.dir / ".locks" / "state.lock"):
                self._writing_state = True
                try:
                    yield
                finally:
                    self._writing_state = False

    @contextmanager
    def status_batch(self):
        """Durable incremental updates during OCR. Always consolidate after worker shutdown."""
        with self._lock:
            self._batch_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._batch_depth -= 1
                if not self._batch_depth and self._journal.path.is_file():
                    with self.state_writer():
                        self.save_state(self._journal.current(self._base_state))

    def _base_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8-sig"))      # -sig: 메모장이 붙인 BOM 도 받는다
            except ValueError:                     # 쓰다 만 JSON(도중에 죽음) — 치우고 새로 시작한다. 판독 기록(readings/)은 그대로
                bad = free_name(self.state_path.with_name("state.json.broken"))     # 앞서 치운 것은 덮지 않는다
                try: os.replace(self.state_path, bad)
                except OSError: pass
                WARN(f"주의: {self.state_path} 이(가) 깨져 있어(쓰다 만 JSON) {bad.name} 으로 옮기고 상태를 새로 시작합니다. 판독 기록은 그대로입니다.")
        return {"file": self.pdf_path.name, "pages": {}}

    def load_state(self) -> dict:
        with self._lock:
            try:
                return read_status_snapshot(self.dir)
            except (ValueError, FileNotFoundError):
                # Existing repair policy for a broken base file. Re-read under the
                # writer lock in case another process has already recovered it.
                if not self.state_path.exists() and not self._journal.path.exists():
                    return {"file": self.pdf_path.name, "pages": {}}
                with self.state_writer():
                    state = self._base_state()
                    replay(state, self._journal.path)
                    return state

    def save_state(self, st: dict) -> None:
        with self.state_writer():
            if self._journal.path.is_file():
                self._journal.current(self._base_state)
            else:
                self._journal.invalidate()
            self._journal.checkpoint(st, write_atomic, WARN)

    def record_document_build(self, pages, *, layout, outputs, template="", preset="", review=None) -> None:
        """Commit verified HWPX output names and page statuses together."""
        with self.state_writer():
            state = self.load_state()
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            state["last_build"] = {
                "at": stamp, "layout": layout, "template": template, "preset": preset,
                "outputs": [path.name if path.parent.resolve() == self.out_dir.resolve()
                            else str(path.resolve()) for path in outputs],
                "review": review or {},
            }
            for number in pages:
                page = state["pages"].setdefault(str(number), {"statuses": [], "notes": []})
                statuses = [status for status in page["statuses"] if status != "미처리"]
                page["statuses"] = list(dict.fromkeys([*statuses, "문서 반영 완료", "파일 구조 검사 완료"]))
                page["updated"] = stamp
            self.save_state(state)

    def set_status(self, page: int, status: str, note: str | None = None, remove: list[str] | None = None) -> None:
        self.set_statuses(page, [status], note=note, remove=remove)

    def set_statuses(self, page: int, flags: list[str], *, note=None, remove=None) -> None:
        """Apply one page's flags together. Human edits always go straight to state.json."""
        if not flags or any(flag not in STATUSES for flag in flags):
            raise ValueError(f"알 수 없는 상태: {flags}. 가능: {STATUSES}")
        with self.state_writer():
            fast = (self._batch_depth and not note and not remove and self.state_path.is_file()
                    and not any(flag in HUMAN_ONLY or flag == "미처리" for flag in flags))
            state = self._journal.current(self._base_state) if fast else self.load_state()
            old = state["pages"].get(str(page), {}).get("statuses", ["미처리"])
            keep = [x for x in old if x != "미처리" and x not in (remove or ())]
            updated = list(dict.fromkeys([*keep, *flags]))
            if updated == old and not note:
                return
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            if fast:
                self._journal.append(page, flags, stamp)
                if self._journal.count >= CHECKPOINT:
                    self.save_state(state)
                return
            entry = state["pages"].setdefault(str(page), {"notes": []})
            entry["statuses"] = updated
            entry["updated"] = stamp
            if note:
                entry.setdefault("notes", []).append(note)
            self.save_state(state)

    def ensure_pages(self, pages: list[int], total_pages: int | None = None) -> None:
        """쪽들을 상태에 등록한다(있으면 그대로). 잠금 안에서 한 번의 읽기-고치기-쓰기 — 판독 스레드의 set_status 와 겹치지 않게."""
        with self.state_writer():
            st = self.load_state()
            for n in pages:
                st["pages"].setdefault(str(n), {"statuses": ["미처리"], "notes": []})
            if total_pages is not None:
                st["total_pages"] = int(total_pages)
            self.save_state(st)

    def statuses(self, page: int) -> list[str]:
        with self._lock:
            if self._batch_depth:
                with self.state_writer():
                    st = self._journal.current(self._base_state)
            else:
                st = self.load_state()
            return list(st["pages"].get(str(page), {}).get("statuses", ["미처리"]))

    # ---- 기록 ----
    def record_path(self, page: int) -> Path:
        return self.readings_dir / f"p{page:03d}.json"

    def _read_record(self, p: Path, *, repair: bool = True) -> dict | None:
        """기록 파일 하나. 쓰다 만 JSON 이면 readings/broken/ 으로 옮기고 None(그 쪽은 안 읽은 것으로) — 결과 폴더 전체가 못 쓰게 되지 않게.
        손으로 고치다 BOM 이 붙은 기록은 깨진 것이 아니다(utf-8-sig). 앞서 broken/ 에 옮긴 같은 쪽 파일은 덮지 않는다."""
        try:
            from .old_readings import at_home
            return at_home(_mended(json.loads(p.read_text(encoding="utf-8-sig")), p.name), self.dir)
        except ValueError:
            if not repair:
                return None
            bd = self.readings_dir / "broken"; bd.mkdir(exist_ok=True)
            dst = free_name(bd / p.name)
            try: os.replace(p, dst)
            except OSError: pass
            WARN(f"주의: 판독 기록 {p.name} 이(가) 깨져 있어 readings/broken/{dst.name} 으로 옮겼습니다. 그 쪽은 다시 판독합니다.")
            return None

    def load_record(self, page: int, *, repair: bool = True) -> dict | None:
        p = self.record_path(page)
        return self._read_record(p, repair=repair) if p.exists() else None

    def save_record(self, page: int, rec: dict) -> None:
        write_atomic(self.record_path(page), json.dumps(rec, ensure_ascii=False, indent=1))

    def save_new_record(self, page: int, rec: dict) -> bool:
        """Publish a complete record only if the destination is still free."""
        path = self.record_path(page)
        tmp = _tmp_path(path)
        try:
            tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            try:
                if os.name == "nt":
                    os.rename(tmp, path)
                else:
                    os.link(tmp, path)
            except FileExistsError:
                return False
            return True
        finally:
            tmp.unlink(missing_ok=True)

    def backup_record(self, page: int) -> Path | None:
        """기록을 readings/prev/ 에 복사해 둔다. 다시 비교·다시 판독으로 덮어쓰기 전에 — 손으로 고친 merged 가 남게.
        처음은 prev/pNNN.json, 그 뒤 내용이 다르면 prev/pNNN.<시각>.json 으로 하나 더(앞의 사본을 덮지 않는다 — 첫 사본 뒤에 고친 글도 남게).
        돌려주는 값은 이번에 쓴 사본 경로, 기록이 없거나 같은 내용의 사본이 이미 있으면 None."""
        src = self.record_path(page)
        if not src.exists():
            return None
        pd = self.readings_dir / "prev"; pd.mkdir(exist_ok=True)
        data = src.read_bytes()
        for old in [pd / src.name, *pd.glob(f"{src.stem}.*{src.suffix}")]:
            if old.is_file() and old.read_bytes() == data:
                return None
        dst = free_name(pd / src.name)
        write_atomic_with(dst, lambda t: shutil.copy2(src, t))
        return dst

    def page_image_path(self, page: int) -> Path:
        return self.pages_dir / f"p{page:03d}.png"

    def textlayer_path(self, page: int) -> Path:
        return self.textlayer_dir / f"p{page:03d}.json"

    def records(self, pages: list[int] | None = None, *, repair: bool = True) -> list[dict]:
        out = []
        for p in sorted(self.readings_dir.glob("p*.json")):
            rec = self._read_record(p, repair=repair)
            if rec is None:
                continue
            if not repair and (not isinstance(rec, dict) or not isinstance(rec.get("pdf_page"), int)):
                continue
            if pages is None or rec["pdf_page"] in pages:
                out.append(rec)
        return sorted(out, key=lambda r: r["pdf_page"])
