"""엔진이 다음 쪽을 미리 읽게 하는 층.

한 쪽은 엔진 판독 뒤에 저장·비교·기록을 거친다. 그동안 엔진(특히 그래픽카드)이 쉬지 않도록, 방금 읽은 쪽과
똑같은 조건으로 다음 쪽을 미리 맡겨 둔다. 그 쪽의 차례가 오면 같은 조건의 요청만 미리 읽은 결과를 받고, 하나라도
다르면 그 자리에서 새로 읽는다. 기록·비교·저장 순서는 바뀌지 않는다.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading

DEPTH = 2                       # pages read before their turn: one is read while another waits, ready
PAGE_ENGINES = frozenset({"tesseract"})      # a program of its own per page on about one core: pages side by side


class ReadAhead:
    """``recognize`` stands in for EnginePool.recognize. ``wanted(number)`` says whether the run will really
    read that page (no record, no saved reading, not blank); it runs on a background thread."""

    def __init__(self, recognize, pages, wanted, *, depth=DEPTH, stopped=lambda: False):
        self._recognize, self._wanted, self._stopped = recognize, wanted, stopped
        self._pages, self._place = list(pages), {number: at for at, number in enumerate(pages)}
        self._depth = depth
        self.workers = 1                       # engines at once, as engine_parallelism decided for the last page
        self.lanes = 1                         # pages at once, where every engine is one of PAGE_ENGINES
        self._lock = threading.Lock()
        self._slot, self._active = threading.Condition(), 0      # engines at work, for this page and ahead of it
        self._ready = {}                       # request key -> Future
        self._asked = {}                       # engine -> (path, arguments) of the current page
        self._usual = {}                       # the same for the last page whose engines were all done
        self._current, self._running = None, 0
        self._next, self._busy, self._closed = 0, 0, False       # _busy: threads reading ahead
        self._threads, self._looked = [], {}

    @staticmethod
    def _key(path, page_number, engine, arguments):
        return (str(path), page_number, engine,
                tuple(sorted((name, repr(value)) for name, value in arguments.items() if name != "should_stop")))

    def recognize(self, path, *, engine, page_number=1, **arguments):
        key = self._key(path, page_number, engine, arguments)
        with self._lock:
            if page_number != self._current:
                self._current, self._asked = page_number, {}
                at = self._place.get(page_number, -1) + 1
                self._next = max(self._next, at)
                for old in [k for k in self._ready if self._place.get(k[1], -1) < at - 1]:
                    self._ready.pop(old).cancel()              # a page passed over
            self._asked[engine] = (path, arguments)
            future = self._ready.pop(key, None)
            self._running += 1
        try:
            if future is not None:
                return future.result()
            return self._engine(path, engine=engine, page_number=page_number, **arguments)
        finally:
            with self._lock:
                self._running -= 1
                done = not self._running and self._usual and set(self._asked) >= set(self._usual)
            if done:
                self.page_read()

    def _engine(self, path, **arguments):
        """One engine at work, never more at once than the memory and cores of this PC allow (workers)."""
        with self._slot:
            while self._active >= max(1, self.workers, self._side_by_side()):
                self._slot.wait()
            self._active += 1
        try:
            return self._recognize(path, **arguments)
        finally:
            with self._slot:
                self._active -= 1
                self._slot.notify_all()

    def _side_by_side(self):
        """Pages that may be read at the same time with the engines of the last page."""
        return max(1, self.lanes) if self._usual and set(self._usual) <= PAGE_ENGINES else 1

    def page_read(self):
        """The engines are done with the current page: let them go on while it is compared and saved."""
        with self._lock:
            if self._closed or self._running or not self._asked or self._stopped():
                return
            self._usual = dict(self._asked)
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            for _ in range(self._side_by_side() - self._busy):
                self._busy += 1
                self._threads.append(threading.Thread(target=self._work, daemon=True, name="yeone-read-ahead"))
                self._threads[-1].start()

    def _work(self):
        looked = self._looked                                  # number -> wanted(), asked while the page before is read
        while True:
            with self._lock:
                waiting = {key[1] for key in self._ready}
                if (self._closed or self._stopped() or self._next >= len(self._pages) or len(waiting) >= max(self._depth, self._side_by_side() + 1)
                        or not self._usual):
                    self._busy -= 1
                    return
                number, self._next = self._pages[self._next], self._next + 1
                asked, known = dict(self._usual), looked.pop(number, None)
            try:
                if not (known.result() if known is not None else self._wanted(number)):
                    continue
            except Exception:
                continue                                       # the page's own turn reports what is wrong
            with ThreadPoolExecutor(len(asked) + 1, thread_name_prefix="yeone-ahead") as pool:
                with self._lock:
                    if self._closed or self._place.get(self._current, -1) >= self._place[number]:
                        continue                               # its turn came first
                    for engine, (path, arguments) in asked.items():
                        self._ready[self._key(path, number, engine, arguments)] = pool.submit(
                            self._engine, path, engine=engine, page_number=number, **arguments)
                    following = self._pages[self._next] if self._next < len(self._pages) else None
                    if following is not None and following not in looked:
                        looked[following] = pool.submit(self._wanted, following)

    def close(self):
        """Drop what was not used and wait for a request already in an engine."""
        with self._lock:
            self._closed = True
            for future in self._ready.values():
                future.cancel()
            self._ready.clear()
            threads = list(self._threads)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join()
