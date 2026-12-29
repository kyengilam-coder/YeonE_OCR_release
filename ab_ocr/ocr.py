"""Local OCR adapters. No network access or automatic language fallback."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

LANGUAGE = re.compile(r"[A-Za-z][A-Za-z0-9_/-]*")
MAX_PIXELS = 40_000_000
INSTALL_HELP = ("Tesseract와 필요한 언어 데이터를 설치한 뒤 다시 실행하십시오. "
                "로컬 엔진 폴더를 선택하거나 YEONE_OCR_TESSERACT 환경 변수로 실행 파일을 지정할 수 있습니다. "
                "설치 절차: docs/LOCAL_OCR.md. "
                "공식 설치 안내: https://tesseract-ocr.github.io/tessdoc/Downloads.html")


class OCRError(RuntimeError):
    pass


class OCRCancelled(OCRError):
    pass


@dataclass(frozen=True)
class RecognitionResult:
    text: str
    words: list[dict]
    source_path: str
    source_sha256: str
    page_number: int
    image_width: int
    image_height: int
    engine_version: str
    languages: str
    psm: int | None
    duration_seconds: float
    preprocessing: dict = field(default_factory=dict)
    engine_metadata: dict = field(default_factory=dict)
    engine: str = "tesseract"

    def to_dict(self) -> dict:
        return {"kind": "recognition", "schema_version": 1,
                "coordinate_system": "rendered-image pixels, xyxy",
                "confidence_note": "Engine confidence is not measured accuracy and is not comparable across engines.",
                **asdict(self)}


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# A cached digest is reused only while the file identity (size, both
# timestamps, inode) is unchanged AND the last change is older than this
# margin. Coarse-timestamp filesystems therefore cannot hide a rewrite.
STABLE_HASH_MIN_AGE_NS = 2_000_000_000
_STABLE_HASHES: dict[tuple, str] = {}
_STABLE_LOCK = threading.Lock()


def stable_file_sha256(path: str | Path) -> str:
    """file_sha256 for repeated source-change checks on an unchanged file.

    Any write changes size or timestamps and forces a full re-read. A file
    changed within the last two seconds (or dated in the future) is never
    served from memory, so the check stays as strict as hashing every time.
    """
    resolved = Path(path)
    before = resolved.stat()
    key = (str(resolved), before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_ino)
    settled = time.time_ns() - max(before.st_mtime_ns, before.st_ctime_ns) >= STABLE_HASH_MIN_AGE_NS
    if settled:
        with _STABLE_LOCK:
            cached = _STABLE_HASHES.get(key)
        if cached is not None:
            return cached
    digest = file_sha256(resolved)
    after = resolved.stat()
    if settled and key == (str(resolved), after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino):
        with _STABLE_LOCK:
            if len(_STABLE_HASHES) > 256:
                _STABLE_HASHES.clear()
            _STABLE_HASHES[key] = digest
    return digest


def find_tesseract(executable=None, *, engine_root=None) -> Path | None:
    from .runtime import engine_root_for
    explicit = str(executable or os.environ.get("YEONE_OCR_TESSERACT", "")
                   or os.environ.get("AB_OCR_TESSERACT", "")).strip().strip('"')
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise OCRError("지정한 Tesseract 실행 파일을 찾을 수 없습니다: " + str(path))
        return path.resolve()
    # An explicitly selected home must never fall back to an unrelated PATH copy.
    installed = engine_root_for("tesseract", engine_root) / "tools" / "tesseract" / "tesseract.exe"
    if engine_root is not None or os.environ.get("YEONE_OCR_ENGINE_ROOT") or os.environ.get("AB_OCR_ENGINE_ROOT"):
        return installed.resolve() if installed.is_file() else None
    candidates = [installed]
    found = shutil.which("tesseract")
    if found:
        candidates.append(Path(found))
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if base := os.environ.get(variable):
            candidates.append(Path(base) / ("Programs/Tesseract-OCR" if variable == "LOCALAPPDATA" else "Tesseract-OCR") / "tesseract.exe")
    return next((p.resolve() for p in candidates if p.is_file()), None)


def _cancelled(should_stop):
    if should_stop is not None and should_stop():
        raise OCRCancelled("인식을 취소했습니다.")


def _run(argv: list[str], *, timeout=30.0, should_stop=None, engine_name="Tesseract", include_stderr=True, env=None) -> str:
    from .runtime import engine_threads, external_process_search, process_tree, subprocess_environment
    _cancelled(should_stop)
    if env is None:
        # Tesseract's threads spin while they wait: on a PC busy with anything else four of them took over
        # half a minute for a page that one reads in two seconds.
        with engine_threads(1):
            env = subprocess_environment()
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("실행 제한 시간은 양수여야 합니다.")
    # CREATE_SUSPENDED (documented Win32 flag 0x4) closes the startup race:
    # no worker code can spawn a server before process_tree attaches its job.
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW | 0x00000004} if os.name == "nt" else {}
    try:
        with external_process_search():
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, shell=False,
                                       env=env, **kwargs)
    except OSError as exc:
        raise OCRError(f"{engine_name}를 실행하지 못했습니다: {exc}") from exc
    deadline = time.monotonic() + timeout
    try:
        with process_tree(process, suspended=os.name == "nt"):
            while True:
                _cancelled(should_stop)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OCRError("OCR 실행 제한 시간을 초과했습니다.")
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                detail = stderr.decode("utf-8", errors="replace").strip()[-1500:] if include_stderr else "로컬 엔진 환경과 모델 설치 상태를 확인하세요."
                raise OCRError(f"{engine_name} 실행 실패 ({process.returncode}): {detail}")
            _cancelled(should_stop)
            return stdout.decode("utf-8", errors="replace")
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def _data_directory(tessdata_dir=None, executable=None) -> Path | None:
    path = tessdata_dir or os.environ.get("YEONE_OCR_TESSDATA") or os.environ.get("AB_OCR_TESSDATA")
    if path:
        directory = Path(path).expanduser().resolve()
        if not directory.is_dir():
            raise OCRError("언어 데이터 폴더를 찾을 수 없습니다.")
        return directory
    if executable:
        adjacent = Path(executable).parent / "tessdata"
        if adjacent.is_dir():
            return adjacent.resolve()
    return None


def _data_options(tessdata_dir=None, executable=None) -> list[str]:
    directory = _data_directory(tessdata_dir, executable)
    return ["--tessdata-dir", str(directory)] if directory else []


_DOCTOR_CACHE: dict[tuple, dict] = {}
_DOCTOR_LOCK = threading.Lock()


def _tesseract_key(executable: Path, directory: Path | None):
    """What `tesseract --version` / `--list-langs` depend on. A replaced program or an added or
    removed language file changes it, so the cached answer is never older than the installation."""
    try:
        program = executable.stat()
        data = directory.stat() if directory else None
    except OSError:
        return None
    return (str(executable), program.st_size, program.st_mtime_ns, str(directory) if directory else None,
            data.st_mtime_ns if data else None, os.environ.get("TESSDATA_PREFIX", ""))


def doctor(*, engine="tesseract", executable=None, tessdata_dir=None, should_stop=None, engine_root=None,
           reuse=False) -> dict:
    """``reuse``: the per-page engine selection may reuse a recent check of an unchanged installation."""
    if engine != "tesseract":
        from .local_engines import inspect_engine
        _cancelled(should_stop)
        return inspect_engine(engine, should_stop=should_stop, engine_root=engine_root, reuse=reuse)
    try:
        _cancelled(should_stop)
        engine = find_tesseract(executable, engine_root=engine_root)
        if engine is None:
            return {"available": False, "engine": "tesseract", "languages": [], "message": INSTALL_HELP}
        directory = _data_directory(tessdata_dir, engine)
        key = _tesseract_key(engine, directory)
        with _DOCTOR_LOCK:
            cached = _DOCTOR_CACHE.get(key)
        if cached is not None:
            return {**cached, "languages": list(cached["languages"])}
        version = _run([str(engine), "--version"], should_stop=should_stop).splitlines()[0]
        output = _run([str(engine), "--list-langs", *_data_options(tessdata_dir, engine)], should_stop=should_stop)
        languages = [s.strip() for s in output.splitlines() if LANGUAGE.fullmatch(s.strip())]
        info = {"available": True, "engine": "tesseract", "executable": str(engine),
                "version": version, "languages": sorted(set(languages)),
                "tessdata_dir": str(directory) if directory else None,
                "message": "로컬 엔진 사용 가능. 설치 언어 목록을 확인하십시오."}
        if key is not None and key == _tesseract_key(engine, directory):
            with _DOCTOR_LOCK:
                if len(_DOCTOR_CACHE) > 16:
                    _DOCTOR_CACHE.clear()
                _DOCTOR_CACHE[key] = {**info, "languages": list(info["languages"])}
        return info
    except OCRCancelled:
        raise
    except (OCRError, IndexError) as exc:
        return {"available": False, "engine": "tesseract", "languages": [], "message": str(exc)}


def document_info(path: str | Path, *, should_stop=None) -> dict:
    """Inspect page count without changing source, rejecting concurrent changes."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise OCRError("원본 파일을 찾을 수 없습니다.")
    _cancelled(should_stop)
    before = stable_file_sha256(source)
    try:
        if source.suffix.lower() == ".pdf":
            import pymupdf
            with pymupdf.open(source) as document:
                if document.needs_pass:
                    raise OCRError("암호가 걸린 PDF입니다. 암호를 해제한 사본을 선택하십시오.")
                count, kind = len(document), "pdf"
        else:
            from PIL import Image
            with Image.open(source) as image:
                # The further frames of an MPO photo are its preview and gain map, not pages (as in pdfio).
                count, kind = 1 if image.format == "MPO" else getattr(image, "n_frames", 1), "image"
    except ImportError as exc:
        raise OCRError("문서 처리 패키지가 없습니다. 연어OCR 패키지 점검 또는 재설치를 실행하십시오.") from exc
    except OCRError:
        raise
    except Exception as exc:
        raise OCRError(f"지원되는 이미지/PDF 문서를 열 수 없습니다: {exc}") from exc
    if count < 1:
        raise OCRError("문서에 쪽이 없습니다.")
    _cancelled(should_stop)
    if stable_file_sha256(source) != before:
        raise OCRError("문서를 여는 동안 원본 파일이 변경되어 다시 열어야 합니다.")
    return {"page_count": count, "source_sha256": before, "source_path": str(source), "kind": kind}


def render_page(path: str | Path, page_number: int = 1, dpi: int = 150, *, should_stop=None):
    """Return a detached RGB Pillow image in the OCR display coordinate frame.

    PDF dimensions scale with DPI; raster images preserve their native pixels.
    Multi-page TIFF/GIF frame selection and EXIF orientation match recognition.
    The caller owns the returned image and should close it when no longer used.
    """
    from PIL import Image
    _cancelled(should_stop)
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise OCRError("원본 파일을 찾을 수 없습니다.")
    with tempfile.TemporaryDirectory(prefix="abocr-preview-", ignore_cleanup_errors=True) as folder:
        temporary = Path(folder) / "page.png"
        details = {}
        _render(source, temporary, page_number, dpi, details=details)
        _cancelled(should_stop)
        with Image.open(temporary) as image:
            result = image.convert("RGB")
            result.info["ab_ocr_preprocessing"] = details
            return result


def render_page_png(path: str | Path, page_number: int, dpi: int, destination, *, should_stop=None) -> dict:
    """Write the page as an RGB PNG at ``destination``: the same pixels as render_page, but the
    rendered (or render-cached) PNG file is copied instead of decoded and encoded again.

    Returns {"size", "details", "exact"}; ``exact`` means the file is byte-identical to the render
    (no colour conversion was needed), so it can be handed to remember_render()."""
    from PIL import Image
    _cancelled(should_stop)
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise OCRError("원본 파일을 찾을 수 없습니다.")
    with tempfile.TemporaryDirectory(prefix="abocr-page-", ignore_cleanup_errors=True) as folder:
        rendered = Path(folder) / "page.png"
        details = {}
        size = _render(source, rendered, page_number, dpi, details=details)
        _cancelled(should_stop)
        with Image.open(rendered) as image:
            ready = image.format == "PNG" and image.mode == "RGB"
            converted = None if ready else image.convert("RGB")
        if converted is not None:                         # grayscale or alpha sources: what render_page returns
            converted.save(rendered, "PNG")
            converted.close()
        shutil.copyfile(rendered, destination)
    return {"size": size, "details": details, "exact": converted is None}


def remember_render(path: str | Path, page_number: int, dpi: int, png, size, details) -> None:
    """Inside a render_cache block, serve later renders of this page from ``png``, a saved file that is
    byte-identical to its render (render_page_png(...)["exact"]). Nothing is copied and nothing is
    evicted: the work folder already keeps that file. A file changed or removed since is not used."""
    with _RENDER_LOCK:
        if not _RENDER_CACHE["depth"]:
            return
        source = Path(path).expanduser().resolve()
        png = Path(png)
        stat = png.stat()
        key = (stable_file_sha256(source), source.suffix.lower(), page_number, dpi, _ENHANCEMENT["mode"])
        _RENDER_CACHE["kept"][key] = {"path": png, "details": json.dumps(details), "size": tuple(size),
                                      "stat": (stat.st_size, stat.st_mtime_ns)}


_HASH_CACHE: dict[tuple[str, int, int], str] = {}


def _cached_file_sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _HASH_CACHE:
        if len(_HASH_CACHE) > 8192:
            _HASH_CACHE.clear()
        _HASH_CACHE[key] = file_sha256(path)
    return _HASH_CACHE[key]


def _engine_metadata(info: dict, selected: list[str]) -> dict:
    """Record actual model bytes so later accuracy comparisons can be reproduced."""
    metadata = {"oem": 1, "model_files": {}, "omp_thread_limit": 1}          # what _run sets
    executable = Path(info["executable"])
    if executable.is_file():
        metadata["executable_sha256"] = _cached_file_sha256(executable)
    directory = _data_directory(info.get("tessdata_dir"), executable)
    if directory:
        for language in selected:
            model = directory / f"{language}.traineddata"
            if model.is_file():
                metadata["model_files"][language] = {"sha256": _cached_file_sha256(model), "bytes": model.stat().st_size}
    provenance = executable.parent / "installation.json"
    if provenance.is_file() and provenance.stat().st_size < 1_000_000:
        try:
            installation = json.loads(provenance.read_text(encoding="utf-8-sig"))
            metadata["installation"] = {key: installation[key] for key in ("distribution_url", "distribution_sha256", "models_commit", "models_family")
                                        if key in installation}
        except (OSError, ValueError, TypeError):
            pass
    return metadata


ENHANCEMENTS = ("contrast",)
_ENHANCEMENT = {"mode": None}


@contextmanager
def input_enhancement(mode):
    """Apply one pixel enhancement to every page render inside the block.

    "contrast": per-channel autocontrast with 0.5 % clipping (geometry and size
    unchanged, so boxes stay valid). Engines, previews and review crops all
    render through _render, so they see the same pixels; the mode is recorded
    in each result's preprocessing details.
    """
    if mode not in (None, *ENHANCEMENTS):
        raise ValueError("지원하지 않는 입력 보정입니다: " + str(mode))
    with _RENDER_LOCK:
        previous, _ENHANCEMENT["mode"] = _ENHANCEMENT["mode"], mode
    try:
        yield
    finally:
        with _RENDER_LOCK:
            _ENHANCEMENT["mode"] = previous


def _enhance(destination: Path, details: dict) -> None:
    mode = _ENHANCEMENT["mode"]
    if mode is None:
        return
    from PIL import Image, ImageOps
    with Image.open(destination) as image:
        enhanced = ImageOps.autocontrast(image.convert("RGB"), cutoff=0.5)
        info = {"dpi": image.info["dpi"]} if "dpi" in image.info else {}
    enhanced.save(destination, **info)
    details["enhancement"] = {"mode": mode, "method": "PIL.ImageOps.autocontrast", "cutoff_percent": 0.5}


_RENDER_CACHE = {"depth": 0, "folder": None, "items": {}, "kept": {}, "pages": 3}
_RENDER_LOCK = threading.RLock()
RENDER_CACHE_PAGES = 3


@contextmanager
def render_cache(pages: int | None = None):
    """Reuse identical page renders inside the block (same bytes, page, DPI).

    Every engine, the preview and the review crops otherwise rasterize and
    PNG-encode the same page again. Entries are keyed on the source digest,
    so a changed source is rendered afresh; files are removed on exit.
    ``pages`` (outermost block only) is how many pages are kept: a run whose AI
    review trails the engines by several pages needs more than the default.
    """
    with _RENDER_LOCK:
        if _RENDER_CACHE["depth"] == 0:
            _RENDER_CACHE["folder"] = tempfile.TemporaryDirectory(prefix="abocr-render-cache-", ignore_cleanup_errors=True)
            _RENDER_CACHE["items"], _RENDER_CACHE["kept"] = {}, {}
            _RENDER_CACHE["pages"] = max(RENDER_CACHE_PAGES, int(pages or 0))
        _RENDER_CACHE["depth"] += 1
    try:
        yield
    finally:
        with _RENDER_LOCK:
            _RENDER_CACHE["depth"] -= 1
            if _RENDER_CACHE["depth"] == 0:
                folder, _RENDER_CACHE["folder"], _RENDER_CACHE["items"] = _RENDER_CACHE["folder"], None, {}
                _RENDER_CACHE["kept"] = {}
                folder.cleanup()


def _render(source: Path, destination: Path, page_number: int, dpi: int, *, details=None) -> tuple[int, int]:
    details = {} if details is None else details
    with _RENDER_LOCK:
        if not _RENDER_CACHE["depth"] or type(page_number) is not int or type(dpi) is not int:
            return _render_uncached(source, destination, page_number, dpi, details=details)
        items, folder = _RENDER_CACHE["items"], Path(_RENDER_CACHE["folder"].name)
        key = (stable_file_sha256(source), source.suffix.lower(), page_number, dpi, _ENHANCEMENT["mode"])
        kept = _RENDER_CACHE["kept"].get(key)
        if kept is not None:
            try:
                stat = kept["path"].stat()
                if (stat.st_size, stat.st_mtime_ns) == kept["stat"]:
                    shutil.copyfile(kept["path"], destination)
                    details.update(json.loads(kept["details"]))
                    return kept["size"]
            except OSError:
                pass
            _RENDER_CACHE["kept"].pop(key, None)          # changed or removed: render again
        entry = items.get(key)
        if entry is not None and entry["path"].is_file():
            shutil.copyfile(entry["path"], destination)
            details.update(json.loads(entry["details"]))
            return entry["size"]
        fresh = {}
        size = _render_uncached(source, destination, page_number, dpi, details=fresh)
        details.update(fresh)
        if stable_file_sha256(source) != key[0]:
            return size
        while len(items) >= _RENDER_CACHE["pages"]:
            items.pop(next(iter(items)))["path"].unlink(missing_ok=True)
        stored = folder / (hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:32] + ".png")
        shutil.copyfile(destination, stored)
        items[key] = {"path": stored, "details": json.dumps(fresh), "size": size}
        return size


def _scan_zoom(page) -> float:
    """The scale at which a page too large to render shows its scan pixel for pixel: such pages often count one point for
    each pixel, and would be blown up to many times what was scanned. No limit where anything but pictures is on the page."""
    import pymupdf
    if (any(kind not in ("fill-image", "ignore-text") for kind, *_box in page.get_bboxlog())
            or any(image[1] for image in page.get_images(full=True))):      # letters or lines drawn, or a mask finer than its picture
        return float("inf")
    native = [max(item["width"] / box.width, item["height"] / box.height) for item in page.get_image_info()
              if (box := pymupdf.Rect(item["bbox"])).width > 0 and box.height > 0]
    return max(*native, 3500 / max(page.rect.width, page.rect.height)) if native else float("inf")


def _render_uncached(source: Path, destination: Path, page_number: int, dpi: int, *, details=None) -> tuple[int, int]:
    details = {} if details is None else details
    if type(page_number) is not int or page_number < 1:
        raise ValueError("쪽 번호는 1 이상의 정수여야 합니다.")
    if type(dpi) is not int or not 72 <= dpi <= 600:
        raise ValueError("렌더링 DPI는 72~600이어야 합니다.")
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise OCRError("이미지 처리 패키지가 없습니다. 연어OCR 패키지 점검 또는 재설치를 실행하십시오.") from exc
    if source.suffix.lower() == ".pdf":
        try:
            import pymupdf
        except ImportError as exc:
            raise OCRError("PDF 처리 패키지가 없습니다. 연어OCR 패키지 점검 또는 재설치를 실행하십시오.") from exc
        with pymupdf.open(source) as document:
            if document.needs_pass:
                raise OCRError("암호가 걸린 PDF입니다. 암호를 해제한 사본을 선택하십시오.")
            if page_number > len(document):
                raise OCRError(f"문서는 {len(document)}쪽입니다.")
            page = document[page_number - 1]
            zoom, area = dpi / 72, page.rect.width * page.rect.height
            if area * zoom ** 2 > MAX_PIXELS:                 # a poster, a page as large as its scan: the scale that fits
                zoom = min((MAX_PIXELS / area) ** 0.5, _scan_zoom(page))
            if zoom < dpi / 72:
                while (box := (page.rect * pymupdf.Matrix(zoom, zoom)).irect).width * box.height > MAX_PIXELS:
                    zoom *= 0.99
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB, alpha=False)
                details.update(requested_dpi=dpi)
            else:
                pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            pixmap.save(destination)
            details.update(input_type="pdf", render_dpi=dpi if zoom == dpi / 72 else round(zoom * 72, 2), colorspace="RGB", annotation_rendering=True)
            _enhance(destination, details)
            return pixmap.width, pixmap.height
    with Image.open(source) as image:
        if page_number > getattr(image, "n_frames", 1):
            raise OCRError("이미지의 쪽 번호가 범위를 벗어났습니다.")
        image.seek(page_number - 1)
        details.update(input_type="image", original_mode=image.mode, exif_orientation=image.getexif().get(274, 1))
        image = ImageOps.exif_transpose(image)
        if image.mode in ("I", "F") or image.mode.startswith("I;16"):
            grayscale = image if image.mode in ("I", "F") else image.convert("I")
            low, high = grayscale.getextrema()
            if not math.isfinite(low) or not math.isfinite(high):
                raise OCRError("회색조 이미지에 유효하지 않은 픽셀 값이 있습니다.")
            if high > low:
                scale = 255.0 / (high - low)
                image = grayscale.point(lambda value: (value - low) * scale).convert("L")
            else:
                image = Image.new("L", grayscale.size, 255 if high > 0 else 0)
            details["high_bit_grayscale"] = {"conversion": "linear min-max to 8-bit", "minimum": low, "maximum": high}
        # Flatten alpha onto white; transparent pixels must not become black.
        if "A" in image.getbands() or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, "white")
            image = Image.alpha_composite(background, rgba)
            details["alpha_background"] = "white"
        image = image.convert("RGB")
        if image.width * image.height > MAX_PIXELS:
            details["reduced_from"] = [image.width, image.height]
            scale = (MAX_PIXELS / (image.width * image.height)) ** 0.5
            image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.Resampling.LANCZOS)
        image.save(destination, dpi=(dpi, dpi))
        _enhance(destination, details)
        return image.width, image.height


def _without_pen(path: Path, details: dict) -> bool:
    """Lift the lines a reader drew beside the text, in Tesseract's own copy only: it takes a line of print and the
    line under it for one row of glyphs."""
    from PIL import Image
    try:
        from .pen_lines import without_pen
        with Image.open(path) as opened:
            plain, dpi = without_pen(opened), opened.info.get("dpi")
    except Exception:                                    # without OpenCV, say: the page as it is, as before
        return False
    if plain is None:
        return False
    plain.save(path, **({"dpi": dpi} if dpi else {}))
    details["pen_lines"] = "lifted"
    return True


def _one_column(path: Path, details: dict):
    """(where the pieces stand, size of the picture) once the columns of the page are set below each other in
    Tesseract's own copy; (None, None) for any other page."""
    from PIL import Image
    if os.environ.get("YEONE_OCR_SPLIT_COLUMNS") == "0":  # the reader's "두 단 조판" is off
        return None, None
    try:
        from .text_columns import stacked
        with Image.open(path) as opened:
            found, dpi = stacked(opened), opened.info.get("dpi")
    except Exception:                                    # without OpenCV, say: the page as it is, as before
        return None, None
    if found is None:
        return None, None
    sheet, places = found
    sheet.save(path, **({"dpi": dpi} if dpi else {}))
    details["columns"] = {"pieces": [[p.x, p.y, p.width, p.height] for p in places],
                          "placed": [[p.left, p.top] for p in places], "boxes": "on the page; tsv: on the joined picture"}
    return places, sheet.size


def _lost_lines(image_path: Path, text: str, tsv: str, argv, details: dict, folder: Path, run):
    """(text, tsv) with the lines Tesseract lost whole read once more, each by itself."""
    from .lost_lines import read_again

    def read(sheet):
        output = folder / "again"
        command = [argv[0], str(sheet), str(output), *argv[3:]]
        command[command.index("--psm") + 1] = "13"
        run(command)
        return output.with_suffix(".tsv").read_bytes().decode("utf-8")
    try:
        text, tsv, first = read_again(image_path, text, tsv, read, folder)
    except OCRCancelled:
        raise
    except Exception:                                    # the page has been read: a second look may fail
        return text, tsv
    if first:
        details["lines_read_again"] = len(first)
        details["lines_first_read"] = first
    return text, tsv


def _calm(path: Path, details: dict) -> bool:
    """Smooth a page whose paper is grainy, in Tesseract's own copy only.

    Tesseract takes the grain of a noisy scan for glyphs: ten times the text, a minute and a half for a page.
    Clean print measures 0 or 1 (levels away from the median of the neighbours), grainy scans 6 to 8.
    Smoothing blurs small print together, so it is light unless the specks then still stand out like print."""
    import numpy as np
    from PIL import Image, ImageFilter
    with Image.open(path) as opened:
        page, dpi = opened.convert("L"), opened.info.get("dpi")
    grain = []
    for row in (0.2, 0.5, 0.8):
        for column in (0.3, 0.7):
            x, y = round(page.width * column), round(page.height * row)
            patch = page.crop((max(0, x - 200), max(0, y - 200), min(page.width, x + 200), min(page.height, y + 200)))
            smooth = np.asarray(patch.filter(ImageFilter.MedianFilter(9)), np.int16)
            paper = smooth >= np.median(smooth) - 10
            grain.append(float(np.median(np.abs(np.asarray(patch, np.int16) - smooth)[paper])))      # thin strokes are few
    grain = sorted(grain)[len(grain) // 2]
    if grain < 4:
        return False
    side = 32
    for radius in (0.8, 1.5):
        smooth = page.filter(ImageFilter.GaussianBlur(radius))
        values = np.asarray(smooth)
        paper = float(np.percentile(values, 60))
        # The ink is measured square by square: a black edge of the scan or a picture must not pass for the print.
        squares = values[:values.shape[0] // side * side, :values.shape[1] // side * side]
        squares = squares.reshape(squares.shape[0] // side, side, -1, side).swapaxes(1, 2).reshape(-1, side * side)
        darkest, middle = squares.min(axis=1), np.median(squares, axis=1)
        # Coarse grain leaves dark specks in empty squares too: only what is clearly darker than those is print.
        specks = paper - float(np.percentile(darkest, 75))
        deepest = paper - float(np.percentile(darkest, 1))
        if specks <= deepest / 4:       # 0.07 to 0.13 for grain, from 0.37 for dark specks and for pages without empty squares
            break
    if specks > deepest / 2 and float((values < paper - deepest / 2).mean()) > 0.06:
        specks = 0.0                    # print in nearly every square: there are no empty ones to measure specks in
    written = darkest[(darkest < paper - max(25, 2 * specks)) & (middle > paper - 25)]
    if len(written) < 8 and specks <= 12.5:
        return False
    # Next to no print on coarse paper: a level the specks do not reach, or Tesseract reads specks for minutes.
    ink = float(np.median(written)) if len(written) >= 8 else min(float(darkest.min()), paper - 4 * specks)
    if paper - ink < 40:
        return False
    low, high = ink + 0.15 * (paper - ink), paper - 0.25 * (paper - ink)
    table = [round(min(255, max(0, (value - low) * 255 / (high - low)))) for value in range(256)]
    smooth.point(table).convert("RGB").save(path, **({"dpi": dpi} if dpi else {}))
    details["grain"] = {"level": round(grain, 2), "treatment": f"gaussian {radius}, levels"}
    return True


def parse_tsv(content: str, width: int, height: int, *, strict=True, warnings=None) -> list[dict]:
    """Read word geometry, optionally preserving OCR when a few boxes are bad.

    Tesseract can emit zero-width placeholder words on actual pages. In tolerant
    mode those boxes are omitted, intersecting boxes are clipped, and every
    change is recorded. The separately produced raw TXT is never rebuilt from
    these boxes. Strict mode remains available for validating stored records.
    """
    words = []
    warnings = [] if warnings is None else warnings
    candidate_count = 0
    reader = csv.DictReader(io.StringIO(content), delimiter="\t", quoting=csv.QUOTE_NONE)
    required = {"level", "left", "top", "width", "height", "conf", "text", "block_num", "par_num", "line_num"}
    if not required.issubset(set(reader.fieldnames or [])):
        raise OCRError("OCR 영역 결과에 필수 TSV 열이 없습니다.")
    for index, row in enumerate(reader):
        if row.get("level") != "5" or not row.get("text"):
            continue
        candidate_count += 1
        try:
            x, y, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
            confidence = float(row["conf"])
            if not math.isfinite(confidence) or not -1 <= confidence <= 100:
                raise ValueError("신뢰도 범위가 올바르지 않습니다.")
            original = [x, y, x + w, y + h]
            bbox = [max(0, x), max(0, y), min(width, x + w), min(height, y + h)]
            if w <= 0 or h <= 0 or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
                if strict:
                    raise ValueError("영역 좌표가 이미지 범위를 벗어났거나 면적이 없습니다.")
                warnings.append({"kind": "omitted_box", "tsv_row": index + 2, "original_bbox": original,
                                 "reason": "zero area or no intersection with image"})
                continue
            if bbox != original:
                if strict:
                    raise ValueError("영역 좌표가 이미지 범위를 벗어났습니다.")
                warnings.append({"kind": "clipped_box", "tsv_row": index + 2, "original_bbox": original,
                                 "bbox": bbox, "reason": "clipped to rendered image"})
            word = {"text": row["text"], "bbox": bbox,
                    "confidence": None if confidence < 0 else confidence,
                    "block": int(row["block_num"]), "paragraph": int(row["par_num"]),
                    "line": int(row["line_num"])}
            if bbox != original:
                word["original_bbox"] = original
            words.append(word)
        except (ValueError, KeyError, TypeError) as exc:
            raise OCRError(f"OCR 영역 결과를 해석하지 못했습니다: {exc}") from exc
    if candidate_count and not words:
        raise OCRError("인식된 모든 단어의 좌표가 유효하지 않아 결과를 적용하지 않습니다.")
    return words


def recognize_file(path: str | Path, *, languages="kor+chi_tra+eng", page_number=1, psm=3,
                   dpi=300, executable=None, tessdata_dir=None, timeout=180.0,
                   should_stop=None, engine="tesseract", engine_root=None, direction="horizontal",
                   verify_chinese_glyphs=False) -> RecognitionResult:
    """Recognize a page; optionally verify Chinese Tesseract lines with local fonts."""
    if verify_chinese_glyphs and (engine != "tesseract" or languages not in
                                 ("chi_sim", "chi_tra", "chi_sim_vert", "chi_tra_vert")):
        raise ValueError("자형 검증은 Tesseract의 단일 중국어 언어팩에서 지원합니다.")
    if direction not in ("horizontal", "vertical"):
        raise ValueError("읽기 방향은 horizontal 또는 vertical이어야 합니다.")
    if engine != "tesseract":
        from .local_engines import recognize_local_file
        if executable is not None or tessdata_dir is not None:
            raise ValueError("--tesseract/--tessdata는 Tesseract 엔진에서만 사용합니다.")
        if psm not in (None, 3):
            raise ValueError("PSM은 Tesseract 전용입니다. 선택한 엔진은 자체 영역 검출을 사용합니다.")
        return recognize_local_file(path, engine=engine, languages=languages, page_number=page_number,
                                    dpi=dpi, timeout=timeout, should_stop=should_stop, engine_root=engine_root,
                                    direction=direction)
    start = time.monotonic()
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise OCRError("원본 파일을 찾을 수 없습니다.")
    if type(psm) is not int or psm not in (3, 4, 5, 6, 7, 11, 12, 13):
        raise ValueError("지원하는 영역 분할 모드: 3, 4, 5, 6, 7, 11, 12, 13")
    selected = languages.split("+")
    if not selected or any(not LANGUAGE.fullmatch(code) for code in selected):
        raise ValueError("언어 코드는 kor+chi_tra+eng처럼 입력하십시오.")
    _cancelled(should_stop)
    info = doctor(executable=executable, tessdata_dir=tessdata_dir, should_stop=should_stop, engine_root=engine_root)
    if not info["available"]:
        raise OCRError(info["message"])
    missing = sorted(set(selected) - set(info["languages"]))
    if missing:
        raise OCRError("설치되지 않은 언어: " + ", ".join(missing) +
                       ". 다른 언어로 자동 대체하지 않습니다. 설치 언어: " + ", ".join(info["languages"]))
    original_hash = stable_file_sha256(source)
    supplement = {}
    _cancelled(should_stop)
    with tempfile.TemporaryDirectory(prefix="abocr-", ignore_cleanup_errors=True) as folder:
        temporary = Path(folder)
        image_path, output_base = temporary / "input.png", temporary / "reading"
        preprocessing = {}
        width, height = _render(source, image_path, page_number, dpi, details=preprocessing)
        calmed = _without_pen(image_path, preprocessing)
        calmed = _calm(image_path, preprocessing) or calmed
        places, size = _one_column(image_path, preprocessing) if psm == 6 else (None, None)
        _cancelled(should_stop)
        argv = [info["executable"], str(image_path), str(output_base), *_data_options(tessdata_dir, info["executable"]),
                "-l", languages, "--oem", "1", "--psm", str(psm),
                "-c", "tessedit_create_txt=1", "-c", "tessedit_create_tsv=1"]
        _run(argv, timeout=timeout, should_stop=should_stop)
        try:
            text = output_base.with_suffix(".txt").read_bytes().decode("utf-8")
            tsv = output_base.with_suffix(".tsv").read_bytes().decode("utf-8")
        except (OSError, UnicodeError) as exc:
            raise OCRError("인식 결과 텍스트/영역 파일이 없거나 UTF-8이 아닙니다.") from exc
        if (calmed or places) and len("".join(text.split())) < 10:      # no treatment may cost the page its text
            preprocessing.clear()
            _render(source, image_path, page_number, dpi, details=preprocessing)
            places, size = _one_column(image_path, preprocessing) if calmed and places else (None, None)
            _run(argv, timeout=timeout, should_stop=should_stop)
            text = output_base.with_suffix(".txt").read_bytes().decode("utf-8")
            tsv = output_base.with_suffix(".tsv").read_bytes().decode("utf-8")
        left = timeout - (time.monotonic() - start)
        if psm == 6 and left > 6:                        # the page and what follows must not run out of time for this
            text, tsv = _lost_lines(image_path, text, tsv, argv, preprocessing, temporary,
                                    lambda command: _run(command, timeout=min(20.0, left / 3), should_stop=should_stop))
        coordinate_warnings = []
        words = parse_tsv(tsv, *(size if places else (width, height)), strict=False, warnings=coordinate_warnings)
        if coordinate_warnings:
            preprocessing["coordinate_warnings"] = coordinate_warnings
            preprocessing["omitted_word_boxes"] = sum(warning["kind"] == "omitted_box" for warning in coordinate_warnings)
            preprocessing["clipped_word_boxes"] = sum(warning["kind"] == "clipped_box" for warning in coordinate_warnings)
            preprocessing["raw_text_preserved"] = True
        if verify_chinese_glyphs:
            from .tesseract_glyph import refine
            def check_verification():
                _cancelled(should_stop)
                if time.monotonic()-start >= timeout:
                    raise OCRError("OCR 실행 제한 시간을 초과했습니다.")
            text, words, supplement = refine(image_path, text, tsv, words,
                vertical=languages.endswith("_vert"), check=check_verification)
            if coordinate_warnings:
                preprocessing["raw_text_location"] = "engine_metadata.model_result.text"
        if places:
            from .text_columns import put_back
            words, supplement = put_back(words, places), put_back(supplement, places)
            if coordinate_warnings:
                preprocessing["coordinate_warnings"] = put_back(coordinate_warnings, places)
            flat = [word for word in words if word["bbox"][0] >= word["bbox"][2] or word["bbox"][1] >= word["bbox"][3]]
            if flat:                                     # specks read in the white between the pieces
                words = [word for word in words if word not in flat]
                preprocessing["omitted_word_boxes"] = preprocessing.get("omitted_word_boxes", 0) + len(flat)
    if stable_file_sha256(source) != original_hash:
        raise OCRError("인식 중 원본 파일이 변경되어 결과를 적용하지 않습니다.")
    _cancelled(should_stop)
    return RecognitionResult(text=text, words=words, source_path=str(source), source_sha256=original_hash,
                             page_number=page_number, image_width=width, image_height=height,
                             engine_version=info["version"], languages=languages, psm=psm,
                             duration_seconds=time.monotonic() - start, preprocessing=preprocessing,
                             engine_metadata={**_engine_metadata(info, selected), **supplement})
