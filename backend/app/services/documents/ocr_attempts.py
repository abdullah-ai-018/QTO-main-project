"""A note on disk of which OCR engine is reading a page, so a crash of the worker process is not repeated.

PaddleOCR is native code: a segfault or the kernel's out-of-memory killer ends the whole worker process, with no
Python exception to catch. So before an engine is called its name is written next to the sheet image, and removed once
it returns. When the page is read again (Celery redelivers the OCR task, or the analysis is started again) the note a
dead process left behind says which engine killed it, and that engine is skipped.

Each reader has its own note and holds an OS lock on it while it lives. The analysis and indexing workers may read one
sheet at the same time: a locked note belongs to a live reader and is ignored; an unlocked one was left by a dead one.
"""

import glob
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager

log = logging.getLogger(__name__)

MAX_DEATHS = 3  # the process died this many times on one page: stop reading it (PaddleOCR, then OCRia, then one more)
_LOCK_BYTE = 1 << 30  # Windows locks bytes, not files: lock one far past the content so the note can still be read
_local = threading.local()


def _lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, _LOCK_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _read(fd: int) -> dict | None:
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        note = json.loads(os.read(fd, 4096))
    except ValueError:
        return None
    return note if isinstance(note, dict) else None


def _prefix(image_path: str, kind: str) -> str:
    return f"{os.path.splitext(image_path)[0]}_ocr_try_{kind}_"


class PageAttempt:
    """One reading of one page. `crashed` holds the engines that took an earlier process down with them."""

    def __init__(self) -> None:
        self.crashed: set[str] = set()
        self.deaths = 0
        self._running: str | None = None
        self._fd: int | None = None
        self._path: str | None = None

    @property
    def exhausted(self) -> bool:
        return self.deaths >= MAX_DEATHS

    @contextmanager
    def running(self, engine: str):
        """Record that `engine` is about to be called. A process that dies inside leaves the record behind."""
        self._running = engine
        self._save()
        try:
            yield
        finally:
            self._running = None
            self._save()

    def _save(self) -> None:
        if self._fd is None:
            return
        data = json.dumps({"deaths": self.deaths, "crashed": sorted(self.crashed), "running": self._running}).encode()
        try:
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.ftruncate(self._fd, 0)
            os.write(self._fd, data)
            os.fsync(self._fd)  # a killed process keeps written data anyway; this also survives a killed container
        except OSError:
            log.warning("Could not save the OCR attempt note %s", self._path)

    def _open(self, image_path: str, kind: str) -> None:
        prefix = _prefix(image_path, kind)
        dead = []
        for path in glob.glob(glob.escape(prefix) + "*.json"):
            try:
                fd = os.open(path, os.O_RDWR)
            except OSError:
                continue
            note = _read(fd) if _lock(fd) else None  # a live reader holds the lock; an empty note is just being made
            if note is None:
                os.close(fd)
                continue
            self.crashed.update(note.get("crashed") or [])
            if note.get("running"):
                self.crashed.add(note["running"])
            self.deaths = max(self.deaths, int(note.get("deaths") or 0) + 1)
            dead.append((fd, path))
        self._path = f"{prefix}{uuid.uuid4().hex}.json"
        try:
            self._fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_EXCL)
            for _ in range(50):  # only another reader peeking at the new, empty note can hold it, and briefly
                if _lock(self._fd):
                    break
                time.sleep(0.02)
            self._save()
        except OSError:
            log.warning("Could not make an OCR attempt note beside %s", image_path)
        for fd, path in dead:  # removed only after their history is in the new note
            os.close(fd)
            _remove(path)

    def _close(self) -> None:
        if self._fd is None:
            return
        os.close(self._fd)
        self._fd = None
        _remove(self._path)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def current() -> PageAttempt | None:
    return getattr(_local, "attempt", None)


@contextmanager
def page_attempt(image_path: str, kind: str = "page"):
    """Cover one read of a sheet image (`kind`: the whole page, or its title block "corner"). Nested use for the same
    page shares the outer attempt. Leaving normally or with an exception removes the note: only a dead process leaves it."""
    outer, key = current(), (image_path, kind)
    if outer is not None and getattr(_local, "key", None) == key:
        yield outer
        return
    attempt = PageAttempt()
    attempt._open(image_path, kind)
    before = getattr(_local, "key", None)
    _local.attempt, _local.key = attempt, key
    try:
        yield attempt
    finally:
        _local.attempt, _local.key = outer, before
        attempt._close()
