"""Helpers to build throwaway git repos in tests."""

import subprocess
from pathlib import Path

from cofabriq.git import git_env


def git(repo: Path, *args: str) -> str:
    """A plain git, without the caller's `GIT_*` variables (inside the
    pre-commit hook `GIT_INDEX_FILE` points at cofabriq's own index)."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=True,
        text=True,
        env=git_env(),
    ).stdout.strip()


def commit_all(repo: Path, message: str = "change") -> None:
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


def init_repo(repo: Path, files: dict[str, str]) -> Path:
    for path, content in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(content)
    git(repo, "init", "-q")
    commit_all(repo, "init")
    return repo


def dated_commit(
    repo: Path, day: str, files: dict[str, str], message: str = "change"
) -> None:
    """A commit with author and committer date on `day` (`--before` reads the
    committer date)."""
    for path, content in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(content)
    stamp = f"{day}T12:00:00+00:00"
    env = git_env() | {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            message,
        ],
        check=True,
        env=env,
    )
