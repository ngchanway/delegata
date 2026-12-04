"""Per-task run locks to prevent concurrent execution (work/.locks/)."""

import os
from contextlib import contextmanager

from .paths import PATHS


def _lock_path(task_id: str):
    return PATHS.work / ".locks" / f"{task_id}.lock"


def lock_held(task_id: str) -> bool:
    """True when a run lock file exists for this task id."""
    return _lock_path(task_id).exists()


@contextmanager
def task_lock(task_id: str):
    """Exclusive per-task lock. Yields True when acquired, False when held elsewhere."""
    lock_path = _lock_path(task_id)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        yield False
        return

    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield True
    finally:
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass
