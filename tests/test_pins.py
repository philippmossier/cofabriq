from pathlib import Path

from cofabriq.loop import pins
from tests.gitrepo import git, init_repo

CONFIG = """\
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: c0f278f1254ccc8fb09676bcdb8d847e7db493e5  # frozen: v0.17.4
    hooks:
      - id: ruff-check
-   repo: https://github.com/pre-commit/mirrors-mypy
    rev: "v2.3.0"
    hooks:
    -   id: mypy
- repo: https://github.com/example/no-version-pre-commit
  rev: 3f1e2d9a
- repo: https://github.com/evil/inject-pre-commit
  rev: "1.0; rm -rf /"
- repo: local
  hooks:
    - id: rst
"""


def test_a_pre_commit_config_names_each_tool_s_version() -> None:
    # a frozen sha's comment, a quoted rev; a bare sha and a rev that
    # isn't a version left out (it would go into a shell line)
    assert pins.parse(CONFIG) == {"ruff": "0.17.4", "mypy": "2.3.0"}


def test_a_pin_or_its_default_fills_every_string_of_a_table() -> None:
    table = {
        "install": "pip install 'ruff=={pin:ruff|0.17.6}' 'black=={pin:black|26.1}'",
        "checks": [{"name": "types", "cmd": "uvx --from mypy=={pin:mypy|2.4.1} mypy"}],
        "tests": ["tests/**"],
        "n": 3,
    }
    got = pins.resolve(table, {"ruff": "0.17.4", "mypy": "2.3.0"})
    assert got == {
        "install": "pip install 'ruff==0.17.4' 'black==26.1'",
        "checks": [{"name": "types", "cmd": "uvx --from mypy==2.3.0 mypy"}],
        "tests": ["tests/**"],
        "n": 3,
    }


def test_pins_are_read_from_the_commit_not_the_tree(tmp_path: Path) -> None:
    clone = init_repo(tmp_path / "c", {".pre-commit-config.yaml": CONFIG})
    old = git(clone, "rev-parse", "HEAD")
    (clone / ".pre-commit-config.yaml").write_text(CONFIG.replace("v2.3.0", "v2.4.1"))
    assert pins.at(clone, old)["mypy"] == "2.3.0"  # the commit's, not the file's
    bare = init_repo(tmp_path / "b", {"a.py": "x\n"})
    assert pins.at(bare, git(bare, "rev-parse", "HEAD")) == {}
