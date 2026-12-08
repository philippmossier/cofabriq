"""Where the target's commands run: a container, never the host.

The coding agent edits files but runs nothing; cofabriq runs the target's
install, repro and checks. Those execute code the agent wrote, and the
agent is steered by issue text anyone can write. So every command runs in
a throwaway podman container that sees only the worktree (mounted at
/app) and three cache volumes. Only the install gets network, and it runs
before the agent has changed anything (the target's own lockfile, as a dev
would install it); the repro and the checks run with `--network none`.

What a command without network can't change: the worktree's `.git` file
(mounted read-only: host git reads it, `git.py`), the cache volumes and
what the install left in ignored folders (node_modules, .venv). Those
three it sees through an overlay: it can write, and its writes are gone
when it exits, so it can't poison the next install or fake the next
check. No capabilities, no new privileges, a cap on processes and memory;
a command that times out is removed, not left running.

The cache volumes are per target (a target's install never runs another
target's tools), and an install writes into them (uv's installer replaces
its binary in /cache/bin, also while another worktree's check runs it).
So a lock file on the host per target, across threads and processes: an
install holds it alone, every other command shares it, so checks run side
by side and never while a tool under them is replaced.
"""

import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from cofabriq import tracing
from cofabriq.files import holding
from cofabriq.loop.report import REPORT_ENV, REPORT_FILE
from cofabriq.loop.worktree import UnsafePath, install_paths

TAIL = 4000  # characters of output kept from a failing command
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# one folder per user, like the named volumes the locks guard
LOCKS = Path(tempfile.gettempdir())


class Ran(BaseModel):
    ok: bool
    seconds: float
    output: str  # the tail of stdout + stderr, ANSI codes stripped
    # a reported run's whole output (up to FULL): unittest's report is its
    # `-v` lines, and a big suite's are past the tail
    full: str = ""


FULL = 4_000_000  # characters of a reported run's whole output kept


class Sandbox(Protocol):
    """Runs `cmd` (a shell line) in `worktree`, with or without network.
    `report`: a host folder the command sees as /report, `$COFABRIQ_REPORT`
    a file in it (`loop/report.py`), and the whole output kept in `full`."""

    def __call__(
        self, cmd: str, worktree: Path, *, network: bool, report: Path | None = None
    ) -> Ran: ...


@dataclass(frozen=True)
class Podman:
    image: str
    setup: str = ""  # shell line run first in every container (e.g. corepack)
    target: str = "shared"  # the repo slug: its own cache volumes and lock
    timeout_s: float = 600
    memory: str = "4g"
    pids: int = 4096
    binary: str = "podman"
    lock: Path | None = None  # default: the target's, in LOCKS

    def lock_file(self) -> Path:
        """Alone with network (the install), else shared."""
        return self.lock or LOCKS / f"cofabriq-{self.target}.lock"

    def command(
        self,
        cmd: str,
        worktree: Path,
        *,
        network: bool,
        name: str = "",
        report: Path | None = None,
    ) -> list[str]:
        """`podman run` of one shell line in a new container, as argv.

        Roughly: `podman run --rm --network none -v <worktree>:/app -w /app
        node:24-slim sh -c "corepack enable && pnpm test"`.
        """
        line = f"{self.setup} && {cmd}" if self.setup else cmd
        root = worktree.resolve()
        # without network the caches are an overlay: writes are dropped
        cache = "z" if network else "O"
        return [
            self.binary,
            "run",
            "--rm",  # delete the container when the command exits (not files)
            *(["--name", name] if name else []),  # to remove it on a timeout
            # "none": no network at all; "bridge": podman's default network
            "--network",
            "bridge" if network else "none",
            "--cap-drop=ALL",  # rootless: root in here is the dev's user
            "--security-opt=no-new-privileges",
            # the install at SELinux level s0: a file it moves into a cache
            # (uv's installer renames from /tmp) keeps the label it had, and
            # a private one can't be run from a check's overlay, which isn't
            # relabelled (measured: "cannot apply additional memory
            # protection after relocation")
            *(["--security-opt=label=level:s0"] if network else []),
            f"--pids-limit={self.pids}",
            f"--memory={self.memory}",
            # the worktree is the only host folder the container sees, as /app
            # (and a test run's empty report folder, outside it: the report
            # never shows in the diff)
            "--volume",
            f"{root}:/app",
            *_report(report),
            *_read_only_git(root),
            *([] if network else _install_overlays(root)),
            "--workdir",
            "/app",
            # named volumes (podman-managed, not host folders), per target:
            # the pnpm package store and the pnpm binary, kept between runs,
            # so a warm install is fast and pnpm exists without network
            "--volume",
            f"cofabriq-{self.target}-pnpm-store:/pnpm-store:{cache}",
            "--volume",
            f"cofabriq-{self.target}-corepack:/corepack:{cache}",
            "--env",
            "pnpm_config_store_dir=/pnpm-store",  # pnpm 11 reads this name
            "--env",
            # pnpm 10 this one; without it the store lands in the worktree
            "npm_config_store_dir=/pnpm-store",
            "--env",
            "COREPACK_HOME=/corepack",
            # one more for any other toolchain (uv, pip, go, npm): what the
            # install downloads is still there for the checks, which run
            # without network. `z`: a label every container shares, else
            # SELinux (podman's Linux VM) keeps one container's files from
            # the next, and the install's tools can't run in the checks
            # (an overlay, `O`, reads them without it)
            "--volume",
            f"cofabriq-{self.target}-cache:/cache:{cache}",
            "--env",
            "XDG_CACHE_HOME=/cache",  # uv, pip, go's build cache
            "--env",
            "GOMODCACHE=/cache/go-mod",
            "--env",
            "npm_config_cache=/cache/npm",
            # plain output for the agent: no interactive mode, no colours
            "--env",
            "CI=1",
            "--env",
            "NO_COLOR=1",
            self.image,  # from the target file, e.g. node:24-slim
            "sh",
            "-c",
            line,  # the shell line runs inside the container, never on the host
        ]

    def __call__(
        self, cmd: str, worktree: Path, *, network: bool, report: Path | None = None
    ) -> Ran:
        attributes = {
            "cofabriq.sandbox.command": cmd,  # the target's own line, no secret
            "cofabriq.sandbox.image": self.image,
            "cofabriq.sandbox.network": network,
        }
        with tracing.span("sandbox.run", attributes, code=Podman.__call__) as span:
            name = f"cofabriq-{uuid.uuid4().hex[:12]}"
            argv = self.command(
                cmd, worktree, network=network, name=name, report=report
            )
            with holding(self.lock_file(), alone=network):
                ran = run_command(
                    argv,
                    worktree,
                    self.timeout_s,
                    lambda: self._remove(name),
                    full=report is not None,
                )
            span.set_attribute("cofabriq.sandbox.ok", ran.ok)  # red can be the goal
            tracing.capture(span, output=ran.output)
        return ran

    def _remove(self, name: str) -> None:
        """A timed-out container: killing the podman client leaves it
        running, still writing the worktree."""
        subprocess.run(
            [self.binary, "rm", "-f", "-t", "0", name],
            capture_output=True,
            timeout=60,
            check=False,
        )


def _report(folder: Path | None) -> list[str]:
    """A test run's report folder as /report, `$COFABRIQ_REPORT` the file
    in it (`loop/report.py`); nothing for any other command."""
    if folder is None:
        return []
    return [
        "--volume",
        f"{folder.resolve()}:/report",
        "--env",
        f"{REPORT_ENV}=/report/{REPORT_FILE}",
    ]


def _read_only_git(root: Path) -> list[str]:
    """The worktree's `.git` read-only over the mount: the container can't
    replace the file host git reads to find the repo."""
    dotgit = root / ".git"
    plain = dotgit.is_file() and not dotgit.is_symlink()
    return ["--volume", f"{dotgit}:/app/.git:ro"] if plain else []


def _install_overlays(root: Path) -> list[str]:
    """What the install left in ignored folders, each an overlay over the
    mount: a check can write there (vite's cache in node_modules), and its
    writes are gone when it exits. A link is never mounted: podman would
    resolve it on the host (it stays a link inside the worktree mount)."""
    mounts: list[str] = []
    for rel in install_paths(root):
        if ":" in rel or "," in rel:  # a `--volume` spec can't carry them
            raise UnsafePath(f"{rel!r}: can't be mounted")
        path = root / rel
        if path.is_symlink():
            continue
        if path.is_dir():
            mounts += ["--volume", f"{path}:/app/{rel}:O"]
        elif path.is_file():
            mounts += ["--volume", f"{path}:/app/{rel}:ro"]
    return mounts


def run_command(
    argv: list[str],
    cwd: Path,
    timeout_s: float,
    on_timeout: Callable[[], None] | None = None,
    *,
    full: bool = False,
) -> Ran:
    """`full`: the whole output kept too (a reported test run)."""
    start = time.perf_counter()
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout_s,
            check=False,
        )
        ok, output = done.returncode == 0, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        if on_timeout is not None:
            on_timeout()
        ok, output = False, f"timed out after {timeout_s:.0f} s"
    return Ran(
        ok=ok,
        seconds=round(time.perf_counter() - start, 1),
        output=tail(output),
        full=_ANSI.sub("", output)[:FULL] if full else "",
    )


def tail(output: str) -> str:
    text = _ANSI.sub("", output).strip()
    return text if len(text) <= TAIL else "...\n" + text[-TAIL:]
