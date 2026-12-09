"""Result files under `data/`: the time stamp in their names, the stamped
writes of runs and evals, the newest record per key over them, the
atomic write every cache and index goes through, and the lock file that
keeps two processes off one shared folder."""

import fcntl
import json
import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter

STAMP = "%Y%m%dT%H%M%S"  # UTC, so names sort by time


def stamp() -> str:
    return f"{datetime.now(UTC):{STAMP}}"


@contextmanager
def holding(lock: Path, *, alone: bool) -> Generator[None]:
    """The block runs holding `lock`: `alone` waits until no one else holds
    it and keeps everyone out; otherwise it is shared with others who
    share. Across threads and processes (each `open` is its own holder, so
    a holder that takes it again inside the block waits for itself); the
    OS drops it when the holder dies."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX if alone else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def write_atomic(path: Path, data: bytes) -> None:
    """A crash mid-write leaves the old file, never half of a new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_stamped[T](
    folder: Path, prefix: str, adapter: TypeAdapter[T], value: T
) -> Path:
    """`<folder>/<prefix>-<stamp>.json`; the path it wrote."""
    out = folder / f"{prefix}-{stamp()}.json"
    write_atomic(out, adapter.dump_json(value, indent=2))
    return out


def newest_by_key[T](
    folder: Path,
    glob: str,
    adapter: TypeAdapter[T],
    keep: Callable[[T], bool] = lambda _: True,
    source: dict[str, Path] | None = None,  # filled: key -> the file it came from
) -> dict[str, T]:
    """Key -> its newest value over the `{key: value}` files `glob` matches
    in `folder` (stamped names sort by time). Newest file first, and a value
    is parsed only if its key is new: superseded entries in an older format
    are never read. A value `keep` refuses never shadows an older one."""
    newest: dict[str, T] = {}
    for path in sorted(folder.glob(glob), reverse=True):
        stored: dict[str, object] = json.loads(path.read_text("utf-8"))
        for key, raw in stored.items():
            if key in newest:
                continue
            value = adapter.validate_python(raw)
            if keep(value):
                newest[key] = value
                if source is not None:
                    source[key] = path
    return newest


def every_by_key[T](
    folder: Path,
    glob: str,
    adapter: TypeAdapter[T],
    keep: Callable[[T], bool] = lambda _: True,
    sources: dict[str, list[Path]] | None = None,  # filled: each value's file
) -> dict[str, list[T]]:
    """Key -> every value `keep` accepts over the `{key: value}` files,
    oldest first: the rounds of an eval that runs each case k times."""
    every: dict[str, list[T]] = {}
    for path in sorted(folder.glob(glob)):
        stored: dict[str, object] = json.loads(path.read_text("utf-8"))
        for key, raw in stored.items():
            value = adapter.validate_python(raw)
            if keep(value):
                every.setdefault(key, []).append(value)
                if sources is not None:
                    sources.setdefault(key, []).append(path)
    return every
