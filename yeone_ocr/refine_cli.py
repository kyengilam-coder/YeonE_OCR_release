"""`refine` command: the AI output refinement of the settings window, from the command line.

    python -m yeone_ocr refine start   원본.pdf --work 결과/작업자료 [--pages 1-3]
    python -m yeone_ocr refine request 원본.pdf --work … "卷 제목을 장 제목으로" [--out 요청문.txt]
    python -m yeone_ocr refine apply   원본.pdf --work … --answer 답.json        (또는 --answer - 로 표준 입력)
    python -m yeone_ocr refine send    원본.pdf --work … "卷 제목을 장 제목으로" [--plan claude]
    python -m yeone_ocr refine undo | redo | status 원본.pdf --work …
    python -m yeone_ocr refine commit  원본.pdf --work …

Unlike other commands, refine reads and (on commit) writes the book settings of the result folder
(book_settings.json), because it refines exactly those settings.
"""
from __future__ import annotations

import sys
from pathlib import Path

ACTIONS = ("start", "request", "apply", "send", "undo", "redo", "status", "commit")


def add_parser(sub):
    p = sub.add_parser("refine", help="AI와 출력 다듬기: 지시 → AI 변경안 → 미리보기 HWPX 확인 → 다음 지시(이 책 설정에는 commit 때만 저장)")
    p.add_argument("action", choices=ACTIONS,
                   help="start=새 대화(대표 쪽 미리보기) · request=웹 채팅에 붙일 요청문 · apply=AI 답 적용 · send=연결된 구독으로 보내기 · "
                        "undo/redo=지시 단위로 되돌리기/다시 적용 · status=지금 상태 · commit=이 책 설정에 저장")
    p.add_argument("pdf", help="원본 PDF")
    p.add_argument("instruction", nargs="?", default="", help="AI에게 할 지시(request·send·apply)")
    p.add_argument("--work", help="결과 폴더의 작업자료(창에서 만든 책이면 그 폴더). 기본은 다른 명령과 같습니다")
    p.add_argument("--pages", default="", help="start: 대표 쪽(예 1-3, 20 · 최대 12쪽, 비우면 자동)")
    p.add_argument("--layout", choices=("flow", "auto"), help="start: 다듬을 형태(기본은 책 설정, 그 밖이면 flow)")
    p.add_argument("--template", help="start: 양식 HWPX(기본은 책 설정)")
    p.add_argument("--preset", help="start: 책 규칙(내장 이름 또는 JSON 경로 · 기본은 책 설정)")
    p.add_argument("--session", help="이어갈 대화 이름(output_refinement/ 아래 폴더 · 기본은 가장 최근)")
    p.add_argument("--answer", help="apply: AI 답 파일(- 이면 표준 입력)")
    p.add_argument("--out", help="request: 요청문을 저장할 파일(없으면 화면에 출력)")
    p.add_argument("--plan", choices=("auto", "chatgpt", "claude", "gemini"), default="auto", help="send: 쓸 구독 계정")
    p.set_defaults(fn=command)
    return p


def _session(refine, work_dir, name):
    if name:
        folder = Path(work_dir) / refine.SESSION_DIR / name
        if not (folder / "session.json").is_file():
            raise refine.RefinementError(f"다듬기 대화가 없습니다: {folder}")
        return refine.Session.load(folder)
    found = refine.sessions(work_dir)
    if not found:
        raise refine.RefinementError("이 책에 다듬기 대화가 없습니다. 먼저 refine start 를 실행하십시오.")
    return refine.Session.load(found[0])


def _status(refine, session, log):
    data = session.data
    log(f"대화 {data['id']} · 대표 쪽 {', '.join(map(str, data['pages'])) or '자동'} · "
        f"지시 {data['current']}/{len(session.turns)} 반영"
        + (f" · 이 책에 적용함({data['applied_to_book']['at']}, {data['applied_to_book']['turn']}번째까지)"
           if data.get("applied_to_book") else ""))
    preview = session.preview_path()
    if preview:
        log(f"미리보기: {preview}")
    if data.get("pending_instruction"):
        log(f"답을 기다리는 지시: {data['pending_instruction']}")
    for turn in session.turns[:data["current"]]:
        log(refine.describe_turn(turn))


def command(args, *, out=None):
    from . import output_refinement as refine
    from .cli import log
    from .state import Work, load_book_settings
    from .rule_request import sample_pages
    from .pdfio import open_pdf

    write = out or (lambda text: print(text, flush=True))
    work_dir = Work(args.pdf, getattr(args, "work", None), initialize=False).dir
    try:
        if args.action == "start":
            settings = load_book_settings(work_dir, warn=log) if work_dir.is_dir() else {}
            for key in ("layout", "template", "preset"):
                if getattr(args, key, None):
                    settings[key] = getattr(args, key)
            with open_pdf(args.pdf) as doc:
                pages = sample_pages(args.pages, len(doc)) if args.pages.strip() else []
            options = ["--mode", settings["mode"]] if settings.get("mode") else []
            work_dir.mkdir(parents=True, exist_ok=True)
            log("대표 쪽 미리보기를 만드는 중입니다(책 설정: " + (str(work_dir / "book_settings.json")
                if (work_dir / "book_settings.json").is_file() else "없음 — 기본값") + ").")
            session = refine.Session.start(args.pdf, work_dir, settings, pages=pages, base_options=options)
            for note in session.data["notes"]:
                log("알림: " + note)
            _status(refine, session, log)
            log("다음: refine request \"지시\" 로 요청문을 만들거나 refine send \"지시\" 로 구독에 보내십시오.")
            return 0

        session = _session(refine, work_dir, getattr(args, "session", None))
        instruction = (args.instruction or "").strip()
        if args.action == "status":
            _status(refine, session, log)
        elif args.action == "request":
            text, images = session.request(instruction)
            if args.out:
                Path(args.out).write_text(text, encoding="utf-8")
                log(f"요청문: {args.out}")
            else:
                write(text)
            log("첨부할 원본 쪽 그림: " + (", ".join(str(path) for path in images) or "없음"))
            log("AI의 답을 파일로 저장한 뒤 refine apply --answer 답.json 으로 적용하십시오.")
        elif args.action == "apply":
            if not args.answer:
                raise refine.RefinementError("--answer 로 AI 답 파일을 주십시오(- 이면 표준 입력).")
            answer = sys.stdin.read() if args.answer == "-" else Path(args.answer).read_text(encoding="utf-8-sig")
            instruction = instruction or session.data.get("pending_instruction", "")
            if not instruction:
                raise refine.RefinementError("이 답이 따르는 지시를 함께 주십시오(refine request 로 만든 지시는 저절로 이어집니다).")
            log("AI 답을 검사하고 미리보기를 다시 만드는 중입니다.")
            log(refine.describe_turn(session.apply_answer(instruction, answer)))
            log(f"미리보기: {session.preview_path()}")
        elif args.action == "send":
            log("연결된 구독으로 보내고 미리보기를 다시 만드는 중입니다.")
            log(refine.describe_turn(refine.send_with_plan(session, instruction, args.plan, log=log)))
            log(f"미리보기: {session.preview_path()}")
        elif args.action in ("undo", "redo"):
            current = session.undo() if args.action == "undo" else session.redo()
            log(f"지금 상태: {current}번째 지시까지 반영" if current else "지금 상태: 시작 상태")
            log(f"미리보기: {session.preview_path()}")
        elif args.action == "commit":
            saved = session.apply_to_book()
            log(f"이 책 설정에 저장했습니다: {work_dir / 'book_settings.json'} · 규칙 {saved.get('preset', '')}")
            log("원시 OCR·교정문은 바뀌지 않았습니다. 다음 HWPX 출력부터 적용됩니다"
                "(명령줄 build 에는 --layout·--template·--preset 을 함께 주십시오).")
        return 0
    except (refine.RefinementError, ValueError, OSError) as exc:
        log(f"다듬기 실패: {exc}")
        return 2
