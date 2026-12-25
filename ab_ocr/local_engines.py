"""Offline subprocess adapters for optional, independently installed OCR engines.

Heavy OCR dependencies live in project-local virtual environments. Selecting an
engine never installs packages/models or uploads the document. Every result keeps
its original text, engine identity, model hashes and rendered-image coordinates.
"""
from __future__ import annotations

from contextlib import contextmanager

import copy
import hashlib
import json
import math
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path, PurePosixPath

from .reading_order import VERTICAL_RTL_ENGINES, order_vertical_payload

ENGINE_LANGUAGES = {
    "ppocrv6": ("chi_sim", "chi_tra", "chi_sim+eng", "chi_tra+eng"),
    "rapidocr": ("chi_sim", "chi_tra", "kor", "chi_sim+eng", "chi_tra+eng", "kor+eng"),
    "easyocr": ("chi_sim", "chi_tra", "kor"),
    "paddle_server": ("chi_sim", "chi_tra", "chi_sim+eng", "chi_tra+eng"),
    "glmocr": ("chi_sim", "chi_tra", "kor", "eng", "chi_sim+eng", "chi_tra+eng", "kor+eng", "kor+chi_tra", "kor+chi_tra+eng"),
    "surya": ("chi_sim", "chi_tra", "kor", "eng", "chi_sim+eng", "chi_tra+eng", "kor+eng", "kor+chi_tra", "kor+chi_tra+eng"),
}
MAX_WORKER_BYTES = 32_000_000


def runtime_inventory(records: dict) -> dict:
    """Compact proof of the verified relative names, file hashes and sizes."""
    rows = [[name, value["sha256"], value["bytes"]] for name, value in sorted(records.items())]
    encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"schema": "local-runtime-files-sha256-v1", "files": len(rows),
            "sha256": hashlib.sha256(encoded).hexdigest()}


def installation_file(directory: Path, name: str, *, nested: bool = False) -> Path:
    """Resolve an installation-owned file without drive, traversal or link escape."""
    from .ocr import OCRError
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or name.startswith("/") or any(part in ("", ".", "..") for part in name.split("/"))
            or (not nested and "/" in name) or PurePosixPath(name).is_absolute()):
        raise OCRError("로컬 엔진 설치 파일의 상대 경로가 올바르지 않습니다.")
    root = Path(directory).resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        raise OCRError("로컬 엔진 설치 경로가 지정 폴더를 벗어났습니다.")
    return target


def _verified_records(directory, records, *, nested=False, required=False, should_stop=None):
    from .ocr import OCRError, _cached_file_sha256, _cancelled
    if not isinstance(records, list):
        raise OCRError("로컬 엔진 파일 기록이 올바르지 않습니다.")
    verified, seen = {}, set()
    for record in records:
        if not isinstance(record, dict):
            raise OCRError("로컬 엔진 모델 기록이 올바르지 않습니다.")
        name, expected = record.get("filename", record.get("file")), record.get("sha256")
        model = installation_file(directory, name, nested=nested)
        if (not isinstance(expected, str) or len(expected) != 64
                or any(char not in "0123456789abcdef" for char in expected.lower()) or name in seen):
            raise OCRError("로컬 엔진 파일명 또는 해시가 올바르지 않습니다.")
        seen.add(name)
        _cancelled(should_stop)
        if not model.is_file():
            if required:
                raise OCRError("로컬 OCR 실행 파일이 누락되었습니다: " + name)
            continue
        actual = _cached_file_sha256(model)
        if actual != expected.lower():
            raise OCRError("로컬 OCR 파일이 설치 후 변경되었습니다: " + name)
        verified[name] = {**record, "sha256": actual, "bytes": model.stat().st_size}
    return verified


def _read_json(path: Path, limit: int) -> dict:
    from .ocr import OCRError
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result
    def invalid(_value):
        raise ValueError("non-finite JSON number")
    try:
        with path.open("rb") as stream:
            content = stream.read(limit + 1)
        if len(content) > limit:
            raise ValueError("JSON too large")
        value = json.loads(content.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=invalid)
        if not isinstance(value, dict):
            raise TypeError("JSON object required")
        json.dumps(value, allow_nan=False)
        return value
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        # Do not echo a worker payload or document content into UI/error logs.
        raise OCRError("로컬 OCR 기록이 없거나 올바른 JSON 형식이 아닙니다.") from exc


VERTICAL_SESSIONS_ENV = "YEONE_OCR_VERTICAL_SESSIONS"


def vertical_sessions_enabled() -> bool:
    """Vertical pages through resident workers (default). 0 restores a fresh worker per page."""
    return os.environ.get(VERTICAL_SESSIONS_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def _vertical_model_info(info, engine, languages):
    """Model records of a vertical reading. EasyOCR's traditional vertical reading may call its
    auxiliary recognizer, part of the ordinary installation: its verified bytes are recorded
    even if this page needs no auxiliary call."""
    from .ocr import OCRError
    if not (engine == "easyocr" and languages == "chi_tra"):
        return info
    auxiliary = "zh_sim_g2.pth"
    if auxiliary not in info["models"]:
        raise OCRError("EasyOCR 번체 세로쓰기의 보조 인식 모델이 없습니다. EasyOCR 설치를 완료하세요: " + auxiliary)
    names = list(info.get("used_model_names") or info["language_models"][languages])
    if auxiliary not in names:
        names.append(auxiliary)
    return {**info, "used_model_names": names}


INSPECT_TTL_SECONDS = 30.0
_INSPECT_CACHE: dict[tuple, tuple[float, dict]] = {}
_INSPECT_LOCK = threading.Lock()


def inspect_engine(engine: str, *, should_stop=None, engine_root=None, reuse=False) -> dict:
    """Check the installation (_inspect_engine_uncached). With ``reuse`` (the per-page engine selection
    only) a result is reused for INSPECT_TTL_SECONDS while installation.json is unchanged: an install
    that records thousands of runtime files costs a stat of each, on every page. Explicit install checks,
    recognition sessions and resume checks keep checking every file every time."""
    from .ocr import _cancelled
    from .runtime import engine_root_for
    _cancelled(should_stop)
    if not reuse:
        return _inspect_engine_uncached(engine, should_stop=should_stop, engine_root=engine_root)
    if engine not in ENGINE_LANGUAGES:
        raise ValueError("지원하지 않는 OCR 엔진입니다: " + str(engine))
    manifest = engine_root_for(engine, engine_root) / "tools" / engine / "installation.json"
    try:
        stat = manifest.stat()
        key = (engine, str(manifest.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ino)
    except OSError:
        key = None
    now = time.monotonic()
    if key is not None:
        with _INSPECT_LOCK:
            cached = _INSPECT_CACHE.get(key)
        if cached is not None and now - cached[0] < INSPECT_TTL_SECONDS:
            return copy.deepcopy(cached[1])
    info = _inspect_engine_uncached(engine, should_stop=should_stop, engine_root=engine_root)
    if key is not None:
        with _INSPECT_LOCK:
            if len(_INSPECT_CACHE) > 32:
                _INSPECT_CACHE.clear()
            _INSPECT_CACHE[key] = (now, copy.deepcopy(info))
    return info


def _inspect_engine_uncached(engine: str, *, should_stop=None, engine_root=None) -> dict:
    """Check the installed manifest and model bytes without importing/downloading.

    Installation manifests are generated by the explicit setup scripts. A missing
    model removes only affected languages from the available list. Hash mismatch
    is a hard error: it must never select another model as an implicit fallback.
    """
    from .ocr import OCRError, OCRCancelled, _cached_file_sha256, _cancelled
    from .runtime import engine_root_for, worker_path
    if engine not in ENGINE_LANGUAGES:
        raise ValueError("지원하지 않는 OCR 엔진입니다: " + str(engine))
    info = {"available": False, "engine": engine, "languages": []}
    try:
        _cancelled(should_stop)
        selected_root = engine_root_for(engine, engine_root)
        folder = selected_root / "tools" / engine
        if not (folder / "installation.json").is_file():
            raise OCRError(f"{engine}가 준비되지 않았습니다. docs/LOCAL_OCR.md의 로컬 엔진 설치 절차를 확인하세요.")
        installation = _read_json(folder / "installation.json", 1_000_000)
        standalone = engine == "ppocrv6" and installation.get("runtime_layout") == "standalone-python"
        executable = folder / "runtime" / "python.exe" if standalone else folder / "venv" / "Scripts" / "python.exe"
        if not standalone and not executable.is_file():
            executable = folder / "venv" / "bin" / "python"
        worker = worker_path(engine)
        manifest_path = folder / "installation.json"
        if not worker.is_file() or not manifest_path.is_file():
            raise OCRError(f"{engine}가 준비되지 않았습니다. docs/LOCAL_OCR.md의 로컬 엔진 설치 절차를 확인하세요.")
        if installation.get("engine") != engine:
            raise OCRError("로컬 엔진 설치 기록의 엔진 이름이 일치하지 않습니다.")
        if "python_executable" in installation:
            executable = installation_file(folder, installation["python_executable"], nested=True)
        elif not standalone:
            executable = folder / "venv" / "Scripts" / "python.exe"
            if not executable.is_file():
                executable = folder / "venv" / "bin" / "python"
        if not executable.is_file():
            raise OCRError("로컬 OCR의 독립 Python 실행 환경이 없습니다.")
        records, mapping = installation.get("models"), installation.get("language_models")
        if not isinstance(records, list) or not isinstance(mapping, dict):
            raise OCRError("로컬 엔진 설치 기록에 언어별 모델 정보가 없습니다. 설치 기록을 다시 생성하세요.")
        directory = folder / "models"
        models = _verified_records(directory, records,
                                   nested=installation.get("model_layout") == "relative-paths-v1",
                                   should_stop=should_stop)
        runtime_files = {}
        if engine in ("glmocr", "surya") and not installation.get("runtime_files"):
            raise OCRError("로컬 OCR 실행 런타임의 해시 기록이 없습니다.")
        if installation.get("runtime_files"):
            name = installation.get("runtime_root", "runtime" if engine == "glmocr" else ".")
            runtime_root = folder if name == "." else installation_file(folder, name, nested=True)
            runtime_files = _verified_records(runtime_root, installation["runtime_files"],
                                             nested=True, required=True, should_stop=should_stop)
        languages = []
        for language in ENGINE_LANGUAGES[engine]:
            required = mapping.get(language)
            if (isinstance(required, list) and required
                    and all(isinstance(name, str) and name in models for name in required)):
                languages.append(language)
        if not languages:
            raise OCRError("사용 가능한 로컬 OCR 언어 모델이 없습니다.")
        worker_args = ["--profile", "server"] if engine == "paddle_server" else []
        if engine == "paddle_server" and installation.get("execution_provider") == "cuda":
            worker_args += ["--provider", "cuda"]
        return {**info, "available": True, "languages": languages, "executable": str(executable),
                "worker": str(worker), "engine_root": str(selected_root), "model_dir": str(directory), "models": models,
                "language_models": mapping, "installation": installation, "worker_args": worker_args,
                "runtime_files": runtime_files, "installation_sha256": _cached_file_sha256(manifest_path),
                "worker_sha256": _cached_file_sha256(worker),
                "message": "로컬 모델 해시 확인 완료. PSM 대신 엔진 자체 영역 검출을 사용합니다."}
    except OCRCancelled:
        raise
    except (OCRError, OSError) as exc:
        return {**info, "message": str(exc)}


# Worker files that read a page alike: 1.2.84 and the same file with the later region request, each as
# checked out with LF and with CRLF. A page read by one need not be read again after an update.
_SAME_WORKERS = (
    {"e078fbc141eaa3ef012d5a682afd31875d82b8353ff096101401e6eeb3f5f64b",
     "cc3373f853b346b14c526683cf50d6a57fed896b835bf248e84ef9118bda89fb",
     "e402d42def7450b904d64ef501858ad7efbd666af3faf60ef86c637d232baa5c",
     "1b77cae362a920aa9928aab7aab403d1b39792f61204a5e043a7ee28c405fe62"},          # worker_sessions.py
    {"66784416679a0afdfe1bbc1de921f7fd1d66a3c40555a9de071272cf04b892b6",
     "164df6295dec45fc139b261756de36471a319a325e0c630183eed137ef257e91",
     "9b49d5c3cf85bfab6334ee9f74bff17338afc09d0af03fd9ad5b14c1fe9c6a74",
     "dc4a9bcd4ccb27ddae6fc210ef1de6b460d86c56887910f021fc39f241bccd6d"},          # rapidocr_worker.py
)


def _same_worker(recorded, current) -> bool:
    return recorded == current or any(recorded in same and current in same for same in _SAME_WORKERS)


def installed_run_unchanged(engine: str, engine_root, metadata: dict) -> bool:
    """Verify a new run's pinned deployment; old runs retain their legacy checks."""
    info = inspect_engine(engine, engine_root=engine_root)
    if not info["available"]:
        return False
    if "worker_protocol_sha256" in metadata:
        from .ocr import file_sha256
        helper = Path(info["worker"]).with_name("worker_sessions.py")
        if not helper.is_file() or not _same_worker(metadata["worker_protocol_sha256"], file_sha256(helper)):
            return False
    if engine in ("paddle_server", "glmocr", "surya"):
        language = metadata.get("requested_languages")
        required = info["language_models"].get(language) if isinstance(language, str) else None
        full_runtime = (isinstance(metadata.get("runtime_files"), dict)
                        and set(metadata["runtime_files"]) == set(info["runtime_files"]))
        compact_runtime = metadata.get("runtime_inventory") == runtime_inventory(info["runtime_files"])
        if (not required or not isinstance(metadata.get("model_files"), dict)
                or set(metadata["model_files"]) != set(required)
                or not (full_runtime or compact_runtime)
                or any(metadata.get(key) != info[key] for key in ("installation_sha256", "worker_sha256"))):
            return False
    for key in ("installation_sha256", "worker_sha256"):
        if key in metadata and not (_same_worker(metadata[key], info[key]) if key == "worker_sha256" else metadata[key] == info[key]):
            return False
    for group in ("model_files", "runtime_files"):
        recorded = metadata.get(group, {})
        current = info["models" if group == "model_files" else group]
        if not isinstance(recorded, dict) or any(
                name not in current or not isinstance(record, dict)
                or record.get("sha256") != current[name]["sha256"] for name, record in recorded.items()):
            return False
    return True


def _fit_model_boxes(payload, width, height):
    """A vision model writes its boxes itself, and one that runs over the page edge must not cost the page
    its text. Boxes are cut to the page; one with nothing left on it is dropped. The text stays whole."""
    kept, cut, dropped = [], 0, 0
    for word in payload["words"]:
        box = word.get("bbox") if isinstance(word, dict) else None
        if (not isinstance(box, list) or len(box) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)):
            kept.append(word)                      # malformed: refused below
            continue
        fitted = [min(max(box[0], 0), width), min(max(box[1], 0), height),
                  min(max(box[2], 0), width), min(max(box[3], 0), height)]
        if fitted[0] >= fitted[2] or fitted[1] >= fitted[3]:
            dropped += 1
            continue
        if fitted != box:
            cut += 1
            word = {**word, "bbox": fitted}
        kept.append(word)
    if cut or dropped:
        payload["words"] = kept
        payload["engine_metadata"]["boxes_fitted"] = {"cut": cut, "dropped": dropped}


def parse_worker_result(path: Path, width: int, height: int, *, engine=None) -> dict:
    """Validate the worker boundary without changing text or geometry silently."""
    from .ocr import OCRError
    payload = _read_json(path, MAX_WORKER_BYTES)
    if (not isinstance(payload.get("text"), str) or not isinstance(payload.get("words"), list)
            or not isinstance(payload.get("engine_version"), str) or not payload["engine_version"]
            or not isinstance(payload.get("engine_metadata"), dict)):
        raise OCRError("로컬 OCR 결과의 필수 텍스트·엔진 정보가 올바르지 않습니다.")
    completion = payload["engine_metadata"].get("generation_complete")
    if (("generation_complete" in payload["engine_metadata"] and type(completion) is not bool)
            or (engine in ("glmocr", "surya") and type(completion) is not bool)):
        raise OCRError("로컬 OCR 응답의 완료 상태가 올바르지 않습니다.")
    if engine in ("glmocr", "surya"):
        _fit_model_boxes(payload, width, height)
    for word in payload["words"]:
        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
            raise OCRError("로컬 OCR 영역 텍스트 형식이 올바르지 않습니다.")
        box = word.get("bbox")
        if (not isinstance(box, list) or len(box) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
            raise OCRError("로컬 OCR 좌표가 렌더링 이미지 범위를 벗어났습니다.")
        confidence = word.get("confidence")
        if confidence is not None and (type(confidence) not in (int, float)
                                      or not math.isfinite(confidence) or not 0 <= confidence <= 100):
            raise OCRError("로컬 OCR 신뢰도 범위가 올바르지 않습니다.")
        if any(type(word.get(key)) is not int or word[key] < 0 for key in ("block", "paragraph", "line")):
            raise OCRError("로컬 OCR 영역 순서 정보가 올바르지 않습니다.")
    return payload


def _recognize_local_file_once(path, *, engine, languages, page_number, dpi, timeout, should_stop, engine_root=None,
                               direction="horizontal"):
    from .ocr import (
        OCRCancelled,
        OCRError,
        _cancelled,
        _render,
        _run,
        stable_file_sha256,
    )
    from .runtime import subprocess_environment
    start = time.monotonic()
    if direction not in ("horizontal", "vertical"):
        raise ValueError("읽기 방향은 horizontal 또는 vertical이어야 합니다.")
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise OCRError("원본 파일을 찾을 수 없습니다.")
    if engine not in ENGINE_LANGUAGES:
        raise ValueError("지원하지 않는 OCR 엔진입니다: " + str(engine))
    if languages not in ENGINE_LANGUAGES[engine]:
        raise ValueError(f"{engine}에서 지원하지 않는 언어 조합입니다. 선택 가능: "
                         + ", ".join(ENGINE_LANGUAGES[engine]) + ". 다른 언어로 자동 대체하지 않습니다.")
    info = inspect_engine(engine, should_stop=should_stop, engine_root=engine_root)
    if not info["available"]:
        raise OCRError(info["message"])
    if languages not in info["languages"]:
        raise OCRError("선택한 언어의 모델이 설치되지 않았습니다: " + languages)
    if direction == "vertical":
        info = _vertical_model_info(info, engine, languages)
    original_hash = stable_file_sha256(source)
    with tempfile.TemporaryDirectory(prefix=f"abocr-{engine}-", ignore_cleanup_errors=True) as folder:
        image_path, output = Path(folder) / "input.png", Path(folder) / "reading.json"
        preprocessing = {}
        width, height = _render(source, image_path, page_number, dpi, details=preprocessing)
        _cancelled(should_stop)
        argv = [info["executable"], "-I", "-B", "-X", "utf8", info["worker"], "--input", str(image_path),
                "--output", str(output), "--languages", languages, "--model-dir", info["model_dir"],
                *info.get("worker_args", [])]
        if engine in ("easyocr", "rapidocr", "ppocrv6"):
            argv.extend(["--direction", direction])
        argv += _verification_args(engine, direction)
        if engine == "glmocr":
            argv += ["--timeout", str(timeout)]
        try:
            _run(argv, timeout=timeout, should_stop=should_stop, engine_name=engine, include_stderr=False,
                 env=subprocess_environment())
        except OCRCancelled:
            raise
        except OCRError:
            failure_path = output.with_name(output.name + ".failure.json")
            if engine != "surya" or not failure_path.is_file():
                raise
            failure = _read_json(failure_path, MAX_WORKER_BYTES)
            if failure.get("engine") != "surya" or failure.get("status") != "failed":
                raise OCRError("로컬 OCR 실패 원시 기록의 종류가 올바르지 않습니다.") from None
            # Retain failed model responses without accepting them as OCR text.
            payload = {"text": "", "words": [], "engine_version": str(info["installation"].get("engine_version", "surya")),
                       "engine_metadata": {"generation_complete": False, "raw_failure": failure,
                                           "text_policy": "failed raw responses preserved; no accepted OCR text"}}
        else:
            payload = parse_worker_result(output, width, height, engine=engine)
        if engine in VERTICAL_RTL_ENGINES and direction == "vertical":
            payload = order_vertical_payload(payload)
    if stable_file_sha256(source) != original_hash:
        raise OCRError("인식 중 원본 파일이 변경되어 결과를 적용하지 않습니다.")
    _cancelled(should_stop)
    return _recognition_result(payload, info, source, original_hash, page_number, dpi, width, height,
                               languages, preprocessing, time.monotonic() - start)


def _recognition_result(payload, info, source, original_hash, page_number, dpi, width, height,
                        languages, preprocessing, duration):
    from .ocr import RecognitionResult
    metadata = dict(payload["engine_metadata"])
    metadata["engine_root"] = info.get("engine_root")
    metadata["requested_languages"] = languages
    metadata["model_files"] = {name: info["models"][name] for name in info.get("used_model_names", info["language_models"][languages])}
    metadata["installation"] = dict(info["installation"])
    if len(info["runtime_files"]) > 128:
        # Thousands of repeated runtime records would exhaust the project size
        # limit on a long book. Keep a canonical fingerprint and the original
        # manifest SHA; the complete inventory remains in that local manifest.
        inventory = runtime_inventory(info["runtime_files"])
        metadata.pop("runtime_files", None)
        metadata["installation"].pop("runtime_files", None)
        metadata["installation"]["runtime_inventory"] = inventory
        metadata["installation"]["inventory_policy"] = "compact view; complete runtime inventory remains in the SHA-pinned local installation manifest"
        metadata["runtime_inventory"] = inventory
    else:
        metadata["runtime_files"] = info["runtime_files"]
    for key in ("installation_sha256", "worker_sha256"):
        metadata[key] = info[key]
    metadata["psm_applicable"] = False
    return RecognitionResult(text=payload["text"], words=payload["words"], source_path=str(source),
                             source_sha256=original_hash, page_number=page_number, image_width=width,
                             image_height=height, engine_version=payload["engine_version"], languages=languages,
                             psm=None, duration_seconds=duration, preprocessing=preprocessing,
                             engine_metadata=metadata, engine=info["engine"])


# Extra per-line passes of PP-OCRv6 (recrop re-reading) and EasyOCR (font glyph matching)
# on horizontal Chinese pages. On by default; local_first can switch them off for a run.
VERIFYING_ENGINES = ("ppocrv6", "easyocr")
_LINE_VERIFICATION = {"enabled": True}


@contextmanager
def line_verification(enabled=True):
    previous, _LINE_VERIFICATION["enabled"] = _LINE_VERIFICATION["enabled"], bool(enabled)
    try:
        yield
    finally:
        _LINE_VERIFICATION["enabled"] = previous


def line_verification_enabled() -> bool:
    return _LINE_VERIFICATION["enabled"]


_FAST_HORIZONTAL = {"enabled": False}


@contextmanager
def fast_horizontal_ocr(enabled=False):
    previous, _FAST_HORIZONTAL["enabled"] = _FAST_HORIZONTAL["enabled"], bool(enabled)
    try:
        yield
    finally:
        _FAST_HORIZONTAL["enabled"] = previous


def fast_horizontal_enabled(engine, direction):
    return _FAST_HORIZONTAL["enabled"] and direction == "horizontal" and engine in ("rapidocr", "paddle_server")


def _verification_args(engine, direction="horizontal") -> list[str]:
    extra = [] if _LINE_VERIFICATION["enabled"] or engine not in VERIFYING_ENGINES else ["--no-line-verification"]
    if fast_horizontal_enabled(engine, direction):
        extra.append("--fast-horizontal")
    return extra + (_easyocr_args() if engine == "easyocr" else [])


# EasyOCR runtime: CPU threads and recognition batch (worker defaults 2 and 1).
EASYOCR_DEFAULTS = {"threads": 2, "batch": 1}
_EASYOCR = dict(EASYOCR_DEFAULTS)


@contextmanager
def easyocr_runtime(threads=2, batch=1):
    if type(threads) is not int or not 1 <= threads <= 32 or type(batch) is not int or not 1 <= batch <= 64:
        raise ValueError("EasyOCR 스레드는 1~32, 묶음은 1~64입니다.")
    previous = dict(_EASYOCR)
    _EASYOCR.update(threads=threads, batch=batch)
    try:
        yield
    finally:
        _EASYOCR.update(previous)


def easyocr_runtime_changes() -> dict:
    """Non-default EasyOCR settings (empty when the defaults are in use)."""
    return {key: value for key, value in _EASYOCR.items() if value != EASYOCR_DEFAULTS[key]}


def _easyocr_args() -> list[str]:
    changes = easyocr_runtime_changes()
    return ((["--threads", str(changes["threads"])] if "threads" in changes else [])
            + (["--batch-size", str(changes["batch"])] if "batch" in changes else []))


def _device(info, requested=None):
    from .ocr import OCRError
    if requested not in (None, "cpu", "cuda"):
        raise ValueError("장치는 cpu 또는 cuda로 명시하세요.")
    engine = info["engine"]
    installed = ("cuda" if engine == "glmocr" else info["installation"].get("backend_device", "cpu")
                 if engine == "surya" else info["installation"].get("execution_provider", "cpu"))
    selected = requested or installed
    if selected == "cuda" and (engine not in ("paddle_server", "glmocr", "surya") or installed != "cuda"):
        raise OCRError("이 엔진의 CUDA 실행 환경이 명시적으로 준비되지 않았습니다.")
    return selected


def recognize_local_file(path, *, engine, languages, page_number, dpi, timeout, should_stop,
                         engine_root=None, direction="horizontal"):
    """Legacy single-page API also participates in the PC-wide GPU queue."""
    from dataclasses import replace
    from .gpu_queue import GPULease
    if engine not in ENGINE_LANGUAGES or languages not in ENGINE_LANGUAGES[engine]:
        raise ValueError("이 로컬 엔진은 선택한 언어 조합을 지원하지 않습니다. 다른 언어로 자동 대체하지 않습니다.")
    info = inspect_engine(engine, should_stop=should_stop, engine_root=engine_root)
    if not info["available"]:
        from .ocr import OCRError
        raise OCRError(info["message"])
    if _device(info) == "cuda":
        with GPULease(engine, should_stop=should_stop) as lease:
            result = _recognize_local_file_once(path, engine=engine, languages=languages,
                page_number=page_number, dpi=dpi, timeout=timeout, should_stop=should_stop, engine_root=engine_root,
                direction=direction)
            return replace(result, engine_metadata={**result.engine_metadata, "gpu_lease": lease.evidence()})
    return _recognize_local_file_once(path, engine=engine, languages=languages, page_number=page_number,
        dpi=dpi, timeout=timeout, should_stop=should_stop, engine_root=engine_root, direction=direction)


class RecognitionSession:
    """Pinned sequential local recognitions, with bounded FIFO GPU ownership.

    Each request supplies one independent image. At most max_requests (default8)
    reuse a private worker/server before yielding the GPU and taking a new ticket.
    No failed inference is replayed. Completed raw payloads belong to each result.
    """
    def __init__(self, engine, languages, *, engine_root=None, device=None, timeout=300,
                 should_stop=None, on_wait=None, max_requests=8, psm=None, direction="horizontal"):
        if engine not in ("tesseract", *ENGINE_LANGUAGES):
            raise ValueError("지원하지 않는 OCR 엔진입니다.")
        if type(max_requests) is not int or not 1 <= max_requests <= 64:
            raise ValueError("세션 묶음은 1~64개 요청이어야 합니다.")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("요청 제한 시간은 양수여야 합니다.")
        if device not in (None, "cpu", "cuda"):
            raise ValueError("장치는 cpu 또는 cuda로 명시하세요.")
        self.engine, self.languages = engine, languages
        if direction not in ("horizontal", "vertical"):
            raise ValueError("읽기 방향은 horizontal 또는 vertical이어야 합니다.")
        self.direction = direction
        self.engine_root, self.device, self.timeout = engine_root, device, timeout
        self.should_stop, self.on_wait = should_stop, on_wait
        self.max_requests, self.psm = max_requests, psm
        self.info = self.pin = self.worker = self.lease = self.folder = None
        self.active = False
        self.started = False                       # a worker process ran at least once
        self.count = 0
        self.cleanup_failures = []

    def __enter__(self):
        if self.active:
            raise RuntimeError("OCR 세션을 중복 시작할 수 없습니다.")
        self.active = True
        return self

    def _inspection(self):
        from .ocr import OCRError, file_sha256
        info = inspect_engine(self.engine, should_stop=self.should_stop, engine_root=self.engine_root)
        if not info["available"] or self.languages not in info["languages"]:
            raise OCRError("OCR 세션의 설치 또는 언어가 준비되지 않았습니다.")
        helper = Path(info["worker"]).with_name("worker_sessions.py")
        pin = {"installation": info["installation_sha256"], "worker": info["worker_sha256"],
               "runtime": runtime_inventory(info["runtime_files"]), "models": info["models"],
               "protocol": file_sha256(helper), "device": _device(info, self.device), "languages": self.languages}
        if self.pin is not None and pin != self.pin:
            self._release_batch()
            raise OCRError("OCR 세션 중 모델·실행 환경·장치 조건이 변경되어 종료했습니다.")
        self.info, self.pin = info, pin
        return info

    def condition_snapshot(self):
        """Verified root/device/deployment; no GPU lease or recognition call."""
        from .ocr import OCRError, doctor, _engine_metadata
        from .runtime import default_engine_root
        if self.engine == "tesseract":
            if self.device == "cuda":
                raise OCRError("Tesseract는 현재 CPU 환경입니다.")
            info = doctor(engine_root=self.engine_root, should_stop=self.should_stop)
            if not info["available"] or not set(self.languages.split("+")).issubset(info["languages"]):
                raise OCRError("Tesseract 세션의 설치 또는 언어가 준비되지 않았습니다.")
            metadata = _engine_metadata(info, self.languages.split("+"))
            pin = {"device": "cpu", "languages": self.languages,
                "executable_sha256": metadata.get("executable_sha256"), "models": metadata["model_files"]}
            if self.pin is not None and self.pin != pin:
                raise OCRError("Tesseract 세션의 설치 조건이 변경되었습니다.")
            self.pin = pin
            actual_root = default_engine_root(self.engine_root)
        else:
            info = self._inspection()
            actual_root = info.get("engine_root") or default_engine_root(self.engine_root)
        return json.loads(json.dumps({"engine": self.engine, "languages": self.languages,
            "engine_root": str(Path(actual_root).resolve()), "device": self.pin["device"],
            "pin": self.pin}, ensure_ascii=False, allow_nan=False))

    def _start_batch(self):
        from .gpu_queue import GPULease
        from .worker_sessions import WorkerProcess
        info = self._inspection()
        selected_device = self.pin["device"]
        try:
            if selected_device == "cuda":
                self.lease = GPULease(self.engine, should_stop=self.should_stop, on_wait=self.on_wait)
                self.lease.__enter__()
                self._inspection()  # Revalidate after a possibly long FIFO wait.
            self.folder = tempfile.TemporaryDirectory(prefix="yeone-session-")
            folder = Path(self.folder.name)
            args = list(info.get("worker_args", []))
            if self.engine == "paddle_server":
                args = ["--profile", "server", "--provider", selected_device, *_verification_args(self.engine, self.direction)]
            elif self.engine in ("surya", "glmocr"):
                args += ["--device", selected_device]
            elif self.engine in ("easyocr", "ppocrv6", "rapidocr"):
                args += ["--direction", self.direction, *_verification_args(self.engine, self.direction)]
            if self.engine == "glmocr":
                args += ["--timeout", str(self.timeout)]
            argv = [info["executable"], "-I", "-B", "-X", "utf8", info["worker"], "--model-dir", info["model_dir"],
                "--languages", self.languages, "--session-root", str(folder), "--max-requests", str(self.max_requests), *args]
            self.worker = WorkerProcess(argv, folder, should_stop=self.should_stop, timeout=self.timeout)
            self.started = True
            self.count = 0
        except BaseException:
            self._release_batch()
            raise

    def recognize_file(self, path, *, page_number=1, dpi=300, psm=None, regions=None):
        from dataclasses import replace
        from .ocr import OCRCancelled, OCRError, _cancelled, _render, stable_file_sha256, recognize_file
        if not self.active:
            raise OCRError("with RecognitionSession 문 안에서 인식하세요.")
        if regions is not None and (self.engine != "rapidocr" or self.direction != "horizontal"):
            raise OCRError("영역 일괄 인식은 가로쓰기 RapidOCR에서 지원합니다.")
        if self.cleanup_failures:
            raise OCRError("이전 OCR 세션 정리가 실패해 새 요청을 시작하지 않습니다. "
                           "완료 원시 결과는 보존되며 자동 재시도하지 않습니다.")
        _cancelled(self.should_stop)
        # Tesseract always reads one-shot. Vertical pages of the neural engines use the resident
        # worker (the worker pins the direction at start) unless YEONE_OCR_VERTICAL_SESSIONS=0;
        # the one-shot reading order and auxiliary model records are applied below either way.
        if self.engine == "tesseract" or (self.direction == "vertical" and not vertical_sessions_enabled()):
            if self.device == "cuda":
                raise OCRError("이 엔진은 현재 CPU 환경입니다.")
            before = self.condition_snapshot()
            if self.engine == "tesseract":
                result = recognize_file(path, engine=self.engine, languages=self.languages, page_number=page_number,
                    dpi=dpi, psm=psm if psm is not None else self.psm if self.psm is not None else 6,
                    timeout=self.timeout, should_stop=self.should_stop, engine_root=self.engine_root,
                    direction=self.direction)
            else:
                result = _recognize_local_file_once(path, engine=self.engine, languages=self.languages,
                    page_number=page_number, dpi=dpi, timeout=self.timeout, should_stop=self.should_stop,
                    engine_root=self.engine_root, direction=self.direction)
            if self.condition_snapshot() != before:
                raise OCRError("OCR 단건 세션의 실행 조건이 변경되었습니다.")
            return replace(result, engine_metadata={**result.engine_metadata,
                "engine_root": before["engine_root"], "session_conditions": before["pin"]})
        started = time.monotonic()
        source = Path(path).expanduser().resolve(strict=True)
        original_hash = stable_file_sha256(source)
        try:
            self._inspection()
            if self.worker is None:
                self._start_batch()
            token = uuid.uuid4().hex
            folder = Path(self.folder.name)
            image, output, ack = (folder / (token + suffix) for suffix in (".png", ".json", ".ack.json"))
            preprocessing = {}
            width, height = _render(source, image, page_number, dpi, details=preprocessing)
            request = {"id": token, "input": image.name, "output": output.name,
                       "ack": ack.name, "languages": self.languages}
            if regions is not None:
                request["regions"] = regions
            response_error = None
            try:
                status = self.worker.request(request)
            except OCRCancelled:
                raise
            except OCRError as error:
                # A completed atomic file survives a crash between file and ack.
                # Recover that exact output once, without executing it again.
                status, response_error = {"status": "failed"}, error
            if output.is_file():
                payload = parse_worker_result(output, width, height, engine=self.engine)
                session = payload["engine_metadata"].get("worker_session", {})
                if session.get("request_id") != token:
                    raise OCRError("OCR 세션의 원시 결과 ID가 일치하지 않습니다.")
                if response_error is not None:
                    payload["engine_metadata"]["session_ack_missing_recovered_from_atomic_output"] = True
            else:
                failure = output.with_name(output.name + ".failure.json")
                if self.engine != "surya" or not failure.is_file():
                    error = response_error or OCRError("전용 OCR 요청이 실패했습니다. 자동 재시도하지 않습니다.")
                    if failure.is_file():
                        error.diagnostics = _read_json(failure, MAX_WORKER_BYTES)
                    elif not getattr(error, 'diagnostics', None):
                        error.diagnostics = {"error_type": type(error).__name__, "message": str(error),
                                             "worker_exit_code": self.worker.process.poll() if getattr(self.worker, 'process', None) else None}
                    raise error
                evidence = _read_json(failure, MAX_WORKER_BYTES)
                payload = {"text": "", "words": [], "engine_version": str(self.info["installation"].get("engine_version", "surya")),
                    "engine_metadata": {"generation_complete": False, "raw_failure": evidence,
                        "worker_session": evidence.get("worker_session", {"request_id": token, "session_id": folder.name,
                                           "request_ordinal": self.count + 1}),
                        "text_policy": "failed raw model response preserved; no accepted OCR text"}}
            _cancelled(self.should_stop)
            if stable_file_sha256(source) != original_hash:
                raise OCRError("인식 중 원본이 변경되어 결과를 적용하지 않습니다.")
            self._inspection()
            payload["engine_metadata"]["session_conditions"] = self.pin
            if self.lease is not None:
                payload["engine_metadata"]["gpu_lease"] = self.lease.evidence()
            info = self.info
            if self.direction == "vertical":
                # The same post-processing as the one-shot path (_recognize_local_file_once).
                if self.engine in VERTICAL_RTL_ENGINES:
                    payload = order_vertical_payload(payload)
                info = _vertical_model_info(info, self.engine, self.languages)
            result = _recognition_result(payload, info, source, original_hash, page_number, dpi, width, height,
                self.languages, preprocessing, time.monotonic() - started)
            self.count += 1
            if (self.count >= self.max_requests or status["status"] != "ok" or response_error is not None
                    or result.engine_metadata.get("generation_complete") is False):
                self._release_batch()
            if self.cleanup_failures:
                # The model response is already complete in memory. Return it
                # so the caller can checkpoint before a cleanup error is raised
                # on the next request/context exit. Never discard paid/computed
                # evidence because a queue row or temporary file cannot close.
                result = replace(result, engine_metadata={**result.engine_metadata,
                    "session_cleanup_failures": json.loads(json.dumps(self.cleanup_failures)),
                    "session_halted_after_completed_raw": True})
            return replace(result, engine_metadata={**result.engine_metadata,
                "worker_protocol_sha256": self.pin["protocol"]})
        except BaseException:
            self._release_batch()
            raise

    def _release_batch(self):
        # Always attempt every owned-resource cleanup. These failures must not
        # mask an original recognition/source/cancellation exception, or prevent
        # a completed response from reaching its durable project checkpoint.
        resources = (("worker", self.worker, "close"), ("gpu_lease", self.lease, "close"),
                     ("temporary_files", self.folder, "cleanup"))
        self.worker = self.lease = self.folder = None
        for stage, resource, method in resources:
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception as error:
                    self.cleanup_failures.append({"stage": stage, "error_type": type(error).__name__})

    def close(self):
        self.active = False
        self._release_batch()
        if self.cleanup_failures:
            from .ocr import OCRError
            raise OCRError("OCR 원시 결과 저장 후 세션 정리 오류가 확인되었습니다. "
                           "새 요청과 자동 재시도는 중단했습니다.")

    def __exit__(self, exception_type, _exception, _traceback):
        if exception_type is not None:
            self.active = False
            self._release_batch()
        else:
            self.close()
