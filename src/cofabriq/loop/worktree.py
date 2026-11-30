"""The throwaway worktrees the loop and the evals work in: add and remove,
what changed, put files back, layers committed locally.

A worktree is detached and never pushed; its commits exist only so that a
later diff measures one step's change and not the ones before it.

Code in the sandbox writes the worktree, so the host follows no link in
it: a path is taken only relative, without `..`, through folders that are
no links, and opened with `O_NOFOLLOW` (`inside`, `read_in`, `write_in`,
`remove_in`). And what the install left in ignored folders (node_modules,
.venv) is fingerprinted once: the checks see it through an overlay
(`loop/sandbox.py`), and an agent turn that changed it fails
(`after_agent`), since nothing ignored shows in a diff.
"""

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path, PurePosixPath

from cofabriq.files import holding
from cofabriq.git import AS_COFABRIQ, git, tracked


def clone_lock(clone: Path) -> Path:
    """Held alone by whatever moves or registers in a clone (a fetch and
    checkout, a worktree added or removed): git keeps worktree bookkeeping
    in the clone's .git, and two processes (a flow started from the
    browser, an eval in a terminal) would else collide in it."""
    return clone.with_name(f"{clone.name}.lock")


class UnsafePath(Exception):
    """A path that would leave the worktree: absolute, `..`, or through a
    link the sandbox made."""


class InstallChanged(UnsafePath):
    """The install's ignored files changed after it ran."""


def inside(worktree: Path, rel: str) -> Path:
    """`worktree / rel`, refused unless `rel` stays in the worktree: no
    absolute path, no `..`, no link among its folders (the last part is the
    caller's: opened with `O_NOFOLLOW`, or removed as a link)."""
    parts = PurePosixPath(rel).parts
    if not parts or PurePosixPath(rel).is_absolute() or ".." in parts:
        raise UnsafePath(f"{rel!r} is not a path inside the worktree")
    folder = worktree
    for part in parts[:-1]:
        folder = folder / part
        if folder.is_symlink():
            raise UnsafePath(f"{rel!r}: {part!r} is a link")
    return worktree.joinpath(*parts)


def read_in(worktree: Path, rel: str) -> bytes:
    """A regular file's bytes, never through a link (`FileNotFoundError`
    when there is none)."""
    path = inside(worktree, rel)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            raise
        raise UnsafePath(f"{rel!r}: {exc.strerror}") from exc
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafePath(f"{rel!r} is not a regular file")
        return f.read()


def write_in(worktree: Path, rel: str, data: bytes) -> None:
    """Write a file, its folders made; never through a link."""
    path = inside(worktree, rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o644)
    except OSError as exc:
        raise UnsafePath(f"{rel!r}: {exc.strerror}") from exc
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def remove_in(worktree: Path, rel: str) -> None:
    """Remove a file, a link (not what it points at) or a folder."""
    path = inside(worktree, rel)
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        shutil.rmtree(path)  # unlinks links inside, never follows them
    else:
        path.unlink()


def add_worktree(clone: Path, path: Path, commit: str) -> None:
    """A fresh detached worktree of `clone` at `commit` (an old one at the
    same path is removed first)."""
    remove_worktree(clone, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with holding(clone_lock(clone), alone=True):
        git(clone, "worktree", "add", "-q", "--detach", str(path.resolve()), commit)


def remove_worktree(clone: Path, path: Path) -> None:
    with holding(clone_lock(clone), alone=True):
        if path.exists():
            git(clone, "worktree", "remove", "--force", str(path.resolve()))
        git(clone, "worktree", "prune")
    install_record(path).unlink(missing_ok=True)


def changed_paths(worktree: Path) -> list[str]:
    """Tracked files changed and untracked files added (ignored ones, like
    node_modules, excluded)."""
    out = git(worktree, "status", "--porcelain", "-z", "--untracked-files=all")
    paths: list[str] = []
    entries = iter(out.split("\0"))
    for entry in entries:
        if not entry:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":  # renames carry the old path as the next entry
            paths.append(next(entries, ""))
    return sorted(p for p in dict.fromkeys(paths) if p)


def restore(worktree: Path, paths: list[str], originals: dict[str, bytes]) -> None:
    """Put protected paths back: the copied repro from its bytes, tracked
    files from HEAD, anything else (a new file) removed."""
    in_index = set(tracked(worktree))
    for p in paths:
        if p in originals:
            remove_in(worktree, p)  # a link in its place goes, not its target
            write_in(worktree, p, originals[p])
        elif p in in_index:
            inside(worktree, p)
            git(worktree, "checkout", "HEAD", "--", p)
        else:
            remove_in(worktree, p)


def diff(worktree: Path, exclude: list[str], base: str = "HEAD") -> str:
    """The change against `base`, new files included, `exclude` left out."""
    return _staged(worktree, base, exclude)


def changed_since(worktree: Path, base: str, exclude: list[str]) -> list[str]:
    """Paths changed against `base` (commits in the worktree included)."""
    names = _staged(worktree, base, exclude, "--name-only")
    return sorted(p for p in names.splitlines() if p)


def _staged(worktree: Path, base: str, exclude: list[str], *flags: str) -> str:
    git(worktree, "add", "-A")
    try:
        skip = [f":(exclude){p}" for p in exclude]
        return git(worktree, "diff", "--cached", *flags, base, "--", ".", *skip)
    finally:
        git(worktree, "reset", "-q")  # the index stays as the agent left it


def reset(worktree: Path) -> None:
    """Back to HEAD: tracked files restored, untracked ones removed (ignored
    ones, like node_modules, kept)."""
    git(worktree, "checkout", "-q", "HEAD", "--", ".")
    git(worktree, "clean", "-fdq")


def reset_hard(worktree: Path, commit: str) -> None:
    """Back to `commit`, layers on top dropped: tracked files restored,
    untracked ones removed (ignored ones kept)."""
    git(worktree, "reset", "-q", "--hard", commit)
    git(worktree, "clean", "-q", "-fd")


def keep_tests_at(worktree: Path, tests: list[str], base: str | None = None) -> None:
    """The code back to `base` (default HEAD) with `tests` as they are now:
    a test written against one tree, run on another."""
    kept = {p: read_in(worktree, p) for p in tests}
    if base is not None:
        git(worktree, "checkout", "-qf", "--detach", base)
    reset(worktree)
    for p, data in kept.items():
        write_in(worktree, p, data)


def commit_layer(worktree: Path, message: str) -> None:
    """Everything in the worktree as a local commit by cofabriq, so the next
    step's diff is measured against it. The clone's hooks don't run; an
    empty layer is still a commit."""
    git(worktree, "add", "-A")
    git(
        worktree,
        *AS_COFABRIQ,
        "commit",
        "-q",
        "--no-verify",
        "--allow-empty",
        "-m",
        message,
    )


def place_planted(worktree: Path, dest: str, repro: Path) -> None:
    """A planted repro (the answer key's test) copied to `dest` in the
    worktree."""
    write_in(worktree, dest, repro.read_bytes())


def install_record(worktree: Path) -> Path:
    """Next to the worktree, out of the sandbox's reach: what the install
    left in ignored folders, and their fingerprint."""
    return worktree.with_name(f"{worktree.name}.install.json")


def ignored(worktree: Path) -> list[str]:
    """The ignored entries git lists (a folder ignored as a whole is one
    entry: `node_modules`)."""
    out = git(worktree, "status", "--porcelain", "-z", "--ignored")
    return sorted(e[3:].rstrip("/") for e in out.split("\0") if e.startswith("!! "))


def fingerprint(worktree: Path, paths: list[str]) -> str:
    """One hash over every file under `paths`: name, mode, size, mtime, a
    link's target; no content read (node_modules is big, a change of
    content changes the mtime)."""
    h = hashlib.sha256()
    for rel in paths:
        for path in _entries(inside(worktree, rel)):
            st = path.lstat()
            link = os.readlink(path) if stat.S_ISLNK(st.st_mode) else ""
            entry = [str(path.relative_to(worktree)), st.st_mode, st.st_size]
            h.update(json.dumps([*entry, st.st_mtime_ns, link]).encode())
    return h.hexdigest()


def _entries(top: Path) -> list[Path]:
    """`top` and, for a folder, everything under it, links included as
    links (`os.walk` lists a link to a folder among the folders, unfollowed)."""
    found = [top]
    if top.is_symlink() or not top.is_dir():
        return found
    for folder, dirs, files in os.walk(top):
        dirs.sort()
        found += [Path(folder, n) for n in sorted([*dirs, *files])]
    return found


def record_install(worktree: Path) -> None:
    """After a green install: its ignored entries and their fingerprint."""
    paths = ignored(worktree)
    record = {"paths": paths, "fingerprint": fingerprint(worktree, paths)}
    install_record(worktree).write_text(json.dumps(record), "utf-8")


def install_paths(worktree: Path) -> list[str]:
    """The install's ignored entries (none before an install ran)."""
    path = install_record(worktree)
    if not path.is_file():
        return []
    return json.loads(path.read_text("utf-8"))["paths"]


def after_agent(worktree: Path) -> list[str]:
    """After an agent turn, before anything runs: the install's files as
    the install left them (`InstallChanged` otherwise), and every other
    ignored file removed, since no diff, gate or patch would show it.
    Returns what was removed."""
    path = install_record(worktree)
    if not path.is_file():
        return []
    record = json.loads(path.read_text("utf-8"))
    kept: list[str] = record["paths"]
    if fingerprint(worktree, kept) != record["fingerprint"]:
        raise InstallChanged(f"the install's files changed: {', '.join(kept)}")
    stray = [p for p in ignored(worktree) if p not in kept]
    for p in stray:
        remove_in(worktree, p)
    return stray
