"""git on a target repo, a clone or a worktree: every call goes through here.

A worktree is written by code running in the sandbox (`loop/sandbox.py`),
so git on the host trusts nothing in it as configuration: the repo is
named explicitly (`GIT_DIR`, checked against the clone's own record, never
read from the worktree alone), git never searches above it, and the
config keys that run a command (`core.fsmonitor`, hooks) are switched off
on every call. `-c` reaches git's child processes too (a nested repo's
status), through `GIT_CONFIG_PARAMETERS`.
"""

import os
import stat
import subprocess
from pathlib import Path

# the identity of every commit cofabriq makes itself (layers, the handoff)
COFABRIQ_EMAIL = "cofabriq@localhost"
AS_COFABRIQ = ("-c", "user.name=cofabriq", "-c", f"user.email={COFABRIQ_EMAIL}")
# config that would run a command on the host, off for every call: git
# reads config from the repo, and a worktree's repo can be the sandbox's
HARDENED = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")


class UnsafeRepo(Exception):
    """A worktree whose `.git` doesn't lead to its clone's own record: the
    sandbox changed it, or removed it."""


def git_env() -> dict[str, str]:
    """The environment for git on a target repo: without the caller's
    `GIT_*` variables. Inside a git hook (cofabriq's own pre-commit runs the
    tests) `GIT_INDEX_FILE` and friends would point git at the wrong repo."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def repo_env(cwd: Path) -> dict[str, str]:
    """Where git looks for `cwd`'s repo, made explicit. A plain clone (a
    `.git` folder): only the ceiling, git never searches above `cwd` (a
    worktree without its `.git` would else find whatever repo holds the
    work dir, cofabriq's own when it is set inside it). A worktree (a `.git`
    file): its gitdir too, once it is
    proven to be the clone's (`worktree_gitdir`)."""
    root = cwd.resolve()
    env = {"GIT_CEILING_DIRECTORIES": str(root.parent)}
    dotgit = root / ".git"
    try:
        mode = dotgit.lstat().st_mode
    except FileNotFoundError:
        return env  # not a repo root: git fails, or the command needs none
    if stat.S_ISLNK(mode):
        raise UnsafeRepo(f"{dotgit} is a link")
    if stat.S_ISREG(mode):
        env |= {"GIT_DIR": str(worktree_gitdir(root)), "GIT_WORK_TREE": str(root)}
    return env


def worktree_gitdir(root: Path) -> Path:
    """The gitdir a worktree's `.git` file names, accepted only when it lies
    outside the worktree and its own `gitdir` record (written by `git
    worktree add`, in the clone, out of the sandbox's reach) points back at
    this worktree. The sandbox can rewrite the file, not that record."""
    try:
        text = (root / ".git").read_text("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UnsafeRepo(f"{root}/.git: {exc}") from exc
    if not text.startswith("gitdir: "):
        raise UnsafeRepo(f"{root}/.git is not a gitfile")
    named = Path(text.removeprefix("gitdir: ").strip())
    gitdir = (named if named.is_absolute() else root / named).resolve()
    if gitdir.is_relative_to(root):
        raise UnsafeRepo(f"{root}/.git names a gitdir inside the worktree")
    try:
        back = Path((gitdir / "gitdir").read_text("utf-8").strip())
    except OSError as exc:
        raise UnsafeRepo(f"{gitdir} is no worktree record: {exc}") from exc
    back = back if back.is_absolute() else gitdir / back
    if back.resolve() != root / ".git":
        raise UnsafeRepo(f"{gitdir} belongs to another worktree")
    return gitdir


def _run(
    cwd: Path, args: tuple[str, ...], input: str | None, env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    base = git_env() if env is None else env
    return subprocess.run(
        ["git", "-C", str(cwd), *HARDENED, *args],
        input=input,
        capture_output=True,
        encoding="utf-8",
        check=False,
        env=base | repo_env(cwd),
    )


def git(
    cwd: Path, *args: str, input: str | None = None, env: dict[str, str] | None = None
) -> str:
    """git's stdout; `CalledProcessError` (stderr attached) when it fails.
    `env` replaces `git_env()`: build it on top of that."""
    done = _run(cwd, args, input, env)
    done.check_returncode()
    return done.stdout


def try_git(cwd: Path, *args: str, input: str | None = None) -> tuple[bool, str]:
    """For a command whose failure is an answer (`git apply`): ok, stderr."""
    done = _run(cwd, args, input, None)
    return done.returncode == 0, done.stderr


def toplevel(path: Path) -> Path | None:
    """The root of the repo `path` lies in, searched upwards: the one
    search `git` itself never does (its ceiling is the folder it runs in).
    For cofabriq's own files only, never a worktree."""
    start = path.resolve()
    return next((d for d in [start, *start.parents] if (d / ".git").exists()), None)


def base_commit(cwd: Path) -> str | None:
    """The newest commit on HEAD not made by cofabriq (its layers sit on
    top in a worktree); None outside a repo."""
    done = _run(cwd, ("log", "--format=%H %ae", "HEAD"), None, None)
    if done.returncode != 0:
        return None
    for line in done.stdout.splitlines():
        sha, _, email = line.partition(" ")
        if email != COFABRIQ_EMAIL:
            return sha
    return None


def files_at(cwd: Path, rev: str) -> list[str]:
    """Every file path in the tree of `rev`."""
    return git(cwd, "ls-tree", "-r", "--name-only", rev).splitlines()


def tracked(worktree: Path) -> list[str]:
    """Every path in the worktree's index."""
    return [p for p in git(worktree, "ls-files", "-z").split("\0") if p]
