"""여러 책을 차례로 읽을 때의 목록과 끝난 책의 결과. 창 없이 시험할 수 있게 화면과 떼어 둔다."""
from pathlib import Path
import os


class NeedsAnswer(Exception):
    """A window that waits for an answer was about to open while nobody may be there."""


def _key(path):
    return os.path.normcase(os.path.abspath(str(path)))


class BookQueue:
    def __init__(self, waiting=()):
        self.waiting: list[str] = [str(p) for p in waiting]
        self.finished: list[tuple[str, str]] = []       # (book, how it ended)
        self.active = False                             # a queue run is going on: no window may wait for an answer
        self.paused = bool(self.waiting)                # left from before: starts only when asked
        self.stopped_at = ""                            # reading this book again goes on with the rest
        self.settings: dict = {}                        # of the first book, for books that have none of their own
        self.again: list[str] = []                      # books Claude's limit left with provisional pages

    def add(self, paths, current="") -> int:
        """Books already waiting, or being read now, are not added again."""
        known = {_key(p) for p in self.waiting} | ({_key(current)} if current else set())
        added = 0
        for path in paths:
            if Path(path).suffix.lower() == ".pdf" and _key(path) not in known:
                known.add(_key(path)); self.waiting.append(str(path)); added += 1
        return added

    def next(self):
        """The next book that is still there, left in the list until take(); a missing one is noted and passed over."""
        while self.waiting:
            path = self.waiting[0]
            if Path(path).is_file():
                return path
            self.finished.append((self.waiting.pop(0), "파일을 찾을 수 없어 건너뜀"))
        return None

    def take(self, path) -> bool:
        """The book is being started. False when it was taken off the list meanwhile."""
        if path not in self.waiting:
            return False
        self.waiting.remove(path)
        return True

    def note(self, path, words):
        self.finished.append((str(path), words))

    def pause(self, at=""):
        self.active, self.paused, self.stopped_at = False, True, _key(at) if at else ""

    def goes_on(self, book) -> bool:
        """Whether the end of this book's run starts the next one."""
        if self.paused and self.stopped_at and _key(book) == self.stopped_at:
            self.paused = False
        return not self.paused and (self.active or bool(self.waiting))

    def end(self):
        lines = [f"· {Path(path).name}: {words}" for path, words in self.finished]
        self.finished, self.active, self.settings = [], False, {}
        if self.again:                                  # not started by itself: the limit may still be closed
            self.waiting, self.again, self.paused = [*self.waiting, *self.again], [], True
        return lines

    def label(self) -> str:
        if not self.waiting:
            return ""
        names = ", ".join(Path(p).stem for p in self.waiting[:3])
        more = f" 외 {len(self.waiting) - 3}권" if len(self.waiting) > 3 else ""
        return f"이어서 읽을 책 {len(self.waiting)}권{' · 멈춰 있음' if self.paused else ''} · {names}{more}"
