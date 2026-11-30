"""The sandbox boundary: a worktree is written by container code, so the host
reads nothing from it as configuration and follows no link out of it."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from cofabriq.git import UnsafeRepo
from cofabriq.loop.worktree import (
    InstallChanged,
    UnsafePath,
    add_worktree,
    after_agent,
    changed_paths,
    commit_layer,
    diff,
    install_paths,
    install_record,
    keep_tests_at,
    record_install,
    remove_worktree,
    restore,
)
from tests.gitrepo import commit_all, git, init_repo


def _worktree(tmp_path: Path) -> Path:
    ignore = "dist\nnode_modules\n"
    clone = init_repo(tmp_path / "clone", {"a.txt": "1\n", ".gitignore": ignore})
    wt = tmp_path / "work" / "w"
    add_worktree(clone, wt, "HEAD")
    return wt


def _hook(tmp_path: Path) -> tuple[str, Path]:
    """A shell line that leaves a marker when it runs on the host."""
    marker = tmp_path / "ran-on-host"
    return f"touch {marker}", marker


def test_a_planted_gitdir_with_fsmonitor_never_runs(tmp_path: Path) -> None:
    # what container code can write: /app/.git -> `gitdir: .g`, a repo of
    # its own there, whose config names a command for git to run
    wt = _worktree(tmp_path)
    cmd, marker = _hook(tmp_path)
    shutil.move(str(init_repo(tmp_path / "evil", {"x": "1"}) / ".git"), wt / ".g")
    git(wt / ".g", "config", "core.fsmonitor", cmd)  # -C into the gitdir
    (wt / ".git").unlink()
    (wt / ".git").write_text("gitdir: .g\n")

    for step in (
        lambda: changed_paths(wt),
        lambda: diff(wt, []),
        lambda: commit_layer(wt, "layer"),
    ):
        with pytest.raises(UnsafeRepo):
            step()
    assert not marker.exists()


def test_a_deleted_gitfile_never_falls_through_to_the_repo_around(
    tmp_path: Path,
) -> None:
    # data/work sits inside cofabriq's own repo: without the worktree's
    # gitfile, git would find that one and commit the dev's work there
    outer = init_repo(tmp_path, {"README": "outer\n", ".gitignore": "work/\nclone/\n"})
    before = git(outer, "rev-parse", "HEAD")
    wt = _worktree(tmp_path)
    (wt / ".git").unlink()
    (wt / "a.txt").write_text("2\n")

    with pytest.raises(subprocess.CalledProcessError, match="128"):
        commit_layer(wt, "layer")  # not a git repository: no search upwards
    assert git(outer, "rev-parse", "HEAD") == before


def test_a_nested_repo_with_fsmonitor_never_runs(tmp_path: Path) -> None:
    # a repo the container makes inside the worktree, committed as a layer
    # (a gitlink): git status then looks into it as a submodule
    wt = _worktree(tmp_path)
    cmd, marker = _hook(tmp_path)
    sub = init_repo(wt / "sub", {"x": "1"})
    git(sub, "config", "core.fsmonitor", cmd)

    commit_layer(wt, "layer")
    (sub / "x").write_text("2")
    changed_paths(wt)
    diff(wt, [])
    assert not marker.exists()


def test_reads_never_follow_a_link_out_of_the_worktree(tmp_path: Path) -> None:
    wt = _worktree(tmp_path)
    secret = tmp_path / "secret"
    secret.write_text("key\n")
    (wt / "a.test.sh").symlink_to(secret)

    with pytest.raises(UnsafePath):
        keep_tests_at(wt, ["a.test.sh"])


def test_writes_never_follow_a_link_out_of_the_worktree(tmp_path: Path) -> None:
    wt = _worktree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (wt / "tests").symlink_to(outside)  # a folder link: the parent, not the file
    (wt / "repro.sh").symlink_to(outside / "file")

    for path in ("tests/repro.sh", "../outside/file"):
        with pytest.raises(UnsafePath):
            restore(wt, [path], {path: b"planted\n"})
    restore(wt, ["repro.sh"], {"repro.sh": b"planted\n"})  # the link itself goes

    assert os.listdir(outside) == []
    assert not (wt / "repro.sh").is_symlink()
    assert (wt / "repro.sh").read_bytes() == b"planted\n"


def test_a_new_link_is_removed_not_followed(tmp_path: Path) -> None:
    wt = _worktree(tmp_path)
    outside = tmp_path / "outside"
    (outside / "keep").mkdir(parents=True)
    (wt / "dir").symlink_to(outside)

    restore(wt, ["dir"], {})

    assert not (wt / "dir").is_symlink() and (outside / "keep").is_dir()


def test_layers_still_work_on_a_clean_worktree(tmp_path: Path) -> None:
    wt = _worktree(tmp_path)
    (wt / "a.txt").write_text("2\n")
    assert changed_paths(wt) == ["a.txt"]
    commit_layer(wt, "layer")
    assert changed_paths(wt) == []
    (wt / "a.txt").write_text("3\n")
    commit_all(wt, "by hand")  # a plain git still works on it after us
    assert git(wt, "log", "--format=%s", "-1") == "by hand"


def test_what_the_install_left_is_kept_as_it_was(tmp_path: Path) -> None:
    # nothing ignored shows in a diff: a patched dependency would fake green
    clone = tmp_path / "clone"
    wt = _worktree(tmp_path)
    (wt / "node_modules/pkg").mkdir(parents=True)
    (wt / "node_modules/pkg/index.js").write_text("ok\n")
    record_install(wt)
    assert install_paths(wt) == ["node_modules"]

    (wt / "dist").mkdir()
    (wt / "dist/out.js").write_text("a check's output\n")
    assert after_agent(wt) == ["dist"]  # removed: no diff would show it
    assert not (wt / "dist").exists()

    (wt / "node_modules/pkg/index.js").write_text("patched to pass\n")
    with pytest.raises(InstallChanged):
        after_agent(wt)

    remove_worktree(clone, wt)
    assert not install_record(wt).exists()
