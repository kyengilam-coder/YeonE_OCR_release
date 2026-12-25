"""Bound the work done per Tk callback without dropping progress or page events."""
import os
import queue
import time
import traceback
from pathlib import Path
from tkinter import TclError

# Leave room in each frame for keyboard input, movement and painting.
BUDGET = 0.012
MAX_ITEMS = 512
MAX_LOG_CHARS = 64 * 1024


def _failure(app, kind):
    """An error painting a widget must not strand the worker's completion notice."""
    from .process_diagnostics import record
    try:
        record(f"GUI event {kind} failed\n{traceback.format_exc()}")
    except (OSError, ValueError, RuntimeError):
        pass  # Diagnostic logging is optional when the disk is unavailable.
    try:
        app.v_status.set("화면 갱신 중 오류가 발생했습니다. 진행 기록과 결과 폴더를 확인하세요.")
    except (AttributeError, TclError):
        pass


def _recover_completion(app, item):
    if item[0] in ("image_order", "bundle"):
        app._bundle_in_progress = False
        vars(app).pop("_paste_queue", None)
    if vars(app).get("_closing"):
        return
    # The worker has exited or finished its writes. Never replay a save or launch.
    try:
        app._set_running(False)
    except Exception:  # noqa: BLE001 - isolate Tk callbacks and recover on the next tick
        app.running = False
        _failure(app, "unlock")
    app.open_after = None
    app._last_writer = None
    app._pending_output_run = None
    try:
        app.v_status.set("완료 처리 오류 · 다시 실행하기 전에 결과 폴더에서 저장 여부를 확인하세요.")
    except (AttributeError, TclError):
        pass


class _Frame:
    """Update accounting at every event. Only the expensive display is batched."""

    def __init__(self, app):
        self.app = app
        self.logs = []
        self.size = 0
        self.ledger = False
        self.stage = False
        self.value = None

    def progress(self, stage, done, total, calls=None):
        from .gui import App
        app = self.app
        tracker = app.tracker
        before = tracker.stage
        if App._count_calls(app, calls):
            self.ledger = True
        self.value = tracker.update(stage, done, total)
        seen = vars(app).setdefault("_seen", {})
        if stage == "again":
            seen.clear()
        if tracker.stage:
            seen[tracker.stage] = (tracker.done, tracker.total)
        if stage == "textlayer":
            seen[stage] = (done, total)
        self.stage |= tracker.stage != before

    def flush(self):
        from .gui import App
        app = self.app
        if self.logs:
            text = "".join(self.logs)
            self.logs.clear()
            self.size = 0
            try:
                app._append(text)
            except Exception:  # noqa: BLE001 - isolate Tk callbacks and recover on the next tick
                _failure(app, "log")
        value, ledger, stage = self.value, self.ledger, self.stage
        self.value = None
        self.ledger = self.stage = False
        if value is None:
            return
        try:
            if ledger:
                App._sync_ledger(app)
            if stage:
                App._sync_run_slot(app)
            app.progress.configure(value=app._bar_value(value))
            app._prog_shown = time.time()
            app.v_prog.set(app.tracker.live_text())
            App._sync_title(app)
            if not vars(app).get("_strip_dirty"):
                App._sync_progress(app)
        except Exception:  # noqa: BLE001 - isolate Tk callbacks and recover on the next tick
            _failure(app, "progress")


def progress(app, stage, done, total, calls):
    frame = _Frame(app)
    frame.progress(stage, done, total, calls)
    frame.flush()


def _dispatch(self, item):
    from .gui import App
    if item[0] == "done":
        self._finish(item[1], item[2])
    elif item[0] == "pkg":
        self._pkg_result(item[1])
    elif item[0] == "keycheck":
        self._keycheck_result(item[1])
    elif item[0] == "sections":
        App._accept_collate_index(self, item)
        self.after(60, lambda: self._reveal(self.ctable.master))      # 색인 결과 표가 위 칸 아래로 숨지 않게(낮은 화면)
    elif item[0] == "styles_suggest":
        same_source = len(item) < 3 or item[2] == os.path.normcase(str(Path(self.v_hwpx.get().strip()).resolve()))
        if same_source and not self.v_hstyles.get().strip():
            self.v_hstyles.set(item[1])
    elif item[0] == "ai_link":
        App._show_ai_link(self, item[1])
    elif item[0] == 'ai_switch_done':
        self._subscription_switch_busy = False
        self._append('  ' + item[1] + '\n')
        App._show_ai_link(self, item[2] if self.running else None)
    elif item[0] == "setup_done":
        App._setup_done(self, *item[1:])
    elif item[0] == "plan_test":
        App._plan_test_done(self, item[1])
    elif item[0] == "plans":
        if vars(self).get("l_plans") is not None:
            self.l_plans.configure(text=item[1])
            if len(item) > 2 and vars(self).get("_plans_tip") is not None:
                self._plans_tip.text = item[2]                       # 마우스를 올리면 계정마다 이유·경로·해결 방법
    elif item[0] == "plan_progress":
        if item[1] == self._plan_seq and self._plan_wait is not None:
            try:
                self._plan_wait.update_progress(*item[2:])
            except TclError:
                pass
    elif item[0] == "plan":
        self._plan_done(*item[1:])                           # 비용 창(wait_window)은 여기서 — 닫힐 때까지 큐는 기다린다(업데이트 알림이 비용 창 위로 뜨지 않게)
    elif item[0] == "bundle":
        self._bundle_msg(*item[1:])
    elif item[0] == "image_order":
        self.image_preview.finish_order(*item[1:])
    elif item[0] == "table":
        self._fill_table(*item[1:])
    elif item[0] == "counts":
        App._counts_done(self, *item[1:])
    elif item[0] == "pagemap":
        App._pagemap_done(self, *item[1:])
    elif item[0] == "page":
        App._on_page(self, *item[1:])
    elif item[0] == "fx":
        self._fx_fetched(item[1], item[2])
    elif item[0] == "update_check":
        self._update_checked(item[1], item[2])
    elif item[0] == "update_download":
        self._update_downloaded(item[1], item[2])


def _refresh(self):
    from .gui import App
    if vars(self).get("_strip_dirty"):                              # 쪽 알림은 큐를 다 비운 뒤 한 번만 다시 그린다(700쪽 책의 첫 알림 수백 개도)
        self._strip_dirty = False
        App._draw_strip(self)
        App._draw_legend(self)
        App._sync_progress(self)
    if getattr(self, "_closing", False):
        return
    self._offer_update()
    if getattr(self, "_closing", False):
        return
    if self.running and time.time() - self._prog_shown > 1.0:
        self.v_prog.set(self.tracker.live_text())
        self._prog_shown = time.time()      # 남은 시간(또는 지난 시간) 글을 1초마다 새로
        App._sync_progress(self)
    App._fit_host(self)                                             # 카드가 접히거나 늘면 본문 높이를 맞춘다(같으면 아무것도 하지 않음)
    if self.running and App._count_calls(self):
        App._sync_ledger(self)                                      # 장부의 이번 실행 호출(재시도 포함)


def poll(app):
    """Modal dialogs may run nested loops. Schedule the next poll only on return."""
    frame = _Frame(app)
    deadline = time.perf_counter() + BUDGET
    try:
        for _ in range(MAX_ITEMS):
            try:
                item = app.q.get_nowait()
            except queue.Empty:
                break
            try:
                kind = item[0]
                if kind == "log":
                    frame.logs.append(item[1])
                    frame.size += len(item[1])
                    if frame.size >= MAX_LOG_CHARS:
                        frame.flush()
                elif kind == "progress":
                    frame.progress(*item[1:])
                else:
                    if kind != "page":
                        frame.flush()
                    _dispatch(app, item)
                    if kind == "update_download" and getattr(app, "_closing", False):
                        return
            except Exception:  # noqa: BLE001 - isolate Tk callbacks and recover on the next tick
                _failure(app, str(item[0]) if item else "empty")
                if item and (item[0] in ("done", "image_order") or item[:2] == ("bundle", "done")):
                    _recover_completion(app, item)
            if time.perf_counter() >= deadline:
                break
        frame.flush()
        _refresh(app)
    except Exception:  # noqa: BLE001 - isolate Tk callbacks and recover on the next tick
        _failure(app, "refresh")
    finally:
        if not getattr(app, "_closing", False) or vars(app).get("_shutdown_wait"):
            try:
                app.after(8 if not app.q.empty() else 100, app._poll)
            except TclError:
                pass  # Window already closed by a nested dialog.
