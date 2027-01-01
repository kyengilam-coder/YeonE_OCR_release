"""명령줄. python -m yeone_ocr <명령> <PDF·이미지> [옵션]   (명령마다 -h 로 자세히)

  inspect  PDF 구조·텍스트 레이어 상태 보고
  prepare  쪽 이미지(내장 스캔 우선)와 기존 텍스트 레이어를 작업 폴더에 꺼냄
  estimate 판독 전에 호출·토큰·비용 어림
  read     모델(기본 gemini)로 영역 분류·판독 → 확대 재판독 비교 → 텍스트 레이어 대조 → 구조 검사
  build    도판 잘라내기(외곽 검사) → HWPX(+DOCX) 조립 → 파일 구조 검사
  remerge  저장된 1차·2차 판독으로 비교·표시만 다시 계산 (모델 호출 없음)
  annotations 쌍행소주 후보 검출·별도 재판독 (--reread일 때만 모델 호출, 본문 반영은 앱에서 위치 지정)
  adjudicate  3차 글자 판별: 1차·2차가 갈린 〔a/b〕 자리를 글자 하나씩 크게 잘라 모델에 자형만으로 묻는다. 이어서 합의 판독 의심
           (1차·2차가 같은데 글자층과 자형 혼동 쌍 한 글자가 다른 자리)도 묻고, 본문은 두고 확인 항목만 단다(--no-suspects 면 안 함)
  ledger   혼동 장부: 어느 글자가 어느 글자로 읽혔는지 결과 폴더 전체에서 모아 confusion.json 과 표로 (모델 호출 없음)
  review   검수용 review.html
  report   작업 상태 보고 report.md
  mark     사람이 확인한 상태 기록 (예: --status "원본 대조 완료(사람)")
  run      한 번에: prepare → read → adjudicate(3차 판별·합의 의심, gemini 일 때 · --no-adjudicate 면 뺌) → build → review → ledger → report
           (읽기 모드·인쇄 쪽수 차이 자동 판정, 이전 판 기록 갱신, --checkpoint 쪽마다 '진행중' HWPX 중간 저장)
  collate  책갈피 교정: --hwpx 의 구획(책갈피·제목)마다 PDF 판독(없는 쪽은 판독)과 대조해 보고, --apply 면 고친 사본(<이름>_교정.hwpx)에 저장.
           자형 혼동 자리는 3차 판별로 가림(--no-glyph-check 면 안 함). --list 는 구획 짝 목록만
  refine   AI와 출력 다듬기: 지시 → AI 변경안(책 규칙·출력 설정) → 미리보기 HWPX 확인 → 다음 지시. 결과 폴더의 책 설정을 읽고 commit 때만 저장(본문 글자는 바꾸지 않음).
  eval     평가: 저장된 판독 기록을 사람이 입력한 원본 HWPX(--hwpx, 교정본은 안 됨)와 맞춰 단계별 CER·표시 밖 오류율·3차 정밀도 (모델 호출 없음)
  textlayer 검색 가능한 PDF: 판독 기록의 글을 원본 PDF 쪽 위에 보이지 않는 글자층으로 넣어 out/<이름> - YYMMDD_HHMMSS.pdf 로 저장
  compare-engines 선택한 로컬 엔진을 같은 쪽에서 비교하고 원시 판독·교정 이력을 별도 프로젝트에 저장 (API 호출 없음)
  plans    구독 계정(Claude Code·Codex CLI·Gemini CLI)의 설치·로그인 상태와 자동 선택 (모델 호출 없음)
  glyph-samples 글자 이미지 조각: 확정된 줄 이미지와 글을 로컬 엔진 미세조정용으로 보기·내보내기(PaddleOCR 인식 형식)·지우기 (모델 호출 없음)
  confusions 엔진 혼동 장부: 로컬 엔진별로 자주 틀린 글자 보기·제외·끄기·비우기 — 의심 구간 검증에만 쓰고 글자는 바꾸지 않음 (모델 호출 없음)
"""
from __future__ import annotations
import argparse, functools, inspect, json, re, time, threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
from PIL import Image
import pymupdf

from . import __version__
from .state import Work, HUMAN_ONLY, STATUSES, legacy_work_dir, write_atomic, write_atomic_with
from .pdfio import open_pdf, parse_pages, page_image, text_layer
from .reader_gemini import ReaderError
from .readers import PROVIDERS, create_reader
from .schema import PageReading, RegionReread, Uncertain, TEXT_KINDS, IMAGE_KINDS, bbox_frac, region_file_part
from .layout import upscale, crop_frac, fit_figure_bbox, grow_to_components, expand_until_clean, detect_figures, overlap_ratio, uncovered_ink_boxes, attach_uncovered, snap_to_gaps, split_bands
from .merge import merge_passes, compare_textlayer
from .verify import verify_page, check_hwpx_file
from .blocks import assemble_blocks, Block
from .report import make_report
from .refit import refit_regions, describe as refit_describe
from .adjudicate import MIN_GLYPH_PX
from .presets import DEFAULT_PRESET, PresetError, resolve_preset
from .providers import provider_of_model

SKIP_ANSWERED = ("any-model", "same-model")      # --skip-answered: 이미 물어 결론 난 3차 자리·문맥 교정 후보를 다시 묻지 않을 범위


def skip_any(args) -> bool:
    """--skip-answered any-model(기본)인가 — 다른 모델이 앞서 물어 결론 난 3차 자리·문맥 교정 후보도 다시 묻지 않는다. 값이 없는 args(옛 호출)도 any-model(돈이 덜 드는 쪽)."""
    return (getattr(args, "skip_answered", None) or "any-model") == "any-model"


CANCEL = threading.Event()   # 창 프로그램의 [중지] 단추가 켠다. 쪽 사이에서 확인한다.
PROGRESS = None              # 창 프로그램이 넣는 진행 알림 함수 f(단계, 끝난 수, 전체 수). 명령줄에서는 None.
PAGE_EVENT = None            # 창 프로그램이 넣는 쪽 알림 함수 f(쪽 번호, 상태) — 쪽 띠의 칸. 상태는 PAGE_STATES. 명령줄에서는 None.
PAGE_STATES = ("record", "remain", "now", "queued", "done", "fail")   # 기록 있어 건너뜀 · 읽을 차례 · 판독 중 · 엔진 끝·AI 차례 기다림 · 끝남 · 판독 실패(다시 시도 가능)
LOCAL_API_CALLS = 0  # Direct selective-review SDK calls, separate from legacy reader counters.
LOCAL_PAGE_CALLS = 0  # Direct page requests, excluding cached responses.
DOC_LOCK = threading.Lock()  # PyMuPDF 문서 객체는 스레드 안전하지 않다. 여러 쪽을 동시에 읽을 때 문서 접근을 직렬화한다.
LOG_LOCK = threading.Lock()


def _from_folder(fn):
    """While the document is made, a folder of pictures stands as the PDF made of them, under the folder's name:
    what looks at the original again (headings, sheets, figures) opens a file."""
    @functools.wraps(fn)
    def wrapped(args, work=None, doc=None, **kwargs):
        folder = Path(args.pdf)
        from .output_names import short_name
        if not folder.is_dir():
            return fn(args, work, doc, **kwargs)
        work = work or Work(args.pdf, args.work)
        doc = doc or open_pdf(args.pdf)
        copy = work.dir / "local-input" / f"{short_name(folder.absolute().stem, 40)}.pdf"
        given = args.pdf
        try:
            copy.parent.mkdir(parents=True, exist_ok=True)
            from .local_first import _source
            try:
                data = _source(work, doc).read_bytes()        # the very file the readings and corrections belong to
            except (OSError, ValueError, KeyError):
                data = doc.tobytes()
            if not copy.is_file() or copy.read_bytes() != data:
                write_atomic(copy, data)
            args.pdf = str(copy)
            return fn(args, work, doc, **kwargs)
        finally:
            args.pdf = given
    return wrapped


def _document_command(fn):
    """명령이 연 PDF만 명령 끝에 닫는다. 호출자가 전달한 문서는 빌려 쓴다."""
    signature = inspect.signature(fn)
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        if bound.arguments.get("doc") is not None:
            return fn(*args, **kwargs)
        doc = open_pdf(bound.arguments["args"].pdf)
        try:
            bound.arguments["doc"] = doc
            return fn(*bound.args, **bound.kwargs)
        finally:
            doc.close()
    return wrapped


def log(*a):
    with LOG_LOCK:
        print(*a, flush=True)


def progress(stage: str, done: int, total: int) -> None:
    """진행 막대에 알린다(창 프로그램에서만). 알림이 실패해도 작업은 계속한다."""
    cb = PROGRESS
    if cb is not None:
        try:
            cb(stage, int(done), int(total))
        except Exception:
            pass


def page_event(n: int, state: str) -> None:
    """쪽 띠에 한 쪽의 상태를 알린다(창 프로그램에서만 — 판독의 쪽마다). 알림이 실패해도 작업은 계속한다. 출력·기록 파일은 바꾸지 않는다."""
    cb = PAGE_EVENT
    if cb is not None:
        try:
            cb(int(n), state)
        except Exception:
            pass


# ---------- inspect ----------
@_document_command
def cmd_inspect(args, doc=None):
    log(f"파일 {Path(args.pdf).name} · 쪽수 {len(doc)} · 메타 { {k: v for k, v in doc.metadata.items() if v} }")
    log("쪽 | 크기(pt) | 쪽 이미지 | 텍스트 레이어 글자수 | 쪽번호 표기(레이어)")
    many = len(doc) > 60
    for n in range(1, len(doc) + 1):
        if many and not (n <= 20 or n > len(doc) - 5 or n % 50 == 0):
            continue                                   # 쪽이 많으면 앞 20쪽·뒤 5쪽·50쪽마다만
        p = doc[n - 1]
        imgs = p.get_images(full=True)
        if len(imgs) == 1:
            info = doc.extract_image(imgs[0][0]); src = f"내장 스캔 {info['width']}x{info['height']} {info['ext']}"
        else:
            src = f"이미지 {len(imgs)}개(렌더 필요)"
        tl = text_layer(doc, n)
        log(f"{n:>3} | {p.rect.width:.0f}x{p.rect.height:.0f} | {src} | {tl.char_count:>5} | {tl.page_label}")
    if many:
        log(f"(쪽이 많아 일부만 표시. 전체 {len(doc)}쪽)")
    return 0


# ---------- prepare ----------
def _page_cache_io(fn):
    @functools.wraps(fn)
    def wrapped(work, doc, n, *args, **kwargs):
        with work.page_lock(n):
            return fn(work, doc, n, *args, **kwargs)
    return wrapped


def _save_png_atomic(img: Image.Image, path: Path) -> None:
    """쪽 이미지를 임시 이름으로 다 쓴 뒤 바꿔 넣는다 — 다른 스레드(판독·미리 준비)가 반쯤 쓴 PNG 를 여는 일이 없게."""
    write_atomic_with(path, lambda t: img.save(t, "PNG"))


@_page_cache_io
def _write_layer(work: Work, doc, n: int) -> dict:
    """쪽 이미지의 좌표 틀에 맞춘 글자층을 textlayer/pNNN.json 에 원자적으로 쓴다. 평문은 원래 글자층 그대로다."""
    d = layer_dict(doc, n)
    write_atomic(work.textlayer_path(n), json.dumps(d, ensure_ascii=False, indent=1))
    return d


def layer_dict(doc, n: int) -> dict:
    """쪽 이미지의 좌표 틀에 맞춘 글자층 사전(쓰지 않음 — 비용 어림도 쓴다)."""
    from .pdfio import page_frame
    with DOC_LOCK:
        tl = text_layer(doc, n)
        x0, y0, width, height = page_frame(doc, n)
    # 내장 스캔은 PDF 쪽 가장자리보다 안쪽에 놓일 수 있다. 판독 bbox 는 이 스캔 기준이므로
    # 2차 영역 보정에 쓰는 줄·열도 같은 원점과 크기로 옮긴다(3차 글자 상자는 별도로 page_frame 을 쓴다).
    vertical = [{**c, "x": c["x"] - x0, "y0": c["y0"] - y0, "y1": c["y1"] - y0} for c in tl.vertical_columns]
    horizontal = [{**line, "bbox": [v - (x0 if i % 2 == 0 else y0) for i, v in enumerate(line["bbox"])]}
                  for line in tl.horizontal_lines]
    return {"char_count": tl.char_count, "page_label": tl.page_label, "plain": tl.plain(),
            "vertical_columns": vertical, "horizontal_lines": horizontal,
            "page_width": width, "page_height": height, "page_frame": [x0, y0, width, height]}


@_page_cache_io
def _load_layer(work: Work, doc, n: int) -> dict:
    """쪽 글자층 사전. 파일이 없거나 깨졌으면(쓰다 만 JSON — 0.6.7 이하 결과 폴더·정전) PDF 에서 다시 만들어 둔다. doc 이 없으면 빈 사전."""
    tp = work.textlayer_path(n)
    if tp.exists():
        try:
            return json.loads(tp.read_text(encoding="utf-8"))
        except ValueError:
            if doc is None:
                return {}
            log(f"주의: 글자층 파일 textlayer/{tp.name} 이(가) 깨져 있어(쓰다 만 JSON) PDF 에서 다시 만듭니다.")
    return _write_layer(work, doc, n) if doc is not None else {}


@_page_cache_io
def _prepare_page(work: Work, doc, n: int, dpi: int, force: bool = False) -> None:
    """쪽 이미지·출처·글자층 파일(없을 때만, force 면 다시). PyMuPDF 접근은 DOC_LOCK 안에서(판독 스레드와 같은 문서 객체).
    있는 파일이 깨졌는지는 여기서 보지 않는다 — 쓰는 쪽(_load_page_image·_load_layer)이 알아보고 다시 만든다."""
    ip = work.page_image_path(n)
    if force or not ip.exists():
        with DOC_LOCK:
            img, src = page_image(doc, n, dpi=dpi)
        _save_png_atomic(img, ip)
        write_atomic(work.pages_dir / f"p{n:03d}.src.txt", src)
    if force or not work.textlayer_path(n).exists():
        _write_layer(work, doc, n)


@_document_command
def cmd_prepare(args, work: Work | None = None, doc=None, pages: list[int] | None = None, quiet: bool = False, stop: threading.Event | None = None,
                force: bool | None = None):
    """쪽 이미지·글자층을 작업 폴더에 꺼낸다. quiet=True 는 한 번에 인식의 미리 준비 스레드용: 진행·요약을 알리지 않고 CANCEL(또는 stop)이 켜지면 멈춘다.
    판독 쪽(read_one)도 없는 파일은 스스로 만든다. 같은 쪽 캐시는 잠금으로 조정하고 원자적으로 저장한다. force=None 이면 args.force 를 따른다."""
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work)
    work.ensure_source(getattr(args, "dpi", 300))
    pages = parse_pages(args.pages, len(doc)) if pages is None else list(pages)
    force = bool(getattr(args, "force", False)) if force is None else bool(force)
    work.ensure_pages(pages, len(doc))
    if not quiet:
        progress("prepare", 0, len(pages))
    for i, n in enumerate(pages, 1):
        if quiet and (CANCEL.is_set() or (stop is not None and stop.is_set())):
            return 0
        _prepare_page(work, doc, n, args.dpi, force)
        if not quiet:
            progress("prepare", i, len(pages))
    if not quiet:
        log(f"prepare: {len(pages)}쪽 → {work.dir}")
    return 0


# ---------- read ----------
def apply_mode(args) -> None:
    """읽기 모드를 지시문(prompts)과 비교 규칙(merge)에 함께 적용한다."""
    from . import prompts, merge
    mode = getattr(args, "mode", None)
    prompts.set_mode(mode if mode in ("vertical", "horizontal_zh") else "vertical")
    merge.FOLD_ZH = prompts.MODE == "horizontal_zh"


def _sample_pages(n: int, k: int = 8) -> list[int]:
    """앞 표지·목차를 피해 고르게 뽑은 표본 쪽."""
    if n <= k:
        return list(range(1, n + 1))
    start = min(4, n // 10 + 1)
    return sorted({start + int(i * (n - start - 1) / (k - 1)) for i in range(k)})


def _detect_mode(doc) -> tuple[str, str, str]:
    """글자층을 우선 보고, 부족하면 실제 쪽 이미지의 글줄 기하를 비교한다."""
    v = h = 0; sample = []
    pages = _sample_pages(len(doc))
    for n in pages:
        try:
            with DOC_LOCK:
                tl = text_layer(doc, n)
        except Exception:
            continue
        v += sum(len(c["text"]) for c in tl.vertical_columns)
        hs = "".join(l["text"] for l in tl.horizontal_lines)
        h += len(hs); sample.append(hs[:400])
    if v + h < 40:
        from .direction import image_direction
        votes = {"horizontal_zh": 0.0, "vertical": 0.0}
        counts = {"horizontal_zh": 0, "vertical": 0}
        failures = 0
        for n in pages:
            try:
                with DOC_LOCK:
                    rect = doc[n - 1].rect
                    dpi = max(1, min(150, int(1800 * 72 / max(rect.width, rect.height, 1))))
                    img, _ = page_image(doc, n, dpi=dpi)
                try:
                    evidence = image_direction(img)
                finally:
                    img.close()
                if evidence.mode:
                    votes[evidence.mode] += evidence.confidence
                    counts[evidence.mode] += 1
            except Exception:
                # Missing optional image libraries or an unreadable sample must
                # not prevent a manual OCR run; do not claim a successful guess.
                failures += 1
        mode = max(votes, key=votes.get)
        weight = sum(votes.values())
        if weight and votes[mode] >= weight * 0.70:
            why = (f"이미지 글줄 배치 표본 {len(pages)}쪽 중 가로 {counts['horizontal_zh']}쪽·세로 {counts['vertical']}쪽"
                   " (로컬 분석, 모델 호출 없음)")
            return mode, why, "image_geometry"
        why = "글자층이 거의 없어 이미지 글줄도 비교했으나 방향 근거가 부족하거나 서로 달라 기본값(세로쓰기 한자·한글)"
        if failures:
            why += f" · 이미지 분석 실패 {failures}쪽"
        return "vertical", why, "fallback"
    if v >= h:
        return "vertical", f"글자층 표본에서 세로 열 글자 {v:,} ≥ 가로 줄 글자 {h:,}", "text_layer"
    note = f"글자층 표본에서 가로 줄 글자 {h:,} > 세로 열 글자 {v:,}"
    try:
        from .collate import zh
        txt = "".join(sample); cjk = "".join(ch for ch in txt if zh.is_cjk(ch))
        if cjk and zh.available():
            changed = sum(1 for a, b in zip(cjk, zh.to_traditional(cjk)) if a != b)
            note += f" · 한자 {len(cjk):,}자 중 번체로 바뀌는 글자 {changed / len(cjk):.0%}" + ("(간체 인쇄)" if changed / len(cjk) > 0.08 else "(번체·한글 혼용으로 보이나 가로쓰기라 같은 모드로 읽음)")
    except Exception:
        pass
    return "horizontal_zh", note, "text_layer"


def detect_mode(doc) -> tuple[str, str]:
    """읽기 방향과 판단 근거. 불확실한 이미지에는 기존 세로 기본값을 쓴다."""
    mode, why, _ = _detect_mode(doc)
    return mode, why


def detect_print_offset(doc) -> int | None:
    """글자층의 쪽번호 표기(- 30 -)로 '인쇄 쪽수 = PDF 쪽수 + N' 의 N 을 짐작한다. 표본 3쪽 이상이 같은 값이면 그 값, 아니면 None."""
    import re
    from collections import Counter
    offs: Counter = Counter()
    for n in _sample_pages(len(doc), 12):
        try:
            tl = text_layer(doc, n)
        except Exception:
            continue
        cands = [tl.page_label] if tl.page_label else []
        H = tl.page_height or 1
        for l in tl.horizontal_lines:                                   # 머리글·꼬리글 자리의 '114' 같은 숫자만인 줄
            t = (l["text"] or "").strip(); bb = l["bbox"]
            if re.fullmatch(r"[-–—ー一·\s]*\d{1,4}[-–—ー一·\s]*", t) and (bb[3] < 0.15 * H or bb[1] > 0.85 * H):
                cands.append(t)
        if cands:
            m = re.search(r"\d{1,4}", cands[0])
            if m:
                offs[int(m.group(0)) - n] += 1
    if offs:
        off, cnt = offs.most_common(1)[0]
        if cnt >= 3 and cnt >= 0.6 * sum(offs.values()):
            return off
    return None


def offset_from_records(records: list[dict]) -> int | None:
    """판독한 쪽번호(merged.print_page)로 '인쇄 쪽수 = PDF 쪽수 + N' 을 판정한다. 2쪽 이상이 같은 값이고 과반이면 그 값."""
    from collections import Counter
    offs: Counter = Counter()
    for rec in records:
        pp = (rec.get("merged") or {}).get("print_page") or ""
        if pp.isdigit():
            offs[int(pp) - rec["pdf_page"]] += 1
    if not offs:
        return None
    off, cnt = offs.most_common(1)[0]
    return off if cnt >= 2 and cnt >= 0.6 * sum(offs.values()) else None


def flag_print_mismatch(work: "Work", records: list[dict], off: int) -> int:
    """판정한 차이와 어긋나는 쪽에 확인 항목을 붙인다(이미 있으면 그대로). 돌려주는 값은 새로 표시한 쪽 수."""
    n = 0
    for rec in records:
        m = rec.get("merged") or {}; pp = m.get("print_page") or ""
        if not pp.isdigit() or int(pp) == rec["pdf_page"] + off:
            continue
        if any((u.get("context") or "").startswith("인쇄 쪽수 판독값") for u in m.get("uncertain", [])):
            continue
        m.setdefault("uncertain", []).append(Uncertain(region_id="", context=f"인쇄 쪽수 판독값 {pp} 이 PDF 쪽수+{off}={rec['pdf_page'] + off} 과 다름 — 원본 확인").model_dump())
        work.save_record(rec["pdf_page"], rec); work.set_status(rec["pdf_page"], "판독 확인 필요"); n += 1
    return n


def resolve_mode(args, doc, work: "Work | None" = None) -> str:
    """자동 판정 근거를 캐시하고, 이미지 분석 이전의 세로 기본값만 재검토한다.

    방향 갱신은 state만 바꾼다. 완료 판독/부분 판독을 지우거나 강제 재판독하지
    않으며, 기존 방향과 다른 부분 판독의 재사용 여부는 기존 읽기 흐름이 결정한다.
    """
    from .direction import DETECTION_VERSION
    mode = getattr(args, "mode", None)
    # run → read/adjudicate shares args. Its resolved auto value is not a new
    # explicit manual choice, which would otherwise lose the cache provenance.
    requested = (getattr(args, "_mode_requested", mode)
                 if mode == getattr(args, "_resolved_mode", None) else mode)
    args._mode_requested = requested
    st = work.load_state() if work else {}
    old_mode = st.get("mode")
    metadata = st.get("mode_detection")
    metadata = metadata if isinstance(metadata, dict) else {}
    if requested not in ("vertical", "horizontal_zh"):
        stale_default = (old_mode == "vertical" and metadata.get("source") != "manual"
                         and metadata.get("version") != DETECTION_VERSION)
        if old_mode in ("vertical", "horizontal_zh") and not stale_default:
            mode = old_mode; why = "결과 폴더에 적힌 값"
            metadata = metadata or {"version": DETECTION_VERSION, "source": "legacy", "reason": why}
        else:
            mode, why, source = _detect_mode(doc)
            if stale_default and source != "image_geometry":
                # Old records do not say whether vertical was chosen manually.
                # Only positive raster evidence can supersede that legacy value.
                mode = old_mode
                why = "결과 폴더의 이전 세로쓰기 값 유지 · " + why
                source = "legacy"
            metadata = {"version": DETECTION_VERSION, "source": source, "reason": why}
            if stale_default and mode != old_mode:
                log("읽기 방향 갱신: 이전 세로쓰기 기본값을 이미지 근거로 변경합니다. 기존 판독 기록은 보존하며 완료 쪽을 자동으로 다시 읽지 않습니다.")
        log(f"읽기 방향: {'가로쓰기 한문' if mode == 'horizontal_zh' else '세로쓰기 한자·한글'} (자동 — {why})")
    else:
        mode = requested
        metadata = {"version": DETECTION_VERSION, "source": "manual", "reason": "사용자가 지정한 읽기 방향"}
    args.mode = mode
    args._resolved_mode = mode
    if work and (old_mode != mode or st.get("mode_detection") != metadata):
        with work.state_writer():
            st = work.load_state()
            st["mode"] = mode
            st["mode_detection"] = metadata
            work.save_state(st)
    apply_mode(args)
    return mode


STALE_MOVE = 0.02        # 이전 기록의 영역 좌표가 이보다 밀려 있으면 2차 조각이 이웃 글을 읽었을 수 있어 다시 판독한다


def refresh_stale_records(work: "Work", doc, pages: list[int]) -> int:
    """다른 판에서 만든 판독 기록을 지금 규칙으로 다시 비교·표시한다(모델 호출 없음). '프로그램을 바꾼 뒤 비교 다시 계산' 을 저절로.
    영역 좌표를 글자층 줄 위치에 맞춰 보고(0.6.1 좌표 보정), 크게 밀려 있던 기록은 readings/stale/ 로 옮겨 다시 판독되게 한다."""
    from . import prompts
    n = 0; backed: list[Path] = []; stale: list[tuple[int, float]] = []
    for rec in work.records(pages):
        if not is_stale_version(rec):
            continue
        pg = rec["pdf_page"]
        layer = _load_layer(work, doc, pg)
        p1, fix, moved = stale_check(rec, layer, (rec.get("mode") or prompts.MODE) == "horizontal_zh")
        if moved:
            sd = work.readings_dir / "stale"; sd.mkdir(exist_ok=True)
            work.record_path(pg).replace(sd / work.record_path(pg).name); stale.append((pg, fix["max_shift"]))
            continue
        bk = work.backup_record(pg)                        # 기존 교정 보존과 별도로 재계산 전 사본도 남긴다.
        if bk:
            backed.append(bk)
        rec["pass1"] = p1.model_dump(); rec["bbox_fix"] = fix
        rec = remerge_record(rec, layer.get("plain", "")); rec["version"] = __version__
        work.save_record(pg, rec); n += 1
    if n:
        log(f"이전 판의 판독 기록 {n}쪽을 저장된 문자 정책으로 다시 비교했습니다(모델 호출 없음). 기존 교정은 보존하고 이전 기록도 readings/prev/ 에 남겼습니다"
            + (f"(이번에 {len(backed)}쪽 복사: {', '.join(b.name for b in backed[:4])}{' …' if len(backed) > 4 else ''})." if backed
               else "(같은 내용의 사본이 이미 있음)."))
    if stale:
        log(f"이전 기록 {len(stale)}쪽({', '.join(str(p) for p, _ in stale[:8])}{' …' if len(stale) > 8 else ''})은 영역 좌표가 최대 {max(m for _, m in stale):.1%} 밀려 있어"
            f"(2차 조각이 이웃 글을 읽었을 수 있음) 다시 판독합니다 — 이전 기록은 readings/stale/ 에 두었습니다.")
    return n


def is_stale_version(rec: dict) -> bool:
    """다른 판에서 만든 1차가 있는 기록 — run 이 판독 전에 지금 규칙으로 다시 비교한다(refresh_stale_records)."""
    return rec.get("version") != __version__ and bool(rec.get("pass1"))


def stale_check(rec: dict, layer: dict, horizontal: bool) -> tuple[PageReading, dict, bool]:
    """이전 판 기록의 1차 영역 좌표를 글자층에 맞춰 본다(읽기만): (맞춘 1차, 보정 요약, 다시 판독할지 — 크게 밀려 2차 조각이 이웃 글을 읽었을 수 있음).
    refresh_stale_records 와 실행 전 비용 어림(costplan)이 함께 쓴다 — 어림이 '다시 판독할 쪽' 을 실행과 같게 세도록."""
    p1 = PageReading.model_validate(rec["pass1"])
    fix = refit_regions(None, p1, horizontal, layer)
    return p1, fix, bool(fix["fixed"] and fix["max_shift"] > STALE_MOVE and rec.get("pass2"))


def make_reader(args, doc, work):
    resolve_mode(args, doc, work)
    if args.reader == "mock":
        from .reader_mock import MockReader
        tls = {}
        with DOC_LOCK:                                     # 미리 준비 스레드가 같은 문서를 쓰고 있을 수 있다
            for n in range(1, len(doc) + 1):
                tls[n] = text_layer(doc, n)
        return MockReader(tls)
    think = getattr(args, "page_thinking", "auto") or "auto"; mres = getattr(args, "page_media_resolution", "auto") or "auto"
    # 1차(쪽 전체) 측정용 손잡이: auto 는 지금까지와 같다(모델 기본 생각·해상도 설정 없음). ultra_high 는 조각(Part)마다 붙는다(image_part)
    return create_reader(args.reader, model=args.model, thinking_budget=(args.thinking_budget if think == "auto" else None), use_cache=not getattr(args, "no_cache", False),
                        thinking=None if think == "auto" else think, media_resolution=None if mres == "auto" else mres)


@_page_cache_io
def _load_page_image(work: Work, doc, n: int, dpi: int) -> tuple[Image.Image, str]:
    """쪽 이미지(없으면 만들어 두고). 바로 다 읽어 파일을 닫는다 — 미리 준비 스레드가 뒤에 같은 파일을 바꿔 넣어도(Windows) 걸리지 않게."""
    ip = work.page_image_path(n)
    if ip.exists():
        src_p = work.pages_dir / f"p{n:03d}.src.txt"
        try:
            img = Image.open(ip)
            try:
                img.load()
            except BaseException:
                img.close(); raise                     # 열린 파일을 닫아야 아래에서 바꿔 넣을 수 있다(Windows)
        except (OSError, ValueError) as e:             # 쓰다 만 PNG(0.6.7 이하 결과 폴더·정전) — '기록 있는 쪽도 다시 판독' 은 쪽 파일을 다시 꺼내지 않으므로 여기서 고친다
            log(f"주의: 쪽 이미지 pages/{ip.name} 이(가) 깨져 있어({str(e)[:60]}) PDF 에서 다시 꺼냅니다.")
        else:
            return img, (src_p.read_text(encoding="utf-8") if src_p.exists() else "작업 폴더")
    with DOC_LOCK:
        img, src = page_image(doc, n, dpi=dpi)
    if work.pages_dir.is_dir():
        _save_png_atomic(img, ip)
        write_atomic(work.pages_dir / f"p{n:03d}.src.txt", src)
    return img, src


def fill_page_marks(pr: PageReading) -> None:
    """모델이 쪽번호·머리말 영역은 만들고 page_label/running_header 칸을 비워 두면 영역 글로 채운다."""
    from .schema import region_text
    for reg in pr.regions:
        t = (reg.title_text or region_text(reg)).strip()
        if not t:
            continue
        if reg.kind == "쪽번호" and not pr.page_label:
            pr.page_label = t
            m = __import__("re").search(r"\d{1,4}", t)
            if m and not pr.print_page:
                pr.print_page = m.group(0)
        elif reg.kind == "머리말" and not pr.running_header:
            pr.running_header = t


def remerge_record(rec: dict, layer_plain: str, layer: dict | None = None, *, mode: str | None = None) -> dict:
    """저장된 문자 정책으로 비교를 다시 계산하고, 기계 재현본과 다른 기존 교정은 보존한다.
    layer(글자층 사전)를 주면 아직 좌표 보정을 안 한 기록의 영역 좌표를 글자층 줄 위치에 맞춘다."""
    from .text_policy import record_fold_zh, record_text_policy
    from .record_preservation import preserve_manual_regions
    from .adjudicate import apply_adjudications
    policy = record_text_policy(rec)
    if mode is not None and mode not in ("vertical", "horizontal_zh"):
        raise ValueError(f"지원하지 않는 읽기 모드: {mode!r}")
    target_fold = record_fold_zh(rec) if mode is None else mode == "horizontal_zh"
    p1 = PageReading.model_validate(rec["pass1"])
    rereads = {k: RegionReread.model_validate(v) for k, v in (rec.get("pass2") or {}).items()}
    previous_base, _ = merge_passes(p1, rereads, text_policy=policy, fold_zh=record_fold_zh(rec))
    fill_page_marks(previous_base)
    apply_adjudications(previous_base, rec.get("adjudications"))
    if layer and not rec.get("bbox_fix"):
        from . import prompts
        fix = refit_regions(None, p1, (mode or rec.get("mode") or prompts.MODE) == "horizontal_zh", layer)
        if fix["fixed"]:
            rec["pass1"] = p1.model_dump(); rec["bbox_fix"] = fix
    merged, mstats = merge_passes(p1, rereads, text_policy=policy, fold_zh=target_fold)
    fill_page_marks(merged)
    from .adjudicate import SUSPECT_NOTE, suspect_notices
    keep = [u for u in PageReading.model_validate(rec["merged"]).uncertain
            if u.context.startswith(("자동 감지한 큰 도형", "인쇄 쪽수 판독값", "2차 판독 실패(", SUSPECT_NOTE))]      # 도판·쪽수 교차 확인, 2차 실패 항목(pass2 에 그 영역이 여전히 없다), 합의 의심(본문을 바꾸지 않은 자형 판별)은 유지
    p2 = rec.get("pass2") or {}; pf = rec.get("pass2_failed") or []     # 2차 실패 영역: [id] 또는 {id: 사유}. 조각 일부만 실패한 영역은 pass2[id]["pass2_failed"]
    pf = pf if isinstance(pf, dict) else dict.fromkeys(pf, "")
    for rid in dict.fromkeys([*pf, *(k for k, v in p2.items() if isinstance(v, dict) and v.get("pass2_failed"))]):
        if not any(u.region_id == rid and u.context.startswith("2차 판독 실패(") for u in keep):      # 항목이 사라진 기록도 다시 만든다 — '판독 확인 필요' 가 남게
            why = pf.get(rid) or (p2.get(rid) or {}).get("pass2_failed") or "사유 기록 없음"
            keep.append(Uncertain(region_id=rid, context=f"2차 판독 실패({why[:60]}) — 이 영역은 1차 판독만으로 들어감, 원본 확인"))
    keep.extend(u for u in suspect_notices(rec) if u not in keep)       # 합의 의심(자형이 글자층 쪽)은 기록(rec['suspects'])에서 다시 만든다 — 항목이 사라진 기록도
    merged.uncertain.extend(u for u in keep if u not in merged.uncertain)
    if rec.get("adjudications"):
        mstats["adjudicated"] = apply_adjudications(merged, rec["adjudications"], stats=mstats)     # 3차 판별로 확정한 글자는 다시 계산해도 남긴다(자리를 못 찾으면 unmapped)
    merged, preserved = preserve_manual_regions(rec, previous_base, merged)
    if preserved:
        mstats["manual_preserved_regions"] = preserved
    rec["merged"] = merged.model_dump(); rec["merge_stats"] = mstats
    rec["textlayer_diff"] = compare_textlayer(merged, layer_plain, fold_zh=target_fold)
    if mode is not None:
        rec["mode"] = mode
    rec["verify"] = verify_page(merged)
    rec["remerged_at"] = time.strftime("%Y-%m-%d %H:%M:%S"); rec["version"] = __version__
    return rec


@_document_command
def cmd_remerge(args, work: Work | None = None, doc=None):
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work)
    work.ensure_source()
    resolve_mode(args, doc, work)                      # 가로쓰기 한문이면 간체·부호 차이를 접어 비교
    records = work.records(parse_pages(args.pages, len(doc)))
    if not records:
        log(f"오류: 판독 기록이 없습니다 — 결과 폴더 {work.dir} 의 readings/ 가 비어 있습니다. 기록이 있는 원본 PDF 를 고르십시오."); return 2
    for k, rec in enumerate(records, 1):
        n = rec["pdf_page"]
        progress("remerge", k - 1, len(records))
        if not rec.get("pass1"):
            log(f"  {n}쪽: 1차 판독 원본이 없어 건너뜀"); continue
        before = len(rec["merged"].get("uncertain", []))
        layer_d = _load_layer(work, doc, n)
        work.backup_record(n)
        rec = remerge_record(rec, layer_d.get("plain", ""), layer_d, mode=args.mode)
        work.save_record(n, rec)
        m = rec["merged"]; ms = rec["merge_stats"]
        if m["uncertain"] or any(i["level"] == "error" for i in rec["verify"]):
            work.set_status(n, "판독 확인 필요")
        else:
            with work.state_writer():
                st = work.load_state(); p = st["pages"].get(str(n))
                if p and "판독 확인 필요" in p["statuses"]:
                    p["statuses"].remove("판독 확인 필요"); work.save_state(st)
        log(f"  {n}쪽: 확인 필요 {before} → {len(m['uncertain'])}건 · 열 비교 {ms.get('columns_compared')}열 중 {ms.get('columns_differ')}열 불일치"
            + (f" · 1차에만 {ms.get('columns_only_pass1')}열, 2차에만 {ms.get('columns_only_pass2')}열" if ms.get('columns_only_pass1') or ms.get('columns_only_pass2') else "")
            + (f" · 3차 확정 위치 못 찾음 {ms['unmapped']}(표시 그대로)" if ms.get("unmapped") else ""))
    progress("remerge", len(records), len(records))
    log("remerge: 끝. 문서에 넣으려면 ④ 문서 만들기 또는 [HWPX 만들기]를 실행하십시오.")
    return 0


def orphan_message(b, horizontal: bool = False) -> str:
    """영역 밖 글줄 흔적을 사람이 읽는 말로. 좌표는 검수 화면이 상자를 그릴 때 다시 읽는다(가로 a~b%, 세로 c~d%)."""
    hx, hy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    hpos = "왼쪽" if hx < 0.33 else ("가운데" if hx < 0.67 else "오른쪽")
    vpos = "위" if hy < 0.33 else ("중간" if hy < 0.67 else "아래")
    edge = " 쪽 가장자리라 머리글·꼬리글·쪽번호일 가능성이 큼." if horizontal and (b[3] < 0.13 or b[1] > 0.9) else ""
    return (f"영역 밖 글줄 흔적 — 쪽 {hpos} {vpos}(가로 {b[0] * 100:.0f}~{b[2] * 100:.0f}%, 세로 {b[1] * 100:.0f}~{b[3] * 100:.0f}%)에 "
            f"모델이 어느 영역에도 넣지 않은 {'가로' if horizontal else '세로'} 글줄이 있음.{edge} 빠진 {'줄' if horizontal else '열'}·주석·쪽번호인지 원본 확인(검수 화면의 붉은 점선 상자)")


_EDGE_RE = __import__("re").compile(r"세로 (\d+)~(\d+)%")


def absorb_edge_lines(p1: PageReading, layer: dict | None) -> list[str]:
    """가로쓰기에서 쪽 가장자리의 '영역 밖 글줄'(머리글·꼬리글·쪽번호)을 글자층 글로 확인해 확인 항목 대신 쪽 표지(page_label·running_header)로 삼는다.
    책 전체를 돌릴 때 쪽마다 2건씩 쌓이던 잡음을 없앤다. 글자층에 그 자리 글이 없으면(선·그림) 항목은 그대로 둔다."""
    if not layer or not layer.get("horizontal_lines"):
        return []
    H = float(layer.get("page_height") or 0)
    if not H:
        return []
    notes = []; keep = []
    for u in p1.uncertain:
        ctx = u.context or ""
        m = _EDGE_RE.search(ctx)
        if not (ctx.startswith("영역 밖 글줄 흔적") and "가장자리" in ctx and m):
            keep.append(u); continue
        y0, y1 = int(m.group(1)) / 100 - 0.01, int(m.group(2)) / 100 + 0.01
        texts = [(l["bbox"][0], (l.get("text") or "").strip()) for l in layer["horizontal_lines"] if y0 <= (l["bbox"][1] + l["bbox"][3]) / 2 / H <= y1]
        text = " ".join(t for _, t in sorted(texts) if t)
        if not text or len(text) > 40:
            keep.append(u); continue
        digits = __import__("re").search(r"(?<!\d)\d{1,4}(?!\d)", text)
        if digits and not p1.print_page:
            p1.print_page = digits.group(0); p1.page_label = p1.page_label or text
        rest = __import__("re").sub(r"[-–—ー一·\s]*\d{1,4}[-–—ー一·\s]*", " ", text).strip() if digits else text
        if rest and not p1.running_header:
            p1.running_header = rest
        notes.append(f"쪽 가장자리 글줄을 머리글·쪽번호로 봄(글자층): 「{text}」")
    p1.uncertain = keep
    return notes


def cover_check(img: Image.Image, p1: PageReading, horizontal: bool = False) -> list[str]:
    """영역 밖에 남은 글 기둥(가로쓰기면 글줄)을 찾아 가까운 문자 영역의 좌표를 넓히거나(2차 조각에 포함되게), 붙일 곳이 없으면 확인 항목으로 남긴다.
    가로쓰기는 줄 단위로 찾아야 머리글 한 줄이 글자 수만큼의 항목으로 쪼개지지 않는다(실측: 머리글 하나가 확인 항목 20건)."""
    from .schema import bbox_frac as _bf, frac_bbox as _fb
    axis = "y" if horizontal else "x"
    all_fr = [_bf(r.bbox) for r in p1.regions]
    boxes = uncovered_ink_boxes(img, all_fr, axis=axis)
    if not boxes:
        return []
    # 도판이 아닌 모든 영역(본문·제목·소주·쪽번호…)에 붙일 수 있다. 제목 글자가 크면 모델 좌표 밖으로 획이 삐져나오기 쉽다.
    targets = [(r.id, _bf(r.bbox)) for r in p1.regions if r.kind not in IMAGE_KINDS]
    if horizontal:
        # 가로쓰기: 쪽 위·아래 가장자리의 줄(머리글·꼬리글·쪽번호)은 본문 영역에 붙이지 않는다 — 붙이면 2차 조각이 머리글을 본문 줄로 읽는다
        edge = [b for b in boxes if b[3] < 0.12 or b[1] > 0.9]
        grown, orphans = attach_uncovered([b for b in boxes if b not in edge], targets, max_gap=0.03, axis=axis)
        orphans = edge + orphans
    else:
        grown, orphans = attach_uncovered(boxes, targets, axis=axis)
    notes = []
    word = "글줄" if horizontal else "글 기둥"
    for r in p1.regions:
        if r.id in grown:
            r.bbox = _fb(grown[r.id])
            notes.append(f"{r.id}: 영역 밖 {word}을 포함하도록 좌표를 넓힘 → {r.bbox}")
    for b in orphans:
        p1.uncertain.append(Uncertain(region_id="", context=orphan_message(b, horizontal)))
        notes.append(f"영역 밖 {word} {'y' if horizontal else 'x'} {(b[1] if horizontal else b[0]):.2f}~{(b[3] if horizontal else b[2]):.2f} → 확인 항목으로 남김")
    return notes


def nfc_reading(pr: PageReading, *, text_policy: str = "legacy-nfc-v1") -> PageReading:
    """새 판독은 문자 코드를 보존하고, 과거 정책일 때만 당시 정규화를 재현한다.
    기본값은 이전 호출과의 호환용이며 read_one은 새 판독의 보존 정책을 명시한다."""
    from .merge import INVISIBLE, nfc_text
    from .text_policy import SOURCE_TEXT_POLICY, validate_text_policy
    if validate_text_policy(text_policy) == SOURCE_TEXT_POLICY:
        return pr                         # 새 원시 판독은 문자 코드·선택자·자모를 그대로 보관한다.
    f = lambda t: INVISIBLE.sub("", nfc_text(t or ""))
    for r in pr.regions:
        r.title_text = f(r.title_text); r.note = f(r.note)
        for p in r.paragraphs:
            for c in p.columns:
                c.text = f(c.text)
        for row in r.table_rows:
            row.cells = [f(x) for x in row.cells]
    for u in pr.uncertain:
        u.context = f(u.context)
    pr.page_label = f(pr.page_label); pr.running_header = f(pr.running_header)
    return pr


def _zoom(w: int, h: int, target_h: int = 1600, longest: int = 3000) -> float:
    """조각 확대 배율. 세로 target_h 안팎으로 키우되 긴 변이 longest 를 넘지 않게(모델은 3072px 안으로 줄이거나 토큰 예산이 고정이라 그 이상은 낭비)."""
    return max(1.0, min(4.0, target_h / max(1, h), longest / max(1, w, h)))


def _contained(part: str, whole: str) -> float:
    """part 의 글자 가운데 whole 에 순서대로 들어 있는 비율(0~1)."""
    if not part or not whole:
        return 0.0
    from difflib import SequenceMatcher
    sm = SequenceMatcher(None, part, whole, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks() if b.size >= 2) / len(part)      # 한 글자짜리 우연한 일치(之·故·阳…)는 세지 않는다


def _misassigned(rereads: dict[str, RegionReread], p1: PageReading) -> list[str]:
    """묶음 2차 응답 가운데 제 영역의 1차 글과는 거의 안 맞고 다른 영역의 1차 글과는 잘 맞는 것(모델이 조각 번호를 섞음)을 찾는다."""
    from .merge import _fold
    from .schema import region_text
    refs = {r.id: _fold(region_text(r)) for r in p1.regions if r.kind in TEXT_KINDS}
    bad = []
    for rid, rr in rereads.items():
        base = rid.split("#")[0]
        got = _fold("".join(c.text or "" for c in rr.columns))[:80]
        if len(got) < 6 or base not in refs:
            continue
        own = _contained(got, refs[base])
        if own >= 0.35:
            continue
        other = max((_contained(got, t) for k, t in refs.items() if k != base), default=0.0)
        if other >= 0.6:
            bad.append(rid)
    return bad


CHUNK_OWN = 0.35       # 조각 응답이 제 영역 1차 글과 이만큼은 맞아야 1차 안 위치를 잰다(_misassigned 와 같은 문턱). 겹친 두 응답의 글이 서로 닮았다고 볼 문턱도 이것
CHUNK_OVERLAP = 0.3    # 두 조각 응답이 1차의 같은 자리를 짧은 쪽 길이의 이만큼 넘게 겹쳐 가리키고 글도 닮으면 한 조각을 두 번 읽은 응답으로 본다
CHUNK_ORDER_NOTE = "1차 판독의 글 차례가 2차 조각(그림) 차례와 다름"   # 낱개로 읽은 조각끼리도 차례가 1차 글과 다를 때의 확인 항목 머리


def _flat(s: str) -> str:
    """조각 위치를 잴 때 쓰는 글: 표시는 알맹이로(〔a/b〕→a), 공백 없이, 부호·이체자 접기(글자 수는 접기 전과 같다)."""
    from .merge import _fold, strip_marks_for_compare
    return _fold(re.sub(r"\s+", "", strip_marks_for_compare(s or "")))


def _locate(part: str, whole: str) -> tuple[float, int]:
    """part 가 whole 안 어디에 있는지 — (들어 있는 비율(_contained 와 같은 셈), part 첫 글자가 놓일 whole 안 위치).
    위치는 두 글자 이상 맞는 묶음마다의 어긋남(whole 위치 − part 위치)을 글자 수로 무게 둔 가운데값 — 끝의 우연한 일치에 끌려가지 않는다."""
    from difflib import SequenceMatcher
    bl = [b for b in SequenceMatcher(None, part, whole, autojunk=False).get_matching_blocks() if b.size >= 2] if part and whole else []
    offs = sorted((b.b - b.a, b.size) for b in bl); tot = sum(k for _, k in offs); acc = 0
    for off, k in offs:
        acc += k
        if 2 * acc >= tot:
            return tot / len(part), off
    return 0.0, 0


def _chunk_check(ids: list[str], texts: dict[str, str], ref: str, trusted: set) -> tuple[list[str], str, list[str]]:
    """한 영역 조각 응답들을 1차 글(ref) 안 위치로 검사한다. 묶음 응답은 같은 영역 안에서 조각 번호를 바꾸거나 한 조각을 두 번 돌려줄 수 있는데,
    _misassigned 는 다른 영역의 글만 잡는다. texts: 응답이 있는 조각 → _flat 글. trusted: 낱개로 읽은 조각(제 그림의 답이 확실 — 다시 읽지 않는다).
    조각은 그림에서 차례대로 잘랐으니 차례를 1차 위치로 옮기지 않는다 — 1차의 열 차례가 틀렸을 수도 있어서, 갈린 조각은 낱개로 다시 읽어 가린다.
    돌려주는 것: (낱개로 다시 읽을 조각, 사유 겹침|순서|"", 걸린 조각). 다시 읽을 조각 없이 순서면 낱개로 읽은 조각끼리 차례가 1차와 다르다(1차 차례가 다름).
    1차 글은 기준으로만 쓰고 바꾸지 않는다."""
    loc: dict[str, tuple[int, int]] = {}; floor = 0
    for c in ids:
        t = texts.get(c, "")
        if len(t) >= 6:
            own, at = _locate(t, ref[floor:]); at += floor           # 앞 조각 뒤에서 먼저 찾는다 — 되풀이되는 글이 앞의 같은 글에 붙지 않게
            if own < CHUNK_OWN:
                own, at = _locate(t, ref)
            if own >= CHUNK_OWN:
                loc[c] = (at, at + len(t)); floor = max(0, at + 1)
    seq = [c for c in ids if c in loc]                        # 조각 번호 순
    if len(seq) < 2:
        return [], "", []
    dup: set[str] = set()
    for i, a in enumerate(seq):
        for b in seq[i + 1:]:
            (s1, e1), (s2, e2) = loc[a], loc[b]
            if (min(e1, e2) - max(s1, s2) > CHUNK_OVERLAP * min(e1 - s1, e2 - s2)
                    and max(_contained(texts[a], texts[b]), _contained(texts[b], texts[a])) >= CHUNK_OWN):   # 글도 닮아야 — 1차가 빠뜨린 글로 자리만 겹쳐 보이는 것은 아니다
                dup |= {a, b}
    if dup - trusted:                                          # 같은 자리를 두 조각이 — 어느 쪽이 맞는지 모르니 둘 다(낱개로 읽은 쪽은 빼고)
        return [c for c in seq if c in dup - trusted], "겹침", [c for c in seq if c in dup]
    odd = [c for i, c in enumerate(seq) if any(loc[a][0] > loc[c][0] for a in seq[:i]) or any(loc[c][0] > loc[b][0] for b in seq[i + 1:])]
    if not odd:
        return [], "", []
    return [c for c in odd if c not in trusted], "순서", odd     # 차례가 갈린 쌍은 두 조각 모두 — 묶음이 번호를 섞었는지 1차 차례가 다른지는 낱개 판독으로만 안다


def _batches(items: list, per: int) -> list[list]:
    """⌈n/per⌉ 묶음으로 거의 고르게 나눈다(9장·8장씩 → 5+4, 17장 → 6+6+5). 8장 묶음 뒤에 1장이 남는 식의 치우침을 없앤다."""
    n = len(items); per = max(1, int(per))
    if not n:
        return []
    k = -(-n // per); base, extra = divmod(n, k)
    out = []; i = 0
    for j in range(k):
        size = base + (1 if j < extra else 0)
        out.append(items[i:i + size]); i += size
    return out


def _reread_batch(reader2, batch: list, n: int, rereads: dict) -> None:
    """묶음 2차 호출. 일시 오류면 조각이 셋 이상일 때 두 반으로 한 번 더 묻고, 그래도 빠진 조각만 낱개 호출로 간다(8장 × 5번 재시도로 번지지 않게)."""
    try:
        rereads.update(reader2.reread_regions(batch, n)); return
    except Exception as e:
        if isinstance(e, ReaderError) and (e.fatal or e.kind == "infrastructure"):
            raise
        if len(batch) <= 2:
            log(f"    {n}쪽: 묶음 2차 판독 실패({str(e)[:60]}) → 영역별로 다시"); return
        log(f"    {n}쪽: 묶음 2차 판독 실패({str(e)[:60]}) → 반으로 나눠 다시")
    h = (len(batch) + 1) // 2
    for half in (batch[:h], batch[h:]):
        if len(half) < 2:
            continue                                                      # 한 장은 낱개 호출로
        try:
            rereads.update(reader2.reread_regions(half, n))
        except Exception as e:
            if isinstance(e, ReaderError) and (e.fatal or e.kind == "infrastructure"):
                raise
            log(f"    {n}쪽: 반 묶음({len(half)}장) 2차 판독 실패({str(e)[:60]}) → 빠진 영역은 낱개로")


def _second_pass(reader2, img, p1: PageReading, n: int, args, *, text_policy: str = "legacy-nfc-v1") -> tuple[dict[str, RegionReread], dict]:
    """문자 영역마다 확대 조각을 만들어 2차 독립 판독. 기본은 조각들을 한 호출에 묶어 보내고(빠르고 쌈), 빠진 영역은 낱개로 다시 묻는다.

    0.6.0: 조각당 글자 수를 줄여 글자당 픽셀을 늘린다.
    - 가로쓰기 모드: 좌우로만 넓히고 위·아래는 글줄 사이 공백에 맞춘다(이웃 줄을 끌어들여 '2차에만 있음' 잡음이 생기던 과확장 방지).
    - 글줄(세로쓰기면 열)이 --chunk-lines 보다 많으면 그만큼씩 나눠 보내고, 돌아온 열을 이어 붙여 영역 하나로 되돌린다.
    0.6.8: 이어 붙이기 전에 조각 응답을 1차 글 안 위치로 검사한다(_chunk_check — 겹쳤거나 차례가 갈린 묶음 응답은 낱개로 다시 읽어 가리고,
    낱개로 읽어도 차례가 다르면 1차 차례를 확인 항목으로). 조각은 늘 그림 차례대로 — 1차 위치로 옮기지 않는다."""
    from . import prompts
    from .merge import nfc_text
    from .text_policy import SOURCE_TEXT_POLICY, validate_text_policy
    preserve_source = validate_text_policy(text_policy) == SOURCE_TEXT_POLICY
    horizontal = prompts.MODE == "horizontal_zh"
    max_bands = max(0, int(getattr(args, "chunk_lines", 8) or 0))
    items: list[tuple[str, str, Image.Image]] = []
    meta: dict[str, dict] = {}
    chunks_of: dict[str, list[str]] = {}
    for reg in p1.regions:
        if reg.kind not in TEXT_KINDS:
            continue
        if horizontal:
            fit = expand_until_clean(img, bbox_frac(reg.bbox), pad=0.0, sides=("left", "right"))
            fr = snap_to_gaps(img, fit["bbox"], axis="y")
            crop = crop_frac(img, fr, pad=0.002); axis = "y"; reverse = False
        else:
            fit = expand_until_clean(img, bbox_frac(reg.bbox), pad=0.012)   # 가장자리 글자가 잘리지 않게 넓힌 뒤 자른다
            fr = fit["bbox"]
            crop = crop_frac(img, fr, pad=0.012); axis = "x"; reverse = True   # 세로쓰기: 오른쪽 열부터 묶는다
        bands = split_bands(crop, axis=axis, max_bands=max_bands, reverse=reverse) if max_bands else [(0, crop.height if axis == "y" else crop.width)]
        meta[reg.id] = {"crop_bbox": list(fr), "crop_steps": fit["steps"], "crop_touching": fit["touching"], "chunks": len(bands)}
        if len(bands) == 1:
            items.append((reg.id, reg.kind, upscale(crop, _zoom(crop.width, crop.height))))
            continue
        if reverse:
            bands = bands[::-1]                                       # 세로쓰기는 오른쪽 구간부터 읽기 순서
        ids = []
        for k, (a, b) in enumerate(bands, 1):
            sub = crop.crop((0, a, crop.width, b)) if axis == "y" else crop.crop((a, 0, b, crop.height))
            cid = f"{reg.id}#{k}"; ids.append(cid)
            items.append((cid, reg.kind, upscale(sub, _zoom(sub.width, sub.height))))
        chunks_of[reg.id] = ids
    rereads: dict[str, RegionReread] = {}
    if not items:
        return rereads, meta
    batched = args.second_mode == "batch" and len(items) > 1 and hasattr(reader2, "reread_regions")
    if batched:
        per = max(1, int(getattr(args, "batch_crops", 8) or 8))         # 한 호출에 조각 N장까지 — 많이 넣을수록 모델이 조각과 번호를 섞는다
        for batch in _batches(items, per):
            if len(batch) == 1:
                continue                                                  # 한 장짜리 묶음은 아래 낱개 호출로
            _reread_batch(reader2, batch, n, rereads)
        bad = _misassigned(rereads, p1)
        for rid in bad:
            rereads.pop(rid, None)
        if bad:
            log(f"    {n}쪽: 묶음 응답 {len(bad)}개({', '.join(bad[:5])})가 다른 영역의 글로 보여 낱개로 다시 읽음")
    single: set[str] = set()                                          # 낱개로 읽은 조각 — 제 그림의 답이 확실하다
    asked: set[str] = set()                                           # 낱개로 물은 조각 — 쪽마다 조각당 한 번까지

    def one(rid: str, kind: str, im) -> str:
        """낱개 2차 호출. 일시 오류면 그 사유를 돌려준다(기록은 부르는 쪽이 — failed)."""
        if CANCEL.is_set():
            raise ReaderError("중지 요청으로 2차 판독을 멈춥니다", kind="cancelled")
        asked.add(rid)
        try:
            rr = reader2.reread_region(im, kind, rid, n)
        except ReaderError as e:
            if e.fatal or e.kind == "infrastructure":
                raise
            return str(e)[:80] or type(e).__name__
        if rr.columns and any(c.text.strip() for c in rr.columns):
            rereads[rid] = rr; single.add(rid)
            return ""
        if getattr(reader2, "allow_empty_reread", False):
            return ""                         # 모의 판독의 생략은 일치한 2차 증거로 저장하지 않는다
        return "빈 2차 판독 응답 — 문자 영역을 확인하지 못함"

    def failed(rid: str, why: str) -> None:
        # 조각 하나의 일시 오류로 쪽 전체(1차 pro 결과까지)를 버리지 않는다 — 그 영역만 2차 없이 두고 기록에 남긴다
        meta.setdefault(rid.split("#")[0], {})["pass2_failed"] = why
        log(f"    {n}쪽: {rid} 2차 판독 실패({why[:60]}) → 이 영역은 1차만으로")

    for rid, kind, im in items:
        if rid in rereads and any(c.text.strip() for c in rereads[rid].columns):
            continue
        rereads.pop(rid, None)                 # 빈 묶음 응답은 낱개로 한 번 더 확인한다
        if err := one(rid, kind, im):
            failed(rid, err)
    odd_of: dict[str, list[str]] = {}
    if chunks_of:
        # 묶음 응답은 같은 영역 안에서 조각 번호를 바꾸거나 한 조각을 두 번 돌려줄 수 있다 — 이어 붙이기 전에 1차 글 안 위치로 검사한다.
        # 조각은 그림 차례 그대로 둔다(1차 위치 순으로 옮기면 1차의 열 차례 오류가 2차에 옮아 가려진다). 겹쳐 읽었거나 차례가 1차 글과 갈린 조각은
        # 낱개로 다시 읽어 가리고(조각마다 한 번까지), 낱개로 읽어도 차례가 다르면 1차 차례를 확인 항목으로 남긴다. 1차 글은 바꾸지 않는다.
        from .schema import region_text
        refs = {r.id: _flat(region_text(r)) for r in p1.regions if r.id in chunks_of}
        by_id = {rid: (kind, im) for rid, kind, im in items}
        flat = lambda ids: {c: _flat("".join(x.text or "" for x in sorted(rereads[c].columns, key=lambda x: x.col_from_right)))
                            for c in ids if c in rereads and rereads[c].columns}
        held: dict[str, tuple[RegionReread, str]] = {}               # 낱개 재판독이 실패한(빈 응답 포함) 조각의 묶음 응답 — 끝에 다시 검사해 통과하면 쓴다
        by_order: dict[str, list[str]] = {}                           # 차례 때문에 낱개로 다시 물은 조각
        for _ in range(len(items) + 1):
            redo: list[str] = []
            for base, ids in chunks_of.items():
                again, why, _ = _chunk_check(ids, flat(ids), refs.get(base, ""), single)
                again = [c for c in again if c not in asked]
                if again:
                    nums = "·".join(c.rsplit("#", 1)[-1] for c in again)
                    meta[base].setdefault("chunk_fix", []).append(f"{why} {nums} 낱개로")
                    log(f"    {n}쪽: {base} 조각 {nums} " + ("응답이 1차의 같은 자리를 겹쳐 읽음 → 낱개로 다시 읽음" if why == "겹침" else "응답 차례가 1차 글과 다름 → 낱개로 다시 읽어 가림"))
                    redo += again
                    if why == "순서":
                        by_order.setdefault(base, []).extend(again)
            if not redo:
                break
            for cid in redo:
                prev = rereads.pop(cid); err = one(cid, *by_id[cid])
                if cid not in single:
                    held[cid] = (prev, err)                          # 갈아 넣을 낱개 응답이 없다 — 묶음 응답을 바로 버리지 않는다
        for base, ids in chunks_of.items():
            back = [c for c in ids if c in held]
            while True:                                               # 되살린 묶음 응답이 다시 걸리면 버린다(짝의 낱개 판독으로 겹침이 풀린 것만 남는다)
                rereads.update({c: held[c][0] for c in back})
                again, why, odd = _chunk_check(ids, flat(ids), refs.get(base, ""), single)
                bad = [c for c in back if c in again]
                if not bad:
                    break
                for c in bad:
                    rereads.pop(c); back.remove(c)
            for c in (c for c in ids if c in held):
                if c in back:
                    log(f"    {n}쪽: {c} 낱개 2차 판독 실패({held[c][1][:60] or '빈 응답'}) → 다시 검사한 묶음 응답을 그대로 씀")
                elif held[c][1]:
                    failed(c, held[c][1])
            if why == "순서" and not again:                          # 낱개로 읽은 조각끼리도 차례가 1차 글과 다르다 — 묶음 탓이 아니라 1차의 차례가 원본과 다를 수 있다
                odd_of[base] = odd; nums = "·".join(c.rsplit("#", 1)[-1] for c in odd)
                meta[base].setdefault("chunk_fix", []).append(f"1차 차례 다름 {nums}")
                log(f"    {n}쪽: {base} 조각 {nums} 낱개로 읽어도 차례가 1차 글과 다름 → 1차 판독의 글 차례를 의심(조각은 그림 차례대로 비교, 확인 목록에)")
            elif base in by_order and all(c in single for c in by_order[base]):
                log(f"    {n}쪽: {base} 조각 차례 — 낱개 판독은 1차 글 차례와 맞음(묶음 응답이 조각을 섞었음)")
    # 조각으로 나눠 읽은 영역은 열을 순서대로 이어 붙여 영역 하나로 되돌린다(열 번호는 1부터 다시)
    for base, ids in chunks_of.items():
        cols: list = []; unc: list = []; got = 0; span: dict[str, str] = {}
        for cid in ids:
            rr = rereads.pop(cid, None)
            if not rr or not rr.columns:
                continue
            got += 1; k0 = len(cols) + 1
            for c in sorted(rr.columns, key=lambda c: c.col_from_right):
                c.col_from_right = len(cols) + 1; cols.append(c)
            for u in rr.uncertain:
                u.region_id = base; unc.append(u)
            span[cid] = f"{k0}~{len(cols)}" if len(cols) > k0 else str(k0)
        if base in odd_of:                                            # 2차 판독 기록(pass2)에 남아 [비교 다시 계산] 뒤에도 확인 목록에 있다
            odd = odd_of[base]
            unc.append(Uncertain(region_id=base, context=f"{CHUNK_ORDER_NOTE}(조각 {'·'.join(c.rsplit('#', 1)[-1] for c in odd)} = 2차 "
                                 f"{'·'.join(span[c] for c in odd if c in span)}{'줄' if horizontal else '열'}) — 본문은 1차 차례대로 들어감, 원본에서 차례 확인"))
        if cols:
            rereads[base] = RegionReread(columns=cols, uncertain=unc)
        meta[base]["chunks_read"] = got
    for rr in rereads.values():
        for c in rr.columns:
            if not preserve_source:
                c.text = nfc_text(c.text or "")        # 과거 부분 기록은 당시 문자 정책으로 이어 읽는다.
    return rereads, meta


def page_upscale(reader, factor: float, size: tuple[int, int]) -> float:
    """쪽 전체를 모델에 보낼 때의 확대 배율. Gemini 3 계열은 이미지 토큰 예산이 media_resolution 으로 고정이라 확대해도 얻는 것 없이
    CPU·전송만 든다 → 1. 2.5 세대·mock 은 그대로(긴 변이 4200px 을 넘지 않을 때만)."""
    if re.search(r"gemini-[3-9]", getattr(reader, "model", "") or ""):
        return 1.0
    return float(factor) if max(size) * factor <= 4200 else 1.0


def partial_path(work: Work, n: int) -> Path:
    """2차 판독 도중 실패한 쪽의 1차 결과를 두는 곳(readings/ 바로 아래가 아니라 기록으로 세지 않는다)."""
    return work.readings_dir / "partial" / f"p{n:03d}.json"


PASS1_CFG0 = ["auto", "auto", None]   # 1차 설정을 적지 않은 기록·부분 기록(0.6.8 시험판)은 기본 설정으로 읽은 것으로 본다


def _load_manual_corrections(args):
    """명령 시작 때 책별 사례를 한 번 읽는다. 판독기·공통 지침에는 상태를 넣지 않는다."""
    target = getattr(args, "manual_corrections", None)
    if not target and getattr(args, "hwpx", None):
        from .collate.run import corrected_path
        target = getattr(args, "out", None) or corrected_path(args.hwpx)
    if not target:
        return None
    from .correction_memory import load_correction_memory
    memory = load_correction_memory(Path(target), Path(args.pdf))
    if memory.warning:
        log(f"주의: 사람 수정 사례 — {memory.warning}")
    if memory.count and memory.prompt:
        log(f"사람 수정 사례 {memory.count}개를 새 1차 판독에 참고합니다. 원본 이미지가 우선이며 2·3차는 독립 판독합니다.")
        log("  기존 판독 기록은 바꾸지 않습니다. 완료 쪽에 새 사례를 쓰려면 '기록 있는 쪽도 다시 판독' 또는 --force를 선택하십시오.")
    return memory


def _manual_correction_provenance(args) -> dict:
    memory = getattr(args, "_correction_memory", None)
    if not memory or not memory.count or not memory.prompt:
        return {}
    return {"digest": memory.digest, "count": memory.count, "path": str(memory.path)}


def _pass1_cfg(args) -> list:
    """1차(쪽 전체) 판독 설정 [생각 수준, 쪽 해상도, 생각 예산(auto 일 때)] — 요청한 값(모델이 거부해 판독기가 실행 중에 끈 것과 상관없이).
    다시 쓸 1차가 지금 설정으로 읽은 것인지 가르고, 기록·부분 기록에 남겨 측정(eval)이 설정이 다른 판독을 섞지 않게 한다."""
    think = getattr(args, "page_thinking", "auto") or "auto"
    cfg = [think, getattr(args, "page_media_resolution", "auto") or "auto", getattr(args, "thinking_budget", None) if think == "auto" else None]
    memory = _manual_correction_provenance(args)
    if memory:
        cfg.append({"manual_corrections": memory["digest"]})
    return cfg


def _same_pass1(d: dict, reader, args) -> bool:
    """기록·부분 기록 d 의 1차가 지금과 같은 모델·읽기 방향·1차 설정(_pass1_cfg)으로 읽은 것인지."""
    return ((d.get("model"), d.get("mode")) == (getattr(reader, "model", ""), getattr(args, "mode", ""))
            and list(d.get("pass1_cfg") or PASS1_CFG0) == _pass1_cfg(args))


def _record_provider(d: dict) -> str:
    """옛 부분 기록에는 reader 필드가 없으므로 모델 이름으로 제공사를 복원한다."""
    if d.get("reader"):
        return d["reader"]
    model = d.get("model", "")
    return "gemini" if model.startswith("gemini") else ("anthropic" if model.startswith("claude") else ("openai" if model.startswith(("gpt", "o1", "o3", "o4")) else ""))


def _pass1_without_memory(cfg: list) -> list:
    """Ignore only the known memory extension; unknown future settings still differ."""
    if (len(cfg) > 3 and isinstance(cfg[3], dict) and set(cfg[3]) == {"manual_corrections"}
            and isinstance(cfg[3]["manual_corrections"], str) and cfg[3]["manual_corrections"]):
        return cfg[:3] + cfg[4:]
    return cfg


def _can_resume_pass1(d: dict, reader, args) -> bool:
    """사례가 바뀌어도 이미 산 1차는 원래 출처로 이어 쓴다. --force는 정확한 설정으로 구분한다."""
    if ((d.get("model"), d.get("mode")) == (getattr(reader, "model", ""), getattr(args, "mode", ""))
            and _pass1_without_memory(list(d.get("pass1_cfg") or PASS1_CFG0)) ==
            _pass1_without_memory(_pass1_cfg(args))):
        return True
    previous = _record_provider(d)
    return (previous in PROVIDERS and previous != getattr(reader, "name", "") and previous != "mock"
            and getattr(reader, "name", "") != "mock" and d.get("mode") == getattr(args, "mode", ""))


def _pass1_origin(d: dict) -> dict:
    return (d.get("provenance") or {}).get("pass1") or {"provider": _record_provider(d), "model": d.get("model", ""),
                                                       "config": list(d.get("pass1_cfg") or PASS1_CFG0)}


def _p2_failed_ids(rec: dict) -> list[str]:
    """2차가 덜 된 영역 id: pass2_failed([id] 또는 {id: 사유})와 조각 일부만 읽힌 영역(pass2[id]['pass2_failed'])."""
    return list(dict.fromkeys([*(rec.get("pass2_failed") or []), *(k for k, v in (rec.get("pass2") or {}).items() if isinstance(v, dict) and v.get("pass2_failed"))]))


def _reusable_pass1(work: Work, n: int, reader, args, old: dict | None = None) -> dict | None:
    """다시 사지 않아도 되는 1차 판독(부분 기록 모양의 사전) 또는 None. 모델·읽기 방향·1차 설정이 같을 때만(_same_pass1).
    ① readings/partial/ — 2차 도중 실패한 쪽(같은 판일 때만). ② 2차가 일부 영역에서 실패한 채 저장된 기록 old(pass2_failed·pass1_raw)
    — 판이 달라도 쓰고, 'record' 에 그 기록을 실어 read_one 이 덜 된 영역의 2차만 다시 묻게 한다. ①이 ②를 다시 묻다 남은 것이면(같은 1차)
    ②로 하되 사용량은 ①의 것(②의 사용량에 실패한 시도까지 더한 것). --force 는 기록 있는 쪽을 처음부터 다시 읽으라는 뜻이라 ②는 쓰지 않는다."""
    pp = partial_path(work, n); part = None
    if pp.exists():
        try:
            part = json.loads(pp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            part = None
        if not (part and _can_resume_pass1(part, reader, args) and part.get("pass1")):
            part = None
        if part:
            try:
                PageReading.model_validate(part["pass1"])
            except ValueError:
                part = None
    if getattr(args, "force", False):
        return part if part and _same_pass1(part, reader, args) else None
    old = old if old is not None else work.load_record(n)
    if old and old.get("pass2_failed") and old.get("pass1_raw") and _can_resume_pass1(old, reader, args) and (part is None or part["pass1"] == old["pass1_raw"]):
        from .text_policy import record_text_policy
        return {"pass1": old["pass1_raw"], "text_policy": record_text_policy(old), "reader": _record_provider(old), "model": old.get("model", ""),
                "pass1_cfg": old.get("pass1_cfg") or PASS1_CFG0, "provenance": old.get("provenance") or {},
                "image_source": old.get("image_source"), "upscale": old.get("upscale"),
                "usage": (part or old).get("usage") or {}, "saved_at": old.get("read_at", ""), "record": old}   # 그 기록의 사용량(1차·실패한 2차·3차)은 새 기록이 이어받는다
    return part


def _keep_finished(old: dict, merged: PageReading, p1: PageReading, redo: set) -> tuple[PageReading, list[str]]:
    """덜 된 영역(redo)의 2차만 다시 물은 쪽의 merged: 이전 기록의 merged(손 고침·3차 확정·합의 의심 항목 포함)에서 다시 물은 영역만 새 비교로 바꾼다.
    돌려주는 값은 (merged, 새 비교 대신 기존 교정을 보존한 영역 id). 구조가 달라 안전하게 대응하지 못하면 이전 교정문 전체를 유지한다."""
    from .adjudicate import apply_adjudications, suspect_notices
    om = PageReading.model_validate(old["merged"]); adj = old.get("adjudications") or []
    from .text_policy import record_fold_zh, record_text_policy
    from .record_preservation import preserve_manual_regions
    base, _ = merge_passes(PageReading.model_validate(old.get("pass1") or p1.model_dump()),
                          {k: RegionReread.model_validate(v) for k, v in (old.get("pass2") or {}).items()},
                          text_policy=record_text_policy(old), fold_zh=record_fold_zh(old))
    fill_page_marks(base)
    apply_adjudications(base, adj)
    ids = [r.id for r in om.regions]
    if ids != [r.id for r in merged.regions] or ids != [r.id for r in base.regions]:
        apply_adjudications(merged, adj)
        merged.uncertain.extend(u for u in suspect_notices(old) if u not in merged.uncertain)
        return preserve_manual_regions(old, base, merged)
    om.regions = [nr if nr.id in redo else r for r, nr in zip(om.regions, merged.regions)]
    om.uncertain = [u for u in om.uncertain if u.region_id not in redo] + [u for u in merged.uncertain if u.region_id in redo]
    apply_adjudications(om, [a for a in adj if a.get("region_id") in redo])      # 다시 물은 영역에 같은 〔a/b〕 가 다시 나왔으면 이전 3차 확정을 그대로
    result, preserved = preserve_manual_regions(old, base, om)
    # 완료 영역은 처음부터 이전 글을 사용하므로 새 비교를 보류했다는 경고에 넣지 않는다.
    return result, [rid for rid in preserved if rid in redo or not rid]


def _usage_add(usage: dict, extra: dict) -> None:
    for k, v in (extra or {}).items():
        if k == "by_model":
            bm = usage.setdefault("by_model", {})
            for m, u in (v or {}).items():
                old = bm.get(m) or {}
                bm[m] = {kk: old.get(kk, 0) + u.get(kk, 0) for kk in set(old) | set(u)}
        elif isinstance(v, (int, float)):
            usage[k] = usage.get(k, 0) + v


def _take_usage(reader, reader2) -> dict:
    """이 쪽에서 쓴 호출·토큰(판독기마다 usage_end)을 합치고 모델별(by_model)로도 나눠 둔다 — 비용 어림에서 모델마다 제 단가로 계산.
    부분 기록에 남길 때도 같은 모양이어야 재사용한 쪽의 1차(pro) 토큰이 모델별 값에서 빠지지 않는다."""
    usage: dict = {}
    for r in {id(reader): reader, id(reader2): reader2}.values():
        if hasattr(r, "usage_end"):
            u = r.usage_end()
            _usage_add(usage, u)
            if u.get("calls"):
                _usage_add(usage, {"by_model": {getattr(r, "model", "?"): u}})      # 1차·2차가 같은 모델 이름이면 더한다(덮지 않음)
    return usage


def read_one(work: Work, doc, reader, reader2, n: int, args) -> dict:
    # 초 단위 경과 시간: 최종 기록 저장 직전까지(저장·상태 파일 쓰기는 제외). 벽시계 변경에도 흔들리지 않는다.
    t0 = time.perf_counter()
    timings = {k: 0.0 for k in ("image_load", "layer_load", "pass1", "layout", "pass2", "postprocess", "total")}
    total = len(doc)
    img, src = _load_page_image(work, doc, n, args.dpi)
    timings["image_load"] = time.perf_counter() - t0
    up = page_upscale(reader, args.upscale, img.size)
    for r in {id(reader): reader, id(reader2): reader2}.values():
        if hasattr(r, "usage_begin"): r.usage_begin()
    stage_start = time.perf_counter()
    layer = _load_layer(work, doc, n)                       # 1차 호출 전에 — 깨진 글자층 파일 때문에 산 1차를 버리지 않게
    timings["layer_load"] = time.perf_counter() - stage_start
    # 이전 실행이 2차 도중(또는 일부 영역에서) 실패해 남긴 1차 결과는 다시 사지 않는다(1차 pro 호출이 쪽 비용의 대부분)
    old = None if getattr(args, "force", False) else work.load_record(n)       # 덮어쓸 기록(2차가 덜 된 채 저장된 쪽) — 바꾸기 전에 prev/ 에 남긴다
    pp = partial_path(work, n); partial = _reusable_pass1(work, n, reader, args, old)
    from .text_policy import SOURCE_TEXT_POLICY, record_text_policy
    text_policy = record_text_policy(partial) if partial else SOURCE_TEXT_POLICY
    origin = _pass1_origin(partial) if partial else {"provider": reader.name, "model": getattr(reader, "model", ""), "config": _pass1_cfg(args)}
    if not partial:
        memory_used = _manual_correction_provenance(args)
        if memory_used:
            origin["manual_corrections"] = memory_used
    keep = None if args.no_second_pass else (partial or {}).get("record")      # ② 그 기록의 1차: 2차가 된 영역은 그 기록의 2차·글을 그대로, 덜 된 영역만 다시 묻는다
    redo = set(_p2_failed_ids(keep)) if keep else set()
    if partial:
        p1 = PageReading.model_validate(partial["pass1"]); src = partial.get("image_source") or src; up = partial.get("upscale") or up
        log(f"  {n}쪽: 이전 실행의 1차 판독을 재사용(2차만 다시)")
        if ((origin.get("manual_corrections") or {}).get("digest", "") !=
                _manual_correction_provenance(args).get("digest", "")):
            log(f"  {n}쪽: 사람 수정 사례가 달라졌지만 이미 읽은 1차는 보존합니다. 새 사례는 이 쪽의 기존 1차에 적용하지 않았습니다.")
    else:
        stage_start = time.perf_counter()
        model_img = upscale(img, up) if up != 1 else img
        memory = getattr(args, "_correction_memory", None)
        extra = memory.prompt if memory and memory.count and memory.prompt else ""
        # The hint is request-local: shared reader/system caches and independent
        # second/third passes never receive corrected text.
        p1 = nfc_reading(reader.read_page(model_img, Path(args.pdf).name, n, total, extra=extra)
                         if extra else reader.read_page(model_img, Path(args.pdf).name, n, total), text_policy=text_policy)
        timings["pass1"] = time.perf_counter() - stage_start
    stage_start = time.perf_counter()
    p1_raw = p1.model_dump()                                  # 좌표 보정·덮개 검사 전의 모델 답 — 부분 기록은 이것을 남긴다(재사용 때 보정을 다시 하므로 중복되지 않게)
    from . import prompts
    horizontal = prompts.MODE == "horizontal_zh"
    # 모델의 영역 좌표가 아래로 갈수록 밀리는 일이 있어(실측 최대 7.8%) 글자층 줄·먹 띠에 맞춘 뒤에 조각을 자른다
    bbox_fix = refit_regions(img, p1, horizontal, layer)
    coverage_notes = ([refit_describe(bbox_fix)] if bbox_fix["fixed"] else []) + cover_check(img, p1, horizontal)
    if horizontal:
        coverage_notes += absorb_edge_lines(p1, layer)
    timings["layout"] = time.perf_counter() - stage_start
    rereads: dict[str, RegionReread] = {}
    meta: dict[str, dict] = {}
    if not args.no_second_pass:
        stage_start = time.perf_counter()
        try:
            sub = p1.model_copy(update={"regions": [r for r in p1.regions if r.id in redo]}) if keep else p1
            rereads, meta = _second_pass(reader2, img, sub, n, args, text_policy=text_policy)
            texts = [r.id for r in p1.regions if r.kind in TEXT_KINDS]
            bad = [rid for rid in texts if meta.get(rid, {}).get("pass2_failed") and rid not in rereads]
            if texts and len(bad) == len(texts):           # 문자 영역 모두 2차 실패(서버 오류 등) — 1차만인 쪽을 '완료'로 저장하지 않고 실패로 센다(1차는 아래에서 partial/ 에)
                raise ReaderError(f"2차 판독이 문자 영역 {len(texts)}개 모두에서 실패 — {meta[bad[0]]['pass2_failed'][:80]}", fatal=False)
        except Exception as e:
            timings["pass2"] = time.perf_counter() - stage_start
            stage_start = time.perf_counter()
            # 2차에서 빠져나온 오류(치명 포함): 이미 산 1차 결과를 부분 기록으로 남겨 다음 실행이 2차만 다시 하게
            usage0 = _take_usage(reader, reader2)
            if partial:
                _usage_add(usage0, partial.get("usage") or {})
            pp.parent.mkdir(exist_ok=True)
            timings["postprocess"] = time.perf_counter() - stage_start
            timings["total"] = time.perf_counter() - t0
            write_atomic(pp, json.dumps({"file": Path(args.pdf).name, "pdf_page": n, "reader": origin["provider"], "model": origin["model"], "version": __version__,
                                         "mode": getattr(args, "mode", ""), "text_policy": text_policy, "pass1_cfg": origin["config"], "provenance": {"pass1": origin},
                                         "image_source": src, "upscale": up, "pass1": p1_raw, "bbox_fix": bbox_fix,
                                         "coverage_notes": coverage_notes, "usage": usage0, "timings": timings, "pass1_reused": bool(partial), "error": f"{type(e).__name__}: {str(e)[:200]}",
                                         "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1))
            log(f"  {n}쪽: 2차 판독 중 오류 — 1차 결과는 readings/partial/ 에 남겨 다음 실행에서 재사용합니다")
            raise
        timings["pass2"] = time.perf_counter() - stage_start
    stage_start = time.perf_counter()
    kept2 = {k: v for k, v in ((keep or {}).get("pass2") or {}).items() if k not in redo}       # 다시 묻지 않은 영역의 이전 2차(조각 정보 포함 그대로)
    for k, v in kept2.items():
        rereads.setdefault(k, RegionReread.model_validate(v))
    merged, mstats = merge_passes(p1, rereads, text_policy=text_policy)
    fill_page_marks(merged)
    for rid, m in meta.items():
        if m.get("pass2_failed"):
            merged.uncertain.append(Uncertain(region_id=rid, context=f"2차 판독 실패({m['pass2_failed'][:60]}) — 이 영역은 1차 판독만으로 들어감, 원본 확인"))
    for f in ("page_label", "print_page", "running_header"):                 # 가장자리 글줄에서 얻은 쪽 표지를 넘긴다
        if not getattr(merged, f) and getattr(p1, f):
            setattr(merged, f, getattr(p1, f))
    # 도판 교차 확인(자동 감지)
    cv = detect_figures(img)
    model_figs = [bbox_frac(r.bbox) for r in merged.regions if r.kind in IMAGE_KINDS]
    for f in cv:
        if not any(overlap_ratio(f, m) > 0.5 for m in model_figs):
            merged.uncertain.append(Uncertain(region_id="", context=f"자동 감지한 큰 도형 {tuple(round(v, 2) for v in f)} 가 도판 영역으로 분류되지 않음 — 영역 분류 확인"))
    # 인쇄 쪽수 일관성(추정으로 확정하지 않고 어긋남만 표시)
    if args.print_offset is not None and merged.print_page.isdigit() and int(merged.print_page) != n + args.print_offset:
        merged.uncertain.append(Uncertain(region_id="", context=f"인쇄 쪽수 판독값 {merged.print_page} 이 PDF 쪽수+{args.print_offset}={n + args.print_offset} 과 다름 — 원본 확인"))
    changed: list[str] = []
    if keep:                                                  # 이전 기록의 글(손 고침·3차 확정)은 다시 묻지 않은 영역에 그대로
        merged, changed = _keep_finished(keep, merged, p1, redo)
    # 기존 텍스트 레이어 대조
    tdiff = compare_textlayer(merged, layer.get("plain", ""))
    issues = verify_page(merged)
    usage = _take_usage(reader, reader2)
    if partial:
        _usage_add(usage, partial.get("usage") or {})          # 이전 실행에서 산 1차 호출도 이 쪽의 비용이다
    failed2 = [rid for rid, m in meta.items() if m.get("pass2_failed")]
    pass2 = {}
    for k, v in rereads.items():
        if k in kept2:
            pass2[k] = kept2[k]; continue
        d = v.model_dump(); d.update(meta.get(k, {})); d["provider"] = reader2.name; d["model"] = getattr(reader2, "model", ""); pass2[k] = d
    rec = {"file": Path(args.pdf).name, "pdf_page": n, "reader": origin["provider"], "model": origin["model"], "version": __version__, "mode": getattr(args, "mode", ""), "text_policy": text_policy,
           "pass1_cfg": origin["config"], "active_reader": reader.name, "active_model": getattr(reader, "model", ""),
           "provenance": {"pass1": origin, "pass2": {k: {"provider": v.get("provider", _record_provider(keep or {})),
                         "model": v.get("model", (keep or {}).get("second_model") or (keep or {}).get("model", ""))} for k, v in pass2.items()}},
           "second_reader": reader2.name, "second_model": getattr(reader2, "model", "") if reader2 is not reader or partial else "",
           "image_source": src, "upscale": up, "read_at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": 0.0,
           "timings": timings, "pass1_reused": bool(partial),
           "usage": usage, "coverage_notes": coverage_notes, "bbox_fix": bbox_fix,
           "pass1": p1.model_dump(), "pass2": pass2,
           "merged": merged.model_dump(), "merge_stats": mstats, "textlayer_diff": tdiff, "verify": issues, "crops": {}}
    if partial:
        rec["pass1_reused_from"] = partial.get("saved_at", "")
    if keep:                                          # 3차 판별·합의 의심 기록은 그 글(이전 merged)과 함께 이어받는다 — 다시 묻지 않게
        for k in ("adjudications", "adjudicate_stats", "suspects", "suspect_stats"):
            if keep.get(k) is not None:
                rec[k] = keep[k]
    if failed2:                                       # 2차가 일부 영역에서 실패 — 쪽은 1차로 살리되 끝나지 않은 쪽으로 세고, 다음 실행은 이 1차로 2차만 다시 묻는다
        rec["pass2_failed"] = failed2; rec["pass1_raw"] = p1_raw
    if old is not None:                               # 덮어쓰기 전에 prev/ 에 — 손으로 고친 merged 를 되찾을 수 있게
        bk = work.backup_record(n)
        try:
            where = bk.relative_to(work.dir).as_posix() if bk else "readings/prev/(같은 사본이 이미 있음)"
        except ValueError:
            where = str(bk)
        if keep:
            log(f"  {n}쪽: 2차가 덜 된 영역 {', '.join(sorted(redo))} 만 다시 물음 — 다른 영역의 글(손 고침·3차 확정)은 이전 기록 그대로")
            if changed:
                log(f"주의: {n}쪽 영역 {', '.join(rid or '쪽 정보' for rid in changed)} 의 기존 교정은 새 비교로 덮지 않고 보존했습니다 — 이전 기록은 {where}")
        else:
            log(f"주의: {n}쪽의 이전 기록을 1차부터 새로 읽은 기록으로 바꿨습니다(손 고침·3차 확정은 이어지지 않음) — 이전 기록은 {where}")
    timings["postprocess"] = time.perf_counter() - stage_start
    timings["total"] = time.perf_counter() - t0
    rec["seconds"] = round(timings["total"], 1)
    work.save_record(n, rec)
    if pp.exists():                                   # 새 기록이 부분 기록을 대신한다(2차 일부 실패면 1차는 기록의 pass1_raw 에)
        try: pp.unlink()
        except OSError: pass
    flags = ["영역 분류 완료", "1차 OCR 완료"]
    if rereads and not failed2:
        flags.append("2차 독립 판독 비교 완료")
    if merged.uncertain or any(i["level"] == "error" for i in issues):
        flags.append("판독 확인 필요")
    work.set_statuses(n, flags, remove=["2차 독립 판독 비교 완료"] if failed2 else None)
    return rec


@_document_command
def cmd_read(args, work: Work | None = None, doc=None, checkpoint_fn=None):
    """쪽을 여러 개 동시에 판독한다(--workers). 치명 오류(키·권한·모델·한도 0)는 전체를 멈추고, 일시 오류는 그 쪽만 건너뛴다.
    checkpoint_fn 이 있으면 --checkpoint 쪽마다, 그리고 멈출 때 호출해 중간 HWPX 를 남긴다."""
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work)
    work.ensure_source(getattr(args, "dpi", 300))
    args = argparse.Namespace(**vars(args))
    if not hasattr(args, "_correction_memory"):
        try:
            args._correction_memory = _load_manual_corrections(args)
        except (OSError, ValueError) as exc:
            log(f"오류: 사람 수정 기록을 확인하지 못했습니다. 기록과 교정본을 확인한 뒤 다시 실행하십시오 — {exc}")
            return 1
    pages = parse_pages(args.pages, len(doc))
    existing = {n: work.load_record(n) for n in pages}
    if not args.force and all(existing[n] is not None and
                              (args.no_second_pass or not existing[n].get("pass2_failed")) for n in pages):
        log(f"read: {len(pages)}쪽은 이미 판독되어 모델 호출 없이 건너뜁니다.")
        for n in pages:
            page_event(n, "record")
        progress("read", len(pages), len(pages))
        return 130 if CANCEL.is_set() else 0
    try:
        reader = make_reader(args, doc, work)
        reader2 = reader
        if args.reader != "mock" and not args.no_second_pass:
            from .reader_gemini import list_models, pick_second_model
            want = (args.second_model or "").strip()
            if want.lower() == "auto":
                try:
                    want = pick_second_model(list_models(reader.key, reader.vertexai), reader.model) if args.reader == "gemini" else reader.model
                    log(f"  2차 판독 모델 자동 선택: {want}" + ("" if want != reader.model else " (1차와 같은 모델)"))
                except Exception as e:
                    want = ""; log(f"  2차 모델 자동 선택 실패({str(e)[:60]}) → 1차와 같은 모델")
            think2 = "low" if args.second_thinking == "low" else None
            mres = getattr(args, "media_resolution", "auto") or "auto"
            mres = "high" if mres == "auto" else (None if mres == "default" else mres)      # auto = 2차 조각은 high(글자당 토큰을 늘린다)
            if (want and want != reader.model) or think2 or mres or getattr(reader, "thinking", None) or getattr(reader, "media_resolution", None):     # 1차 생각·해상도 설정이 2차로 새지 않게
                reader2 = create_reader(args.reader, model=want or reader.model, thinking_budget=args.thinking_budget, use_cache=not args.no_cache, thinking=think2, media_resolution=mres)
    except Exception as e:
        log(f"오류: {e}"); return 1
    todo: list[int] = []; redo2: list[int] = []; redo1: list[int] = []
    for n in pages:
        if args.force:
            work.backup_record(n)                                       # '기록 있는 쪽도 다시 판독' — 덮어쓰기 전 readings/prev/ 에 사본(손으로 고친 merged 보존)
        old = None if args.force else work.load_record(n)
        if old is None:
            todo.append(n)
        elif old.get("pass2_failed") and not args.no_second_pass:      # 2차가 일부 영역에서 실패한 채 저장된 쪽 — 1차는 기록의 것을 쓰고 덜 된 영역의 2차만 다시
            todo.append(n)
            (redo2 if old.get("pass1_raw") and _can_resume_pass1(old, reader, args) else redo1).append(n)
    skipped = len(pages) - len(todo)
    ceiling = max(1, int(args.workers or 1))
    cur = max(1, min(ceiling, int(args.workers_start or ceiling)))     # 동시 쪽 수: 여기서 시작해 한도(429)가 나면 줄이고, 안정되면 늘린다
    log(f"read: 판독기 {reader.name} {getattr(reader, 'model', '')}"
        + (f" (1차 {reader.settings_note()})" if hasattr(reader, "settings_note") else "")              # 측정 실행이 스스로 설명되게(생각 수준·쪽 해상도)
        + (f" · 2차 {reader2.model}{' (생각 줄임)' if getattr(reader2, 'thinking', None) == 'low' else ''}{' · 조각 해상도 ' + reader2.media_resolution if getattr(reader2, 'media_resolution', None) else ''}" if reader2 is not reader else "")
        + (f" · 조각 {args.chunk_lines}줄 묶음" if getattr(args, "chunk_lines", 0) else "")
        + f" · {len(pages)}쪽 중 읽을 쪽 {len(todo)}개 · 동시 {cur}쪽(최대 {ceiling}, 자동 조절) · 2차 판독 {'묶음 호출' if args.second_mode == 'batch' else '영역별 호출'}"
        + (f" · {reader.cache_note}" if getattr(reader, "cache_note", "") else ""))
    if skipped:
        log(f"  기록이 있어 건너뛴 쪽 {skipped}개 (다시 읽으려면 '기록 있는 쪽도 다시 판독' 또는 --force)")
    if redo2:
        log(f"  2차 판독이 일부 영역에서 실패했던 쪽 {len(redo2)}개({', '.join(map(str, redo2[:10]))}{' …' if len(redo2) > 10 else ''})는 1차를 다시 사지 않고 덜 된 영역의 2차만 다시 묻습니다")
    if redo1:
        log(f"  2차 판독이 일부 영역에서 실패했던 쪽 {len(redo1)}개({', '.join(map(str, redo1[:10]))}{' …' if len(redo1) > 10 else ''})는 1차의 모델·읽기 방향·설정이 지금과 달라 1차부터 다시 읽습니다")
    reading = set(todo)
    for n in pages:                                                     # 쪽 띠: 기록이 있어 건너뛸 쪽과 읽을 차례인 쪽(다시 판독·2차만 다시 묻는 쪽은 기록이 있어도 읽을 차례)
        page_event(n, "remain" if n in reading else "record")
    progress("read", 0, len(todo))
    failed: list[int] = []; incomplete: list[int] = []; fatal: Exception | None = None
    done_now = 0; since_ckpt = 0; t_start = time.time()

    def checkpoint(reason: str):
        nonlocal since_ckpt
        if checkpoint_fn and done_now:
            try:
                checkpoint_fn(reason)
            except Exception as e:
                log(f"  중간 저장 실패(계속 진행): {e}")
        since_ckpt = 0

    it = iter(todo)
    futures: dict = {}
    readers = list({id(reader): reader, id(reader2): reader2}.values())
    def n429() -> int:
        return sum(getattr(r, "n_429", 0) for r in readers)
    seen_429 = n429(); clean_since = 0; pause_until = 0.0; exhausted = False
    with work.status_batch(), ThreadPoolExecutor(max_workers=ceiling) as ex:
        def submit_next() -> bool:
            nonlocal exhausted
            if fatal is not None or CANCEL.is_set() or exhausted:
                return False
            for n in it:
                futures[ex.submit(read_one, work, doc, reader, reader2, n, args)] = n
                page_event(n, "now")
                return True
            exhausted = True
            return False
        while True:
            while len(futures) < cur and time.time() >= pause_until and submit_next():
                pass
            if not futures:
                if not exhausted and fatal is None and not CANCEL.is_set() and time.time() < pause_until:
                    time.sleep(1); continue
                break
            done_set, _ = wait(list(futures), return_when=FIRST_COMPLETED, timeout=5)
            for fut in done_set:
                n = futures.pop(fut)
                try:
                    rec = fut.result()
                    done_now += 1; since_ckpt += 1
                    page_event(n, "done")
                    progress("read", done_now + len(failed), len(todo))
                    m = rec["merged"]; u = rec.get("usage") or {}
                    if rec.get("pass2_failed"):
                        incomplete.append(n)
                    log(f"  {n}쪽: 영역 {len(m['regions'])} · 확인 필요 {len(m['uncertain'])} · 구조 검사 {len(rec['verify'])} · 레이어 일치율 {rec['textlayer_diff'].get('ratio')} · {rec['seconds']}s"
                        + (f" · 호출 {u.get('calls')}회 · 토큰 입력 {u.get('prompt_tokens', 0):,} 출력 {u.get('output_tokens', 0) + u.get('thinking_tokens', 0):,}" if u.get("calls") else "")
                        + (f" · 2차 실패 영역 {', '.join(rec['pass2_failed'])}" if rec.get("pass2_failed") else ""))
                    for line in rec.get("coverage_notes") or []:
                        log("    " + line)
                    clean_since += 1                                   # 성공한 쪽만 '깨끗한' 것으로 센다(실패를 세면 실패 중에도 동시 쪽 수가 는다)
                except ReaderError as e:
                    if e.fatal:
                        fatal = e; log(f"오류: {n}쪽 판독 실패 — {e}")
                        page_event(n, "remain")                         # 치명 오류(키·한도·호출 상한)는 쪽 탓이 아니다 — 다시 실행하면 그 쪽부터
                    else:
                        failed.append(n); work.set_status(n, "판독 확인 필요", note=f"판독 실패(다시 시도 가능): {e}")
                        log(f"  {n}쪽: 판독 실패 — {str(e)[:120]} → 건너뛰고 계속")
                        page_event(n, "fail")
                        progress("read", done_now + len(failed), len(todo))
                except Exception as e:
                    failed.append(n); work.set_status(n, "판독 확인 필요", note=f"판독 중 예외: {type(e).__name__}: {e}")
                    log(f"  {n}쪽: 판독 중 예외 {type(e).__name__}: {str(e)[:120]} → 건너뛰고 계속")
                    page_event(n, "fail")
                    progress("read", done_now + len(failed), len(todo))
            # 동시 쪽 수 자동 조절: 한도 초과가 새로 보이면 하나 줄이고 20초 쉼, 10쪽 연속 깨끗하면 하나 늘림
            now429 = n429()
            if now429 > seen_429:
                seen_429 = now429; clean_since = 0
                if cur > 1:
                    cur -= 1; log(f"  — 한도 초과(429) 감지 → 동시 {cur}쪽으로 줄이고 20초 쉼")
                else:
                    log("  — 한도 초과(429) 감지 → 20초 쉼")
                pause_until = time.time() + 20
            elif clean_since >= 10 and cur < ceiling:
                cur += 1; clean_since = 0; log(f"  — 안정적 → 동시 {cur}쪽으로 늘림")
            if done_set and done_now and done_now % 10 == 0 and len(todo) > 10:
                per = (time.time() - t_start) / done_now; left = len(todo) - done_now - len(failed)
                log(f"  — 진행 {done_now}/{len(todo)}쪽 · 실효 쪽당 {per:.0f}초(동시 {cur}) · 남은 {left}쪽 예상 {left * per / 60:.0f}분")
            if args.checkpoint and since_ckpt >= args.checkpoint:
                checkpoint(f"{done_now}쪽 진행")
    if fatal is not None or CANCEL.is_set():
        checkpoint("멈춤")
    if failed:
        log(f"오류: 판독에 실패한 쪽 {len(failed)}개: {', '.join(map(str, sorted(failed)[:30]))}{'…' if len(failed) > 30 else ''} — ③ 판독을 다시 누르면 이 쪽들만 다시 시도합니다")
    if incomplete:
        log(f"오류: 2차 판독이 일부 영역에서 실패한 쪽 {len(incomplete)}개: {', '.join(map(str, sorted(incomplete)[:30]))}{'…' if len(incomplete) > 30 else ''}"
            " — 그 영역은 1차만으로 들어갔습니다(확인 항목). 다시 실행하면 이 쪽들의 2차만 다시 묻습니다(1차는 다시 사지 않음)")
    u = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cached_tokens": 0}
    for r in {id(reader): reader, id(reader2): reader2}.values():
        for k in u:
            u[k] += (getattr(r, "usage", None) or {}).get(k, 0)
    if u["calls"]:
        log(f"모델 호출 통계(이번 실행, 1차+2차): 호출 {u['calls']}회 · 토큰 입력 {u['prompt_tokens']:,} 출력 {u['output_tokens'] + u['thinking_tokens']:,}"
            + (f" · 캐시 적중 {u['cached_tokens']:,}" if u["cached_tokens"] else "") + f" · {time.time() - t_start:.0f}초  — 쪽별 누적은 ⑥ 보고에 있음")
    if fatal is not None:
        return 1
    if CANCEL.is_set() and done_now + len(failed) < len(todo):        # 남은 쪽이 있을 때만 '중지'(마지막 쪽들이 도는 중에 눌렸으면 다 끝난 것)
        log(f"중지 요청으로 판독을 멈춤. 지금까지의 쪽은 기록에 남아 있음. (이번에 {done_now}쪽 판독)"); return 130
    return 3 if failed or incomplete else 0                            # 3 = 끝까지 갔지만 일부 쪽 실패·2차 덜 됨(성공으로 보이지 않게)


# ---------- build ----------
CROP_FIT = 2        # 도판 자르기 방식이 바뀌면 올린다 — 예전 판으로 잘라 둔 도판을 [④ 문서 만들기] 때 다시 자른다(0.6.6: 연결 성분으로 넓힘)


def make_crops(work: Work, rec: dict, img: Image.Image) -> dict:
    """도판을 원본 이미지에서 잘라 저장한다. 같은 좌표로 이미 잘라 둔 파일이 있으면 다시 자르지 않는다(중간 저장을 자주 해도 빠르게)."""
    crops = dict(rec.get("crops") or {})
    pr = PageReading.model_validate(rec["merged"])
    out: dict = {}
    for reg in pr.regions:
        if reg.kind not in IMAGE_KINDS:
            continue
        old = crops.get(reg.id)
        if old and old.get("path") and Path(old["path"]).exists() and old.get("bbox_model") == list(bbox_frac(reg.bbox)) and old.get("fit") == CROP_FIT:
            out[reg.id] = old; continue
        grown = grow_to_components(img, bbox_frac(reg.bbox))           # 모델 좌표가 도판을 크게 자른 경우(원형 도판 반쪽 등) 도판 전체로
        fit = fit_figure_bbox(img, grown, pad=0.01)
        crop = crop_frac(img, fit["bbox"], pad=0.01)
        path = work.crops_dir / f"p{pr.pdf_page:03d}_{region_file_part(reg.id)}.jpg"     # 스캔 도판은 JPEG 가 PNG 의 1/4~1/5 크기. 수백 장이 들어가도 문서가 가볍다
        (crop.convert("L") if crop.mode not in ("L", "RGB") else crop).save(path, "JPEG", quality=90)
        out[reg.id] = {"path": str(path), "kind": reg.kind, "bbox_model": list(bbox_frac(reg.bbox)), "bbox_used": list(fit["bbox"]),
                       "steps": fit["steps"], "touching": fit["touching"], "frac_w": round(fit["bbox"][2] - fit["bbox"][0] + 0.02, 4),
                       "ratio": round(crop.height / max(1, crop.width), 4), "size": list(crop.size),
                       "grown": grown != bbox_frac(reg.bbox), "fit": CROP_FIT}
    return out


def context_snapshots(work: Work, records: list[dict], write: bool = True) -> dict[int, dict]:
    """문맥 추정(context.analyze): 결과 폴더의 모든 판독 기록을 바탕으로 이번에 문서에 넣을 쪽들의 추정을 낸다.
    글도 판독 기록도 바꾸지 않고, write 면 <결과 폴더>/context.json 에만 남긴다. 실패해도 문서 만들기는 계속한다(밑줄만 빠짐)."""
    try:
        from .context import analyze, fold_zh_for, load_ledger_pairs, write_snapshot
        allrec = []
        for f in sorted(work.readings_dir.glob("p*.json")):
            try:
                allrec.append(json.loads(f.read_text(encoding="utf-8-sig")))      # 손으로 고치다 BOM 이 붙은 기록도
            except Exception:
                continue
        res = analyze(allrec or records, records, fold_zh=fold_zh_for(records), ledger_pairs=load_ledger_pairs(work.dir))
        if write:
            write_snapshot(work.dir, res)
        return res
    except Exception as e:
        log(f"문맥 추정을 건너뜀: {e}")
        return {}


CHOICE_WINDOW = 60      # 문맥 교정: 모델에 보내는 앞뒤 글자 수(변환 뒤 글). 원문은 그 절반
CHOICE_BATCH = 80       # 문맥 교정: 한 호출에 묻는 후보 수


def clip_choice_item(item: dict, window: int = CHOICE_WINDOW) -> dict:
    """문맥 후보 하나를 모델에 보낼 작은 꼴로. 문서 쪽(normalization)은 앞뒤 600자 문맥을 두 벌(변환 뒤·원문) 붙여 주는데,
    글자 하나를 고르는 데는 앞뒤 몇십 자면 되고 그대로 보내면 후보 하나에 2천 자가 넘어 호출이 크고 느리다."""
    def clip(text, at, n, span):
        text = text or ""
        if at is None:
            return text[:2 * n + span], None
        a = max(0, int(at) - n)
        return text[a:int(at) + span + n], int(at) - a
    out = {k: item[k] for k in ("id", "source", "candidates", "source_is_valid_traditional", "reason") if k in item}
    src = len(item.get("source") or "")
    out["context"], at = clip(item.get("context"), item.get("target_offset"), window, src)
    if at is not None:
        out["target_offset"] = at
    if item.get("original_context") is not None:
        span = len(item.get("original_source") or item.get("source") or "")
        out["original_context"], at = clip(item["original_context"], item.get("original_target_offset"), window // 2, span)
        if at is not None:
            out["original_target_offset"] = at
    return out


def _choice_hashes() -> tuple[str, str]:
    """(규칙 파일 해시, 문맥 교정 지시문 해시) — 재사용 열쇠의 재료. 후보·모델마다 다시 읽지 않게 어림·실제가 한 번씩 만든다."""
    import hashlib
    from .normalization import RULE_FILE
    from .readers import TEXT_CHOICE_SYSTEM
    return hashlib.sha256(RULE_FILE.read_bytes()).hexdigest(), hashlib.sha256(TEXT_CHOICE_SYSTEM.encode("utf-8")).hexdigest()


def _normalization_keys(item: dict, provider: str, model: str, rules_hash: str, prompt: str | None = None) -> tuple[str, ...]:
    """(예전 열쇠: 문서 쪽이 준 항목 그대로 + 판 번호 — 0.7.4 까지의 재사용 기록을 읽기 위해 그대로 둔다,
    새 열쇠: 모델에 보내는 작은 꼴 — 앞뒤 몇십 자만 같으면 같은 후보).
    새 열쇠에는 판 번호를 넣지 않는다 — 판이 바뀔 때마다 고른 답·못 고른 기억이 모두 버려져 수천 건을 다시 사게 된다.
    답이 달라질 수 있는 것만 넣는다: 제공사·모델·규칙 파일·앞뒤 글자 수·모델에 주는 지시문(TEXT_CHOICE_SYSTEM, prompt 는 그 해시 — 없으면 여기서)."""
    import hashlib
    def h(d, **more):
        d = {k: v for k, v in d.items() if k != "id"}
        d.update(provider=provider, model=model, rules=rules_hash, **more)
        return hashlib.sha256(json.dumps(d, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    prompt = prompt or _choice_hashes()[1]
    small = clip_choice_item(item)
    return (h(item, version=__version__), h(small, clip=CHOICE_WINDOW, prompt=prompt),
            *(h(small, clip=CHOICE_WINDOW, version=v) for v in _CLIP_KEY_VERSIONS))   # 판 번호가 든 작은 열쇠(0.7.4 의 #9~#11 판) — 이미 산 답을 버리지 않는다


_CLIP_KEY_VERSIONS = ("0.7.4",)   # 작은 열쇠에 판 번호를 넣던 판들(그 기록을 읽기 위한 호환 열쇠)


def _load_normalization_cache(work: Work) -> tuple[dict, dict, list]:
    """(고른 답 {열쇠: 글자}, 물었지만 모델이 고르지 못한 후보 {열쇠: 모델}, 물은 적 있는 [[제공사, 모델], …] — 0.7.4 까지의 기록에는 없어 [])."""
    try:
        saved = json.loads((work.dir / "normalization_cache.json").read_text(encoding="utf-8"))
        if saved.get("schema_version") != 1:
            return {}, {}, []
        choices, undecided, askers = saved.get("choices", {}), saved.get("undecided", {}), saved.get("askers", [])
        return ((choices if isinstance(choices, dict) else {}), (undecided if isinstance(undecided, dict) else {}),
                (askers if isinstance(askers, list) else []))
    except (OSError, ValueError, AttributeError):
        return {}, {}, []


def _asker_pairs(askers) -> set[tuple[str, str]]:
    """재사용 기록의 askers 가운데 꼴이 맞는 (제공사, 모델)만 — 손으로 고치다 깨진 항목은 버린다."""
    return {(a[0], a[1]) for a in (askers if isinstance(askers, list) else [])
            if isinstance(a, (list, tuple)) and len(a) == 2 and all(isinstance(x, str) and x for x in a)}


def _normalization_askers(work: Work, provider: str, model: str, undecided: dict, askers: list) -> list[tuple[str, str]]:
    """이 책에서 문맥 교정을 물은 적 있는 다른 (제공사, 모델): 재사용 기록의 askers, 못 고른 기록의 모델 이름(제공사는 provider_of_model 로 짐작),
    out/*_normalization.json 의 reader.provider·model(모델을 끈 보고는 뺌). 지금 (provider, model) 과 mock 은 뺀다. 차례는 정해진 대로(sorted).
    깨진 기록·보고는 건너뛴다 — 찾지 못한 모델의 답은 다시 물을 뿐(호출이 들 뿐 틀리지 않는다)."""
    found = _asker_pairs(askers)
    for m in set(v for v in (undecided or {}).values() if isinstance(v, str)):
        if provider_of_model(m):
            found.add((provider_of_model(m), m))
    try:
        reports = sorted(work.out_dir.glob("*_normalization.json"))
    except OSError:
        reports = []
    for f in reports:
        try:
            r = json.loads(f.read_text(encoding="utf-8")).get("reader") or {}
            pm = (r.get("provider"), r.get("model"), r.get("disabled"))
        except (OSError, ValueError, AttributeError):
            continue
        if all(isinstance(x, str) and x for x in pm[:2]) and not pm[2]:
            found.add(pm[:2])
    return sorted(x for x in found if x != (provider, model) and x[0] != "mock")


def _other_answer(item: dict, others, rules_hash: str, choices: dict, undecided: dict, prompt: str | None = None) -> tuple[str, object]:
    """다른 모델의 결론: ("choice", 글자) | ("undecided", 모델) | ("", None) — 그 모델의 열쇠(_normalization_keys)를 다시 만들어 찾는다.
    고른 답이 있으면 못 고른 모델보다 먼저 쓴다. 고른 답은 _cached_choice 와 같은 검사(후보에 있고, 간체 원문을 확정 답으로 쓰지 않음)를 거친다."""
    gave_up = None
    for p, m in others:
        keys = _normalization_keys(item, p, m, rules_hash, prompt)
        got = _cached_choice(item, keys, choices)
        if got is not None:
            return "choice", got
        if gave_up is None and any(k in undecided for k in keys[1:]):
            gave_up = m
    return ("undecided", gave_up) if gave_up is not None else ("", None)


def _known_choice(item: dict, keys: tuple[str, ...], choices: dict, undecided: dict, others, rules_hash: str, prompt: str) -> tuple[str, object, bool]:
    """앞서 물어 난 결론: (종류, 값, 다른 모델의 것인가). 종류 "choice"=고른 글자 · "undecided"=못 고름(다시 묻지 않음) · ""=새로 물음.
    이 모델의 기록을 먼저 보고, 다른 모델(others — --skip-answered any-model 일 때만)은 그다음. 실행 전 어림(normalization_plan)과
    실제 문맥 교정(_normalization_resolver)이 이 하나를 같이 써서 어림 = 실제가 된다."""
    got = _cached_choice(item, keys, choices)
    if got is not None:
        return "choice", got, False
    if any(k in undecided for k in keys[1:]):                       # 이 모델이 앞서 물어 고르지 못한 후보(호환 열쇠 포함)
        return "undecided", None, False
    kind, val = _other_answer(item, others, rules_hash, choices, undecided, prompt) if others else ("", None)
    return kind, val, bool(kind)


def _cached_choice(item: dict, keys: tuple[str, ...], choices: dict):
    for key in keys:
        c = choices.get(key)
        if c in (item.get("candidates") or []) and (item.get("source_is_valid_traditional", True) or c != item.get("source")):
            return c
    return None


def normalization_plan(work: Work, records: list[dict], provider: str, model: str, layout: str = "page",
                       join_pages: bool = True, preset=DEFAULT_PRESET, any_model: bool = True, options=None) -> dict:
    """문맥 교정에서 모델에 새로 물을 후보 수 어림(모델 호출 없음·파일을 쓰지 않음). 문서 조립·규칙 변환까지 해 보고 재사용 기록과 견준다.
    문서를 만들 때와 같은 조건(짜임·쪽 잇기·짜임 규칙 preset — 이름이나 Preset)으로 조립해야 앞뒤 60자 열쇠가 같다
    — 그래도 등급 표시·굵기 범위는 글을 바꾸지 않으므로 '약' 이다. any_model 이면(--skip-answered any-model) 다른 모델이 앞서 물은 결론도 센다.
    돌려주는 값: {total, reused, remembered, ask, calls, other_reused, other_remembered, ask_chars, near_marks} — reused·remembered 는 다른 모델 몫을 포함,
    ask_chars 는 새로 물을 후보(같은 글 묶음마다 하나)를 모델에 보낼 꼴(clip_choice_item)의 JSON 글자 수 합(토큰 어림용),
    near_marks 는 재사용·기억으로 묻지 않을 후보 가운데 모델에 보낼 앞뒤 글에 〔a/b〕 가 든 것(글 묶음 수) — 같은 실행의 3차 판별이 그 표시를 글자로 바꾸면
    열쇠가 달라져 다시 묻는다(run 의 어림은 그만큼을 위쪽 범위로 둔다)."""
    from .marks import MARK_AB
    from .normalization import normalize_blocks
    if layout == 'auto':
        layout, preset = 'flow', 'basic'
    blocks = assemble_blocks(records, grades=False, layout=layout, join_pages=join_pages)
    if layout == "flow":
        from .structure import apply_structure
        blocks, _ = apply_structure(blocks, preset or DEFAULT_PRESET, bold_measured=False)
    seen: list[dict] = []
    def capture(items):
        seen.extend(items); return {}
    capture.batch_size = 1 << 30
    normalize_blocks(blocks, resolver=capture, options=options)
    rules_hash, prompt = _choice_hashes()
    cache, undecided, askers = _load_normalization_cache(work)
    others = _normalization_askers(work, provider, model, undecided, askers) if any_model else []
    n = {"choice": 0, "undecided": 0}; other = {"choice": 0, "undecided": 0}; ask: dict[str, dict] = {}; near: set[str] = set()
    for item in seen:
        keys = _normalization_keys(item, provider, model, rules_hash, prompt)
        kind, _, by_other = _known_choice(item, keys, cache, undecided, others, rules_hash, prompt)
        if kind:
            n[kind] += 1; other[kind] += by_other
            small = clip_choice_item(item)
            if MARK_AB.search(small.get("context") or "") or MARK_AB.search(small.get("original_context") or ""):
                near.add(keys[1])
        else:
            ask.setdefault(keys[1], item)                              # 같은 글 묶음의 첫 후보가 실제로 묻는 것(_normalization_resolver 와 같게)
    return {"total": len(seen), "reused": n["choice"], "remembered": n["undecided"], "ask": len(ask), "calls": -(-len(ask) // CHOICE_BATCH),
            "other_reused": other["choice"], "other_remembered": other["undecided"],
            "ask_chars": sum(len(json.dumps(clip_choice_item(rep), ensure_ascii=False)) for rep in ask.values()), "near_marks": len(near - set(ask))}


def _normalization_resolver(work: Work, args):
    """실제로 문맥 후보가 있을 때만 모델을 만들고, 같은 근거의 확정 답은 재사용한다.
    - 모델에는 후보마다 앞뒤 CHOICE_WINDOW 자만 보내고 CHOICE_BATCH 건씩 묻는다(clip_choice_item).
    - 앞뒤 글이 같은 후보는 한 번만 묻고, 모델이 고르지 못한 후보도 기억해 다시 묻지 않는다(같은 제공사·모델일 때).
    - --skip-answered any-model(기본)이면 다른 제공사·모델이 앞서 고른 답도 그대로 쓰고, 그 모델이 고르지 못한 후보는 묻지 않고 원문대로 둔다.
      다른 모델의 답은 이 모델의 열쇠로 옮겨 적지 않는다(same-model 로 바꾸면 이번 모델로 정말 다시 묻게).
    - 판독기는 생각을 줄여(thinking=low) 만든다 — 객관식 글자 고르기라 깊은 생각이 필요 없다.
    - 재사용 기록(normalization_cache.json)을 쓰지 못하면 한 번만 알리고 더 묻지 않는다(기억 못 하는 답을 사면 다음 실행에서 또 산다).
    - --no-context-model 이면 모델을 부르지 않는다(규칙 변환은 그대로, 갈리는 후보는 원문 유지·보고)."""
    from .readers import default_model
    provider = getattr(args, "reader", "gemini") or "gemini"
    model = getattr(args, "model", None) or default_model(provider)
    meta = {"provider": provider, "model": model, "cache_hits": 0, "remembered": 0, "deduped": 0, "asked": 0, "other_hits": 0, "other_remembered": 0, "usage": {}}
    if provider == "mock":
        return None, meta
    if getattr(args, "no_context_model", False):
        meta["disabled"] = True
        return None, meta
    rules_hash, prompt = _choice_hashes()
    cache_path = work.dir / "normalization_cache.json"
    cache, undecided, askers = _load_normalization_cache(work)
    known = _normalization_askers(work, provider, model, undecided, askers)    # 앞서 물은 다른 모델 — 쓰지 않을 때(same-model)도 기억은 해 둔다
    others = known if skip_any(args) else []
    stored = _asker_pairs(askers)
    active = None
    failure = None
    said = [0.0]

    def save():
        """재사용 기록을 원자적으로 쓴다. askers 에는 이번 모델과 찾은 다른 모델을 적는다 — 보고(out/*_normalization.json)는 다음 문서 만들기에서
        이번 모델로 덮이므로, 적어 두지 않으면 다른 모델이 고른 답을 다음 번에 찾지 못해 다시 산다."""
        write_atomic(cache_path, json.dumps({"schema_version": 1, "choices": cache, "undecided": undecided,
                                             "askers": [list(a) for a in sorted(set(known) | {(provider, model)})]}, ensure_ascii=False, indent=1))
        stored.update(known)

    def resolve(items):
        """후보 전체를 한 번에 받아(batch_size 가 크다) 재사용·기억을 먼저 가르고, 새로 물을 것만 CHOICE_BATCH 건씩 꽉 채워 묻는다.
        (문서 쪽 묶음마다 부르면, 재사용이 많을 때 묶음마다 몇 건씩만 보내는 호출이 수십 번 생긴다.)"""
        nonlocal active, failure
        answers = {}; groups: dict[str, list] = {}
        for item in items:
            keys = _normalization_keys(item, provider, model, rules_hash, prompt)
            kind, got, by_other = _known_choice(item, keys, cache, undecided, others, rules_hash, prompt)
            if kind == "choice":
                answers[item["id"]] = got; meta["cache_hits"] += 1; meta["other_hits"] += by_other
            elif kind == "undecided":
                meta["remembered"] += 1; meta["other_remembered"] += by_other   # 앞서 물어 고르지 못한 후보 — 다시 사지 않는다(원문 그대로)
            else:
                groups.setdefault(keys[1], []).append(item)
        if set(known) - stored:                                         # 처음 찾은 다른 모델은 묻기 전에 적어 둔다(물을 것이 없거나 묻다 실패해도)
            try:
                save()
            except OSError:
                pass                                                    # 쓰지 못하면 아래에서 묻고 저장할 때 한 번 알린다
        meta["deduped"] += sum(len(g) - 1 for g in groups.values())     # 앞뒤 글이 같은 후보는 하나만 묻는다
        done = len(items) - sum(len(g) for g in groups.values())
        order = list(groups)
        for at in range(0, len(order), CHOICE_BATCH):
            tell(done, len(items))
            if CANCEL.is_set():
                meta["cancelled"] = True
                break
            if failure:
                break
            chunk = order[at:at + CHOICE_BATCH]
            try:
                if active is None:                                    # 객관식 글자 고르기 — 3차 판별처럼 생각을 줄인다(OpenAI·Anthropic 판독기는 이 선택지를 무시)
                    active = create_reader(provider, model=model, use_cache=False, thinking="low")
                    log(f"문맥 교정: {provider} / {getattr(active, 'model', model)} (생각 줄임) — 한자 치환 후보와 云/雲을 문맥으로 확인"
                        f"(후보마다 앞뒤 {CHOICE_WINDOW}자 · 한 호출에 {CHOICE_BATCH}건 · 새로 물을 것 {len(order):,}건)")
                chosen = active.resolve_text_choices([clip_choice_item(groups[k][0]) for k in chunk])
                meta["usage"] = dict(getattr(active, "usage", {}) or {})
                meta["asked"] += len(chunk)
                for key in chunk:
                    group = groups[key]; rep = group[0]; choice = chosen.get(rep["id"])
                    if choice is None:
                        continue                                          # 답에서 빠진 후보 — 기억하지 않고 다음에 다시 묻는다
                    if (choice and choice in rep["candidates"] and
                            (rep.get("source_is_valid_traditional", True) or choice != rep.get("source"))):
                        cache[key] = choice
                        for it in group:
                            answers[it["id"]] = choice
                    else:
                        undecided[key] = getattr(active, "model", model)
                try:
                    save()
                except OSError as exc:                                # 기억하지 못하면 다음 실행에서 같은 후보를 다시 사게 된다 — 한 번만 알리고 더 묻지 않는다
                    failure = (f"문맥 판단 재사용 기록을 저장하지 못했습니다({type(exc).__name__}: {str(exc)[:80]}). "
                               "지금까지의 판단은 문서와 변환 보고에 반영하고, 남은 후보는 묻지 않고 변환 보고에 남깁니다.")
                    meta["cache_error"] = meta["error"] = failure
                    log("주의: " + failure)
            except Exception as exc:
                failure = str(exc) if isinstance(exc, ReaderError) else f"{type(exc).__name__}: 문맥 교정 모델을 사용할 수 없습니다."
                meta["error"] = failure
                meta["usage"] = dict(getattr(active, "usage", {}) or {})
                log(f"주의: {failure} 해당 후보는 바꾸지 않고 변환 보고에 남깁니다.")
            done += sum(len(groups[k]) for k in chunk)
        return answers

    def tell(done: int, total: int):
        """진행 막대(문서 조립 칸에 '문맥 교정 n/N건')와, 30초마다·끝에 진행 기록 한 줄."""
        progress("normalize", done, total)
        now = time.time()
        if done == 0:
            said[0] = now
            log(f"문맥 교정: 후보 {total:,}건 — 앞서 고른 답과 이미 물어 못 고른 후보는({'다른 모델 포함' if skip_any(args) else '이 모델만'}) 다시 묻지 않고, "
                f"새로 물을 것만 {CHOICE_BATCH}건씩"
                + (f" · 앞서 물은 다른 모델: {', '.join(f'{p}/{m}' for p, m in others)}(그 답을 쓰지 않고 이번 모델로 다시 물으려면 --skip-answered same-model)"
                   if others else ""))
        elif done >= total or now - said[0] >= 30:
            said[0] = now
            log(f"  문맥 교정 {done:,}/{total:,}건 · 새로 물음 {meta['asked']:,}건(호출 {meta['usage'].get('calls', 0):,}회)"
                f" · 재사용 {meta['cache_hits']:,} · 이미 물어 못 고름 {meta['remembered']:,} · 같은 글 묶음 {meta['deduped']:,}"
                + (f" · 다른 모델 답 재사용 {meta['other_hits']:,}" if meta["other_hits"] else "")
                + (f" · 다른 모델이 못 고름 {meta['other_remembered']:,}" if meta["other_remembered"] else ""))

    resolve.batch_size = 1 << 30                                        # 문서 쪽(normalization)은 후보 전체를 한 번에 넘긴다
    resolve.progress = tell
    return resolve, meta


def _book_decisions(work, records):
    """Takes the marks off that the user compared with the print. By the text as read: before any other change."""
    from copy import deepcopy
    from . import quick_review
    if not (work.dir / quick_review.FILE).is_file():
        return records
    records = deepcopy(records)
    kept = quick_review.drop_kept(records, work.dir)
    if kept:
        log(f"  원본과 대조를 마친 표시 {kept}곳 해제")
    return records


def _book_forms(work, records):
    """The printed forms the user chose for this book; ``records`` are the caller's own copies."""
    from . import glyph_rules
    change, _mixed = glyph_rules.load(work.dir)
    changed = sum(glyph_rules.apply_record(record, change) for record in records) if change else 0
    if changed:
        log(f"  이 책의 자형 적용: {changed}자")
    return records


def _output_records(work, records, source, **review):
    from copy import deepcopy
    from .local_reading import corrected_output_records

    records = _book_decisions(work, corrected_output_records(records, source, **review))
    repair_path = work.dir / 'output_repairs.json'
    if repair_path.is_file():
        from .output_recovery import apply_repairs
        from ab_ocr.ocr import file_sha256
        manifest = json.loads(repair_path.read_text(encoding='utf-8-sig'))
        # Repairs are tied to the text as it was: the printed forms come after them.
        return _book_forms(work, apply_repairs(records, manifest, file_sha256(source)))
    return _book_forms(work, deepcopy(records))


def _chem_output_records(doc, records, args):
    """Chemical structures go into the document as source pictures, not as lines of atom labels."""
    if not getattr(args, "chem_structures", True):
        return records
    from .chem_structures import structure_output_records
    with DOC_LOCK:
        return structure_output_records(records, doc, log=log)


def _ai_editor(work, args):
    """The AI that divides the book into paragraphs, headings, originals and translations, or None (ai_editor)."""
    choice = getattr(args, "hwpx_editor_ai", None) or "off"
    if choice == "off":
        return None
    from . import subscriptions
    plan, reason = subscriptions.pick(choice, prefer="claude")
    if not plan:
        log(f"AI 편집 · 쓸 수 있는 구독 계정이 없어 PC에서만 편집합니다. {reason}")
        return None
    client = subscriptions.Session(plan, requested=choice, api=None, should_stop=CANCEL.is_set, log=log)
    model = "sonnet" if plan == "claude" else subscriptions.model(plan)

    def run(pages, words):
        from .ai_editor import batches, edit
        parts = len(batches(pages))
        if not parts:
            return {}
        log(f"AI 편집 · {len(pages)}쪽의 글을 {parts}묶음으로 나눠 {subscriptions.NAMES[plan]} 구독에 보냅니다. "
            "그림은 보내지 않으며, AI는 문단과 제목만 정하고 글자는 바꾸지 않습니다.")
        edited, aside, failed, asked = edit(pages, client, model, cache=work.dir / "ai-editor", stop=CANCEL.is_set,
                                            log=lambda k, n: log(f"AI 편집 · {k}/{n}묶음"), words=words)
        for first, last, why in failed:
            log(f"주의: AI 편집 · {first}–{last}쪽은 답을 받지 못해 PC에서 편집합니다. {why}")
        log(f"AI 편집 · {len(edited)}쪽 적용 · 새로 보낸 요청 {asked}회" + (f" · 저장된 답 {parts - asked - len(failed)}묶음 재사용" if parts - asked - len(failed) else ""))
        path = work.dir / "AI편집_뺀_글.txt"
        try:
            if aside:
                noise, folios = ([f"[{n}쪽] {t}" for n, t, code in aside if code == kind] for kind in "ZX")
                path.write_text("HWPX 본문에서 뺀 글입니다. 원본과 대조해 필요한 글이면 비교·교정에서 고치세요.\n\n"
                                "■ 뜻이 없는 판독으로 본 글\n" + "\n".join(noise or ["없음"])
                                + "\n\n■ 쪽 번호·머리말로 본 글\n" + "\n".join(folios or ["없음"]) + "\n", encoding="utf-8")
                where = ", ".join(map(str, sorted({n for n, _t, code in aside if code == "Z"})[:20]))
                log(f"주의: 본문에서 뜻이 없는 판독 {len(noise)}곳{f'({where}쪽)' if where else ''}과 쪽 번호·머리말 {len(folios)}곳을 뺐습니다. 뺀 글: {path}")
            else:
                path.unlink(missing_ok=True)
        except OSError as exc:
            log(f"주의: 본문에서 뺀 글의 목록을 저장하지 못했습니다({type(exc).__name__}).")
        return edited
    return run


def _ai_outline(work, args, total):
    """The AI that arranges the bookmarks of the whole book, or None (ai_outline)."""
    choice = getattr(args, "hwpx_editor_ai", None) or "off"
    if choice == "off":
        return None

    def run(entries, contents):
        from . import subscriptions
        from .ai_outline import levels
        try:
            plan, reason = subscriptions.pick(choice, prefer="claude")
            if not plan:
                log(f"AI 책갈피 정리 · 쓸 수 있는 구독 계정이 없어 PC에서만 정리합니다. {reason}")
                return None
            client = subscriptions.Session(plan, requested=choice, api=None, should_stop=CANCEL.is_set, log=log)
            log(f"AI 책갈피 정리 · 책 전체의 제목과 목차를 {subscriptions.NAMES[plan]} 구독에 보내 단계를 정합니다. 제목의 글자와 쪽은 바꾸지 않습니다.")
            found, sent = levels(entries, client, "sonnet" if plan == "claude" else subscriptions.model(plan), contents=contents,
                                 title=Path(args.pdf).stem, total=total, cache=work.dir / "ai-editor", stop=CANCEL.is_set)
        except Exception as exc:                         # the bookmarks are made without it
            if not CANCEL.is_set():
                log(f"주의: AI 책갈피 정리 · 답을 쓰지 못해 PC에서 정리합니다. {str(exc)[:120] or type(exc).__name__}")
            return None
        fixed = [new for (old, *_rest), new in zip(entries, found) if old != new]
        args._outline_arranged = True
        log(f"AI 책갈피 정리 · 단계 바꿈 {sum(1 for (old, *_r), new in zip(entries, found) if old and new and old != new)}개 · 새로 넣음 "
            f"{sum(1 for (old, *_r), new in zip(entries, found) if new and not old)}개 · 뺌 {sum(1 for (old, *_r), new in zip(entries, found) if old and not new)}개"
            + (f" · 새로 보낸 요청 {sent}회" if sent else " · 저장된 답 재사용") if fixed else "AI 책갈피 정리 · 바꿀 곳이 없습니다.")
        return found
    return run


def _structured_records(work, doc, records, args, *, ask=True):
    """Paragraphs, headings, contents and index entries of the AI-read pages and the vertical ones, from the printed lines' places."""
    from .page_structure import eligible, structure_records
    chosen = sum(map(eligible, records))
    if not chosen:
        return True
    args._aside_dir = work.dir
    from .garbled import garbled_pages, spans
    from .local_first import _book_records
    if broken := garbled_pages(_book_records(work, len(doc)), {r["pdf_page"] for r in records}):
        log(f"주의: {spans(broken)}쪽은 판독이 깨진 것으로 보입니다. 편집으로는 고칠 수 없습니다. "
            "쪽 보기의 「다시 읽기…」를 누르면 이 쪽만 구독 AI가 원본 그림에서 다시 읽습니다.")
    log("쪽 짜임 분석 · 인쇄된 줄의 위치로 목차·색인·제목·문단을 구분합니다.")
    kept = {}
    try:
        kinds = structure_records(records, lambda n: _load_page_image(work, doc, n, args.dpi)[0],
                                  cache=work.dir / "page-structure", title=Path(args.pdf).stem, stop=CANCEL.is_set, keep=kept, editor=_ai_editor(work, args) if ask else None)
        args._book_words = kept.get("words")
    except InterruptedError:
        return False
    except Exception:                                    # the book is still made, as it was read
        import traceback
        from .old_readings import as_read
        for record in records:
            if not record.get("_page_structure"):
                as_read(record)
        log("주의: 쪽 짜임 분석을 마치지 못해 일부 쪽은 기존 방식으로 정리합니다. 아래 오류를 알려 주시면 고치겠습니다.\n" + traceback.format_exc())
        kinds = {r["pdf_page"]: r["_page_structure"]["kind"] for r in records if r.get("_page_structure")}
    from collections import Counter
    counts = Counter(kinds.values())
    log("쪽 짜임 · " + (" · ".join(f"{kind} {count}쪽" for kind, count in counts.items()) or "판단한 쪽 없음")
        + f" · 기존 방식으로 정리할 쪽 {chosen - len(kinds)}")
    return True


def _figure_page(work, doc, record, dpi):
    """The page picture the places of the reading refer to."""
    path = work.page_image_path(record["pdf_page"])
    if path.is_file():
        return _load_page_image(work, doc, record["pdf_page"], dpi)[0]
    from .local_reading import render_for_record
    with DOC_LOCK:
        image = render_for_record(work, doc, record["pdf_page"], dpi, record)[0]
    if work.pages_dir.is_dir():                              # the next look, and the lines, use the same picture
        _save_png_atomic(image, path)
        write_atomic(work.pages_dir / f"p{record['pdf_page']:03d}.src.txt", "로컬 OCR 전체 쪽 렌더링" if record.get("image_frame") == "full-page" else "쪽 이미지")
    return image


def _mark_figures(work, doc, records, args):
    """Look for the pictures of each page. False when stopped."""
    from .page_figures import mark
    log("원본 그림 찾기 · 쪽마다 그림·도표·사진이 있는지 확인합니다.")

    def stamp(record):
        try:
            found = work.page_image_path(record["pdf_page"]).stat()
            return f"{found.st_size}-{found.st_mtime_ns}"
        except OSError:
            return f"{args.dpi}"
    try:
        count = mark(records, lambda record: _figure_page(work, doc, record, args.dpi), work.dir / "figures", stamp=stamp, stop=CANCEL.is_set, log=log,
                     step=lambda k, n: log(f"원본 그림 찾기 · {k}/{n}쪽") if k % 100 == 0 and k < n else None)
    except InterruptedError:
        return False
    if not getattr(args, "chem_structures", True):           # asked to keep the letters of the structures as text
        from .chem_structures import classify, line_text
        from .page_figures import _share, region_boxes
        for record in records:
            formula = [box for box, region in zip(region_boxes(record), record["merged"]["regions"])
                       if box and classify(line_text(region)) == "strong"] if record.get("_page_figures") else []
            stay = [f for f in record.get("_page_figures") or () if not any(_share(box, f["box"]) > 0.5 for box in formula)]
            count -= len(record.get("_page_figures") or ()) - len(stay)
            if formula:
                record["_page_figures"] = stay
    if count:
        from .garbled import spans
        log(f"원본 그림 찾기 · {spans(sorted(r['pdf_page'] for r in records if r.get('_page_figures')))}쪽에서 그림 {count}개를 찾아 문서에 넣습니다.")
    else:
        log("원본 그림 찾기 · 따로 넣을 그림이 없습니다.")
    return True


def _figure_places(work, doc, record, dpi):
    """[box or None] of the regions of a page an AI read, whose lines have their places from the ink (None: another page)."""
    from . import page_structure
    if not record.get("_page_figures") or not page_structure.eligible(record) or page_structure.engine_places(record):
        return None
    texts = page_structure._texts(record)
    boxes = [None] * len(record["merged"]["regions"])
    try:
        found = page_structure.around_figures(record, texts, lambda n: _load_page_image(work, doc, n, dpi)[0]) if texts else ((), (), 0)
        for line, spot in enumerate(page_structure.line_spots(record, texts, *found[:2])):
            boxes[texts[line][0]] = spot
    except Exception:                                        # one odd picture never keeps the book from being written
        record["_inside_figures"] = set()
        return boxes
    record["_inside_figures"] = {texts[k][0] for k in record.get("_inside_figures", ())}
    return boxes


def _figure_regions(work, doc, records, args):
    """The pictures as regions of the pages, for every output but the new typesetting."""
    from . import page_figures
    page_figures.as_regions(records, {r["pdf_page"]: boxes for r in records if (boxes := _figure_places(work, doc, r, args.dpi))})


def _refine_output_records(work, doc, records, args, protected_pages, *, reread):
    from .mixed_line_recheck import refine_records

    return refine_records(records, doc, work, engine_root=getattr(args, "local_engine_root", None),
                          should_stop=CANCEL.is_set, protected_pages=protected_pages, log=log, reread=reread)


def _source_spelling(args):
    """The document's hanja forms and punctuation for the pieces of the page-true layout (None: keep as printed)."""
    from .blocks import Block
    from .normalization import normalize_blocks
    options = normalization_options(args)
    if not options.enabled:
        return None

    def spell(texts):
        blocks, _report = normalize_blocks([Block(type="para", text=text) for text in texts], resolver=None, options=options)
        out = [block.text for block in blocks]
        if len(out) != len(texts):
            return texts
        return [re.sub(r"(?<=[,;?!])[^\S\r\n]{2,}(?=\S)", " ", text) for text in out] if options.punctuation else out
    return spell


def _build_source_output(work, doc, records, args, stem, companion, already_reviewed):
    from copy import copy
    from tempfile import TemporaryDirectory
    from xml.etree.ElementTree import ParseError
    from zipfile import BadZipFile
    from ab_ocr.ocr import OCRCancelled
    from hwpx.opc.package import HwpxPackageError
    from .output_names import next_document_path
    from .source_layout_hwpx import write_source_hwpx
    import shutil

    target = work.out_dir / f"{stem or args.out or next_document_path(work.out_dir, args.pdf, '.hwpx').stem}.hwpx"
    try:
        if companion is not None and companion.is_file() and companion.samefile(args.pdf):
            log("오류: 문자 PDF 저장 경로가 원본과 같습니다. 새 파일 이름을 지정하십시오.")
            return False
        protected = set()
        precise = getattr(args, "mixed_line_recheck", False)
        if not already_reviewed:
            review = {"protected_pages": protected} if precise else {}
            records = _output_records(work, records, args.pdf, **review)
        records = _chem_output_records(doc, records, args)
        if not (precise and already_reviewed):
            records = _refine_output_records(work, doc, records, args, protected, reread=precise)
        if any(record.get("mode") == "vertical" for record in records):
            raise ValueError("세로쓰기 판독은 원본 대조용 또는 편집용 HWPX로 출력하세요.")
        if not _mark_figures(work, doc, records, args):
            return False
        from . import page_figures
        for record in records:                                 # what the pictures show is not set again as text
            if record.get("_page_figures"):
                seen = {**record, "_page_figures": [dict(f) for f in record["_page_figures"]], "merged": dict(record["merged"])}
                page_figures.settle_regions(seen, _figure_places(work, doc, seen, args.dpi))
                record["_figure_text"] = seen.get("_figure_text") or []
        page_figures.keep_texts(records, work.dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="source-layout-", dir=work.dir, ignore_cleanup_errors=True) as temporary:
            layer = Path(temporary) / "aligned.pdf"
            layer_args = copy(args)
            layer_args.textlayer_pdf = True
            layer_args.mixed_line_recheck = False
            pages = [record["pdf_page"] for record in records]
            if make_textlayer(layer_args, work, pages, out=layer, report=False, output_records=records):
                return False
            progress("build", 0, len(pages)+1)
            with open_pdf(layer) as aligned:
                count = write_source_hwpx(doc, aligned, records, target, should_stop=CANCEL.is_set, spell=_source_spelling(args),
                                          bookmarks=getattr(args, "hwpx_bookmarks", "") != "none",
                                          step=lambda done, total: progress("build", done, total))
            if companion is not None:
                write_atomic_with(companion, lambda temporary: shutil.copyfile(layer, temporary))
        work.record_document_build(pages, layout="source", outputs=[target])
        log(f"원본 배치 HWPX {count}쪽: {target}")
        return True
    except OCRCancelled:
        return False
    except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError, BadZipFile, ParseError, HwpxPackageError) as exc:
        log(f"원본 배치 HWPX 생성 실패: {exc}")
        return False


def _hard_to_edit(layout):
    """Did the new typesetting leave half of the pages or more as they were? (blank and joined pages and a layout the user chose do not count)"""
    failed = [n for n, why in (layout.get("held") or {}).items() if not str(why).startswith(("빈 쪽", "세로쓰기 또는 사용자가"))]
    return len(failed) >= 2 and len(failed) >= len(layout.get("pages") or {})


def _source_look(work, doc, records, args, stem, reviewed):
    """The same pages in the look of the PDF, for a book the new typesetting does not suit. Its path, or None."""
    if any(record.get("mode") == "vertical" for record in records):
        log("원본 모양 HWPX는 가로쓰기에만 만들 수 있어 편집본만 남깁니다.")
        return None
    log("편집이 잘 맞지 않는 책이어서 원본 모양 그대로의 HWPX를 만듭니다.")
    name = f"{stem}_원본 모양"
    return work.out_dir / f"{name}.hwpx" if _build_source_output(work, doc, records, args, name, None, reviewed) else None


def _save_edited_hwpx(target, blocks, args, *, template, preset, simple, edited, source_records,
                      bookmark_policy, review_letters, note_evidence, originals=None):
    from tempfile import TemporaryDirectory

    options = dict(min_mm=args.figure_min_mm, large_min_mm=args.figure_large_min_mm,
                   highlight=not args.no_highlight, memos=getattr(args, "memo", "none") != "inline",
                   preset=preset, simple=simple, edited=edited, source_pdf=args.pdf if edited else None,
                   source_records=source_records, bookmark_policy=bookmark_policy, review_letters=review_letters)
    target.parent.mkdir(parents=True, exist_ok=True)
    trace = [] if originals is not None else None
    if trace is not None:
        options["page_trace"] = trace
    # Keep the basename for the list reports the writer generates beside the HWPX.
    with TemporaryDirectory(prefix=".hwpx-", dir=target.parent, ignore_cleanup_errors=True) as directory:
        staged = Path(directory) / target.name
        art = {}
        if trace is not None and getattr(args,"hwpx_publication",False):
            from .publication_art import cover_blocks
            if not template and getattr(args, "hwpx_document_format", None):
                options["document_format"] = args.hwpx_document_format
            blocks, art = cover_blocks(blocks,args,originals,Path(directory))
        if template:
            from .hwpx_template import build_hwpx_template

            stats = build_hwpx_template(blocks, str(staged), template, **options)
        else:
            from .hwpx_builder import build_hwpx

            stats = build_hwpx(blocks, str(staged), page_breaks=not args.no_page_breaks and not simple, **options)
        issues = check_hwpx_file(str(staged), template_numbering=stats.get("template_numbering"))
        if issues:
            raise ValueError(" / ".join(f"{item['rule']}: {item.get('msg', '')}" for item in issues[:5]))
        count = stats.get("validate_issues")
        if isinstance(count, int) and count > 0:
            raise ValueError(f"python-hwpx 검증 {count}건: " + " / ".join(stats.get("validate_messages") or [])[:300])
        expected_images = sum(block.type == "image" for block in blocks)
        if stats.get("images_in_file") != expected_images:
            raise ValueError(f"그림 수 불일치 ({stats.get('images_in_file')}/{expected_images})")
        if note_evidence is not None:
            from .common_layout import verify_written_note_cues

            verify_written_note_cues(staged, note_evidence)
        if trace is not None:
            from .automatic_output import format_staged
            def verify_candidate(candidate):
                issues = check_hwpx_file(str(candidate), template_numbering=stats.get("template_numbering"))
                if issues:
                    raise ValueError("자동 편집본의 HWPX 구조를 확인하지 못했습니다.")
                if note_evidence is not None:
                    verify_written_note_cues(candidate, note_evidence)
            stats["editing_layout"] = format_staged(staged, originals, trace, args, verify_candidate,
                                                    stop=CANCEL.is_set, log=log, art=art)
            layout = stats["editing_layout"]
            if getattr(args,"hwpx_publication",False):
                if layout.get("fallback"):
                    raise ValueError("편집 정교화 결과가 검사를 통과하지 못했습니다. 기존 정상본과 진행 기록은 보존했습니다. 편집 이어하기로 다시 시도하세요.")
                extra = sum(len(items) for items in layout.get("figures",{}).values())
                for key in ("images","images_in_file"):
                    stats[key] = stats.get(key,0)+extra
            stats["paragraphs"] += stats["editing_layout"].get("paragraph_delta", 0)
            stats["page_breaks"] = stats["editing_layout"].get("page_breaks", stats["page_breaks"])
        if CANCEL.is_set() and trace is not None:
            raise InterruptedError("문서 저장 중지 · 편집 기록은 유지합니다.")
        write_atomic_with(target, staged.replace)
        if trace is not None and getattr(args,"hwpx_publication",False):
            from .publication_progress import finish
            finish(args,stats["editing_layout"])
        for key in ("list_review_html", "list_review_json"):
            if stats.get(key):
                report = Path(stats[key])
                destination = target.with_name(report.name)
                write_atomic_with(destination, report.replace)
                stats[key] = str(destination)
    return stats


def _write_edited_reports(output, quality, normalization, options):
    quality_path = output.with_name(f'{output.stem}_quality.json')
    write_atomic(quality_path, json.dumps(quality, ensure_ascii=False, indent=2))
    if "editing_layout" in quality:
        from .automatic_output import layout_report
        page_report = quality_path.with_suffix(".html")
        write_atomic(page_report, layout_report(output.name, quality["editing_layout"]))
        log(f"한글 자동 정리 결과와 쪽별 유지 사유 · {page_report}")
    if quality['status'] == 'needs-review':
        log(f"출력 검수 필요: 문자·출전 이상 {len(quality['findings'])}건 · 미확정 제안 {len(quality['unresolved_history'])}쪽 · {quality_path}")
    if normalization is None:
        return
    from .normalization_report import render_normalization_report

    report = output.with_name(f'{output.stem}_normalization.json')
    write_atomic(report, json.dumps(normalization, ensure_ascii=False, indent=2))
    html = report.with_suffix('.html')
    write_atomic(html, render_normalization_report(normalization))
    summary = normalization.get('summary', {})
    complete = normalization.get('complete', True)
    log((f"번체·문맥 교정: 변경 {summary.get('changes', 0)}건 · 확인 필요 {summary.get('review', 0)}건 · 보고 {html}"
         + (' — 미확정 후보는 원문을 유지했습니다.' if not complete else ''))
        if normalization.get('enabled') else '자동 교정: 모든 교정 항목을 꺼서 생략')
    if (normalization.get('reader') or {}).get('disabled'):
        unresolved = summary.get('context_unresolved', 0) + summary.get('yun_ambiguous', 0)
        log(f"  문맥 교정 모델 끔(--no-context-model): 갈리는 후보 {unresolved}건은 원문을 유지했습니다 — 교정 보고 {html}")
    elif not complete:
        log('주의: 문맥으로 확정하지 못한 글자는 원문을 유지했습니다. '
            + ('HWPX 본문의 빨간 글자를 확인하십시오.' if options.mark_pending else '검수 색상이 꺼져 있습니다.'))


def build_outputs(work: Work, doc, records: list[dict], args, interim: bool = False, *, document_stem: str | None = None,
                  note_evidence: list | None = None, source_pdf_out: Path | None = None) -> bool:
    """판독 기록들로 HWPX(+DOCX)를 만든다. interim=True 면 '<이름>_진행중.hwpx' 한 파일만 조용히 만든다(중간 저장)."""
    from .hwpx_output_rules import HwpxOutputRules
    output_rules = HwpxOutputRules.from_args(args)
    if not output_rules.review_colors and not interim:
        args.no_highlight = True
    if not interim and (error := _check_document(args)):
        log(error + ' — 문서를 만들지 않았습니다(판독 기록은 그대로)'); return False
    if not interim:
        args._normalization_incomplete = False
        from .script_detection import mismatch_warning
        try:
            warning = mismatch_warning(records, work.load_state())
        except (OSError, ValueError):
            warning = None
        if warning:
            log(warning)
    if not interim and getattr(args, "layout", None) == "source":
        return _build_source_output(work, doc, records, args, document_stem, source_pdf_out, note_evidence is not None)
    import copy
    as_read, hard = records, False
    try:
        records = copy.deepcopy(records) if interim or note_evidence is not None else _output_records(work, records, args.pdf)
    except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
        log(f'오류: 교정 기록을 적용하지 못했습니다: {exc} — 문서를 만들지 않았습니다.');return False
    if not interim:
        from . import pdf_outline
        prints, line_marks = pdf_outline.fingerprints(records), pdf_outline.line_marks(records)
        records = _chem_output_records(doc, records, args)
    bookmark_policy = 'legacy' if interim else getattr(args, 'hwpx_bookmarks', 'legacy')
    edit_document = not interim and not getattr(args, 'no_document_editing', False)
    auto_layout = not interim and getattr(args, 'layout', None) == 'auto'
    layout = 'flow' if auto_layout else (getattr(args, 'layout', 'page') or 'page')
    preset = None
    if layout == 'flow' and not interim:
        try:
            preset = resolve_preset('basic' if auto_layout else preset_ref(args))
        except PresetError as exc:
            log(f"오류: {exc} — 문서를 만들지 않았습니다. 짜임 규칙을 다시 고르십시오.")
            return False
    template = getattr(args, 'template', None) or (preset.template if preset else None)
    if layout == 'page' and template:
        log("주의: 양식 HWPX 는 내용별 문서(--layout flow)에만 씁니다 — 원본 쪽대로 만들고 양식은 쓰지 않습니다.")
        template = None
    if template and (error := _template_error(template)):
        log(error)
        return False
    if not interim and getattr(args, "mode", None) == "vertical" and getattr(args, "hwpx_auto_layout", False):
        from .page_structure import eligible
        if not any(map(eligible, records)):                    # pages without the places of their columns
            args.hwpx_auto_layout = args.hwpx_publication = False
            log("세로쓰기 · 줄의 위치를 아는 쪽이 없어 편집 정교화 없이 만듭니다.")
    typeset = False
    args._bookmarks = args._page_headings = args._outline_ai = None
    args._outline_arranged = False
    if (not interim and edit_document and layout == 'flow' and not auto_layout and not template
            and getattr(args, 'hwpx_publication', False) and getattr(args, 'hwpx_auto_layout', False)):
        from .automatic_output import applicable
        from .old_readings import as_lines, settle_doubts
        if applicable(args) and getattr(args, "no_highlight", False) and getattr(args, "display", "standard") == "simple":
            for record in records:
                settle_doubts(record)
        if applicable(args) and not getattr(args, 'hwpx_layout_ai', None) and (count := sum(map(as_lines, records))):
            log(f"주의: {count}쪽은 예전 방식으로 읽은 기록입니다. 새 편집에 맞춰 출력하지만, 새 방식으로 다시 읽으면 더 정확합니다(OCR 시작 → [예]).")
    if not interim and not _mark_figures(work, doc, records, args):
        return False
    if (edit_document and layout == 'flow' and not auto_layout and not template and getattr(args, 'hwpx_publication', False)
            and getattr(args, 'hwpx_auto_layout', False)):
        from .automatic_output import applicable
        typeset = applicable(args)
        if typeset and not _structured_records(work, doc, records, args, ask=not interim):
            return False
    if not interim:
        from .page_figures import INSIDE, keep_texts, settle_regions
        if typeset:                                            # publication.apply sets them between its paragraphs
            pdf_outline.keep(work.dir, prints, [r for r in records if r.get("_page_structure")])
            try:
                args._page_headings = pdf_outline.ranked(pdf_outline.known(work.dir, prints, records), len(doc), as_read,
                                                            pdf_outline.document_form(normalization_options(args)))
            except Exception:                              # the document has its own headings
                args._page_headings = ()
            args._outline_ai = _ai_outline(work, args, len(doc))
            for record in records:
                if any("letters" not in figure for figure in record.get("_page_figures") or ()):
                    settle_regions(record)
        else:
            _figure_regions(work, doc, records, args)
        if keep_texts(records, work.dir):
            log(f"원본 그림 찾기 · 그림 안에 인쇄된 글자는 본문에서 빼고 {INSIDE}에 남겼습니다.")
    if not interim and edit_document and getattr(args, "hwpx_publication", False):
        from . import book_font, document_format
        if book_font.FACE in {**document_format.DEFAULTS, **(getattr(args, "hwpx_document_format", None) or {})}.values():
            book_font.ensure(log)
    if edit_document and output_rules.source_typography:
        for record in records:
            if record.get('_output_repairs') or record.get('source_row_layout') == 'measured':
                record['_preserve_repaired_lines'] = True
    automatic_records = None
    if not interim and getattr(args, "hwpx_auto_layout", False):
        from .automatic_output import applicable
        if applicable(args) and not template and edit_document:
            # prepare_records builds its own view. Keep the verified pre-merge
            # geometry for the last formatting pass, including custom work dirs.
            automatic_records = {item["pdf_page"]: item for item in records}
            if getattr(args, "hwpx_publication",False):
                args._publication_dir = work.dir / "publication-progress"
            if bookmark_policy == "legacy":
                bookmark_policy = "headings"
        else:
            log("자동 문단 정리는 기본 편집용 HWPX에 적용합니다. 선택한 문서 설정을 유지합니다.")
    entry_names=set()
    effective_fields = None
    if edit_document:
        from .document_editing import prepare_records
        if not getattr(args,'no_common_layout',False):
            layout_file=work.dir/'document_layout.json'
            if layout_file.is_file():
                try:
                    layout_data=json.loads(layout_file.read_text(encoding='utf-8-sig'))
                    expected={r.get('local_first',{}).get('source_sha256') for r in records}
                    if not re.fullmatch(r'[0-9a-f]{64}',str(layout_data.get('source_sha256',''))) or layout_data.get('source_sha256') not in expected:
                        raise ValueError('원본 지문 불일치')
                    for record in records:
                        record['_verified_layout']=layout_data.get('pages',{}).get(str(record['pdf_page']),{})
                except (OSError,ValueError,TypeError,AttributeError) as exc:
                    log(f'주의: 확인된 문서 배치 파일을 적용하지 못했습니다({type(exc).__name__}). 원본 판독은 유지합니다.')
        from .template_headings import read_template_headings
        from zipfile import BadZipFile
        from xml.etree.ElementTree import ParseError
        title_template = getattr(args, 'template', None) or template
        try:
            template_titles=read_template_headings(title_template,preset) if title_template else None
        except (OSError,ValueError,KeyError,BadZipFile,ParseError) as exc:
            log(f'오류: 양식의 제목 스타일을 읽을 수 없습니다: {exc}');return False
        page_types = None
        if auto_layout:
            from ab_ocr.ocr import OCRCancelled
            from .adaptive_layout import analyze_records
            log('PDF와 OCR 줄 위치를 함께 분석해 제목·문단·표·각주·열을 판정합니다.')
            try:
                page_types = analyze_records(records, doc, stop=CANCEL.is_set)
            except OCRCancelled:
                return False
            log('구조 판정: ' + ' · '.join(f'{kind} {len(numbers)}쪽' for kind, numbers in page_types.items()))
        if preset and preset.page_types:
            from ab_ocr.ocr import stable_file_sha256
            if preset.page_types['source_sha256'] == stable_file_sha256(args.pdf):
                page_types = preset.page_types['pages']
            else:
                log('책별 규칙의 쪽 유형은 분석한 PDF의 배열을 사용합니다. 현재 PDF에서 배치를 다시 판별합니다.')
        if preset:
            effective_fields = preset.field_labels
            if preset.source_sha256 and effective_fields is None:
                from .rule_layout_scan import saved_ocr_fields
                effective_fields = saved_ocr_fields(records)
                if effective_fields:
                    log('이 PDF의 판독에서 반복된 문단 표지: ' + ', '.join(effective_fields))
        measured_view = [r for r in records if r.get('_page_structure')]     # already paragraphs and list entries, in reading order
        records,entry_names=prepare_records([r for r in records if not r.get('_page_structure')],common_layout=not getattr(args,'no_common_layout',False),
                                          citation=preset.citation if preset else None, headings=preset.headings if preset else None,
                                          template_headings=template_titles, source_pdf=doc, page_types=page_types,
                                          infer_entries=bool(preset and preset.entry), output_rules=output_rules,
                                          field_labels=effective_fields,
                                          adaptive=auto_layout or bool(preset and preset.source_sha256),
                                          auto_layout=auto_layout,
                                          source_lines=getattr(args, '_source_layout_lines', None))
        if measured_view:
            records = sorted([*records, *measured_view], key=lambda r: r['pdf_page'])
    steps = len(records) + 1                                    # 쪽마다 도판 자르기 + 문서 조립 한 번
    if not interim:
        progress("build", 0, steps)
    for k, rec in enumerate(records, 1):
        n = rec["pdf_page"]
        if not interim:
            progress("build", k - 1, steps)
        if any((region.get('kind') or region.get('k')) in IMAGE_KINDS
               for region in rec['merged'].get('regions', ())):
            work.crops_dir.mkdir(parents=True, exist_ok=True)
            img, _ = _load_page_image(work, doc, n, args.dpi)
            with img:
                new_crops = make_crops(work, rec, img)
        else:
            new_crops = {}
        if new_crops != (rec.get("crops") or {}):
            rec["crops"] = new_crops
            # Derived document crops belong to this output view. Never save
            # corrected text or inferred paragraph boundaries over raw OCR.
    if not interim:
        progress("build", len(records), steps)                  # 쪽 다 함 → 이제 문서 조립
    whole = len(records) == len(doc)
    ctx = None
    gstats: dict = {}
    if not interim and not getattr(args, "no_context", False):
        ctx = context_snapshots(work, records)
    if interim:
        chunks = [records]
    else:
        if not whole:
            log(f"build: 판독 기록이 있는 {len(records)}쪽만 문서에 넣음 (PDF 전체 {len(doc)}쪽). 전체를 만들려면 쪽 범위를 비우고 HWPX 만들기에서 판독을 이어 가십시오.")
        chunks = [records[i:i + args.split] for i in range(0, len(records), args.split)] if getattr(args, "split", 0) and args.split > 0 else [records]
    written = []
    review_counts = dict(marks=0, findings=0, pending_proposals=0, missing_styles=0)
    missing_styles = set()
    norm_options = normalization_options(args) if not interim else None
    if norm_options is not None and not getattr(args, "hwpx_original_text", False):
        from dataclasses import replace
        from .glyph_rules import load as load_glyph_rules
        change, mixed = load_glyph_rules(work.dir)
        norm_options = replace(norm_options, glyph_rules=change or None, glyph_keep=frozenset().union(*mixed))
    normalize = norm_options is not None and norm_options.enabled
    resolver = resolver_meta = None
    if normalize:
        from .normalization import normalize_blocks
        resolver, resolver_meta = _normalization_resolver(work, args)
    if preset:
        log(f"짜임 규칙: {preset.label} ({preset.ref})")
    bold = None; bold_measured = False
    want_bold = layout == "flow" and not interim and not getattr(args, "no_bold", False)
    if want_bold and not template:                                      # 기본 모양은 쓰임별 스타일이 없다 — 쪽 그림을 다 그려 재는 몇 분을 아낀다
        log("획 굵기: 양식 없이 만드는 문서에는 굵은 글씨 구분이 보이지 않아 재지 않습니다(양식 HWPX 를 고르면 잽니다).")
    elif want_bold and preset.entry is None:                            # 굵은/보통 글씨의 쓰임도 약재명 떼기도 없으면 재도 쓸 데가 없다(emphasis 는 entry 가 있어야 쓴다)
        log(f"획 굵기: 짜임 규칙 '{preset.label}' 에는 굵은 글씨 해석이 없어 재지 않습니다.")
    elif want_bold:
        if preset.emphasis is None:                                     # 굵기는 쓰지 않지만 판독이 빠뜨린 약재명 뒤 빈칸(gap)은 같은 쪽 그림에서 잰다
            log(f"획 굵기: 짜임 규칙 '{preset.label}' 에는 굵은 글씨 해석이 없지만, 판독이 빠뜨린 약재명 뒤 빈칸을 쪽 이미지에서 재려고 잽니다(--no-bold 로 끔).")
        from .structure import measure_bold
        from .pdfio import page_frame
        state_mode = work.load_state().get("mode")

        def pages_for_bold():
            for rec in records:
                n = rec["pdf_page"]
                mode = rec.get("mode") if rec.get("mode") in ("vertical", "horizontal_zh") else state_mode
                img, _ = _load_page_image(work, doc, n, args.dpi)
                with DOC_LOCK:
                    frame = page_frame(doc, n, prefer_embedded=rec.get("image_frame") != "full-page")
                yield n, PageReading.model_validate(rec["merged"]), img, frame, mode != "horizontal_zh"
        t0 = time.time()
        bold, binfo = measure_bold(pages_for_bold(), log=log)
        log(f"획 굵기: {binfo['pages']}쪽 {binfo['chars']:,}자 · 중앙값 {binfo['median']} · 굵은 글자가 있는 문단 {binfo['bold_paragraphs']}개 ({time.time() - t0:.0f}초)")
        bold_measured = bool(bold) and binfo.get("chars", 0) > 0        # 재지 못했으면(글자층 없음 등) '굵은 글자 없음' 을 본경 아님으로 읽지 않는다
    simple_display = getattr(args, "display", "standard") == "simple" and not interim
    from .output_names import next_document_path
    if not interim and document_stem is None:
        document_stem = args.out or next_document_path(work.out_dir, args.pdf, ".hwpx").stem
    for ci, chunk in enumerate(chunks):
        blocks = assemble_blocks(chunk, join_pages=not args.no_join_pages, whole_offset=args.whole_offset,
                                 check_list=getattr(args, "check_list", "none") or "none", grades=not interim,
                                 context=ctx, memo_mode=getattr(args, "memo", "none") or "none",
                                 legend=not args.no_highlight, stats=gstats, layout=layout if not interim else "page", bold=bold,
                                 display=simple_display and "simple" or "standard",edit_paragraphs=edit_document)
        if layout == "flow" and not interim:
            from .structure import apply_structure
            blocks, roles = apply_structure(blocks, preset, bold_measured=bold_measured)
            names = {"chapter": "장 제목", "section": "절 제목", "subsection": "소제목", "entry": "약재명", "body": "본문", "bonjing": "본경",
                     "bielu": "별록", "commentary": "주석", "small": "소주", "caption": "그림·표 제목", "note": "작업 표시",
                     "page_split": "쪽 첫머리에서 가른 조문"}
            log("내용별 짜임: " + " · ".join(f"{names.get(k, k)} {v}" for k, v in roles.items())
                + (f" · 쪽 머리말로 보고 뺀 제목 {gstats['running_heads']}" if gstats.get("running_heads") else ""))
            heads = gstats.get("running_head_texts") or []               # 어떤 글을 머리말로 보고 뺐는지 — 장 제목을 잘못 뺐으면 여기서 보인다
            if heads:
                from collections import Counter
                top = Counter(t for _, t in heads).most_common(6)
                log("뺀 머리말 글: " + " · ".join(f"{t}×{c}" if c > 1 else t for t, c in top) + (" …" if len(set(t for _, t in heads)) > 6 else ""))
        if not interim and args.append_report and ci == len(chunks) - 1 and not simple_display:
            blocks.append(Block(type="report", text=make_report(work, len(doc))))
        if interim:
            from .output_names import book_stem
            stem = f"{book_stem(work.out_dir, args.pdf)}_진행중"
        else:
            stem = document_stem + (f"_{ci + 1:02d}" if len(chunks) > 1 else "")
        out_h = work.out_dir / f"{stem}.hwpx"
        if template and out_h.resolve()==Path(template).resolve():
            log('오류: 출력 문서는 양식 파일과 다른 이름으로 저장해야 합니다.');return False
        t0 = time.time()
        norm_report = None
        if normalize:
            blocks, norm_report = normalize_blocks(blocks, resolver=resolver, options=norm_options)
            norm_report["enabled"] = True
            norm_report["reader"] = dict(resolver_meta)
            norm_report["output"] = out_h.name
            if norm_report["options"].get("printed_traditional"):
                log("  한자: 이미 번체로 인쇄된 문서 — 간체→번체 변환과 문맥 치환을 하지 않고 인쇄된 글자를 유지(간체에만 있는 글자는 번체로)")
            if resolver_meta.get("error") or resolver_meta.get("cancelled"):
                norm_report["complete"] = False
            if not resolver_meta.get("disabled"):                          # 모델을 일부러 끈 것은 미완료로 알리지 않는다(보고서에는 남음)
                args._normalization_incomplete |= not norm_report.get("complete", True)
        elif not interim:
            norm_report = {"schema_version": 1, "enabled": False, "complete": True,
                           "output": out_h.name, "summary": {"changes": 0, "review": 0}}
        if edit_document:
            from .document_editing import format_blocks, clean_output_blocks
            # Names were collected before normalization; add the converted
            # forms too, without touching the source name inventory.
            from .collate.zh import _cc
            from .korean_forms import korean_forms
            names=entry_names | {_cc('s2t').convert(n) for n in entry_names}
            if norm_options and norm_options.korean_forms:
                names |= {korean_forms(n) for n in names}
            fields = effective_fields
            if fields and normalize:
                variants = set(fields)
                if norm_options.traditional:
                    variants.update(_cc('s2t').convert(label) for label in fields)
                if norm_options.korean_forms:
                    variants.update(korean_forms(label) for label in list(variants))
                fields = sorted(variants, key=lambda label: (-len(label), label))
            blocks,edit_stats=format_blocks(blocks,names,punctuation=bool(norm_options and norm_options.punctuation),
                                            titles=template_titles, output_rules=output_rules, field_labels=fields,
                                            measured={r['pdf_page'] for r in chunk if r.get('_page_structure')})
            blocks=clean_output_blocks(blocks, keep_anchors=bool(preset and preset.source_sha256))
            if not getattr(args,'no_common_layout',False):
                from .common_layout import apply_common_layout
                front_pages = {r['pdf_page'] for r in chunk if r.get('_source_front_page')}
                blocks,layout_stats=apply_common_layout(
                    blocks, front_pages=front_pages, break_front_pages=output_rules.front_pages,
                    mark_note_transitions=bool(output_rules.footnote_groups and
                                               (note_evidence is not None or preset and preset.source_sha256)))
                edit_stats['common_layout']=layout_stats
                edit_stats['common_layout_review']=[dict(page=r['pdf_page'],**item) for r in chunk for item in r.get('_common_layout_review',())]
                log(f"공통 편집: 제목 가운데 {layout_stats['centered_headings']}개 · 책/권/장 새 쪽 {layout_stats['chapter_page_breaks']}개"
                    f" · 내지·서문 등 새 쪽 {layout_stats['front_page_breaks']}개")
            excluded=[dict(page=r['pdf_page'],**item) for r in chunk for item in r.get('_document_excluded',())]
            edit_stats['excluded_marginalia']=excluded
            narrowed = {str(r['pdf_page']): r['_narrowed_local_disagreements']
                        for r in chunk if r.get('_narrowed_local_disagreements')}
            edit_stats['narrowed_local_disagreements'] = narrowed
            if narrowed:
                log(f"검수 표시 정리: 엔진의 대응이 어긋난 넓은 표시 {sum(narrowed.values())}자 · {len(narrowed)}쪽")
            edit_stats['navigation_bookmarks'] = (sum(b.type == 'heading' and bool(b.text.strip()) for b in blocks)
                                                  if bookmark_policy == 'headings' else 0)
            if norm_report is not None:
                norm_report['document_editing']=edit_stats
            log(f"문단·공백 정리: 약재 {edit_stats['entries']}개 · 빈 줄 {edit_stats['blank_paragraphs']}개 · 문단 안 줄바꿈 {edit_stats['removed_line_breaks']}개 제거")
        chunk_evidence = None
        if not interim:
            if note_evidence is not None:
                from .common_layout import note_transition_evidence
                chunk_evidence = note_transition_evidence(blocks, chunk,
                                                          set((page_types or {}).get('각주', ())) if edit_document else ())
                note_evidence.extend(chunk_evidence)
            from .output_recovery import quality_report
            quality=quality_report(blocks,chunk)
            if auto_layout:
                quality['automatic_layout'] = [dict(page=r['pdf_page'], **r['_automatic_layout'])
                                               for r in chunk if '_automatic_layout' in r]
            review_counts['findings'] += len(quality['findings'])
            review_counts['pending_proposals'] += sum(item['pending_proposals'] for item in quality['unresolved_history'])
        try:
            st = _save_edited_hwpx(out_h, blocks, args, template=template if not interim else None,
                                   preset=preset, simple=simple_display, edited=edit_document, source_records=chunk,
                                   bookmark_policy=bookmark_policy,
                                   review_letters=output_rules.review_letters and not interim,
                                   note_evidence=chunk_evidence,
                                   originals=([automatic_records[r["pdf_page"]] for r in chunk]
                                              if automatic_records is not None else None))
            if st.get("editing_layout") is not None:
                quality["editing_layout"] = st["editing_layout"]
                hard = hard or getattr(args, "hwpx_publication", False) and _hard_to_edit(st["editing_layout"])
        except Exception as exc:
            if getattr(args,"_publication_progress",None):
                args._publication_progress.close()
                args._publication_progress = None
            if CANCEL.is_set() and not interim and getattr(args,"hwpx_publication",False):
                log("편집을 중지했습니다. 저장된 OCR과 편집 기록으로 이어갈 수 있습니다.")
                return False
            template_name = f" (양식 {Path(template).name})" if template and not interim else ""
            log(f"오류: HWPX 저장·검증 실패: {out_h.name}{template_name} · {type(exc).__name__}: {exc}")
            from ab_ocr.ocr import OCRCancelled
            # A stop is a stop, and a good document made before stays the result of this name.
            if (not interim and automatic_records is not None and getattr(args, "hwpx_publication", False)
                    and not isinstance(exc, (OCRCancelled, InterruptedError)) and not out_h.exists()):
                return _source_look(work, doc, as_read, args, document_stem, note_evidence is not None) is not None
            return False
        if template and not interim:
            log(f"양식 {Path(template).name}: " + " · ".join(f"{k}→{v}" for k, v in st["styles"].items())
                + (f" · 양식에 없어 바탕글로: {', '.join(st['missing'])}" if st["missing"] else "") + f" · 원본 쪽 책갈피 {st['bookmarks']}개")
            td = st.get("template_dropped") or {}
            missing_styles.update(st["missing"])
            if any(td.get(k) for k in ("headers", "footers", "sections")):
                log(f"양식에서 뺀 것: 머리말 {td.get('headers', 0)}·꼬리말 {td.get('footers', 0)}·구역 {td.get('sections', 0)}")
        if st.get('source_list_columns'):
            log(f"원본 목록 배치: {st['source_list_columns']}구간의 단 구성 적용 · 문헌·저자 {st.get('source_bibliography_rows',0)}항목을 원본의 채움선 모양에 따라 정렬")
        if st.get('source_contents_rows'):
            log(f"원본 목차 배치: 제목·점선 탭·다열 목록 {st['source_contents_rows']}줄을 배치했습니다.")
        if st.get('source_list_unresolved'):
            log(f"원본 목록 배치: 대응·단 구성·채움선이 불확실한 {st['source_list_unresolved']}구간은 기존 배치 유지")
        if st.get('toc_alignment_skipped'):
            log(f"목록 탭: 원본 채움선 또는 단 너비를 확정하지 못한 {st['toc_alignment_skipped']}항목은 기존 모양 유지")
        if st.get('source_list_missing'):
            log(f"목록 누락 확인: 원본에 있으나 출력에서 찾지 못한 항목 {st['source_list_missing']}개 — 확인 보고서에 원본 위치를 기록했습니다")
        if st.get('list_review_html'):
            log(f"목록 정렬 확인 보고: {st['list_review_html']}")
        size_mb = out_h.stat().st_size / 1e6
        if interim:
            log(f"  중간 저장: {out_h.name} ({len(chunk)}쪽, {size_mb:.1f}MB, {time.time() - t0:.0f}초)")
            continue
        written.append(out_h)
        review_counts['marks'] += st['marks']
        log(f"build: HWPX {out_h} ({size_mb:.1f}MB, {time.time() - t0:.0f}초) · 쪽 {len(chunk)} · 문단 {st['paragraphs']} 제목 {st['headings']} 표 {st['tables']} 그림 {st['images']}(파일 안 {st['images_in_file']}) · 의심 표시 {st['marks']}곳 · 쪽 나누기 {st['page_breaks']} · 구조 검사 이상 없음")
        try:
            _write_edited_reports(out_h, quality, norm_report, norm_options)
        except OSError as exc:
            log(f"오류: 검증한 HWPX는 저장했으나 편집 보고서를 저장하지 못했습니다: {exc}")
            return False
        if args.docx:
            from .docx_builder import build_docx
            out_d = work.out_dir / f"{stem}.docx"
            sd = build_docx(blocks, str(out_d), min_mm=args.figure_min_mm, large_min_mm=args.figure_large_min_mm,
                            highlight=not args.no_highlight, page_breaks=not args.no_page_breaks, memos=getattr(args, "memo", "none") != "inline")
            log(f"build: DOCX {out_d} · {sd}")
    if not interim and gstats:
        anyc = next(iter((ctx or {}).values()), {})
        quiet = (getattr(args, "memo", "none") or "none") == "none" and gstats.get("notices")
        log(f"등급: 초록 {gstats.get('green', 0)} · 파랑 {gstats.get('blue', 0)} · 문맥 밑줄 {gstats.get('red_ctx', 0)} · 쪽 고지 {gstats.get('notices', 0)}"
            + ("(색상만 표시 — 문서에는 넣지 않음, 검수 화면에서 확인)" if quiet else "")
            + (f" · 3차 확정 위치 못 찾음 {gstats['unmapped']}" if gstats.get("unmapped") else "")
            + (f" · 3차와 다른 대목 어긋남 {gstats['conflict']}" if gstats.get("conflict") else "")
            + (f" · 문맥 바탕 {anyc.get('corpus_chars', 0):,}자/{anyc.get('corpus_pages', 0)}쪽(1차·2차 일치 글)" if ctx else " · 문맥 추정 끔")
            + (" — 검수 등급과 미확정 한자 선택은 본문 색상으로 표시" if not args.no_highlight else " — 검수 색상 끔"))
    if not interim:
        if getattr(args, "_bookmarks", None):
            pdf_outline.keep_document(work.dir, prints, args._bookmarks, line_marks, args._outline_arranged)
        review_counts['missing_styles'] = len(missing_styles)
        if hard and (look := _source_look(work, doc, as_read, args, document_stem, note_evidence is not None)):
            written.append(look)
        try:
            work.record_document_build((rec["pdf_page"] for rec in records), layout='auto' if auto_layout else layout,
                                       outputs=written, template=template or "", preset=preset.ref if preset else "",
                                       review=review_counts)
        except OSError as exc:
            log(f"오류: 검증한 HWPX는 저장했으나 완료 상태를 기록하지 못했습니다: {exc}")
            return False
        progress("build", steps, steps)
    return True


def preset_ref(args) -> str:
    """내용별 짜임 규칙의 이름: --preset, 없으면 예전 --structure 값(auto=kaibao · bencao=kaibao 약재명 늘 · none=regions), 없으면 기본 regions."""
    return getattr(args, "preset", None) or getattr(args, "structure", None) or DEFAULT_PRESET


def normalization_options(args):
    """CLI·창에서 고른 자동 교정 항목. 사용하지 않는 규칙 파일은 읽지 않는다."""
    from .normalization import NormalizationOptions, load_punctuation_rules
    enabled = not (getattr(args, "no_normalize", False) or getattr(args, "hwpx_original_text", False))
    punctuation = enabled and not getattr(args, "no_punctuation", False)
    path = getattr(args, "punctuation_rules", None)
    rules = load_punctuation_rules(path) if punctuation and path else None
    from .hanja_rules import load_hanja_rules
    hanja_path = getattr(args, 'hanja_rules', None)
    hanja_enabled = enabled and (not getattr(args, 'no_traditional', False) or not getattr(args, 'no_korean_forms', False))
    hanja = load_hanja_rules(hanja_path) if hanja_enabled and hanja_path else None
    return NormalizationOptions(traditional=enabled and not getattr(args, "no_traditional", False),
                                yun=enabled and not getattr(args, "no_yun", False),
                                punctuation=punctuation, punctuation_rules=rules,
                                hanja_rules=hanja,
                                yu_policy=getattr(args,'yu_policy','classical'),
                                korean_forms=enabled and not getattr(args, "no_korean_forms", False),
                                editorial_simplified=not getattr(args,'no_document_editing',False),
                                mark_pending=not getattr(args,'no_highlight',False))


def _template_error(template) -> str | None:
    import zipfile
    from .ziplimits import check_archive
    if not Path(template).is_file():
        return f"오류: 양식 HWPX 가 없습니다: {template}"
    try:
        with zipfile.ZipFile(template) as archive:
            check_archive(archive)
            for part in ("Contents/header.xml", "Contents/section0.xml"):
                if part not in archive.namelist():
                    return f"오류: 양식 HWPX에 {part} 파일이 없습니다: {template}"
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return f"오류: 양식 HWPX를 열 수 없습니다: {template} ({exc})"
    return None


def _check_document(args) -> str | None:
    """문서 설정(--template·--preset)을 모델을 부르기 전에 검사한다: 양식 파일이 없거나 원본 쪽대로(--layout page)와 함께 주었거나,
    --preset 과 예전 --structure 를 함께 주었거나, 내용별(--layout flow)인데 짜임 규칙을 쓸 수 없으면 오류 글, 괜찮으면 None.
    (전에는 문서 조립 단계에서 알리고 양식 없이 계속 만들었다 — 문맥 교정 호출을 다 쓴 뒤에 원하지 않은 문서가 나온다.)
    원본 쪽대로에서는 짜임 규칙을 보지 않는다(쓰지 않는 규칙 파일이 없어도 막지 않게)."""
    template = getattr(args, "template", None)
    if appearance := getattr(args, "hwpx_document_format", None):
        from .automatic_output import applicable
        if not getattr(args, "hwpx_publication", False) or not applicable(args):
            return "문서 서식은 가로쓰기 기본 편집용 HWPX(--layout flow --hwpx-publication)에 적용하세요. 양식과 원문 유지 설정도 확인하세요."
        if appearance.get("review") is False:
            args.no_highlight = True
        if "body" in appearance:
            args.hwpx_body_pt = appearance["body"]
        if "line" in appearance:
            args.hwpx_line_percent = appearance["line"]
    if getattr(args, "hwpx_publication", False):
        args.hwpx_auto_layout = True
    if getattr(args,"hwpx_resume",False) or getattr(args,"hwpx_repair_ai",None) or getattr(args,"hwpx_repair_pages",""):
        from .publication_progress import validate_options
        if error := validate_options(args):
            return error
    if getattr(args, "hwpx_design_instruction", "") and (
            not getattr(args, "hwpx_layout_ai", None) or len(args.hwpx_design_instruction)>1200):
        return "배치 설계 지시는 대표 쪽과 AI를 지정하고 1,200자 이내로 입력하세요."
    if getattr(args, "hwpx_layout_ai", None) or getattr(args, "hwpx_layout_pages", ""):
        from .automatic_output import validate_request
        if error := validate_request(args):
            return error
    flow = (getattr(args, "layout", "page") or "page") == "flow"
    if getattr(args, "mixed_line_recheck", False) and getattr(args, "layout", None) != "source":
        return "혼용 정밀 재인식 HWPX에는 원본 배치(--layout source)를 선택하세요."
    if getattr(args, "layout", None) == "source":
        if Path(args.pdf).suffix.lower() != ".pdf":
            return "원본 배치 HWPX는 PDF 입력에 적용됩니다. 이미지 입력에는 다른 짜임을 선택하세요."
        if getattr(args, "mode", None) == "vertical":
            return "원본 배치 HWPX는 가로쓰기 PDF에 적용됩니다. 세로쓰기에는 다른 짜임을 선택하세요."
        if getattr(args, "docx", False) or getattr(args, "split", 0):
            return "원본 배치 HWPX는 한 권을 한 HWPX로 만듭니다. DOCX 또는 나눠 저장하려면 다른 짜임을 선택하세요."
    if template and not flow:
        return f"오류: 양식 HWPX 는 내용별 문서(--layout flow)에만 씁니다 — 짜임을 내용별로 바꾸거나 양식 칸을 비우십시오: {template}"
    if getattr(args, "preset", None) and getattr(args, "structure", None):
        return "오류: --preset 과 예전 이름 --structure 를 함께 주었습니다 — --preset 하나만 쓰십시오."
    if flow:
        try:
            selected_rule=resolve_preset(preset_ref(args))
            if selected_rule.source_sha256:
                from ab_ocr.ocr import stable_file_sha256
                if selected_rule.source_sha256 != stable_file_sha256(args.pdf):
                    return '오류: 분석 규칙의 원본과 현재 PDF가 다릅니다. 이 책 설정에서 현재 PDF를 분석하십시오.'
            template = template or selected_rule.template
        except (OSError, PresetError) as e:
            return f"오류: {e}"
    if template:
        error = _template_error(template)
        if error:
            return error
    try:
        normalization_options(args)
    except ValueError as e:
        return f"오류: {e}"
    return None


@_document_command
@_from_folder
def cmd_build(args, work: Work | None = None, doc=None):
    reuse = getattr(args, "reuse_records", False)
    if reuse:
        work = work or Work(args.pdf, args.work, initialize=False)
        if not work.source_matches():
            log("기존 OCR 재사용 중단: 선택한 PDF가 판독 당시 원본과 일치하지 않습니다. 원본 PDF와 작업자료 폴더를 확인하십시오. 기존 기록은 이동하지 않았습니다.")
            return 2
        args.no_context_model = True
    if (getattr(args, "layout", None) == "source" and getattr(args, "mode", None) == "vertical"
            and not getattr(args, "mixed_line_recheck", False)):
        # The run found out itself that the book is vertical, and has read it: a document it can have, not a refusal.
        from copy import copy
        args = copy(args)
        args.layout = "page"
        log("세로쓰기 책이라 원본 배치 대신 검수용 쪽 배치로 HWPX를 만듭니다.")
    bad = _check_document(args)
    if bad:
        log(bad); return 2
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work)
    if not reuse:
        work.ensure_source()
    from .old_way import settle_quietly
    settle_quietly(work, log)
    pages = parse_pages(args.pages, len(doc))
    records = work.records(pages, repair=not reuse)
    if not records:
        log("build: 판독 기록이 없습니다. 먼저 read 를 실행하십시오."); return 2
    if (getattr(args, "layout", None) == "source" and not getattr(args, "mixed_line_recheck", False)
            and getattr(args, "mode", "auto") in (None, "auto", "vertical")
            and any(record.get("mode") == "vertical" for record in records)):
        from copy import copy
        args = copy(args)
        args.layout = "page"
        log("세로쓰기 판독이 있어 검수용 쪽 배치로 HWPX를 만듭니다.")
    with_pdf = getattr(args, "textlayer_pdf", False)
    source_review = getattr(args, 'source_review', False)
    document_stem = None
    if with_pdf or source_review:
        from .output_names import next_document_path
        document_stem = args.out or next_document_path(work.out_dir, args.pdf, ".hwpx").stem
    reviewed, note_evidence = None, None
    if source_review:
        from ab_ocr.ocr import OCRCancelled
        from .source_review import review_records
        protected, saved = set(), {}
        try:
            current = _output_records(work, records, args.pdf, protected_pages=protected, comparison_runs=saved)
            protected.update(r['pdf_page'] for r in current if r.get('_output_repairs'))
            if getattr(args, "mixed_line_recheck", False):
                current = _refine_output_records(work, doc, current, args, protected, reread=True)
            records, reviewed = review_records(work, doc, current, args, saved=saved, protected=protected,
                                               should_stop=CANCEL.is_set, log=log,
                                               step=lambda done, total: progress('source-review', done, total))
        except OCRCancelled:
            log('원본 대조를 중지했습니다. 저장된 판독과 이전 출력은 그대로입니다.')
            return 130
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f'오류: 원본 대조를 완료하지 못했습니다({type(exc).__name__}: {str(exc)[:180]}).')
            return 2
        if CANCEL.is_set():
            return 130
        if not work.source_matches():
            log('원본 PDF가 바뀌어 두 문서의 생성을 중단했습니다. 저장된 판독은 보존했습니다.')
            return 2
        note_evidence = []
    source_layout = getattr(args, "layout", None) == "source"
    opts = {"source_pdf_out": work.out_dir / f"{document_stem}.pdf"} if with_pdf and source_layout else {}
    ok = build_outputs(work, doc, records, args, document_stem=document_stem, note_evidence=note_evidence, **opts)
    from .output_names import book_stem
    interim = work.out_dir / f"{book_stem(work.out_dir, args.pdf)}_진행중.hwpx"
    if not reuse and ok and interim.exists():
        try: interim.unlink(); log("  진행중 파일을 지움(최종 문서가 만들어짐)")
        except OSError: pass
    if CANCEL.is_set():
        return 130
    if with_pdf and not source_layout:
        try:
            pdf_rc = make_textlayer(args, work, pages, out=work.out_dir / f"{document_stem}.pdf", report=False,
                                    output_records=records if source_review else None)
        except Exception as e:
            log(f"오류: 검색 가능한 PDF를 만들지 못했습니다({type(e).__name__}: {str(e)[:120]}).")
            pdf_rc = 1
        if pdf_rc == 130:
            return 130
        if pdf_rc and ok:
            log("주의: HWPX는 출력 폴더에 저장했습니다. 검색 가능한 PDF 만들기만 실패했습니다.")
        ok = ok and pdf_rc == 0
    if reviewed is not None:
        from .common_layout import audit_note_transitions
        from .source_review import write_report
        missing = sorted(set(pages) - {r['pdf_page'] for r in records})
        boundaries = audit_note_transitions(note_evidence)
        path = work.out_dir / f'{document_stem}_원본대조.html'
        write_report(path, reviewed, boundaries, missing, ok=ok)
        log(f'원본 대조·각주 경계 검수 보고서: {path}')
    return (5 if getattr(args, "_normalization_incomplete", False) else 0) if ok else 1


# ---------- textlayer ----------
def _save_textlayer_diagnostics(work, pdf, out, pages, details):
    """What was written and what was read back on the pages that failed the text-layer check (JSON)."""
    try:
        work.textlayer_dir.mkdir(parents=True, exist_ok=True)
        target = work.textlayer_dir / f"verification-{time.strftime('%Y%m%d-%H%M%S')}.json"
        write_atomic(target, json.dumps({"source": Path(pdf).name, "output": Path(out).name,
                                         "pages_without_new_layer": sorted(pages), "pages": details,
                                         "note": "written/read: 넣은 글과 다시 읽은 글(빈칸 제외)의 처음 다른 자리 주변"},
                                        ensure_ascii=False, indent=1))
        return target
    except OSError:
        return None


def make_textlayer(args, work: Work, pages: list[int], out: str | Path | None = None, report: bool = True, *, output_records=None) -> int:
    """검색 가능한 PDF: 판독 기록(merged)의 글을 원본 PDF 쪽 위에 보이지 않는 글자층으로 넣어 새 PDF 로 저장한다(원본은 그대로, 모델 호출 없음).
    글자 자리는 판독에 쓴 쪽 이미지에서 잰다(textlayer.plan_page). 판독 기록이 있는 쪽만 넣고, 그 쪽에 있던 다른 OCR 의 숨은 글자층은
    지운다(--keep-old-layer 면 둠). report=False 면 진행 막대에 알리지 않는다(문서 만들기에 붙어 돌 때)."""
    from ab_ocr.ocr import OCRCancelled
    from .textlayer import searchable_pdf, TextlayerCancelled, TextlayerVerificationError
    from .pdfio import page_frame
    protected = set()
    if output_records is None:
        from .old_way import settle_quietly
        settle_quietly(work, log)
    precise = getattr(args, "mixed_line_recheck", False)
    records = output_records
    if records is None:
        try:
            records = _output_records(work, work.records(pages, repair=False), args.pdf,
                                      protected_pages=protected, include_automatic=precise, should_stop=CANCEL.is_set)
        except OCRCancelled:
            log("중지: 문자 PDF에 사용할 교정 기록 확인을 멈췄습니다. 기존 파일은 보존했습니다.")
            return 130
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            log(f"문자 PDF에 사용할 교정 기록을 읽지 못했습니다: {exc}")
            return 2
    if not records:
        log("검색 가능한 PDF: 판독 기록이 없습니다. 먼저 [HWPX 만들기](run) 이나 read 를 실행하십시오."); return 2
    from .output_names import next_document_path
    if out is None and getattr(args,'pdf_only',False): out=getattr(args,'out',None)
    out = Path(out) if out else next_document_path(work.out_dir, args.pdf, ".pdf")
    if out.is_file() and Path(args.pdf).is_file() and out.samefile(args.pdf):
        log("오류: 문자 PDF 저장 경로가 원본과 같습니다. 새 파일 이름을 지정하십시오.")
        return 2
    state_mode = work.load_state().get("mode")
    dpi = getattr(args, "dpi", 300)
    doc = open_pdf(args.pdf)                                  # 글자층을 넣을 새 사본: 다른 단계가 쓰는 문서 객체는 건드리지 않는다
    copied = False

    def original():
        """An untouched copy of the original; of a damaged one that could not be saved, its pages in a new PDF."""
        opened = open_pdf(args.pdf)
        if not copied:
            return opened
        from .pdfio import rebuilt
        try:
            clean, lost = rebuilt(opened)
        finally:
            opened.close()
        if lost:
            log(f"  주의: 원본 PDF가 깨져 {', '.join(map(str, lost))}쪽은 문자 PDF에 그림 없이 빈 쪽으로 들어갑니다.")
        return clean

    def write():
        return searchable_pdf(doc, todo, page_data, out, strip_old=not getattr(args, "keep_old_layer", False), log=log,
                              step=lambda d, t: progress('textlayer', d, t), should_stop=CANCEL.is_set, save_already_searchable=True, outline=outline, spread=spread)

    try:
        if precise or output_records is None:
            try:
                records = _refine_output_records(work, doc, records, args, protected, reread=precise)
            except OCRCancelled:
                return 130
        records = {record["pdf_page"]: record for record in records}
        todo = [n for n in sorted(records) if n <= len(doc)]

        def page_data(n: int):
            rec = records[n]
            mode = rec.get("mode") if rec.get("mode") in ("vertical", "horizontal_zh") else state_mode
            if rec.get("image_frame") == "full-page":
                from .local_reading import render_for_record
                img, frame = render_for_record(work, doc, n, dpi, rec)
            else:
                img, _ = _load_page_image(work, doc, n, dpi)
                frame = page_frame(doc, n)
            return PageReading.model_validate(rec["merged"]), img, frame, mode != "horizontal_zh"
        from . import pdf_outline
        try:
            outline, source = pdf_outline.make([records[n] for n in todo], doc, work.dir, lambda n: _load_page_image(work, doc, n, dpi)[0],
                                               Path(args.pdf).stem, CANCEL.is_set, getattr(args, "bookmarks", None) or "auto", _ai_outline(work, args, len(doc)))
        except InterruptedError:
            log("중지: 검색 가능한 PDF 만들기를 멈췄습니다. 판독 기록은 보존되어 다시 실행할 수 있습니다.")
            return 130
        found = pdf_outline.summary(outline)
        log(f"  책갈피 {len(outline)}개 · " + {"원본": "원본 PDF의 책갈피를 살립니다.", "제목": "판독한 제목으로 만듭니다.",
                                               "새로": "원본 PDF의 책갈피 대신 판독한 제목으로 새로 만듭니다.",
                                               "쪽": "제목을 찾지 못해 쪽 번호로 만듭니다."}[source] + (f" {found}" if found else ""))
        taken = sum(1 for row in outline if len(row) > 4 and row[4].get("own"))
        added = sum(1 for row in outline if len(row) == 4 and isinstance(row[3], dict) and row[3].get("added"))
        if added:
            log(f"  기존 책갈피와 같은 형식으로 빠진 책갈피 {added}개를 채웠습니다.")
        if taken:
            log(f"  원본 PDF에 있던 책갈피 {taken}개의 이름과 위치, 색·굵기, 번호 적는 방식을 참고했습니다.")
        if source in ("제목", "새로") and pdf_outline.LIST not in found:
            log("  목차와 색인을 찾지 못해 책갈피에 넣지 못했습니다. 책에 있으면 그 쪽의 판독을 확인하세요.")
        outline = pdf_outline.dress(outline, pdf_outline.korean([records[n] for n in todo]))
        log(f"▶ 검색 가능한 PDF: 판독 기록이 있는 {len(todo)}쪽에 보이지 않는 글자층을 넣습니다 → {out}")
        excluded, diagnostics, spread = [], {}, set()
        most = max(20, len(todo) // 2)
        while True:
            try:
                damaged = doc.is_repaired
                try:
                    st = write()
                except (TextlayerCancelled, PermissionError):
                    raise
                except Exception as exc:
                    if not damaged or copied or getattr(exc, "pages", None):
                        raise
                    log("  원본 PDF의 구조가 깨져 있어 쪽을 새 PDF로 옮겨 담아 다시 만듭니다.")
                    copied = True
                    doc.close()
                    doc = original()
                    st = write()
                break
            except TextlayerCancelled:
                log("중지: 검색 가능한 PDF 만들기를 멈췄습니다. 판독 기록은 보존되어 다시 실행할 수 있습니다."); return 130
            except TextlayerVerificationError as exc:
                failed = [n for n in exc.pages if n in todo]
                if set(failed) - spread:                      # before a page goes without its text: evenly over the page
                    log(f"  {', '.join(map(str, sorted(set(failed) - spread)))}쪽은 줄의 자리가 맞지 않아 글을 읽는 순서대로 쪽에 고르게 넣습니다"
                        "(찾기와 복사는 되고, 표시되는 자리는 어긋날 수 있습니다).")
                    spread |= set(failed)
                    doc.close()
                    doc = original()
                    continue
                diagnostics.update({str(n): exc.details.get(n, []) for n in failed})
                report_path = _save_textlayer_diagnostics(work, args.pdf, out, excluded + failed, diagnostics)
                # A few pages whose text does not read back exactly must not cost the whole book its
                # searchable PDF: build it again from the untouched original without those pages,
                # which keep the original's own content (and any earlier OCR layer). Every page that
                # gets this layer is still verified; a whole-file failure is not retried.
                if not failed or len(failed) == len(todo) or len(excluded) + len(failed) > most:
                    log(f'오류: {exc} — 기존 출력 PDF와 OCR·교정 기록은 보존했습니다.'
                        + (f" 쪽별 원인: {report_path}" if report_path else ""))
                    return 1
                excluded += failed
                todo = [n for n in todo if n not in failed]
                log(f"  주의: {', '.join(map(str, failed))}쪽은 글자 위치 또는 재추출 검증에 실패해 해당 쪽의 기존 배치를 유지합니다"
                    f"(그 쪽은 원본 그대로 · 쪽별 원인: {report_path}).")
                doc.close()
                doc = original()                              # an untouched copy: page_data reads this one too
            except PermissionError:
                log(f"오류: {out.name} 을(를) 저장하지 못했습니다 — PDF 뷰어에서 열려 있으면 닫고 다시 실행하십시오."); return 1
            except (OSError, RuntimeError, pymupdf.mupdf.FzErrorBase) as exc:
                log(f"오류: 문자 PDF 저장 실패: {disk_trouble(exc) or exc}")
                return 1
    finally:
        doc.close()
    names = {"ink": "먹 실측", "ink/group": "먹 실측(획 묶음)", "ink/split": "먹 실측(붙은 글자 가름)", "layer": "기존 글자층 자리",
             "protected-table-line": "표 셀 좌표 보존", "measured-line": "원본 줄 좌표",
             "ink~": "먹 범위 나눔", "uniform": "영역 균등 분할"}
    how = " · ".join(f"{names.get(k.split('/', 1)[1], k) + '(쪽 전체에서 찾음)' if k.startswith('page-') else names.get(k, k)} {v}" for k, v in sorted(st["how"].items(), key=lambda kv: -kv[1]))
    log(f"  글자 {st['chars']:,}자 · {st['pages']}쪽 · 줄 자리: {how or '없음'}"
        + (f" · 원래 숨은 글자층(다른 OCR)을 지운 쪽 {st['stripped']}개" if st["stripped"] else "")
        + (f" · 이전에 넣은 이 글자층을 지운 쪽 {st['own_stripped']}개" if st.get("own_stripped") else "")
        + (f" · 지우면서 다시 넣은 링크 {st['links_kept']}개" if st.get("links_kept") else ""))
    if st.get("bad_chars"):
        log(f"  주의: 글자층에 넣을 수 없는 글자(깨진 유니코드 대리 코드·제어 문자) {st['bad_chars']}자는 자리만 두고 글은 넣지 않았습니다 — 판독 기록을 확인하십시오.")
    if st.get("replaced"):
        log(f"  줄 위치가 겹친 {len(st['replaced'])}쪽은 원본 그림의 인쇄 줄에 맞춰 다시 배치했습니다(글은 그대로입니다. 표시되는 자리가 어긋나거나 일부 낱말이 찾아지지 않을 수 있습니다): "
            f"{', '.join(map(str, st['replaced']))}쪽")
    if st.get("collided"):
        excluded += sorted(st["collided"])
        diagnostics.update({str(n): why for n, why in st["collided"].items()})
        _save_textlayer_diagnostics(work, args.pdf, out, excluded, diagnostics)
    if st["skipped"]:
        log(f"  건너뛴 쪽: {', '.join(f'{n}쪽({why})' for n, why in sorted(st['skipped'].items()))}")
    if st.get('already_searchable'):
        log(f"  기존 검색 글자가 있는 {st['already_searchable']}쪽을 유지한 문자 PDF: {out}")
        return 0
    if not st["pages"]:
        log(("끝. " if report else "  ") + "검색 가능한 PDF: 글자층을 넣은 쪽이 없어 만들지 않았습니다."
            + (" 쪽별 원인은 작업자료의 textlayer 폴더에 남겼습니다." if excluded else ""))
        return 2
    if st["mismatch"]:
        log(f"주의: 다시 읽은 글이 넣은 글과 다른 쪽: {', '.join(map(str, st['mismatch']))} — 그 쪽의 검색·복사 결과를 확인하십시오.")
    else:
        log("  확인: 저장한 PDF 를 다시 열어 넣은 글이 그대로 읽히는지 보았습니다(모든 쪽 같음).")
    if excluded:
        log(f"  주의: {', '.join(map(str, sorted(excluded)))}쪽에는 이 글자층을 넣지 않았습니다(원본 그대로). "
            "판독 기록에는 그 쪽 글이 있습니다. 쪽별 원인은 작업자료의 textlayer 폴더에 남겼습니다.")
    log(("끝. " if report else "  ") + f"검색 가능한 PDF: {out}")
    return 0 if not st["mismatch"] else 1


@_document_command
def cmd_textlayer(args, work: Work | None = None, doc=None):
    """결과 폴더는 읽기만 한다 — ensure_source 는 원본이 바뀌었으면 readings/ 를 archives/ 로 옮기므로 부르지 않는다
    (원본을 다시 저장했거나 만들어진 검색 가능한 PDF 를 원본 이름으로 두면 기록이 통째로 옮겨졌다). 다르면 알리고 멈춘다."""
    work = work or Work(args.pdf, args.work, initialize=False)
    if not work.source_matches() and any(work.readings_dir.glob("p*.json")):
        log("오류: 원본 PDF 가 판독 기록의 원본과 다릅니다(바이트가 바뀜) — 기록을 만든 원본 PDF 로 실행하십시오"); return 2
    return make_textlayer(args, work, parse_pages(args.pages, len(doc)), out=getattr(args, "out", None))


# ---------- adjudicate / ledger ----------
def run_adaptive(items: list, fn, readers: list, ceiling: int, start: int, on_result, on_error, pause: float = 20.0) -> bool:
    """items 를 동시 start→ceiling 스레드로 fn(item) 실행(판독·판별 공통). 한도 초과(429)가 새로 보이면 하나 줄이고 20초 쉬며,
    10개 연속 깨끗하면 하나 늘린다. CANCEL 이 켜지거나 on_error 가 True(치명)를 돌려주면 새 작업을 내지 않는다. 돌려주는 값은 멈췄는지."""
    cur = max(1, min(ceiling, start)); it = iter(items); futures: dict = {}
    def n429() -> int:
        return sum(getattr(r, "n_429", 0) for r in readers if r is not None)
    seen = n429(); clean = 0; pause_until = 0.0; exhausted = False; stop = False
    with ThreadPoolExecutor(max_workers=max(1, ceiling)) as ex:
        def submit_next() -> bool:
            nonlocal exhausted
            if stop or CANCEL.is_set() or exhausted:
                return False
            for item in it:
                futures[ex.submit(fn, item)] = item
                return True
            exhausted = True
            return False
        while True:
            while len(futures) < cur and time.time() >= pause_until and submit_next():
                pass
            if not futures:
                if not exhausted and not stop and not CANCEL.is_set() and time.time() < pause_until:
                    time.sleep(1); continue
                break
            done_set, _ = wait(list(futures), return_when=FIRST_COMPLETED, timeout=5)
            for fut in done_set:
                item = futures.pop(fut)
                try:
                    on_result(item, fut.result()); clean += 1          # 성공만 '깨끗한' 것으로 센다
                except Exception as e:
                    if on_error(item, e):
                        stop = True
            now = n429()
            if now > seen:
                seen = now; clean = 0
                if cur > 1:
                    cur -= 1; log(f"  — 한도 초과(429) 감지 → 동시 {cur}쪽으로 줄이고 {pause:.0f}초 쉼")
                else:
                    log(f"  — 한도 초과(429) 감지 → {pause:.0f}초 쉼")
                pause_until = time.time() + pause
            elif clean >= 10 and cur < ceiling:
                cur += 1; clean = 0; log(f"  — 안정적 → 동시 {cur}쪽으로 늘림")
    return stop or CANCEL.is_set()


def make_glyph_readers(args) -> tuple:
    """3차 글자 판별 판독기 (주 판독기, 보완 판독기 또는 None).
    --adjudicate-model: 비우면 1차 모델, 이름을 주면 그 모델, auto 면 같은 세대 flash 로 먼저 묻고 못 가린 자리만 1차 모델로.
    생각 수준은 기본 LOW(객관식 자형 질문이라 깊은 생각이 필요 없음), 조각 해상도 high."""
    from .reader_gemini import list_models, pick_second_model
    from .prompts import glyph_system_prompt
    think = None if getattr(args, "adjudicate_thinking", "low") == "full" else "low"
    system = glyph_system_prompt()                      # 눈가림: 지침 전문(문맥 단서 포함) 대신 자형 전용 지시. 짧아서 캐시는 쓰지 않는다
    def make(model):
        return create_reader(getattr(args, "reader", "gemini"), model=model, thinking_budget=(getattr(args, "thinking_budget", None) if think is None else None), use_cache=False,
                            media_resolution="high", thinking=think, system=system)
    want = (getattr(args, "adjudicate_model", "") or "").strip()
    if not want:
        return make(args.model), None
    if want.lower() == "auto":
        primary = make(args.model)
        if getattr(args, "reader", "gemini") != "gemini":
            return primary, None
        try:
            flash = pick_second_model(list_models(primary.key, primary.vertexai), primary.model)
        except Exception as e:
            log(f"  3차 판별 모델 자동 선택 실패({str(e)[:60]}) → 1차 모델만"); return primary, None
        if flash == primary.model:
            return primary, None
        return make(flash), primary
    return make(want), None


def glyph_skip_models(args) -> set[str]:
    """3차 판별에서 '이미 답했으니 다시 묻지 않을' 모델 이름(이번에 물을 모델). --readjudicate 면 빈 집합(모두 다시 묻는다).
    auto 의 flash 처럼 판독기를 만들어야 아는 이름은 판독기를 만든 뒤 더한다."""
    if getattr(args, "readjudicate", False):
        return set()
    from .readers import default_model
    names = {getattr(args, "model", None) or default_model(getattr(args, "reader", "gemini") or "gemini")}
    want = (getattr(args, "adjudicate_model", "") or "").strip()
    if want and want.lower() != "auto":
        names.add(want)
    return {n for n in names if n}


@_document_command
def cmd_adjudicate(args, work: Work | None = None, doc=None, standalone: bool = True):
    """3차 글자 판별. 〔a/b〕 자리를 조각 묶음(--batch-sites)으로 묻고, 쪽은 동시(--workers)에 돌린다. 확정한 글자는 merged 와
    adjudications 에 남고, remerge 뒤에도 유지된다. 자리 창은 글자층 글자 상자 → 먹 실측 → 균등 분할 순으로 잡는다.
    이어서 같은 쪽의 합의 판독 의심 자리(1차·2차가 같게 읽었는데 글자층과 자형 혼동 쌍 한 글자가 다름 — 〔a/b〕 가 없는 쪽도)를 같은 방식으로 묻는다
    (--no-suspects 면 안 함, 쪽당 --suspect-max 곳, 이미 물은 자리는 --force-suspects 가 아니면 다시 묻지 않음). 본문은 바꾸지 않고 확인 항목만 단다.
    〔a/b〕 자리도 앞 차례에 답했지만 고르지 못한 자리·글자가 작아 묻지 않은 자리는 --readjudicate 가 아니면 다시 묻지 않는다
    (다시 [▶] 를 누를 때마다 책 전체의 미정 자리를 다시 사지 않게). 다른 모델이 답한 자리도 건너뛰는지는 --skip-answered(기본 any-model)."""
    from . import prompts
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work)
    work.ensure_source()
    resolve_mode(args, doc, work)
    max_sites = int(getattr(args, "max_sites", 0) or 0); zoom = int(getattr(args, "zoom", 6) or 6)
    batch = int(getattr(args, "batch_sites", 8) or 0)
    min_px = float(getattr(args, "adjudicate_min_px", MIN_GLYPH_PX) or 0); blind = bool(getattr(args, "adjudicate_blind", False))
    records = work.records(parse_pages(args.pages, len(doc)))
    if not records:
        log(f"오류: 판독 기록이 없습니다 — 결과 폴더 {work.dir} 의 readings/ 가 비어 있습니다. 기록이 있는 원본 PDF 를 고르십시오."); return 2
    from .adjudicate import pending_sites, adjudicate_page, suspect_page, suspects_pending, suspect_freq, SUSPECT_MAX
    sus = not getattr(args, "no_suspects", False)
    smax = max(0, int(SUSPECT_MAX if getattr(args, "suspect_max", None) is None else args.suspect_max)) if sus else 0
    sforce = bool(getattr(args, "force_suspects", False)); freq = suspect_freq(work.dir) if smax else None
    skip = glyph_skip_models(args); again = bool(getattr(args, "readjudicate", False)); anym = skip_any(args)
    reader = fallback = None; readers: list = []
    if args.reader != "mock":                                            # 판독기를 세기 전에 만든다 — auto 의 flash 처럼 만들어야 아는 모델 이름도 '다시 묻지 않을' 집합에 넣고 세게(전에는 세고 나서 더해 〔a/b〕 수가 많이 찍혔다)
        try:
            reader, fallback = make_glyph_readers(args)
        except Exception as e:
            log(f"오류: {e}"); return 1
        readers = [r for r in (reader, fallback) if r is not None]
        if not again:
            skip |= {r.model for r in readers if getattr(r, "model", "")}
    todo = []                                                            # (기록, 〔a/b〕 자리 수, 물을 합의 의심 수(어림), 글자층 글)
    already = 0                                                          # 앞 차례에 결론 낸 미정 자리(다시 사지 않음 — any-model 이면 다른 모델 것도)
    for rec in records:
        sites, k_old = pending_sites(rec, skip, min_px, anym)
        n = len(sites); already += k_old
        layer = _load_layer(work, doc, rec["pdf_page"]).get("plain", "") if smax else ""
        k = suspects_pending(rec, layer, smax, sforce, freq) if layer else 0
        if n or k:
            todo.append((rec, n, k, layer))
    total_sites = sum(t[1] for t in todo); total_sus = sum(t[2] for t in todo)
    skip_note = (f" · 앞서 물어 결론 난 미정 자리 {already}곳은 다시 묻지 않음"
                 + ("(다른 모델이 물은 것 포함 — 이번 모델로 다시 물으려면 --skip-answered same-model, 모두 다시 물으려면 --readjudicate)" if anym
                    else "(다시 물으려면 --readjudicate)") if already else "")
    if not total_sites and not total_sus:
        log("판별할 〔a/b〕 자리가 없습니다." + (" 합의 판독 의심 자리(1차·2차가 같게 읽었는데 글자층과 자형 혼동 쌍 한 글자가 다름)도 새로 물을 곳이 없습니다." if smax else "")
            + skip_note); return 0
    if args.reader == "mock":
        log(f"mock 판독기는 자형을 보지 못합니다. 〔a/b〕 자리 {total_sites}곳" + (f" · 합의 판독 의심 {total_sus}곳" if smax else "") + "만 셌습니다."); return 0
    from .pdfio import layer_chars, page_frame
    ceiling = max(1, int(getattr(args, "workers", 6) or 1)); start = max(1, min(ceiling, int(getattr(args, "workers_start", 4) or ceiling)))
    log(f"adjudicate: 판독기 {reader.model}" + (f" → 못 가리면 {fallback.model}" if fallback else "") + (" (생각 줄임)" if getattr(reader, "thinking", None) == "low" else "")
        + f" · {len(todo)}쪽 · 〔a/b〕 {total_sites}곳" + (f" · 합의 의심 {total_sus}곳(쪽당 최대 {smax})" if total_sus else "")
        + f" · 조각 확대 {zoom}배 · 한 호출에 {batch}자리" + (f" · 쪽당 최대 {max_sites}곳" if max_sites else "")
        + f" · 동시 {start}쪽(최대 {ceiling}, 자동 조절)" + " · 눈가림(앞뒤 글자를 글로 주지 않음·후보 섞음)" + (" + 후보 없이 재확인" if blind else "")
        + (f" · 글자 {min_px:g}px 미만은 묻지 않음" if min_px else "") + skip_note)
    horizontal = prompts.MODE == "horizontal_zh"
    progress("adjudicate", 0, len(todo))
    pages_done = [0]
    agg = {"sites": 0, "decided": 0, "undecided": 0, "failed": 0, "misplaced": 0, "batched": 0, "fallback_decided": 0, "batch_rechecked": 0, "skipped": 0,
           "lowres": 0, "blind_checked": 0, "blind_rejected": 0, "blind_failed": 0}
    sagg = {"asked": 0, "differs": 0, "confirmed": 0, "undecided": 0, "failed": 0, "lowres": 0, "skipped": 0, "already": 0, "low_ratio": 0}
    loc_agg: dict[str, int] = {}
    fatal: list = []; t0 = time.time(); ran: set[int] = set()            # ran: 이번에 합의 의심을 본 쪽(지난 실행의 suspect_stats 를 세지 않게)
    sus_cut: list[int] = []                                              # 중지로 합의 의심을 건너뛴 쪽

    def one(item):
        rec, n, _, layer = item; pg = rec["pdf_page"]
        img, _ = _load_page_image(work, doc, pg, args.dpi)
        with DOC_LOCK:                                   # PyMuPDF 문서는 스레드 안전하지 않다
            try:
                lines = layer_chars(doc, pg); frame = page_frame(doc, pg)
            except Exception:
                lines, frame = [], None
        for r in readers:
            if hasattr(r, "usage_begin"): r.usage_begin()
        def account(rec, more: bool = False):           # 이 쪽에서 지금까지 쓴 호출·토큰을 기록에 더한다(more 면 이어서 새로 센다)
            usage = rec.get("usage") or {}; used = False
            for i, r in enumerate(readers):
                u = r.usage_end() if hasattr(r, "usage_end") else {}
                if more and hasattr(r, "usage_begin"): r.usage_begin()
                if u.get("calls"):
                    used = True
                    rec.setdefault("provenance", {}).setdefault("adjudicate", []).append(
                        {"provider": getattr(r, "name", getattr(args, "reader", "gemini")), "model": r.model,
                         "calls": u["calls"], "read_at": time.strftime("%Y-%m-%d %H:%M:%S")})
                    for k, v in u.items():
                        usage[k] = usage.get(k, 0) + v
                    key = r.model + (" (3차)" if i == 0 else " (3차 보완)")
                    bm = usage.setdefault("by_model", {}); old = bm.get(key) or {}
                    bm[key] = {k: old.get(k, 0) + u.get(k, 0) for k in set(old) | set(u)}      # 다시 실행해도 누적(합계와 같은 셈법)
            if used:
                rec["usage"] = usage
        try:
            if n and pending_sites(rec, skip, min_px, anym)[0]:      # 물을 자리가 정말 남은 쪽만 — 없는 쪽을 보내면 앞 실행의 adjudicate_stats 가 0 으로 덮인다
                rec = adjudicate_page(rec, img, reader, horizontal, max_sites=max_sites, zoom=zoom, batch=batch, fallback_reader=fallback,
                                      layer_lines=lines, frame=frame, should_stop=CANCEL.is_set, min_px=min_px, blind=blind, skip_models=skip,
                                      skip_any_model=anym)
            if smax and layer and not CANCEL.is_set():                  # 〔a/b〕 를 정한 뒤의 글로(3차가 정한 글자와 그 곁은 묻지 않는다)
                if n:                                                    # 값을 치른 〔a/b〕 판정은 합의 의심 전에 남긴다(그 단계가 호출 상한·키 오류로 멈춰도 다시 사지 않게)
                    account(rec, more=True); work.save_record(pg, rec)
                rec = suspect_page(rec, img, reader, horizontal, layer, max_n=smax, force=sforce, freq=freq, zoom=zoom, batch=batch, fallback_reader=fallback,
                                   layer_lines=lines, frame=frame, should_stop=CANCEL.is_set, min_px=min_px, blind=blind)
                ran.add(pg)
            elif smax and layer:
                sus_cut.append(pg)
        finally:                                         # 오류로 멈춰도 끝난 판정과 쓴 호출은 기록에 남긴다(두 단계 모두 rec 을 끝에서 한 번에 바꾼다)
            account(rec); work.save_record(pg, rec)
        if pg in ran and rec["suspect_stats"].get("differs"):
            work.set_status(pg, "판독 확인 필요")                       # 자형 판별이 1차·2차 합의와 다름 — 사람이 원본 확인
        return rec

    def on_result(item, rec):
        rec0, n, _, _ = item; pg = rec["pdf_page"]
        pages_done[0] += 1; progress("adjudicate", pages_done[0], len(todo))
        st = (rec.get("adjudicate_stats") or {}) if n else {}
        ss = (rec.get("suspect_stats") or {}) if pg in ran else {}
        for k in agg: agg[k] += st.get(k, 0)
        for k in sagg: sagg[k] += ss.get(k, 0)
        for k, v in (st.get("loc") or {}).items(): loc_agg[k] = loc_agg.get(k, 0) + v
        sus_txt = (f"합의 의심 {ss['asked']}곳 → 글자층 쪽 {ss.get('differs', 0)} · 판독 쪽 {ss.get('confirmed', 0)} · 못 가림 {ss.get('undecided', 0)}"
                   + (f" · 실패 {ss['failed']}" if ss.get("failed") else "")) if ss.get("asked") else ""
        if not n:
            if sus_txt:
                log(f"  {pg}쪽: {sus_txt}")
            return
        shown = "; ".join(f"〔{a['a']}/{a['b']}〕→{a['choice'] or '미정'}" for a in (rec.get("adjudications") or [])[-n:])
        log(f"  {pg}쪽: {st.get('sites', 0)}곳 중 확정 {st.get('decided', 0)} · 미정 {st.get('undecided', 0)}" + (f" · 실패 {st['failed']}" if st.get("failed") else "") + (f" · 중지로 못 물은 {st['skipped']}" if st.get("skipped") else "")
            + (f" · 보완 확정 {st['fallback_decided']}" if st.get("fallback_decided") else "") + (f" · {sus_txt}" if sus_txt else "") + f"  {shown[:160]}")

    def on_error(item, e) -> bool:
        rec = item[0]; pg = rec["pdf_page"]
        pages_done[0] += 1; progress("adjudicate", pages_done[0], len(todo))
        if isinstance(e, ReaderError) and e.fatal:
            fatal.append(e); log(f"오류: {pg}쪽 판별 실패 — {e}"); return True
        log(f"  {pg}쪽: 판별 중 예외 {type(e).__name__}: {str(e)[:120]} → 건너뜀"); return False

    run_adaptive(todo, one, readers, ceiling, start, on_result, on_error)
    if fatal:
        return 1
    names = {"layer": "글자층", "ink": "먹 실측", "uniform": "균등 분할"}
    if total_sites:
        log(f"adjudicate: 끝. {agg['sites']}곳 중 확정 {agg['decided']} · 미정 {agg['undecided']}" + (f" · 실패 {agg['failed']}" if agg["failed"] else "") + (f" · 중지로 못 물은 {agg['skipped']}" if agg.get("skipped") else "")
            + (f" · 조각 위치 어긋나 보류 {agg['misplaced']}" if agg.get("misplaced") else "") + (f" · 묶음으로 답한 자리 {agg['batched']}" if agg.get("batched") else "")
            + (f" · 보완 확정 {agg['fallback_decided']}" if agg.get("fallback_decided") else "") + (f" · 묶음 창 불일치로 낱개 재질문 {agg['batch_rechecked']}" if agg.get("batch_rechecked") else "")
            + (f" · 저해상이라 묻지 않음 {agg['lowres']}" if agg.get("lowres") else "")
            + (f" · 눈가림 재확인 {agg['blind_checked']}곳 중 불일치 보류 {agg['blind_rejected']}" if agg.get("blind_checked") else "") + (f" · 재확인 실패 보류 {agg['blind_failed']}" if agg.get("blind_failed") else "")
            + (" · 자리: " + ", ".join(f"{names.get(k, k)} {v}" for k, v in sorted(loc_agg.items(), key=lambda kv: -kv[1])) if loc_agg else "")
            + f" · {time.time() - t0:.0f}초 — 확정한 글자는 본문에 들어갔고 확인 목록에 '3차 판별' 메모가 남았습니다." + (" ④ 문서 만들기를 다시 실행하십시오." if standalone and not ran else ""))
    if ran:                                                              # 글자층이 있어 합의 의심을 본 쪽이 있을 때만
        log(f"합의 의심: {sagg['asked']}곳 물음 → 자형이 글자층 쪽 {sagg['differs']}(확인 항목) · 판독 쪽 {sagg['confirmed']} · 못 가림 {sagg['undecided']}"
            + (f" · 실패 {sagg['failed']}(다음 실행에서 다시)" if sagg["failed"] else "") + (f" · 저해상이라 묻지 않음 {sagg['lowres']}" if sagg["lowres"] else "")
            + (f" · 중지로 못 물은 {sagg['skipped']}" if sagg["skipped"] else "") + (f" · 이미 물은 자리 {sagg['already']}" if sagg["already"] else "")
            + (f" · 글자층 일치율이 낮아 뺀 쪽 {sagg['low_ratio']}" if sagg["low_ratio"] else "")
            + " — 본문은 판독대로 두고 확인 항목만 더함(지침 20)" + (" ④ 문서 만들기를 다시 실행하십시오." if standalone else ""))
    if CANCEL.is_set() and (pages_done[0] < len(todo) or agg.get("skipped") or sagg.get("skipped") or sus_cut):
        log("중지 요청으로 판별을 멈춤. 끝난 쪽은 기록에 남아 있음."); return 130
    return 0


def cmd_ledger(args, work: Work | None = None, doc=None):
    work = work or Work(args.pdf, args.work)
    from .ledger import write_ledger, ledger_text, confusable_candidates
    out, led = write_ledger(work.dir)
    log("\n".join(["# 혼동 장부 — " + work.pdf_path.name] + ledger_text(led, top=args.top)))
    cands = confusable_candidates(led, min_count=2)
    if cands:
        log("혼동 묶음 후보(두 번 이상): " + ", ".join(f"{a}{b}({n})" for a, b, n in cands[:30]))
    log(f"ledger: {out}")
    return 0


# ---------- review / report / mark ----------
@_document_command
def cmd_review(args, work: Work | None = None, doc=None):
    work = work or Work(args.pdf, args.work)
    doc = doc or open_pdf(args.pdf)
    from .review_html import make_review
    recs = work.records(parse_pages(args.pages, len(doc)))
    if not recs:
        log("오류: 판독 기록이 없어 검수 화면을 만들지 않았습니다. 먼저 ③ 판독(read)을 실행하십시오."); return 2
    progress("review", 0, 1)
    ctx = None if getattr(args, "no_context", False) else context_snapshots(work, recs, write=False)
    out = make_review(work, recs, context=ctx)
    progress("review", 1, 1)
    log(f"review: {out} ({len(recs)}쪽)")
    return 0


@_document_command
def cmd_report(args, work: Work | None = None, doc=None):
    work = work or Work(args.pdf, args.work)
    doc = doc or open_pdf(args.pdf)
    progress("report", 0, 1)
    txt = make_report(work, len(doc))
    work.report_path.write_text(txt, encoding="utf-8")
    progress("report", 1, 1)
    log(txt)
    return 0


@_document_command
def cmd_mark(args, doc=None):
    work = Work(args.pdf, args.work)
    for n in parse_pages(args.pages, len(doc)):
        work.set_status(n, args.status, note=args.note, remove=["판독 확인 필요"] if args.status in HUMAN_ONLY and args.clear_check else None)
    log(f"mark: {args.pages} → {args.status}")
    return 0


@_document_command
def cmd_estimate(args, work: Work | None = None, doc=None):
    """판독 전에 호출·토큰·비용을 어림해 보여 준다."""
    from .estimate import estimate, format_estimate
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work, initialize=False)
    pages = parse_pages(args.pages, len(doc))
    same_source = work.source_matches(getattr(args, "dpi", 300))
    prices = {}
    if getattr(args, "price_in", None) or getattr(args, "price_out", None):
        prices[args.model or ""] = {"in": args.price_in or 0, "out": args.price_out or 0}
    e = estimate(args.pdf, pages, upscale=args.upscale, second_pass=not args.no_second_pass, model=args.model or "", reader=getattr(args, "reader", "gemini"),
                 second_model=getattr(args, "second_model", "") or "", use_cache=not getattr(args, "no_cache", False),
                 prices=prices, fx_krw=getattr(args, "fx", None), force=bool(getattr(args, "force", False)),
                 records=work.records(pages, repair=False) if same_source else [])          # --force 도 이 책의 실측 평균으로(모두 새로 읽는 셈)
    if not same_source and any(work.readings_dir.glob("p*.json")):
        e["notes"].append("원본·영상 설정이 바뀌었거나 기존 기록의 원본을 확인할 수 없어 선택한 쪽을 모두 새로 판독하는 비용입니다. 실행할 때 이전 결과는 보관됩니다.")
    log(format_estimate(e))
    return 0


@_document_command
def cmd_run(args, work: Work | None = None, doc=None):
    """한 번에 인식: 준비 → (읽기 방향·인쇄 쪽수 차이 자동 판정) → 이전 판 기록 갱신 → 판독 → 3차 글자 판별 → 문서 → 검수 화면 → 보고(장부 포함).
    사용자는 PDF 를 고르고 이 명령 하나만 실행하면 된다."""
    if getattr(args, 'recheck_from', None):
        from .recheck import command
        return command(args)
    from .local_options import FAST_STRATEGIES
    if getattr(args, "reread", False):
        # The chosen pages only, twice by the AI and with a closer look; the documents are made by the next output.
        from .local_first import _plan_ready
        if not getattr(args, "pages", None):
            log("오류: 다시 읽을 쪽을 --pages 로 정하세요."); return 2
        if not _plan_ready(args):
            log("오류: 쪽을 다시 읽으려면 로그인된 구독 AI가 있어야 합니다. 설정 → AI 계정에서 연결을 확인하세요."); return 2
        args.ocr_strategy, args.local_ai_page, args.local_ai_level, args.local_ai_review = "local-first", "prefer", "precise", True
        args.local_resume, args.pdf_only, args.defer_recheck_hwpx, args.force = "unfinished", False, True, False
        log("▶ 고른 쪽을 AI가 원본 그림에서 정밀하게 다시 읽습니다. 직접 고친 쪽은 그대로 둡니다.")
    strategy = getattr(args, "ocr_strategy", "ai-full")
    if strategy == "local-plans":                            # every engine beside the plans, and never a paid key
        strategy = args.ocr_strategy = "local-first"
        args.local_all_engines, args.local_ai_api_fallback = True, False
    if strategy in FAST_STRATEGIES and not getattr(args, "local_review_only", False):
        args.local_ai_review = strategy == "local-fast-review"
        args.local_ai_page = "off"
        args.local_ai_accept = False
        args.local_skip_blank = True
        args.source_review = False
        # With the review on, pages whose review stopped half-way are taken up again.
        if strategy == "local-fast" and getattr(args, "local_resume", "unfinished") == "unfinished":
            args.local_resume = "continue"
    if (getattr(args, 'pdf_only', False) and not getattr(args, 'local_review_only', False)
            and not getattr(args, 'force', False) and getattr(args, 'local_resume', 'unfinished') == 'unfinished'):
        existing = work or Work(args.pdf, getattr(args, 'work', None), initialize=False)
        if doc is None:
            with open_pdf(args.pdf) as source_doc:
                count = len(source_doc)
        else:
            count = len(doc)
        selected = parse_pages(getattr(args, 'pages', None), count)
        saved = [existing.load_record(n) for n in selected]
        if (saved and existing.source_matches(getattr(args, 'dpi', 300))
                and all(r and r.get('merged') and (r.get('local_first') or {}).get('review', {}).get('status')
                        in ('reviewed','no-api-needed','blank-page','needs-local-review') for r in saved)):
            log('기존 판독·교정 기록으로 문자 PDF를 만듭니다(AI 재호출 없음).')
            return make_textlayer(args, existing, selected)
    if strategy in ("local-first", *FAST_STRATEGIES) and args.reader != "mock":
        from .local_first import command
        return command(args, work=work, doc=doc)
    pdf_only = getattr(args, "pdf_only", False)
    bad = None if pdf_only else _check_document(args)         # PDF 전용은 문서의 양식·자동 교정 설정을 쓰지 않는다
    if bad:
        log(bad); return 2
    doc = doc or open_pdf(args.pdf)
    work = work or Work(args.pdf, args.work)
    work.ensure_source(args.dpi)
    log(f"▶ 한 번에 인식: {Path(args.pdf).name} ({len(doc)}쪽) → {work.dir}")
    pages = parse_pages(args.pages, len(doc))
    work.ensure_pages(pages, len(doc))
    # 준비는 기록이 있는 쪽(이전 판 기록 갱신에 글자층 파일이 필요)만 먼저 하고, 나머지는 판독이 읽을 차례대로 뒤에서 미리 만든다
    # — 300쪽을 다 꺼내는 7~15분 동안 모델이 노는 일이 없게. 판독 쪽이 먼저 닿은 쪽은 스스로 만든다(원자적 쓰기라 겹쳐도 됨).
    # run 의 --force 는 '다시 판독' 이지 쪽 파일을 다시 꺼내라는 뜻이 아니다(그러면 전체를 다시 꺼내느라 다시 판독 때마다 모델이 논다) — 다시 꺼내려면 prepare --force
    have = {n for n in pages if work.record_path(n).exists()}
    cmd_prepare(args, work, doc, pages=[n for n in pages if n in have], force=False)
    ahead = [n for n in pages if n not in have]
    ahead_stop = threading.Event()

    def prepare_ahead():
        try:
            cmd_prepare(args, work, doc, pages=ahead, quiet=True, stop=ahead_stop, force=False)
        except Exception as e:
            log(f"  미리 준비 중 예외(판독 쪽에서 직접 준비합니다): {type(e).__name__}: {str(e)[:80]}")
    ahead_thread = threading.Thread(target=prepare_ahead, daemon=True, name="prepare-ahead")

    def ahead_done(timeout: float | None = None):
        ahead_stop.set()
        if ahead_thread.is_alive():
            ahead_thread.join(timeout)
    resolve_mode(args, doc, work)
    auto_offset = getattr(args, "print_offset", None) is None
    if auto_offset:
        st = work.load_state()
        if isinstance(st.get("print_offset"), int):
            args.print_offset = st["print_offset"]; log(f"인쇄 쪽수 = PDF 쪽수 + {args.print_offset} (결과 폴더에 적힌 값)")
        else:
            off = detect_print_offset(doc)
            if off is not None:
                args.print_offset = off
                with work.state_writer():
                    st = work.load_state(); st["print_offset"] = off; work.save_state(st)
                log(f"인쇄 쪽수 = PDF 쪽수 + {off} (글자층의 쪽번호 표기로 자동 판정)")
            else:
                log("인쇄 쪽수 차이는 글자층으로 알 수 없어, 판독한 쪽번호가 모이면 판정합니다.")
    # 다른 제공사로 이어갈 때는 완료 기록(손 고침 포함)을 버전 변경 때문에 다시 비교하거나 재판독하지 않는다.
    switched = {r["pdf_page"] for r in work.records(pages) if _record_provider(r) and _record_provider(r) != args.reader}
    refresh_stale_records(work, doc, [n for n in pages if n not in switched])

    def checkpoint(reason: str):
        recs = work.records(pages)
        if recs:
            build_outputs(work, doc, recs, args, interim=True)

    ahead_thread.start()                                      # 문서 객체를 혼자 쓰는 판정(읽기 방향·쪽수)이 끝난 뒤에
    try:
        rc = cmd_read(args, work, doc, checkpoint_fn=checkpoint if args.checkpoint and not pdf_only else None)
    finally:
        ahead_done()
    partial = rc == 3                                         # 끝까지 갔지만 실패한 쪽이 있음 — 문서는 만들되 성공으로 돌려주지 않는다
    adj_failed = False                                        # 3차 판별을 못 마침(〔a/b〕 남음) — 실패한 쪽과는 다른 말·끝 코드(4)로
    if rc not in (0, 3) or CANCEL.is_set():
        if work.records(pages):
            log("판독이 중간에 멈췄습니다. 판독 기록을 보존했으며 다시 실행하면 남은 쪽부터 이어서 합니다." if pdf_only else
                "판독이 중간에 멈춰 '진행중' HWPX 를 남겼습니다. 다시 실행하면 남은 쪽부터 이어서 합니다.")
        return rc if rc not in (0, 3) else 130
    if auto_offset and getattr(args, "print_offset", None) is None:
        recs = work.records(pages); off = offset_from_records(recs)
        if off is not None:
            args.print_offset = off
            with work.state_writer():
                st = work.load_state(); st["print_offset"] = off; work.save_state(st)
            flagged = flag_print_mismatch(work, recs, off)
            log(f"인쇄 쪽수 = PDF 쪽수 + {off} (판독한 쪽번호로 판정)" + (f" · 어긋난 쪽 {flagged}개를 확인 항목으로" if flagged else ""))
    if args.reader != "mock" and not getattr(args, "no_adjudicate", False):
        try:
            rc_a = cmd_adjudicate(args, work, doc, standalone=False)
            if rc_a not in (0, None, 130):
                log("3차 글자 판별이 중단되었습니다(위 오류). 가리지 못한 〔a/b〕 표시는 그대로 남고, 문서는 계속 만듭니다."); adj_failed = True
        except Exception as e:
            log(f"오류: 3차 글자 판별을 건너뜀({e}). 〔a/b〕 표시는 그대로 남습니다."); adj_failed = True
        if CANCEL.is_set(): return 130
    if pdf_only:
        rc = make_textlayer(args, work, pages, out=getattr(args,'out',None))
    elif getattr(args, 'defer_recheck_hwpx', False):
        rc = 0
    else:
        rc = cmd_build(args, work, doc)
    if CANCEL.is_set(): return 130
    cmd_review(args, work, doc)
    try:
        from .ledger import write_ledger
        write_ledger(work.dir)
    except Exception:
        pass
    cmd_report(args, work, doc)
    output_label = ("out/ 의 검색 가능한 PDF" if rc == 0 else "PDF 생성·검증을 완료하지 못했습니다(위 오류 확인)") if pdf_only else "out/ 의 HWPX"
    if not pdf_only and getattr(args, 'defer_recheck_hwpx', False):
        output_label = "재판독 기록 저장 · 전체 범위의 HWPX 조립 대기"
    log(f"끝. 결과: {output_label} · review.html(검수 화면) · report.md(상태·다발 오인식 장부) · confusion.json"
        + (" — 실패한 쪽이 있습니다(위 '오류:' 줄). 다시 [▶] 를 누르면 그 쪽만 다시 시도합니다." if partial else "")
        + ((" —" if not partial else "") + " 3차 글자 판별을 마치지 못해 〔a/b〕 표시가 남았습니다(위 '오류:' 줄). 다시 [▶] 를 누르면 3차 판별을 이어서 합니다." if adj_failed else ""))
    return rc or (3 if partial else (4 if adj_failed else 0))         # 3 = 실패한 쪽 있음, 4 = 쪽은 다 읽었지만 3차 판별을 못 마침


def build_parser():
    ap = argparse.ArgumentParser(prog="yeone-ocr", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"YeonE_OCR {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    local = sub.add_parser("compare-engines", help="로컬 엔진 비교·원본 보존 프로젝트 만들기(API 호출 없음)")
    local.add_argument("pdf", help="원본 PDF 또는 이미지")
    local.add_argument("--work", help="기존 연어OCR 작업 폴더")
    local.add_argument("--project", help="비교 프로젝트 저장 경로")
    local.add_argument("--pages", help="예: 1-5,8 (기본 전체)")
    local.add_argument("--profile", choices=("traditional", "simplified", "mixed"), default="traditional")
    local.add_argument("--direction", choices=("horizontal", "vertical"), default="horizontal")
    local.add_argument("--dpi", type=int, default=300)
    local.add_argument("--engine-root", help="tools 폴더를 포함하는 로컬 엔진 설치 루트")
    from ab_ocr.engine_registry import ENGINES as comparison_engines
    engine_mode = local.add_mutually_exclusive_group()
    engine_mode.add_argument("--auto-engine", action="store_true", help="설치된 엔진을 비교해 쪽별 결과 자동 선택(기본)")
    engine_mode.add_argument("--engines", nargs="+", choices=comparison_engines,
                            help="자동 선택을 끄고 비교할 엔진을 직접 지정")
    local.add_argument("--engine-set", choices=("recommended", "legacy", "all", "primary"), default=None,
                       help="판독 모델 묶음: 권장 조합/기존 세 엔진/전체/주력만 (기본 legacy)")
    local.add_argument("--primary-engine", choices=comparison_engines,
                       help="이번 묶음 안에서 명시적으로 기준 선택; 생략 시 기존 프로젝트 기준 보존")
    local.add_argument("--force", action="store_true", help="완료 엔진도 다시 읽고 이전 원시 결과를 이력에 보존")
    from .comparison_cli import command as comparison_command
    local.set_defaults(fn=comparison_command)

    def bookmark_policy(p):
        p.add_argument("--bookmarks", choices=["auto", "original", "new"], default="auto",
                       help="문자 PDF의 책갈피: auto=기존 책갈피를 살리고 같은 형식으로 빠진 곳을 채움, 쓸 만하지 않으면 새로 만듦(기본) / original=원본 그대로 / new=기존 책갈피를 참고해 새로 만듦")
    def common(p, pages=True):
        p.add_argument("pdf", help="스캔 PDF, 또는 이미지 파일(PNG·JPG·TIFF…, 여러 쪽 TIFF 는 쪽마다)·이미지 폴더(이름의 숫자 순서로 한 권)")
        p.add_argument("--work", help="작업 폴더(기본 work/<PDF 이름>, 이미지는 work/<이름>_<확장자>, 이미지 폴더는 work/<폴더>_이미지)")
        if pages:
            p.add_argument("--pages", help="예 1-5,8 (기본 전체)")
        p.add_argument("--dpi", type=int, default=300, help="내장 스캔이 없을 때 렌더 해상도")

    def read_opts(p):
        p.add_argument("--reader", choices=PROVIDERS, default="gemini", help="판독 제공사: Gemini / ChatGPT(OpenAI) / Claude(Anthropic) / mock")
        p.add_argument("--model", help="선택한 제공사의 이미지 판독 모델(기본은 제공사별 MODEL 환경 변수 또는 기본 모델)")
        p.add_argument("--thinking-budget", type=int, default=None, help="Gemini 생각 토큰 예산(모델이 지원할 때)")
        p.add_argument("--upscale", type=float, default=2.0, help="모델에 보낼 쪽 이미지 확대 배율")
        p.add_argument("--no-second-pass", action="store_true", help="영역 확대 재판독·비교를 생략")
        p.add_argument("--batch", type=int, default=5, help="묶음 쪽수(지침 25: 본문 3~5, 복잡한 판면 1~3)")
        p.add_argument("--force", action="store_true", help="기존 기록이 있어도 다시 판독")
        p.add_argument("--print-offset", type=int, default=None, help="인쇄 쪽수 = PDF 쪽수 + N 인지 어긋남만 표시")
        p.add_argument("--workers", type=int, default=8, help="동시에 판독할 쪽 수의 최대(기본 8). 한도(429)가 나면 자동으로 줄인다")
        p.add_argument("--workers-start", type=int, default=4, help="시작 동시 쪽 수(기본 4). 10쪽 연속 문제없으면 하나씩 늘린다")
        p.add_argument("--second-mode", choices=["batch", "each"], default="batch", help="2차 판독을 조각 묶음 한 호출(batch, 기본)로 할지 영역별 호출(each)로 할지")
        p.add_argument("--second-model", default="auto", help="같은 제공사의 2차 모델. auto=Gemini 는 flash 자동 선택, OpenAI·Anthropic 은 1차와 같은 모델")
        p.add_argument("--second-thinking", choices=["low", "full"], default="low", help="2차 판독(전사)의 생각 수준. low(기본)=줄여서 빠르게")
        p.add_argument("--no-cache", action="store_true", help="지침 컨텍스트 캐시를 쓰지 않음")
        p.add_argument("--manual-corrections", help="사람 수정 사례를 참고할 교정 HWPX(같은 PDF만). 책갈피 OCR은 기존 교정본을 자동 사용하며, 새 1차 판독에만 참고")
        p.add_argument("--chunk-lines", type=int, default=8, help="2차 조각 한 장에 넣을 글줄(세로쓰기는 열) 수. 넘으면 나눠 보낸다(0=안 나눔). 글자당 픽셀을 늘려 획 하나 차이를 가린다")
        p.add_argument("--media-resolution", choices=["auto", "default", "low", "medium", "high", "ultra_high"], default="auto",
                       help="2차 조각 이미지의 토큰 예산(Gemini media_resolution). auto(기본)=high. ultra_high 는 Gemini 3 에서 조각마다 2,240 토큰(두 배). 모델이 거부하면 자동으로 한 단계 아래로")
        p.add_argument("--checkpoint", type=int, default=20, help="N쪽 판독마다 '<이름>_진행중.hwpx' 를 중간 저장(0=안 함). run 에서만")
        p.add_argument("--no-adjudicate", action="store_true", help="run 에서 판독 뒤 3차 글자 판별(〔a/b〕 자리)과 합의 판독 의심 확인을 하지 않음(--no-suspects 는 합의 의심만 뺌)")
        p.add_argument("--batch-crops", type=int, default=8, help="2차 묶음 호출 한 번에 넣을 조각 수(기본 8). 많으면 모델이 조각과 영역 번호를 섞는다")
        p.add_argument("--page-thinking", choices=["auto", "low", "medium", "high"], default="auto",
                       help="1차(쪽 전체) 판독의 생각 수준. auto(기본)=모델 기본. Gemini 3 은 thinking_level, 2.5 는 예산(low 512 · medium 4096 · high 24576, 2.5 Pro 32768). 측정(eval) 뒤에 바꾸십시오")
        p.add_argument("--page-media-resolution", choices=["auto", "high", "ultra_high"], default="auto",
                       help="1차 쪽 이미지의 토큰 예산. auto(기본)=설정 없음. ultra_high 는 Gemini 3 에서 쪽 이미지에 조각별로 붙인다. 거부되면 자동으로 한 단계 아래로")
        max_calls_opt(p)
        if not any(a.dest == "mode" for a in p._actions):
            p.add_argument("--mode", choices=["auto", "vertical", "horizontal_zh"], default="auto",
                           help="읽기 모드: auto(기본)=글자층으로 판정(결과 폴더에 적힌 값 우선), vertical=세로쓰기 한자·한글, horizontal_zh=가로쓰기 한문(간체)")

    def max_calls_opt(p):
        def count(s):
            n = int(s)
            if n < 0:
                raise argparse.ArgumentTypeError("0 이상의 정수(0 = 상한 없음)")
            return n
        p.add_argument("--max-calls", type=count, default=0, help="이 명령 전체의 모델 호출 상한(재시도 포함, 0=없음, 기본 0). 닿으면 멈추고 끝난 쪽은 기록에 남음")

    def thinking_opt(p):
        p.add_argument("--adjudicate-thinking", choices=["low", "full"], default="low", help="3차(자형) 판별의 생각 수준. low(기본)=줄여서 빠르게(객관식 자형 질문)")
        p.add_argument("--adjudicate-blind", action="store_true",
                       help="3차 판별에서 고른 자리를 후보 없이 한 번 더 읽게 해 같을 때만 확정. 호출이 더 든다: adjudicate·run 은 쪽마다 ⌈확정 자리/--batch-sites⌉회, 책갈피 교정(collate)은 확정 항목마다 1회")
        p.add_argument("--adjudicate-min-px", type=float, default=MIN_GLYPH_PX,
                       help=f"원본 글자 크기가 이 픽셀보다 작은 자리는 3차로 묻지 않고 미정으로 둠(기본 {MIN_GLYPH_PX:g}, 0=끔. 지침 24)")

    def adjudicate_opts(p):
        p.add_argument("--adjudicate-model", default="", help="3차 글자 판별 모델. 비우면 1차 모델(--model), auto=같은 세대 flash 로 먼저 묻고 못 가린 자리만 1차 모델로")
        thinking_opt(p)
        p.add_argument("--batch-sites", type=int, default=8, help="3차 판별 한 호출에 넣을 글자 조각 수(기본 8, 1=낱개 호출)")
        p.add_argument("--no-suspects", action="store_true",
                       help="합의 판독 의심을 묻지 않음: 1차·2차가 같게 읽었는데 PDF 글자층과 자형 혼동 쌍(入/人 등) 한 글자가 다른 자리를 3차처럼 자형으로 묻고, "
                            "자형이 글자층 쪽이면 본문은 그대로 두고 확인 항목만 다는 일(기본은 함)")
        p.add_argument("--suspect-max", type=int, default=8, help="쪽당 묻는 합의 의심 자리 수 상한(기본 8, 이미 물은 자리도 셈. 혼동 장부가 있으면 잦은 쌍부터)")
        p.add_argument("--force-suspects", action="store_true", help="이미 물은 합의 의심 자리도 다시 물음(앞 결과를 바꿈)")
        p.add_argument("--readjudicate", action="store_true",
                       help="앞 차례에 답했지만 고르지 못한 〔a/b〕 자리와 글자가 작아 묻지 않은 자리도 다시 물음(기본은 건너뜀 — 다시 실행할 때마다 다시 사지 않게. --skip-answered 보다 앞섬)")

    def answered_opt(p):                                                # adjudicate·build·run 에 한 번씩(run 은 adjudicate_opts·build_opts 를 둘 다 써서 그 안에 두면 겹친다)
        p.add_argument("--skip-answered", choices=SKIP_ANSWERED, default="any-model",
                       help="이미 물어 결론 난 3차 자리·문맥 교정 후보를 다시 묻지 않을 범위. any-model(기본)=어느 모델이 물었든 — 문맥 교정은 다른 모델이 고른 답도 그대로 쓰고 "
                            "못 고른 후보는 원문대로 둠 / same-model=이번 모델이 물은 것만(모델을 바꾸면 그 모델로 다시 물음 — 호출 듦). 3차는 --readjudicate 가 이것보다 앞섬(모두 다시 물음)")

    def build_opts(p):
        p.add_argument("--docx", action="store_true", help="DOCX 도 함께 생성")
        p.add_argument("--out", help="출력 파일 이름(확장자 제외)")
        p.add_argument("--figure-min-mm", type=float, default=70)
        p.add_argument("--figure-large-min-mm", type=float, default=120, help="나경도·복잡한 표·계통도 최소 폭")
        p.add_argument("--chem-structures", action=argparse.BooleanOptionalAction, default=True,
                       help="화학구조식(OH·HO·CH₂OH·OGlc 같은 원자 기호 줄 묶음)을 원본 그림으로 넣고 원자 기호 줄은 본문에서 뺌(기본 켬). "
                            "판독 기록은 그대로. 끄려면 --no-chem-structures")
        p.add_argument("--no-join-pages", action="store_true", help="앞 쪽에서 이어지는 문단을 잇지 않음")
        p.add_argument("--whole-offset", type=int, default=None, help="분할 전 전체 PDF 쪽수 = PDF 쪽수 + N 을 기록에 함께 적음")
        p.add_argument("--append-report", action="store_true", help="문서 끝에 〔작업 기록〕 덧붙임")
        p.add_argument("--no-highlight", action="store_true", help="확인 등급 색·밑줄·범례를 넣지 않음(〔〕 표기와 고지 메모는 그대로)")
        p.add_argument("--display", choices=["standard", "simple"], default="standard",
                       help="문서 표시: standard=색·밑줄·〔〕·메모(검수용, 기본) / simple=단순 표시(형광 바탕 + 빨강·파랑·초록 글자만, 메모·괄호·쪽 기록 줄 없음, 제목·문단 스타일)")
        p.add_argument("--memo", choices=["none", "notice", "all", "inline"], default="none",
                       help="한컴 메모: none=색상만, 메모·고지를 문서에 넣지 않음(기본 — 고지는 검수 화면에) / notice=고지 사항만 메모 / "
                            "all=등급 근거까지 / inline=메모 없이 고지를 글 속 회색 〔고지: …〕 로")
        p.add_argument("--no-context", action="store_true", help="문맥 추정(이 판독의 다른 대목이 가리키는 후보에 밑줄)을 하지 않음")
        p.add_argument("--no-page-breaks", action="store_true", help="원본 쪽마다 쪽 나누기를 넣지 않음")
        p.add_argument("--check-list", choices=["none", "extra", "all"], default="none",
                       help="쪽 끝 확인 목록: none=없음(기본, 문서에는 OCR 본문만), extra=본문에 표시 못 한 항목만, all=전부. 전체 목록은 검수 화면에 있음")
        p.add_argument("--split", type=int, default=0, help="N쪽씩 여러 HWPX 로 나눔(0=한 파일). 700쪽짜리를 권별로 나눌 때")
        p.add_argument("--no-document-editing", action="store_true", help="기본 HWPX의 문단 이음·약재 사이 빈 줄·약재명과 쉼표 뒤 공백 정리를 끔")
        p.add_argument("--no-common-layout", action="store_true", help="공통 편집의 제목 가운데 맞춤·책/권/장 새 쪽 시작·외톨이줄 보호를 끔")
        from .hwpx_output_rules import add_arguments
        add_arguments(p)
        p.add_argument("--no-normalize", action="store_true", help="최종 문서의 간체→번체·MSR 부호·한자 문맥 교정을 생략(기본은 적용)")
        p.add_argument("--no-traditional", action="store_true", help="간체→번체 변환과 한자 치환 문맥 후보를 끔(云/雲·부호는 별도)")
        p.add_argument("--no-yun", action="store_true", help="云/雲 문맥 교정을 끔(원래 글자 보존)")
        p.add_argument("--no-korean-forms", action="store_true",
                       help="한국 표준 한자체(KS X 1001) 변환을 끔: 爲·眞·說 대신 為·真·説처럼 판독·간체→번체 결과의 자형을 그대로 둠")
        p.add_argument("--no-punctuation", action="store_true", help="중문부호 치환을 끔")
        p.add_argument("--punctuation-rules", help="편집한 중문부호 규칙 JSON: [{\"find\": \"，\", \"replace\": \", \"}, ...], 기본 부호 목록을 대체")
        p.add_argument('--hanja-rules', help='설정에서 편집한 한자 변환 규칙 JSON. 자동 치환·문맥 확인을 구분하며 내장 한자 규칙을 대체')
        p.add_argument('--yu-policy',choices=('classical','post1900','vernacular'),default='classical',
                       help='책별 于 표기: 고전은 일반 문장의 于→於, 1900년 이후 출판물·현대 백화문은 于 유지')
        p.add_argument("--no-context-model", action="store_true",
                       help="번체 문맥 교정에 모델을 부르지 않음: 규칙 변환(간체→번체·부호)은 하고, 문맥으로 갈리는 후보(发→發/髮, 云/雲 등)는 원문을 두고 교정 보고에 남김")
        p.add_argument("--layout", choices=["page", "flow", "source", "auto"], default="page",
                       help="문서 짜임: auto=자료 구조에 맞춰 자동 정리 / source=가로 PDF의 원본 배치 / flow=내용별 문단 / page=쪽별 대조. "
                            "명령줄 기본값은 page(예전 스크립트와 같은 결과). 창의 새 설정은 가로 PDF에 source를 쓰고, "
                            "결과 폴더의 책별 설정(book_settings.json)은 명령줄이 읽지 않으므로 필요하면 --layout·--template·--preset을 함께 주십시오")
        p.add_argument("--template", help="내용별 문서(--layout flow)를 채울 양식 HWPX — 그 스타일(제목-장·제목-절·본경 원문·주석…)과 쪽 설정을 쓴다")
        p.add_argument("--preset", default=None,
                       help="내용별 짜임 규칙: basic(기본 · 제목·문단 스타일) · regions(영역 종류만) · kaibao(本草 조문 — 開寶本草·證類 계열) · 또는 규칙 JSON 파일 경로(README '짜임 규칙 파일 만들기')")
        p.add_argument("--structure", choices=["auto", "bencao", "none"], default=None, help=argparse.SUPPRESS)   # 예전 이름: auto=kaibao · bencao=kaibao(약재명 늘) · none=regions
        p.add_argument("--no-bold", action="store_true", help="내용별 문서에서 쪽 이미지의 획 굵기를 재지 않음 — 굵은 글씨·보통 글씨(本草: 本經·別錄) 가르기와 판독이 빠뜨린 약재명 뒤 빈칸 찾기를 하지 않음(양식 HWPX 가 있고 짜임 규칙에 약재명 떼기(entry)가 있을 때만 잼)")
        bookmark_policy(p)
        p.add_argument("--textlayer-pdf", action="store_true",
                       help="HWPX와 같은 기본 이름·시각으로 검색 가능한 PDF도 만듦")
        p.add_argument('--source-review', action='store_true', help='원본 이미지 교차 판독 후 오독 후보와 각주 뒤 경계를 검수')
        p.add_argument("--hwpx-auto-layout", action="store_true",
                       help="편집용 기본 HWPX를 저장하기 전에 PDF와 OCR 위치를 대조하여 문단·열·목차를 정리")
        p.add_argument("--hwpx-publication",action="store_true",
                       help="편집 정교화 · 책 전체의 표제 위계, 글꼴, 주석, 쪽 나누기를 한글 스타일로 적용")
        from .document_format import parse as parse_document_format
        p.add_argument("--hwpx-document-format", type=parse_document_format, metavar="JSON",
                       help="편집 정교화용 언어별 글꼴·문단·용지 설정")
        p.add_argument("--hwpx-body-pt", type=float, choices=[n/2 for n in range(18,31)], default=11.5, metavar="PT")
        p.add_argument("--hwpx-line-percent",type=int,choices=range(140,201),default=165,metavar="PERCENT")
        p.add_argument("--hwpx-design-instruction", default="", help="대표 쪽 AI 설계에 사용할 편집 지시")
        p.add_argument("--hwpx-resume", action="store_true", help="같은 원본·판독·서식의 편집 기록 이어하기")
        p.add_argument("--hwpx-repair-ai", choices=("chatgpt","claude"),
                       help="해당 범위에서만 원본 이미지·판독 문구로 미흡한 문단을 AI 자동 보완")
        p.add_argument("--hwpx-repair-pages", default="", help="AI 자동 보완 전송 허용 범위 (예 10,18-20)")
        p.add_argument("--hwpx-editor-ai", choices=("auto", "claude", "chatgpt", "gemini", "off"), default="off",
                       help="책 전체의 판독 글을 구독 AI에 보내 문단·제목·원문·번역문을 나눔(그림은 보내지 않고 글자는 바꾸지 않음)")
        p.add_argument("--hwpx-layout-ai", choices=("chatgpt", "claude"),
                       help="지정한 대표 쪽 이미지와 본문을 선택한 외부 AI에 보내 한 번만 서식 설계")
        p.add_argument("--hwpx-layout-pages", default="", help="외부 AI에 보낼 PDF 쪽 번호(편집 범위에서 최대 6쪽, 예 3,9,21)")
        p.add_argument('--hwpx-bookmarks', choices=('headings', 'none'), default='legacy',
                       help='HWPX 책갈피를 제목마다 하나씩 달거나 모두 뺌')

    p = sub.add_parser("inspect"); common(p, pages=False); p.set_defaults(fn=cmd_inspect)
    p = sub.add_parser("plans", help="구독 계정(Claude Code·Codex CLI·Gemini CLI)의 설치·로그인 상태(모델 호출 없음)")
    p.add_argument("--test", action="store_true",
                   help="연결 시험: 쓸 수 있는 계정마다 작은 요청 하나를 실제로 보내 답하는지, 어느 모델인지, 실패하면 그 이유를 보임")
    p.set_defaults(fn=cmd_plans)
    p = sub.add_parser("confusions", help="엔진 혼동 장부: 로컬 엔진이 자주 틀린 글자 보기·제외·초기화(모델 호출 없음)")
    p.add_argument("--top", type=int, default=30, metavar="N", help="보일 줄 수(기본 30)")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--reset", action="store_true", help="장부를 비움(교정본·비교 프로젝트는 그대로)")
    action.add_argument("--enable", action="store_true", help="검증 경로에 장부를 씀")
    action.add_argument("--disable", action="store_true", help="장부를 모으기만 하고 검증 경로에는 쓰지 않음")
    action.add_argument("--exclude", nargs=3, metavar=("엔진", "읽은글자", "확정글자"), help="잘못 쌓인 쌍을 제외")
    action.add_argument("--include", nargs=3, metavar=("엔진", "읽은글자", "확정글자"), help="제외한 쌍을 되살림")
    p.set_defaults(fn=cmd_confusions)
    p = sub.add_parser("glyph-samples", help="글자 이미지 조각: 로컬 엔진 미세조정용 (줄 이미지, 확정 글) 보기·내보내기·지우기(모델 호출 없음)")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--export", metavar="빈폴더", help="PaddleOCR 인식 학습 형식(images/ · rec_gt.txt · samples.jsonl)으로 내보냄")
    action.add_argument("--enable", action="store_true", help="저장·인식이 끝날 때 조각을 모음(기본)")
    action.add_argument("--disable", action="store_true", help="조각을 더 모으지 않음(모은 것은 그대로)")
    action.add_argument("--reset", action="store_true", help="모은 조각을 모두 지움")
    p.add_argument("--min-grade", choices=("ai_auto", "ai_confirmed", "human"), default="ai_confirmed",
                   help="내보낼 최소 등급(기본 ai_confirmed: 사람이 직접 고쳤거나 사람이 고르거나 검수한 것)")
    p.add_argument("--engine", action="append", metavar="엔진", help="이 엔진의 조각만 내보냄(여러 번 쓸 수 있음)")
    p.add_argument("--kind", action="append", choices=("corrected", "verified"),
                   help="내보낼 종류(기본: 둘 다 — 고친 줄과 사람이 검수한 그대로의 줄)")
    p.add_argument("--rotate-vertical", action="store_true", help="세로쓰기 줄 조각을 90° 돌려 내보냄")
    p.set_defaults(fn=cmd_glyph_samples)
    p = sub.add_parser("prepare"); common(p); p.add_argument("--force", action="store_true"); p.set_defaults(fn=cmd_prepare)
    p = sub.add_parser("read"); common(p); read_opts(p); p.set_defaults(fn=cmd_read)
    p = sub.add_parser("estimate", help="판독 전 호출·토큰·비용 어림"); common(p); read_opts(p)
    p.add_argument("--price-in", type=float, help="입력 토큰 100만 개당 USD"); p.add_argument("--price-out", type=float, help="출력 토큰 100만 개당 USD")
    p.add_argument("--fx", type=float, help="원/달러 환율(원화 표시)"); p.set_defaults(fn=cmd_estimate)
    def mixed_recheck(p):
        p.add_argument("--mixed-line-recheck", action="store_true",
                       help="가로쓰기 한글·한자 혼용 스캔의 줄을 로컬 RapidOCR로 재인식. HWPX는 --layout source 사용")

    p = sub.add_parser("build"); common(p); build_opts(p); answered_opt(p); mixed_recheck(p)
    p.add_argument("--reuse-records", action="store_true", help="기존 OCR 기록으로 문서 생성. 원본 불일치 시 기록을 이동하지 않고 중단")
    p.add_argument("--reader", choices=PROVIDERS, default="gemini", help="한자 치환 후보의 문맥을 판단할 제공사")
    p.add_argument("--model", help="문맥 판단 모델(기본은 선택한 제공사 기본 모델)")
    max_calls_opt(p); p.set_defaults(fn=cmd_build)
    p = sub.add_parser("remerge", help="저장된 1차·2차 판독으로 비교·표시를 다시 계산(모델 호출 없음)"); common(p)
    p.add_argument("--mode", choices=["auto", "vertical", "horizontal_zh"], default="auto", help="읽기 모드(auto=결과 폴더에 적힌 값·글자층 판정)")
    p.set_defaults(fn=cmd_remerge)
    p = sub.add_parser("annotations", help="쌍행소주 후보 검출·별도 재판독(본문은 위치를 지정하여 수동 반영)"); common(p)
    p.add_argument("--direction", choices=["auto", "vertical", "horizontal"], default="auto",
                   help="소주 방향(auto=기존 판독 방향, 기록이 없으면 vertical)")
    p.add_argument("--reread", action="store_true", help="검출을 마친 후보의 두 소열을 각각 재판독(모델 호출)")
    p.add_argument("--candidate", action="append", help="재판독할 후보 ID(여러 번 지정 가능, 생략 시 전체)")
    p.add_argument("--reader", choices=PROVIDERS, default="gemini")
    p.add_argument("--model", help="재판독 모델(비우면 제공사 기본값)")
    p.add_argument("--max-calls", type=int, default=12, help="재시도 포함 호출 상한(기본 12, 1 이상)")
    from .small_annotations import command as annotations_command
    p.set_defaults(fn=annotations_command)
    p = sub.add_parser("adjudicate", help="3차 글자 판별: 1차·2차가 갈린 〔a/b〕 자리를 글자 하나씩 크게 잘라 모델에 자형만으로 묻는다"); common(p)
    p.add_argument("--reader", choices=PROVIDERS, default="gemini")
    p.add_argument("--model", help="선택한 제공사의 이미지 판별 모델(비우면 제공사 기본 모델)")
    p.add_argument("--thinking-budget", type=int, default=None)
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--max-sites", type=int, default=0, help="쪽당 판별할 자리 수 상한(0=전부)")
    p.add_argument("--zoom", type=int, default=6, help="글자 조각 확대 배율(기본 6)")
    p.add_argument("--workers", type=int, default=8, help="동시에 판별할 쪽 수의 최대(기본 8). 한도(429)가 나면 자동으로 줄인다")
    p.add_argument("--workers-start", type=int, default=4, help="시작 동시 쪽 수(기본 4)")
    max_calls_opt(p)
    adjudicate_opts(p); answered_opt(p)
    p.add_argument("--mode", choices=["auto", "vertical", "horizontal_zh"], default="auto")
    p.set_defaults(fn=cmd_adjudicate)
    p = sub.add_parser("ledger", help="혼동 장부: 결과 폴더의 판독·대조 기록에서 글자 쌍 빈도를 모아 confusion.json 과 표로"); common(p, pages=False)
    p.add_argument("--top", type=int, default=30); p.set_defaults(fn=cmd_ledger)
    p = sub.add_parser("review"); common(p); p.set_defaults(fn=cmd_review)
    p = sub.add_parser("eval", help="평가: 저장된 판독 기록을 사람이 입력한 원본 HWPX 와 맞춰 단계별 CER·표시 밖 오류율·3차 정밀도를 잼(모델 호출 없음)"); common(p)
    from .evaluate import add_arguments as _eval_args, cmd_eval
    _eval_args(p); p.set_defaults(fn=cmd_eval)
    p = sub.add_parser("report"); common(p); p.set_defaults(fn=cmd_report)
    p = sub.add_parser("mark"); common(p); p.add_argument("--status", required=True, choices=STATUSES); p.add_argument("--note")
    p.add_argument("--clear-check", action="store_true", help="'판독 확인 필요' 표시를 지움(사람이 확인한 뒤)"); p.set_defaults(fn=cmd_mark)
    p = sub.add_parser("run"); common(p); read_opts(p); adjudicate_opts(p); build_opts(p); answered_opt(p); mixed_recheck(p); p.set_defaults(fn=cmd_run)
    p.add_argument('--recheck-from', help='기존 OCR 작업 폴더를 보존하고 새 --work 폴더에서 재판독')
    p.add_argument('--recheck-mode', choices=('suspect', 'all'), default='suspect', help='의심 쪽 우선 또는 전체 재판독')
    from .local_options import FAST_STRATEGIES
    p.add_argument("--ocr-strategy", choices=("local-first", "local-plans", *FAST_STRATEGIES, "ai-full"), default="local-first",
                   help="local-first(기본)=구독 계정이 읽고, 모두 막히면 API(--local-ai-api-fallback) → 로컬 엔진; "
                        "local-plans=설치된 로컬 엔진 모두와 구독 계정이 함께 읽음(API 없음); local-fast=빠른 로컬 인식; local-fast-review=빠른 로컬과 AI 선별 검증 병행; ai-full=전체 쪽 AI 판독")
    p.add_argument("--reread", action="store_true",
                   help="--pages 로 고른 쪽만 구독 AI가 정밀하게 다시 읽음(문서는 만들지 않음 — 다음 HWPX 출력에 들어감). 직접 고친 쪽은 그대로")
    p.add_argument("--local-engine-root", help="tools 폴더를 포함하는 로컬 엔진 설치 루트")
    p.add_argument("--local-profile", choices=("traditional", "simplified", "mixed"), default="traditional")
    p.add_argument("--local-profile-check", action=argparse.BooleanOptionalAction, default=True,
                   help="번체·간체로 읽기 전에 원본 글자층(없으면 Tesseract 표본 쪽)에서 한글을 찾아, 한글 책이면 "
                        "한글·한자 혼용(mixed)으로 바꿔 읽음(기본 켬). 중국어 모델은 한글을 읽지 못함. 끄려면 --no-local-profile-check")
    p.add_argument("--local-ai-review", action=argparse.BooleanOptionalAction, default=True,
                   help="로컬 인식의 의심 구간을 구독 또는 API로 검증(연결이 없으면 대상으로 보관). 끄더라도 --local-ai-page 쪽 판독은 별도")
    p.add_argument("--local-engine-plan", choices=("all", "fast"), default="all",
                   help="(시험) fast=처음 5쪽은 모든 엔진, 그 뒤로는 이긴 엔진 1~2개만 먼저 읽고 점수가 낮은 쪽만 모든 엔진으로 다시")
    p.add_argument("--local-all-engines", action="store_true",
                   help="절약 읽기에서도 설치된 로컬 엔진을 모두 실행(기본: 엔진 글은 대조용이라 처음 읽는 쪽은 Tesseract 하나만 — 훨씬 빠름)")
    p.add_argument("--local-vote", action="store_true", help="(시험) 엔진 3개 이상 중 과반이 같게 읽은 글자를 기준 판독 대신 채택(초록, 되돌릴 수 있음)")
    p.add_argument("--local-columns", action=argparse.BooleanOptionalAction, default=True,
                   help="가로쓰기 두 단 본문 쪽을 문서에서 왼쪽 단·오른쪽 단 차례로 놓음(기본 켬). 표·사진 설명처럼 짧은 조각은 두 단으로 보지 않음. "
                        "Tesseract는 두 단을 처음부터 나눠 읽음. 끄려면 --no-local-columns")
    p.add_argument("--local-textlayer-witness", action="store_true", help="(시험) PDF에 있던 글자층이 다르게 읽은 글자를 파랑으로 표시")
    p.add_argument("--local-skip-blank", action="store_true", help="(시험) 어두운 화소가 거의 없는 빈 쪽은 엔진을 실행하지 않음")
    p.add_argument("--local-enhance", choices=("none", "contrast"), default="none",
                   help="(시험) 엔진 입력 보정: contrast=자동 대비(0.5%% 자름, 크기·좌표 그대로). 미리보기·AI 조각도 같은 화소")
    p.add_argument("--local-ai-auth", choices=("auto", "subscription", "api"), default=None,
                   help="AI 검증 연결 방식. subscription=PC에 로그인된 구독 계정 프로그램(Claude Code·Codex CLI·Gemini CLI)으로 "
                        "구독 사용량에서 차감(API 요금 없음, 개인 사용), api=API 키만, auto(기본)=API 키가 없으면 로그인된 구독 계정. "
                        "환경 변수 YEONE_OCR_CLAUDE_AUTH 로도 지정")
    p.add_argument("--local-ai-plan", choices=("auto", "claude", "chatgpt", "gemini"), default=None,
                   help="구독 계정: claude=Claude Code(claude -p), chatgpt=OpenAI Codex CLI(codex exec, ChatGPT 로그인), "
                        "gemini=Antigravity CLI(agy -p, Google 계정 · 없으면 Gemini CLI). auto(기본)=Claude → ChatGPT → Antigravity(Google) 순. "
                        "계정을 고르면 그것부터 쓰고, 한도에 닿으면 나머지 순서대로. "
                        "환경 변수 YEONE_OCR_AI_PLAN 으로도 지정. 상태 확인: `yeone-ocr plans`")
    p.add_argument("--local-review-only", action="store_true",
                   help="기존 OCR·쪽 AI 판독·교정문을 보존하고 미완료 검증만 실행. 새 교정은 제안으로 저장하며 자동 적용하지 않음")
    p.add_argument("--old-records", choices=("keep", "reread"), default="keep",
                   help="예전 방식(AI 전체 쪽 판독)으로 읽은 쪽: keep(기본)=그대로, reread=새 방식으로 다시 읽어 저장. "
                        "직접 고친 쪽은 두고, AI가 읽지 못한 쪽은 예전 기록으로 되돌림")
    p.add_argument("--local-resume", choices=("unfinished", "continue", "all"), default="unfinished",
                   help="판독 기록이 있는 쪽(중간에 멈춘 실행을 이어서 할 때): unfinished(기본)=끝나고 조건이 같은 쪽은 건너뛰고 "
                        "보류·실패한 검증이나 바뀐 쪽만 다시, continue=앞선 쪽은 점검하지 않고 그대로 둔 채 기록 없는 쪽부터(가장 빠름), "
                        "all=앞선 쪽을 모두 다시 점검한 뒤 이어서(조건 확인·검증 계획·남은 검증, 끝난 검증은 다시 사지 않음)")
    p.add_argument("--local-ai-parallel", type=int, choices=range(1, 5), metavar="1-4", default=3,
                   help="구독 계정으로 검증할 때 동시에 보내는 AI 요청 수(기본 3, 1 = 하나씩). 한 쪽의 검증 묶음 여럿을 함께 보내 "
                        "빨라지며 총 사용량은 같고 한도가 그만큼 빨리 참. 응답 확인·기록은 차례대로. API 키로 검증할 때는 하나씩")
    p.add_argument("--local-ai-split", action=argparse.BooleanOptionalAction, default=False,
                   help="로그인된 구독 계정 여럿(Claude·ChatGPT·Gemini)에 쪽을 나눠 보냄(기본 끔: 정한 순서대로 한 계정씩): 엔진이 다음 쪽을 읽는 동안 "
                        "계정마다 맡은 쪽의 AI 쪽 판독·검증을 함께 진행. 한 쪽은 한 계정이 끝까지 검증. 한도를 나눠 쓰고 빨라지지만 "
                        "쪽마다 검증한 모델이 다를 수 있음(ChatGPT·Gemini의 정확도는 아직 재지 않음)")
    p.add_argument("--local-ai-pages", type=int, choices=range(1, 9), metavar="1-8", default=8,
                   help="구독 계정 하나가 AI 판독·검증을 함께 맡는 쪽 수(기본 8, 1 = 한 쪽씩). 엔진은 AI의 답을 기다리지 않고 다음 쪽을 "
                        "계속 읽고, 엔진을 마친 쪽은 차례대로 계정에 넘어감. 쪽 수만큼 빨라지며 총 사용량은 같고 한도가 그만큼 빨리 참")
    p.add_argument("--local-gemini-model", help="Antigravity 구독 모델 ID(agy models); API 모델과 별도")
    p.add_argument('--local-reference-hwpx', help='이 책의 기존 OCR HWPX를 읽기 전용 참고 문맥으로 대조. 정답으로 덮어쓰거나 원본 이미지 검증을 생략하지 않음')
    p.add_argument("--local-ai-api-fallback", action=argparse.BooleanOptionalAction, default=False,
                   help="구독 계정을 모두 쓸 수 없으면 API 키(Claude → ChatGPT → Gemini)로 이어 읽음. 요금이 청구됨(기본 끔). "
                        "키는 ANTHROPIC_API_KEY·OPENAI_API_KEY·GEMINI_API_KEY")
    p.add_argument("--local-ai-api-calls", type=int, default=None, metavar="N", help="그때 한 번 실행에서 쓸 API 호출 상한(기본 300)")
    p.add_argument("--local-ai-api-model", action="append", metavar="제공사=모델", help="그때 쓸 모델. 예: gemini=모델이름 (여러 번 쓸 수 있음)")
    p.add_argument("--local-ai-page", choices=("auto", "off", "witness", "prefer"), default="auto",
                   help="구독 계정(--local-ai-plan)으로 쪽 전체를 원래 해상도 띠로 잘라 처음부터 한 번 더 읽고 엔진 판독과 맞춰 봄. "
                        "auto(기본)=구독 계정에 로그인되어 있으면 prefer, 아니면 off. "
                        "prefer=짧게 다른 곳은 AI 글자를 문서에 넣음(초록), witness=엔진 글자를 두고 다른 곳만 파랑. 긴 차이는 빨강. "
                        "비교·교정 창의 엔진 판독은 그대로")
    p.add_argument("--local-ai-double", action=argparse.BooleanOptionalAction, default=True,
                   help="AI 쪽 판독(prefer)을 자르는 위치를 바꿔 따로 두 번 읽고, 서로 다르거나 엔진이 다르게 본 글자만 확대해 다시 확인(기본 켬). "
                        "두 판독이 일치하면 엔진이 거의 못 읽은 쪽도 AI 판독이 문서 글이 되고 의심 구간 검증은 생략. "
                        "끄면(--no-local-ai-double) 한 번만 읽어 구독 사용량이 줄지만 덜 정확함")
    p.add_argument("--local-ai-level", choices=("economy", "precise"), default="economy",
                   help="AI가 쪽을 읽는 방식. economy(절약, 기본): Claude 구독이면 가장 정확한 모델로 한 번만 읽고 의심 글자를 빨강으로 표시. "
                        "precise(정밀): 두 모델이 따로 읽고 다른 글자를 확대해 재확인(쪽당 요청 보통 3회). 오류 수는 비슷하고 확인할 빨강 표시가 줄어듦. "
                        "Claude 구독이 없으면 economy도 두 번 읽음")
    p.add_argument("--local-ai-pen", action="store_true",
                   help="절약에서 밑줄·필기가 보이는 쪽만 선을 지운 그림으로 한 번 더 읽고, 다르게 읽힌 글자를 확대해 확인(기본 끔). "
                        "그런 쪽의 요청이 약 2.5배로 늘며 줄어드는 오류는 적음")
    p.add_argument("--local-ai-limit", choices=("other", "provisional", "wait"), default="other",
                   help="Claude 구독으로 읽다가 한도가 차면. other(기본): 다음 구독 계정이 이어 읽음(기다리지 않음). provisional: 다른 구독으로 임시로 읽어 문서를 만들고, 한도가 6시간 안에 풀리면 기다렸다가 "
                        "그 쪽만 Claude로 다시 읽음. wait: 임시로 읽지 않고 풀리면 이어 읽음")
    p.add_argument("--local-korean-forms", action=argparse.BooleanOptionalAction, default=True,
                   help="한글·한자 혼용 문서(--local-profile mixed)의 한자를 한국 표준 모양(KS X 1001)으로 맞춤(기본 켬): "
                        "説→說, 真→眞, 絕→絶, 緒→緖 등 KS X 1001에 없는 모양만. 비교·교정 창의 엔진 판독은 그대로. 끄려면 --no-local-korean-forms")
    p.add_argument("--local-ai-detail-tile", type=int, default=None, metavar="화소",
                   help="AI 검증 이미지가 이 크기(512~2048 화소)보다 크면 원래 해상도 조각도 함께 보냄(0=끔, 기본: 구독 계정이면 1024, 아니면 끔). "
                        "AI는 큰 이미지를 줄여서 보기 때문에 쪽 크기의 글 덩어리에서 작은 한글이 흐려짐. 예: 1024")
    p.add_argument("--local-ai-accept", action=argparse.BooleanOptionalAction, default=None,
                   help="AI 검증이 확신하고 안전 검사를 통과한 수정 제안을 본문에 바로 반영(초록, 되돌릴 수 있음). 기본: 구독 계정이면 켬, 아니면 끔")
    p.add_argument("--local-learned-confusions", action=argparse.BooleanOptionalAction, default=True,
                   help="엔진 혼동 장부(로컬 엔진별로 자주 틀린 글자)를 써서, 신뢰도가 높아도 그런 글자가 든 자리를 AI 검증에 보탬. "
                        "글자를 바꾸지는 않음(기본: 켬). 끄려면 --no-local-learned-confusions")
    p.add_argument("--local-ai-batch", type=int, choices=range(1, 5), metavar="1-4", default=None,
                   help="의심 구간 AI 검증 한 호출에 넣을 구간 수(기본: 구독 계정이면 4, 아니면 1)")
    p.add_argument("--local-ai-subscription-calls", type=int, default=0, metavar="N",
                   help="구독 계정의 의심 구간 검증 호출 상한(기본 0: 프로그램 자체 상한 없음). "
                        "양수이면 지정 횟수까지 검증. 쪽 판독 호출과 별도이며 서비스 사용 한도와 유료 API 상한은 유지")
    p.add_argument("--local-line-verification", action=argparse.BooleanOptionalAction, default=False,
                   help="PP-OCRv6의 줄 다시 읽기와 EasyOCR의 글꼴 대조(가로쓰기 한문)를 함(기본 끔). 측정한 4개 문서 19쪽에서 "
                        "결과 글자는 같고 번체 쪽당 시간만 30~37%% 늘었음. 흐린 스캔본에서 비슷한 글자를 더 가리고 싶을 때 켬")
    p.add_argument("--local-gpu-engines", action=argparse.BooleanOptionalAction, default=None,
                   help="설치된 CUDA 엔진(GLM-OCR·Surya·PaddleOCR server) 중 하나를 쪽마다 함께 돌림. 기본: 켬"
                        "(환경 변수 YEONE_OCR_GPU_ENGINES=0 이면 끔). 생성형 엔진이라 쪽당 시간이 크게 늘고, "
                        "켜면 그 엔진 결과가 없는 이미 읽은 쪽도 다시 처리함")
    p.add_argument("--local-exclude-engines", nargs="+", default=[], metavar="ENGINE",
                   choices=("ppocrv6", "rapidocr", "easyocr", "tesseract", "surya", "glmocr", "paddle_server"),
                   help="(시험) 자동 선택에서 뺄 엔진. 예: --local-exclude-engines easyocr")
    p.add_argument("--local-easyocr", action=argparse.BooleanOptionalAction, default=None,
                   help="EasyOCR도 함께 읽음. 기본: 가로쓰기는 끔(측정한 4개 문서에서 빼는 편이 한자가 더 정확하고 27~35%% 빠름, "
                        "문장부호 대조는 약해짐), 세로쓰기는 켬(측정 전)")
    p.add_argument("--local-easyocr-threads", type=int, choices=range(1, 33), metavar="1-32", default=2,
                   help="(시험) EasyOCR CPU 스레드 수(기본 2). 결과 글자는 같고 속도만 달라지는 설정")
    p.add_argument("--local-easyocr-batch", type=int, choices=range(1, 65), metavar="1-64", default=1,
                   help="(시험) EasyOCR가 한 번에 읽는 줄 수(기본 1). 늘리면 빨라질 수 있으나 글자가 조금 달라질 수 있음")
    p.add_argument("--local-engine-parallel", type=int, choices=range(0, 9), metavar="0-8", default=0,
                   help="로컬 우선 인식에서 한 쪽을 동시에 읽을 엔진 수(0=코어·메모리로 자동, 1=차례로). Tesseract만 쓸 때는 함께 읽는 쪽 수의 상한")
    p.add_argument("--local-ai-max-calls", type=int, choices=range(1, 101), metavar="1-100", default=20,
                   help="API 키로만 하는 의심 구간 검증의 호출 상한(기본 20, --max-calls도 함께 적용). 구독에서 API로 넘어간 요청은 --local-ai-api-calls를 따름")
    p.add_argument("--pdf-only", action="store_true", help="판독·3차 판별 뒤 검색 가능한 PDF만 만듦(문서 조립·자동 교정·HWPX 중간 저장 생략)")
    p = sub.add_parser("textlayer", help="검색 가능한 PDF: 판독 기록의 글을 원본 PDF에 보이지 않는 글자층으로 넣어 새 PDF로 저장"); common(p); mixed_recheck(p)
    p.add_argument("--out", help="저장할 PDF 경로(기본 결과 폴더 out/<이름> - YYMMDD_HHMMSS.pdf)")
    bookmark_policy(p)
    p.add_argument("--hwpx-editor-ai", choices=("auto", "claude", "chatgpt", "gemini", "off"), default="off",
                   help="책갈피의 단계를 구독 AI가 책 전체의 제목과 목차를 보고 정함(제목의 글자와 쪽은 그대로). 기본은 끔")
    p.add_argument("--keep-old-layer", action="store_true",
                   help="원본에 있던 숨은 글자층(다른 OCR)을 지우지 않고 둠. 기본은 판독 기록이 있는 쪽에서 지운다(검색이 두 번 걸리지 않게)")
    p.set_defaults(fn=cmd_textlayer)
    p = sub.add_parser("collate", help="책갈피 교정: HWPX 구획을 PDF 판독과 대조해 고친 사본을 저장"); common(p, pages=False); read_opts(p); thinking_opt(p)
    p.add_argument("--hwpx", required=True, help="교정할 HWPX")
    p.add_argument("--list", action="store_true", help="HWPX 책갈피·제목과 PDF 책갈피의 짝 목록만 보여 줌")
    p.add_argument("--limit", type=int, default=0, help="--list 에서 보여 줄 줄 수(0=전부)")
    p.add_argument("--section", help="교정할 책갈피·제목 이름(정확히, 또는 일부)")
    p.add_argument("--nth", type=int, help="같은 이름이 여럿일 때 몇 번째인지(1부터)")
    p.add_argument("--anchor-index", type=int, help="--list 번호로 구획을 바로 지정(1부터). 화면에서 쓴다")
    p.add_argument("--anchor-para", type=int, help="화면에서 선택한 구획의 시작 문단(0부터). 실행 전 위치를 확인한다")
    p.add_argument("--anchor-name", help="화면에서 선택한 구획 이름. 문단 위치와 함께 선택을 확인한다")
    p.add_argument("--heading-styles", help="책갈피처럼 쓸 HWPX 스타일 이름(쉼표로 여러 개, 앞이 큰 단위). 예 \"제목-본초명,제목-본초명(소)\". 비우면 이름에 '제목'이 든 스타일 전부")
    p.add_argument("--anchor-source", choices=["auto", "hwpx", "pdf"], default="auto",
                   help="구획 기준: auto(기본)=HWPX 책갈피·제목 스타일, 없으면 PDF 책갈피 이름으로 본문 검색 / hwpx / pdf")
    p.add_argument("--pdf-pages", help="PDF 책갈피 짝이 없을 때 쪽 범위를 직접(예 120-123)")
    p.add_argument("--policy", choices=["all", "sure", "memo"], default="sure", help="all=A·B2 자동, C 는 표시만 / sure=A 만(기본) / memo=표시만(글자 안 바꿈)")
    p.add_argument("--apply", action="store_true", help="대조 결과를 HWPX 에 반영해 사본(<이름>_교정.hwpx)으로 저장. 없으면 보고만")
    p.add_argument("--out", help="저장할 HWPX 경로(기본 <이름>_교정.hwpx)")
    p.add_argument("--memo", choices=["none", "notice", "all", "inline"], default=None,
                   help="교정 표시: none=색상만(기본, 메모·글 속 고지 없음; 상세 근거는 보고서) / notice=고지 사항만 메모 / all=모든 항목에 메모 / inline=글 뒤 〔…〕(이전 방식)")
    p.add_argument("--no-memo", action="store_true", help="(예전 이름) --memo inline 과 같음")
    p.add_argument("--all", action="store_true", help="구획 전체를 차례로 대조(--apply 면 교정본 하나에 쌓음). PDF 쪽을 못 찾는 구획은 건너뛰고 요약에 적음")
    p.add_argument("--no-glyph-check", action="store_true", help="대조 뒤 자형 편향·혼동 자리(入/人 등)를 글자 조각으로 모델에 묻는 3차 판별을 하지 않음")
    p.set_defaults(mode="auto")
    from .collate.run import cmd_collate
    p.set_defaults(fn=cmd_collate)
    from .refine_cli import add_parser as add_refine
    add_refine(sub)
    return ap


def cmd_confusions(args):
    """Show or manage the per-engine confusion ledger; touches no document or project."""
    from . import confusion_memory as memory
    try:
        if args.reset:
            memory.reset(); log("엔진 혼동 장부를 비웠습니다.")
        elif args.enable or args.disable:
            memory.set_enabled(bool(args.enable)); log("검증 경로에 엔진 혼동 장부를 " + ("씁니다." if args.enable else "쓰지 않습니다."))
        elif args.exclude:
            memory.suppress(*args.exclude); log("제외했습니다: " + " ".join(args.exclude))
        elif args.include:
            memory.unsuppress(*args.include); log("되살렸습니다: " + " ".join(args.include))
    except (OSError, ValueError) as exc:
        log(f"엔진 혼동 장부를 바꾸지 못했습니다: {exc}"); return 2
    learned = memory.LearnedConfusions.load()
    if learned.warning:
        log(learned.warning)
    for line in memory.summary_lines(learned, top=max(1, args.top)):
        log(line)
    return 0


def cmd_glyph_samples(args):
    """Show, export or manage collected line images; touches no document or project."""
    from . import glyph_samples as samples
    try:
        if args.enable or args.disable:
            samples.set_enabled(bool(args.enable)); log("글자 조각을 " + ("모읍니다." if args.enable else "더 모으지 않습니다."))
        elif args.reset:
            log(f"글자 조각을 지웠습니다(문서 {samples.reset()}개).")
        elif args.export:
            done = samples.export(args.export, min_grade=args.min_grade, engines=args.engine,
                                  kinds=tuple(args.kind or samples.KINDS), rotate_vertical=args.rotate_vertical)
            log(f"내보냄: {done['exported']}개 → {done['destination']}"
                + (f" · 파일이 없거나 바뀐 조각 {done['skipped']}개는 뺌" if done["skipped"] else ""))
    except (OSError, ValueError) as exc:
        log(f"글자 조각을 처리하지 못했습니다: {exc}"); return 2
    for line in samples.summary_lines(samples.stats()):
        log(line)
    return 0


def cmd_plans(args):
    """Which signed-in plans this PC can use; runs only the CLIs' status commands."""
    from . import subscriptions
    chosen, reason = subscriptions.pick(None)
    for plan in subscriptions.PLANS:
        state = subscriptions.status(plan, refresh=True)
        mark = ("사용 가능" if state["usable"] else "실행 실패" if state.get("runs") is False
                else "설치됨" if state.get("installed") else "없음")
        line = f"{subscriptions.NAMES[plan]:8} ({subscriptions.program(plan)}): {mark}"
        if state.get("path"):
            line += f" · {state['path']}"
        if state.get("plan") and state["usable"]:
            line += f" · {state['plan']}"
        log(line + ("" if state["usable"] else f" — {state.get('reason') or ''}"))
    log(f"자동 선택(YEONE_OCR_AI_PLAN={subscriptions.plan_choice()}): "
        + (subscriptions.NAMES[chosen] if chosen else "없음 — API 키로만 검증"))
    if getattr(args, "test", False):
        log("연결 시험(계정마다 작은 요청 하나를 실제로 보냅니다 · 구독 사용량에서 조금 차감):")
        for line in plan_test_lines():
            log("  " + line)
    return 0 if chosen else 1


def plan_test_lines(plans=None, *, gemini_model=None) -> list:
    """[연결 시험] / `plans --test`: one small real request through each usable plan, as a run sends it."""
    from . import subscriptions
    lines = []
    for plan in plans or subscriptions.PLANS:
        name = subscriptions.NAMES[plan]
        state = subscriptions.status(plan)
        if not state["usable"]:
            lines.append(f"{name}: 시험 안 함 — {state.get('reason') or '로그인 필요'}")
            continue
        result = subscriptions.probe(plan, gemini_model=gemini_model) if gemini_model else subscriptions.probe(plan)
        if result["ok"]:
            lines.append(f"{name}: 응답함 · 모델 {result['model']} · {result['seconds']:.0f}초")
        else:
            lines.append(f"{name}: 실패({result['seconds']:.0f}초) — {result['error']}")
    return lines


def disk_trouble(exc) -> str | None:
    """What a person can do about a drive that is full, gone, or not ours to write to; None for any other fault."""
    import errno
    if not isinstance(exc, OSError):                         # MuPDF gives the words of the system only
        text = str(exc)
        if not re.search(r"cannot (?:fwrite|fflush|fclose|open file|create file)", text):
            return None
        number = next((n for words, n in (("No space|too large|quota", errno.ENOSPC), ("denied|Read-only", errno.EACCES), ("Input/output error", errno.EIO))
                       if re.search(words, text, re.I)), None)
        if number is None:
            return None
        exc = OSError(number, text)
    where = f" ({exc.filename2 or exc.filename})" if exc.filename else ""
    code = getattr(exc, "winerror", None)
    if exc.errno in (errno.ENOSPC, errno.EFBIG, getattr(errno, "EDQUOT", -1)) or code in (39, 112):
        return f"저장 공간이 모자라 멈췄습니다{where}. 공간을 비운 뒤 다시 실행하면 끝난 쪽부터 이어서 합니다."
    if code in (32, 33):
        return f"다른 프로그램이 파일을 쓰고 있습니다{where}. 그 프로그램에서 닫은 뒤 다시 실행하세요. 끝난 쪽은 저장되어 있습니다."
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS) or code in (5, 19):
        return f"파일을 쓸 권한이 없습니다{where}. 다른 프로그램에서 열려 있으면 닫고, 아니면 결과 폴더를 쓸 수 있는 곳으로 바꾼 뒤 다시 실행하세요."
    if code in (21, 53, 59, 64, 67, 1167) or exc.errno in (errno.EIO, errno.ENODEV):
        return f"드라이브나 네트워크 폴더에 닿지 않습니다{where}. 연결을 확인한 뒤 다시 실행하면 끝난 쪽부터 이어서 합니다."
    if exc.errno in (errno.EEXIST, errno.ENOTDIR) and exc.filename:
        return f"결과 폴더 자리에 같은 이름의 파일이 있습니다{where}. 그 파일을 옮기거나 이름을 바꾼 뒤 다시 실행하세요."
    if code in (3, 206):
        return f"파일 이름이나 폴더 이름이 너무 깁니다{where}. 책을 이름이 짧은 폴더로 옮기거나 책 이름을 줄인 뒤 다시 실행하세요."
    return None


def main(argv=None):
    global LOCAL_API_CALLS, LOCAL_PAGE_CALLS
    LOCAL_API_CALLS = 0
    LOCAL_PAGE_CALLS = 0
    args = build_parser().parse_args(argv)
    if args.cmd in ("compare-engines", "plans", "confusions", "glyph-samples"):
        return args.fn(args)
    from ab_ocr.ocr import OCRCancelled
    from .comparison import ComparisonError
    from .pdfio import UnreadablePDF
    from .reader_gemini import set_call_cap, set_cancel_event
    set_call_cap(getattr(args, "max_calls", 0) or 0)        # 호출 상한은 명령마다 새로 센다(창 프로그램은 한 프로세스에서 명령을 여럿 돌린다)
    if getattr(args, "max_calls", 0):
        log(f"모델 호출 상한: 이번 명령에서 {args.max_calls}회(재시도 포함)")
    if not Path(args.pdf).exists() and not (args.cmd == "eval" and getattr(args, "pages", None)):   # eval 은 --pages 가 있으면 PDF 없이 기록만으로 잰다
        log(f"파일이 없습니다: {args.pdf}"); return 2
    if not getattr(args, "work", None) and (old := legacy_work_dir(args.pdf)):     # 예전 판의 이미지 결과 폴더(work/<이름>)는 저절로 옮겨 쓰지 않고 알린다
        log(f"참고: 예전 판의 결과 폴더가 있습니다: {old} — 그 판독 기록을 이어 쓰려면 --work \"{old}\" 을(를) 붙이십시오.")
    set_cancel_event(CANCEL)
    try:
        rc = args.fn(args)
        return 130 if CANCEL.is_set() and rc not in (0, None) else rc
    except ReaderError as e:
        if e.kind == "cancelled":
            log(str(e)); return 130
        raise
    except OCRCancelled:
        log("중지 — 끝난 쪽까지 저장했습니다. 다시 실행하면 이어서 읽습니다.")
        return 130
    except UnreadablePDF as exc:
        log(f"오류: {exc}")
        return 2
    except ComparisonError as exc:
        log(f"오류: {exc}")
        return 2
    except (OSError, pymupdf.mupdf.FzErrorBase) as exc:
        if (told := disk_trouble(exc)) is None:
            raise
        log(f"오류: {told}")
        return 2
    except KeyboardInterrupt:
        CANCEL.set()
        log("중지 — 끝난 쪽까지 저장했습니다. 다시 실행하면 이어서 읽습니다.")
        return 130
    finally:
        set_cancel_event(None)
