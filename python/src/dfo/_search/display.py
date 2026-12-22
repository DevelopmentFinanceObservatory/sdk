"""How an answer reads: its text, its notebook HTML and its incomplete-answer message.

The functions read an answer's public members, so the async and sync answers share
them. Each line of the text is shown without control characters, so server text
cannot break a line or steer a terminal, and every server string in the HTML is
escaped.
"""

import html
import importlib
import json
import sys
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from typing import Any, Protocol

from dfo._core.text import single_line
from dfo._core.types import (
    Candidate,
    DefinitePart,
    Gap,
    Notice,
    Option,
    Part,
    PartSource,
    option_line,
)
from dfo._datasets.progress import progress_mode
from dfo._search.structured import asked_code

_SHOWN_SEVERITIES = frozenset({"warn", "degraded"})

_DECLINED_REASONS = {
    "out_of_scope": (
        "Search declined the question: it asks for no published statistic about a "
        "place, a population or a financial flow."
    ),
    "requires_analysis": (
        "Search declined the question: it asks for an argument and names no data "
        "to show."
    ),
}
# The refusal code of a `/v2` answer to a question about the catalogue.
_CATALOGUE_QUESTION = "catalogue_question"
_FETCH_LINE = "  Fetch: answer.fetch()"
_CATALOGUE = (
    "Search answered with the catalogue: the question asks what DFO holds and names "
    "no indicator.\n"
    "  Next: dfo.lookup.catalogue() lists what DFO holds, with example questions."
)
_DECLINED_NEXT = (
    "\n  Next: ask for a figure DFO publishes; dfo.lookup.catalogue() lists "
    "example questions."
)


class AnswerView(Protocol):
    """The members of an answer the display reads."""

    @property
    def kind(self) -> str: ...
    @property
    def sentence(self) -> str | None: ...
    @property
    def reason(self) -> str | None: ...
    @property
    def parts(self) -> tuple[Part, ...]: ...
    @property
    def gaps(self) -> tuple[Gap, ...]: ...
    @property
    def complete(self) -> bool: ...
    @property
    def warnings(self) -> tuple[Notice, ...]: ...
    @property
    def datasets(self) -> tuple[str, ...]: ...


def answered(parts: Sequence[Part], gaps: Iterable[Gap]) -> frozenset[int]:
    """The indices of the parts with a reading `fetch` builds: the parts that
    leave no gap."""
    gapped = {gap.part_index for gap in gaps}
    return frozenset(index for index in range(len(parts)) if index not in gapped)


def hints(answer: AnswerView, /, *, departures: bool) -> list[tuple[str, str]]:
    """How the answered parts differ from the question, as `(code, line)` pairs.

    Lists each computation Search did not run, each `warn` and `degraded` warning
    of the answer and its answered parts and, with `departures`, each departure.
    Search's sentence already closes with the departures, so the display leaves
    them out. `info` warnings stay hidden.
    """
    found: dict[str, str] = {}
    read = answered(answer.parts, answer.gaps)
    for index, part in enumerate(answer.parts):
        if not isinstance(part, DefinitePart) or index not in read:
            continue
        for operation in part.operations:
            found.setdefault(
                f"Not done: {operation.verb} ({_quote(operation.phrase)})",
                operation.verb,
            )
        if departures:
            for departure in part.departures:
                found.setdefault(departure.text, departure.code)
        _add_notices(found, part.warnings)
    _add_notices(found, answer.warnings)
    return [(code, line) for line, code in found.items()]


def answer_text(
    answer: AnswerView,
    /,
    *,
    codes: Sequence[str | None] | None,
    fetch_each: str | None = None,
) -> str:
    """The answer as a reader sees it: the sentence, or what is missing. `codes`
    are the series codes its parts are checked against, None for a question in
    words. `fetch_each` is the code that fetches each dataset of an answer from
    `/v2/search/resolve`, whose fetch takes one, shown when it names several;
    None for a `/api/v1` answer."""
    if answer.kind != "resolution":
        return declined_text(answer.kind, answer.reason)
    if answer.complete:
        lines = [line for _, line in hints(answer, departures=False)]
        return _text_lines(
            [
                answer.sentence or "",
                *(f"  {line}" for line in lines),
                *_follow_lines(answer),
                f"  Fetch each dataset: {calls}"
                if (calls := _per_dataset(answer, fetch_each))
                else _FETCH_LINE,
            ]
        )
    return _incomplete(answer, lead="Answered", codes=codes, fetch_each=fetch_each)


def _per_dataset(answer: AnswerView, fetch_each: str | None, /) -> str | None:
    """`fetch_each` for an answer that names several datasets, which a `/v2`
    answer's `fetch` refuses; None for any other answer."""
    return fetch_each if len(answer.datasets) > 1 else None


def answer_html(
    answer: AnswerView,
    /,
    *,
    codes: Sequence[str | None] | None,
    fetch_each: str | None = None,
) -> str:
    """The answer for a notebook, with every server string escaped."""
    head, _, rest = answer_text(answer, codes=codes, fetch_each=fetch_each).partition(
        "\n"
    )
    body = f"<pre>{html.escape(rest)}</pre>" if rest else ""
    return f'<div class="dfo-answer"><p>{html.escape(head)}</p>{body}</div>'


def declined_text(kind: str, reason: str | None, /) -> str:
    """Why Search gave a declined or catalogue answer instead of readings, and
    the call to make next."""
    if kind == "catalogue" or reason == _CATALOGUE_QUESTION:
        return _CATALOGUE
    if kind == "declined":
        why = _DECLINED_REASONS.get(
            reason or "",
            single_line(
                f"Search declined the question ({reason or 'no reason given'})."
            ),
        )
        return why + _DECLINED_NEXT
    return single_line(f"Search answered with kind {kind!r}, which holds no readings.")


def incomplete_message(
    answer: AnswerView,
    /,
    *,
    codes: Sequence[str | None] | None,
    fetch_each: str | None = None,
) -> str:
    """The `IncompleteAnswerError` message: every gap and the line that settles it.
    `codes` and `fetch_each` are as `answer_text` takes them."""
    return _incomplete(
        answer, lead="Search answered", codes=codes, fetch_each=fetch_each
    )


@contextmanager
def search_status(question: str, /) -> Generator[None]:
    """Show one status line while Search runs in a notebook, and clear it after.

    Outside a notebook, or with `DFO_PROGRESS=0`, it shows nothing.
    """
    display = _notebook_display()
    if display is None:
        yield
        return
    handle = display(
        {"text/plain": f"Searching DFO: {question}"}, raw=True, display_id=True
    )
    try:
        yield
    finally:
        handle.update({"text/plain": ""}, raw=True)


def _notebook_display() -> Any:
    """IPython's `display`, when progress would show in a notebook."""
    if progress_mode(None, stream=sys.stderr) != "notebook":
        return None
    return importlib.import_module("IPython.display").display


def _add_notices(found: dict[str, str], notices: Sequence[Notice]) -> None:
    for notice in notices:
        if (line := _note(notice)) is not None:
            found.setdefault(line, notice.code)


def _note(notice: Notice) -> str | None:
    """The line that shows a `warn` or `degraded` warning, None for any other."""
    if notice.severity in _SHOWN_SEVERITIES and notice.message:
        return f"Note: {notice.message}"
    return None


def _quote(text: str | None) -> str:
    return json.dumps(text or "", ensure_ascii=False)


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _incomplete(
    answer: AnswerView,
    *,
    lead: str,
    codes: Sequence[str | None] | None,
    fetch_each: str | None,
) -> str:
    """What is answered and what is missing, with the calls that settle each gap."""
    gaps = {gap.part_index: gap for gap in answer.gaps}
    count = len(answered(answer.parts, answer.gaps))
    lines = [f"{lead} {count} of {_asked(answer.parts, codes)}."]
    for index, part in enumerate(answer.parts):
        name = _quote(part.variable_text)
        gap = gaps.get(index)
        if gap is None:
            lines.append(f"  answered {name}: {part.sentence or ''}".rstrip())
            continue
        lines.append(f"  missing  {name}: {gap.message}")
        for number, choice in enumerate(gap.options):
            lines.append(f"    [{number}] {option_line(choice)}")
            if isinstance(choice, Candidate):
                notes = map(_note, choice.warnings)
                lines.extend(f"        {note}" for note in notes if note is not None)
    several = len(waiting(answer.gaps)) > 1
    lines.extend(
        f"  Choose: {call}.fetch()"
        for gap in answer.gaps
        if (call := _choose_call(answer, gap, several=several)) is not None
    )
    lines.extend(_follow_lines(answer))
    if calls := _per_dataset(answer, fetch_each):
        lines.append(f"  Or take each answered dataset: {calls}")
    elif count:
        noun = "part" if count == 1 else "parts"
        lines.append(f"  Or take the answered {noun}: answer.fetch(partial=True)")
    return _text_lines(lines)


def followable(row: PartSource, /) -> bool:
    """Whether `follow` can read a part from `row`: offered, not current and
    carrying a request."""
    return row.status == "offered" and not row.current and row.request is not None


def followable_parts(parts: Sequence[Part], /) -> list[int]:
    """The indices of the parts with a row to follow, which `follow` without
    `part` picks among."""
    return [
        index
        for index, part in enumerate(parts)
        if any(followable(row) for row in part.sources)
    ]


def _follow_lines(answer: AnswerView) -> list[str]:
    """One line per part with a row to follow: the other sources it offers and
    the call that follows the first, naming the part when several qualify."""
    listed = followable_parts(answer.parts)
    lines = []
    for index in listed:
        rows = [row for row in answer.parts[index].sources if followable(row)]
        names = ", ".join(row.label or row.key for row in rows)
        if len(listed) == 1:
            lines.append(
                f"  Other sources: {names} · answer.follow({_quote(rows[0].key)})"
            )
            continue
        part = _named_part(answer, index)
        lines.append(
            f"  Other sources for {_quote(answer.parts[index].variable_text)}: {names}"
            f" · answer.follow({_quote(rows[0].key)}, part={part})"
        )
    return lines


def _named_part(answer: AnswerView, index: int) -> str:
    """The part's words when they name it alone, else its index."""
    text = answer.parts[index].variable_text
    named = [part for part in answer.parts if part.variable_text == text]
    return _quote(text) if text and len(named) == 1 else str(index)


def _asked(parts: Sequence[Part], codes: Sequence[str | None] | None) -> str:
    """What the parts ask for: series codes when each part is checked against one,
    by the codes the answer carries or else by its restatement, else parts of the
    question."""
    checks = codes if codes is not None else [asked_code(part) for part in parts]
    if parts and all(code is not None for code in checks):
        return _plural(len(parts), "series code")
    return f"{_plural(len(parts), 'part')} of your question"


def _text_lines(lines: Sequence[str]) -> str:
    """`lines` joined, each on one line without control characters."""
    return "\n".join(single_line(line) for line in lines)


def waiting(gaps: Sequence[Gap], /) -> list[Gap]:
    """The gaps that await a choice, which `choose` without `part` picks among."""
    return [gap for gap in gaps if gap.kind == "choice" or gap.options]


def _choose_call(answer: AnswerView, gap: Gap, *, several: bool) -> str | None:
    """The call that settles a gap with its first choice, or None when none can.

    The call names the part only when `several` gaps await a choice.
    """
    if not gap.options:
        return None
    first = gap.options[0]
    if isinstance(first, Option):
        option = _quote(option_line(first))
        part = _option_key(answer, first, gap)
    else:
        option = "0"
        part = _part_key(answer, gap)
    if not several:
        return f"answer.choose({option})"
    return f"answer.choose({option}, part={part})"


def _part_key(answer: AnswerView, gap: Gap) -> str:
    """The gap's part's words when they name it alone, else its index."""
    return _named_part(answer, gap.part_index)


def _option_key(answer: AnswerView, option: Option, gap: Gap) -> str:
    """The word `option` settles when it names the part alone, else the part's
    key."""
    mentions = option.mentions
    if mentions:
        mention = mentions[0]
        elsewhere = any(part.variable_text == mention for part in answer.parts) or any(
            isinstance(other_option, Option) and mention in other_option.mentions
            for other in answer.gaps
            if other.part_index != gap.part_index
            for other_option in other.options
        )
        if not elsewhere:
            return _quote(mention)
    return _part_key(answer, gap)
