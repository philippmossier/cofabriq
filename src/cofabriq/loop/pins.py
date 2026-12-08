"""The tool versions a commit pinned (0.10): checks on an older base run the
linter and type checker the repo ran then, not today's.

A target file names a tool's version as `{pin:ruff|0.17.6}`: the version
the commit's `.pre-commit-config.yaml` pins for that tool, else the default
after the bar. Measured on the real-issue set: 22 of its 39 bases that
failed the proof were red only on today's ruff or mypy (a rule added since,
an ignore that became unused), green on what the repo pinned at the time.

The config is read from git at the commit (the clone, never a worktree the
sandbox wrote), and a version goes into a shell line only when it is
digits and dots: it comes from the target repo.
"""

import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from cofabriq.git import git

CONFIG = ".pre-commit-config.yaml"

_REPO = re.compile(r"^\s*-\s*repo:\s*['\"]?([^'\"\s#]+)", re.M)
# `rev: v0.17.6`, `rev: "v0.17.6"`, or a frozen sha with its version after
_REV = re.compile(
    r"^\s*rev:\s*['\"]?([^'\"\s#]+)['\"]?[ \t]*(?:#\s*frozen:\s*([^\s]+))?", re.M
)
_VERSION = re.compile(r"\d+(?:\.\d+)*")
_PIN = re.compile(r"\{pin:([\w.-]+)\|([^}]*)\}")


def parse(config: str) -> dict[str, str]:
    """`{tool: version}` from a pre-commit config: the hook repo's name
    without `mirrors-` and `-pre-commit` (`astral-sh/ruff-pre-commit` ->
    ruff, `pre-commit/mirrors-mypy` -> mypy), its `rev` without a leading
    v, or a frozen sha's `# frozen:` version. A rev that isn't a version
    (a sha without the comment, a branch) is left out."""
    found: dict[str, str] = {}
    starts = list(_REPO.finditer(config))
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(config)
        rev = _REV.search(config, m.end(), end)
        if rev is None:
            continue
        version = (rev.group(2) or rev.group(1)).removeprefix("v")
        if not _VERSION.fullmatch(version):
            continue
        name = m.group(1).rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
        name = name.removeprefix("mirrors-").removesuffix("-pre-commit")
        found.setdefault(name, version)
    return found


def at(clone: Path, commit: str) -> dict[str, str]:
    """The pins of `commit`'s pre-commit config; none without one."""
    try:
        return parse(git(clone, "show", f"{commit}:{CONFIG}"))
    except subprocess.CalledProcessError:
        return {}


def resolve(value: object, pins: Mapping[str, str]) -> object:
    """Every `{pin:tool|default}` in a target table's strings, nested
    tables and lists included, replaced by the pin or the default."""
    if isinstance(value, str):
        return _PIN.sub(lambda m: pins.get(m.group(1), m.group(2)), value)
    if isinstance(value, dict):
        table = cast(dict[str, object], value)  # TOML: keys are strings
        return {k: resolve(v, pins) for k, v in table.items()}
    if isinstance(value, list):
        return [resolve(v, pins) for v in cast(list[object], value)]
    return value
