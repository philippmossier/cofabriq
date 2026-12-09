from pathlib import Path

from cofabriq.eval import screen
from cofabriq.eval.screen import Answer, Job
from cofabriq.llm import Usage

USAGE = Usage(input_tokens=8000, output_tokens=200, latency_ms=1500)
FLIPS = [
    "tests.test_wrappers::test_mixed_iterable_warns[str-bytes]",
    "tests.test_wrappers::test_mixed_iterable_warns[bytes-str]",
    "tests.test_wrappers::test_disabled_auto_content_length",
]


class FakeScreener:
    """Answers with a fixed answer, keeps the prompts it got."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.prompts: list[str] = []

    def screen(self, prompt: str, what: str) -> tuple[Answer, Usage]:
        self.prompts.append(prompt)
        return self.answer, USAGE


def job(
    flips: list[str] = FLIPS, body: str = "Mixed str and bytes should warn."
) -> Job:
    return Job(
        key="pallets/werkzeug#3323",
        number=3323,
        title="Deprecate mixed iterables",
        body=body,
        fix="+warn()",
        tests="+def test_mixed_iterable_warns(): ...",
        flips=flips,
    )


def answer(**update: object) -> Answer:
    base = Answer(
        enough=True,
        quote="mixed str and bytes should warn",
        missing="",
        in_scope=["tests.test_wrappers::test_mixed_iterable_warns"],
    )
    return base.model_copy(update=update)


def test_flips_are_grouped_by_test_then_by_class_when_too_many() -> None:
    assert screen.groups(FLIPS) == [
        "tests.test_wrappers::test_mixed_iterable_warns",
        "tests.test_wrappers::test_disabled_auto_content_length",
    ]
    many = [f"tests.test_m.T::t{i}" for i in range(70)] + ["tests.test_n::u"]
    assert screen.groups(many) == ["tests.test_m.T", "tests.test_n"]


def test_in_scope_keeps_the_flips_of_the_kept_groups() -> None:
    kept = screen.in_scope_flips(
        FLIPS, ["tests.test_wrappers::test_mixed_iterable_warns"]
    )
    assert kept == FLIPS[:2]
    assert screen.in_scope_flips(["tests.test_m.T::t1"], ["tests.test_m.T"]) == [
        "tests.test_m.T::t1"
    ]


def test_a_screen_keeps_only_offered_groups_and_a_found_quote(tmp_path: Path) -> None:
    fake = FakeScreener(answer(in_scope=[*answer().in_scope, "tests.made_up::t"]))
    done, batch = screen.screen_all([job()], tmp_path / "s.json", fake)
    r = done[3323]
    assert r.solvable and r.quote_found  # case folded, as readiness does
    assert r.in_scope == ["tests.test_wrappers::test_mixed_iterable_warns"]
    assert batch.sent == 1
    # the issue, the fix and the tests fenced; the groups listed as offered
    p = fake.prompts[0]
    assert "<issue>" in p and "<fix>" in p and "<tests>" in p
    assert "- tests.test_wrappers::test_disabled_auto_content_length" in p


def test_a_quote_not_in_the_issue_makes_it_not_enough(tmp_path: Path) -> None:
    fake = FakeScreener(answer(quote="all information is provided"))
    done, _ = screen.screen_all([job()], tmp_path / "s.json", fake)
    assert not done[3323].enough and not done[3323].quote_found
    assert done[3323].said_enough and not done[3323].solvable


def test_a_quote_may_be_wrapped_or_cut_but_its_words_are_the_issue_s() -> None:
    shown = (
        "When `register()` declines a plugin, the name is recorded.\nThen a KeyError."
    )
    assert screen.quoted("“When `register()` declines a plugin”", shown)
    assert screen.quoted("When `register()` declines ... a KeyError.", shown)
    assert screen.quoted("when register() declines a plugin", shown)  # backticks
    assert not screen.quoted("When register declines ... a ValueError", shown)
    assert not screen.quoted("...", shown) and not screen.quoted("  ", shown)


def test_a_screen_is_cached_until_the_flips_change(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    fake = FakeScreener(answer())
    screen.screen_all([job()], path, fake)
    _, again = screen.screen_all([job()], path, fake)
    assert again.cached == 1 and len(fake.prompts) == 1
    _, changed = screen.screen_all([job(FLIPS[:1])], path, fake)
    assert changed.sent == 1  # a new proof's flips: screened again
