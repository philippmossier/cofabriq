"""`GitHubIssueSource`: a repo's issues over the GitHub GraphQL API.

The queries live in `queries/*.graphql`, checked against GitHub's schema by
`tests/test_queries.py`.
"""

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from importlib.resources import files
from typing import Any

import httpx

from cofabriq.issues.model import Closer, Comment, Issue, IssueRef, check_repo

API = "https://api.github.com"
PAGE_SIZE = 50
MAX_RETRIES = 5

QUERIES = files("cofabriq.issues") / "queries"


def _load(name: str) -> str:
    return (QUERIES / f"{name}.graphql").read_text()


# A query and the fragments it spreads go out as one document.
FIELDS = _load("issue_fields")
QUERY = _load("issues") + FIELDS
ISSUE_QUERY = _load("issue") + FIELDS
SEARCH_QUERY = _load("search") + FIELDS
OPEN_QUERY = _load("open") + FIELDS
MAX_OPEN = 100  # GraphQL's page size limit: one request
COUNT_QUERY = _load("count")
PULLS_QUERY = _load("pulls")
HISTORY_FIELDS = _load("history")
HISTORY_BATCH = 25
FIXED_QUERY = _load("fixed")
FIRST_BODY_QUERY = _load("first_body")
MAX_FILES = 100  # a closing PR's files listed in one request

SEARCH_CAP = 1000
CLOSERS: dict[str, Closer] = {"PullRequest": "pull_request", "Commit": "commit"}

type Json = dict[str, Any]


class GitHubError(RuntimeError):
    pass


@dataclass(frozen=True)
class History:
    labels_ever: frozenset[str]
    body_edited: bool


@dataclass(frozen=True)
class Closing:
    """A merged pull request that closed an issue. `files`: None when it
    changes more than MAX_FILES (not listed whole); `issues`: how many
    issues it closes, this one included."""

    number: int
    merge: str
    files: list[str] | None
    merged_at: datetime
    issues: int


@dataclass(frozen=True)
class Fixed:
    """An issue closed as completed by merged pull requests. `kinds`: its
    issue type and labels, lower case."""

    number: int
    created_at: datetime
    kinds: list[str]
    closing: list[Closing]


class GitHubIssueSource:
    """Issues of one repo, read-only. Needs a token (GraphQL has no anonymous
    access); a fine-grained token with public read-only access is enough.

    Rate limits: the query reports its cost and the remaining budget, so the
    source waits for the reset before a page it can't afford. Secondary limits,
    gateway errors (403/429 with `retry-after`, 502-504) and transport errors
    (a search page that times out) are retried with backoff.
    """

    def __init__(
        self,
        repo: str,
        token: str,
        *,
        comments: int = 10,
        page_size: int = PAGE_SIZE,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo = check_repo(repo)
        self._comments = comments
        self._page_size = page_size
        self._sleep = sleep
        self._now = now
        self._client = httpx.Client(
            base_url=API,
            headers={"Authorization": f"Bearer {token}"},
            timeout=60,
            transport=transport,
        )

    @property
    def repo(self) -> str:
        return self._repo

    def issues(self, since: datetime | None = None) -> Iterator[Issue]:
        owner, name = self._repo.split("/")
        variables: Json = {
            "owner": owner,
            "name": name,
            "since": since.isoformat() if since else None,
            "after": None,
            "pageSize": self._page_size,
            "comments": self._comments,
        }
        while True:
            data = self._query(QUERY, variables)
            if data["repository"] is None:
                raise GitHubError(f"repository not found: {self._repo}")
            page = data["repository"]["issues"]
            for node in page["nodes"]:
                yield _issue(self._repo, node)
            if not page["pageInfo"]["hasNextPage"]:
                return
            variables["after"] = page["pageInfo"]["endCursor"]
            self._wait_for_budget(data["rateLimit"])

    def open_issues(self, limit: int) -> tuple[list[Issue], int]:
        """The newest `limit` open issues (at most MAX_OPEN), newest first,
        and how many are open in all."""
        if not 1 <= limit <= MAX_OPEN:
            raise ValueError(f"limit must be 1 to {MAX_OPEN}, got {limit}")
        owner, name = self._repo.split("/")
        variables: Json = {
            "owner": owner,
            "name": name,
            "limit": limit,
            "comments": self._comments,
        }
        data = self._query(OPEN_QUERY, variables)
        if data["repository"] is None:
            raise GitHubError(f"repository not found: {self._repo}")
        found = data["repository"]["issues"]
        issues = [_issue(self._repo, node) for node in found["nodes"]]
        return issues, int(found["totalCount"])

    def created(self, start: date, end: date) -> Iterator[Issue]:
        """Issues created from `start` to `end` (both included, UTC days),
        oldest first."""
        for first, last in self._slices(start, end):
            variables: Json = {
                "q": f"{self._search(first, last)} sort:created-asc",
                "after": None,
                "pageSize": self._page_size,
                "comments": self._comments,
            }
            while True:
                data = self._query(SEARCH_QUERY, variables)
                page = data["search"]
                for node in page["nodes"]:
                    if node:  # a pull request matches `... on Issue` as {}
                        yield _issue(self._repo, node)
                if not page["pageInfo"]["hasNextPage"]:
                    break
                variables["after"] = page["pageInfo"]["endCursor"]
                self._wait_for_budget(data["rateLimit"])

    def _search(self, first: date, last: date) -> str:
        return f"repo:{self._repo} is:issue created:{first}..{last}"

    def _slices(self, start: date, end: date) -> Iterator[tuple[date, date]]:
        """Day ranges in order, each under the search cap; halved until it fits."""
        todo = [(start, end)]
        while todo:
            first, last = todo.pop()
            count = self._query(COUNT_QUERY, {"q": self._search(first, last)})
            if count["search"]["issueCount"] <= SEARCH_CAP:
                yield first, last
                continue
            if first == last:
                raise GitHubError(f"more than {SEARCH_CAP} issues created on {first}")
            middle = first + timedelta(days=(last - first).days // 2)
            todo += [(middle + timedelta(days=1), last), (first, middle)]

    def issue(self, number: int) -> Issue | None:
        """One issue by number; None if it doesn't exist, is a pull request or
        isn't visible to the token."""
        owner, name = self._repo.split("/")
        variables: Json = {
            "owner": owner,
            "name": name,
            "number": number,
            "comments": self._comments,
        }
        try:
            data = self._query(ISSUE_QUERY, variables)
        except GitHubError as exc:
            # GraphQL answers an unknown number with a NOT_FOUND error.
            if "Could not resolve to an Issue" in str(exc):
                return None
            raise
        if data["repository"] is None:
            raise GitHubError(f"repository not found: {self._repo}")
        node = data["repository"]["issue"]
        return _issue(self._repo, node) if node else None

    def open_pulls(self, head_prefix: str) -> list[int]:
        """Numbers of the repo's open pull requests whose branch starts with
        `head_prefix` (cofabriq's own: `cofabriq/`), newest 100 only."""
        owner, name = self._repo.split("/")
        data = self._query(PULLS_QUERY, {"owner": owner, "name": name})
        if data["repository"] is None:
            raise GitHubError(f"repository not found: {self._repo}")
        nodes: list[Json] = data["repository"]["pullRequests"]["nodes"]
        return [n["number"] for n in nodes if n["headRefName"].startswith(head_prefix)]

    def history(self, numbers: Sequence[int]) -> dict[int, History]:
        """Labels each issue ever carried and whether its body was edited,
        HISTORY_BATCH issues per request. Absent: not an issue (any more).

        For eval sets: current labels hide one that was removed, and an
        edited body is not the text a maintainer reacted to.
        """
        owner, name = self._repo.split("/")
        out: dict[int, History] = {}
        for start in range(0, len(numbers), HISTORY_BATCH):
            batch = numbers[start : start + HISTORY_BATCH]
            # one request for the whole batch: each issue under an alias
            # (`i12: issue(number: 12)`), read back by its key below
            fields = "\n".join(
                f"i{n}: issue(number: {int(n)}) {{ ...History }}" for n in batch
            )
            query = (
                "query($owner: String!, $name: String!) {\n"
                "  repository(owner: $owner, name: $name) {\n"
                f"{fields}\n  }}\n}}\n{HISTORY_FIELDS}"
            )
            try:
                data = self._query(query, {"owner": owner, "name": name})
            except GitHubError as exc:
                if "Could not resolve" not in str(exc):
                    raise
                # A transferred or deleted issue fails the whole batch.
                if len(batch) > 1:
                    for n in batch:
                        out |= self.history([n])
                continue
            for key, node in data["repository"].items():
                if node is None:
                    continue
                labels = {
                    e["label"]["name"]
                    for e in node["timelineItems"]["nodes"]
                    if e.get("label")
                }
                out[int(key[1:])] = History(
                    labels_ever=frozenset(labels),
                    body_edited=node["lastEditedAt"] is not None,
                )
        return out

    def fixed(self, since: datetime) -> Iterator[Fixed]:
        """Issues created from `since` on and closed as completed by at least
        one merged pull request, newest first. For eval sets of real work."""
        owner, name = self._repo.split("/")
        variables: Json = {
            "owner": owner,
            "name": name,
            "since": since.isoformat(),
            "after": None,
        }
        while True:
            data = self._query(FIXED_QUERY, variables)
            if data["repository"] is None:
                raise GitHubError(f"repository not found: {self._repo}")
            page = data["repository"]["issues"]
            for node in page["nodes"]:
                created = datetime.fromisoformat(node["createdAt"])
                if created < since:  # newest first: the rest is older
                    return
                found = _fixed(node, created)
                if found is not None:
                    yield found
            if not page["pageInfo"]["hasNextPage"]:
                return
            variables["after"] = page["pageInfo"]["endCursor"]
            self._wait_for_budget(data["rateLimit"])

    def first_body(self, number: int) -> str | None:
        """The issue's body as first filed; None when it isn't an issue or
        its first version is gone (an edit history whose oldest entry was
        deleted: the body now may hold what was learned later)."""
        owner, name = self._repo.split("/")
        variables: Json = {"owner": owner, "name": name, "number": number}
        data = self._query(FIRST_BODY_QUERY, variables)
        repository: Json | None = data["repository"]
        node: Json | None = repository["issue"] if repository else None
        if node is None:
            return None
        edits: list[Json] = node["userContentEdits"]["nodes"]
        if not edits:
            return str(node["body"])
        first: str | None = edits[0]["diff"]
        return first

    def _query(self, query: str, variables: Json) -> Json:
        for attempt in range(MAX_RETRIES):
            try:
                resp = self._client.post(
                    "/graphql", json={"query": query, "variables": variables}
                )
            except httpx.TransportError:  # timeout, dropped connection
                self._sleep(_backoff(attempt))
                continue
            wait = self._retry_after(resp, attempt)
            if wait is not None:
                self._sleep(wait)
                continue
            resp.raise_for_status()
            body: Json = resp.json()
            if errors := body.get("errors"):
                if any(e.get("type") == "RATE_LIMITED" for e in errors):
                    self._sleep(self._until_reset(resp, attempt))
                    continue
                raise GitHubError("; ".join(e.get("message", "?") for e in errors))
            return body["data"]
        raise GitHubError(f"gave up after {MAX_RETRIES} attempts")

    def _retry_after(self, resp: httpx.Response, attempt: int) -> float | None:
        """Seconds to wait before retrying, or None if the response is final."""
        if resp.status_code in {502, 503, 504}:
            return _backoff(attempt)
        if resp.status_code in {403, 429} and (
            "retry-after" in resp.headers
            or resp.headers.get("x-ratelimit-remaining") == "0"
        ):
            return self._until_reset(resp, attempt)
        return None

    def _until_reset(self, resp: httpx.Response, attempt: int) -> float:
        if "retry-after" in resp.headers:
            return float(resp.headers["retry-after"])
        if "x-ratelimit-reset" in resp.headers:
            reset = datetime.fromtimestamp(int(resp.headers["x-ratelimit-reset"]), UTC)
            return max((reset - self._now()).total_seconds(), 0) + 1
        return _backoff(attempt)

    def _wait_for_budget(self, rate: Json) -> None:
        if rate["remaining"] >= rate["cost"]:
            return
        reset = datetime.fromisoformat(rate["resetAt"])
        self._sleep(max((reset - self._now()).total_seconds(), 0) + 1)


def _backoff(attempt: int) -> float:
    return 5.0 * 2**attempt


def _login(author: Json | None) -> str | None:
    return author["login"] if author else None


def _ref(target: Json | None) -> IssueRef | None:
    """None when the issue was deleted or isn't visible to the token."""
    if not target:
        return None
    repo = target["repository"]["nameWithOwner"].lower()
    return IssueRef(repo=repo, number=target["number"])


def _issue(repo: str, node: Json) -> Issue:
    # GitHub shows a duplicate mark on the canonical's timeline (observed on
    # open-webui: not on the duplicate's), so both directions are kept.
    me = IssueRef(repo=repo, number=node["number"])
    pairs: dict[tuple[IssueRef, IssueRef], None] = {}  # (duplicate, canonical)
    for event in node["timelineItems"]["nodes"]:
        duplicate = _ref(event.get("duplicate"))
        canonical = _ref(event.get("canonical"))
        if duplicate is None or canonical is None:
            continue
        if event["__typename"] == "MarkedAsDuplicateEvent":
            pairs[(duplicate, canonical)] = None
        else:
            pairs.pop((duplicate, canonical), None)
    reason = node["stateReason"]
    closed = node["closed"]["nodes"]
    closer = closed[0]["closer"] if closed else None
    return Issue(
        repo=repo,
        number=node["number"],
        title=node["title"],
        body=node["body"],
        state=node["state"].lower(),
        state_reason=reason.lower() if reason else None,
        author=_login(node["author"]),
        labels=[label["name"] for label in node["labels"]["nodes"]],
        created_at=node["createdAt"],
        updated_at=node["updatedAt"],
        closed_at=node["closedAt"],
        closed_by=CLOSERS.get(closer["__typename"]) if closer else None,
        comment_count=node["comments"]["totalCount"],
        comments=[
            Comment(
                author=_login(c["author"]),
                bot=bool(c["author"]) and c["author"]["__typename"] == "Bot",
                body=c["body"],
                created_at=c["createdAt"],
            )
            for c in node["comments"]["nodes"]
        ],
        duplicate_of=[c for d, c in pairs if d == me],
        duplicates=[d for d, c in pairs if c == me],
        blocked_by=_blockers(node),
    )


def _fixed(node: Json, created: datetime) -> Fixed | None:
    """A `fixed.graphql` issue node, or None unless it was closed as
    completed by a merged pull request."""
    if node["stateReason"] != "COMPLETED":
        return None
    closing: list[Closing] = []
    for pr in node["closedByPullRequestsReferences"]["nodes"]:
        if not pr["merged"] or pr["mergeCommit"] is None:
            continue
        listed = pr["files"]
        whole = listed["totalCount"] <= MAX_FILES
        files = [f["path"] for f in listed["nodes"]] if whole else None
        closing.append(
            Closing(
                pr["number"],
                pr["mergeCommit"]["oid"],
                files,
                datetime.fromisoformat(pr["mergedAt"]),
                pr["closingIssuesReferences"]["totalCount"],
            )
        )
    if not closing:
        return None
    kinds = [n["name"].lower() for n in node["labels"]["nodes"]]
    if node["issueType"] is not None:
        kinds.append(node["issueType"]["name"].lower())
    return Fixed(node["number"], created, kinds, closing)


def _blockers(node: Json) -> list[IssueRef]:
    """`blockedBy` (absent in recorded fixtures from before 0.3)."""
    blocked: Json | None = node.get("blockedBy")
    nodes: list[Json] = blocked["nodes"] if blocked else []
    return [r for r in map(_ref, nodes) if r is not None]
