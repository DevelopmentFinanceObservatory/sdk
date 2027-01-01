"""How an answer reads: its text, its notebook HTML and its incomplete-answer message.

The functions read an answer's public members, so the async and sync answers share
them. Each line of the text is shown without control characters, so server text
cannot break a line or steer a terminal, and every server string in the HTML is
escaped.
"""

import html
import importlib
import json
import os
import sys
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Protocol

from dfo._core.text import single_line
from dfo._core.types import (
    Alternative,
    Candidate,
    DefinitePart,
    Departure,
    Gap,
    Notice,
    Option,
    Part,
    PartSource,
    option_line,
)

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
# The refusal code of a question about the catalogue.
_CATALOGUE_QUESTION = "catalogue_question"
_FETCH_LINE = "  Fetch: answer.fetch()"
_CATALOGUE = (
    "Search answered with the catalogue: the question asks what DFO holds and names "
    "no indicator.\n"
    "  Next: dfo.lookup.stat_vars() lists the indicators DFO holds."
)
_DECLINED_NEXT = (
    "\n  Next: ask for a figure DFO publishes; dfo.lookup.stat_vars() lists "
    "the indicators DFO holds."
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

    Lists each computation Search did not run, each warning above `info`
    of the answer and its answered parts and each departure. Search's sentence
    closes with the departures it words, so without `departures` only those it
    gives no words are listed. `info` warnings stay hidden.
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
        for departure in part.departures:
            if departures or not departure.text:
                found.setdefault(_departure_line(departure), departure.code)
        _add_notices(found, part.warnings)
    _add_notices(found, answer.warnings)
    return [(code, line) for line, code in found.items()]


def answer_text(
    answer: AnswerView,
    /,
    *,
    codes: Sequence[str | None] | None,
) -> str:
    """The answer as a reader sees it: the sentence, or what is missing. `codes`
    are the series codes its parts are checked against, None for a question in
    words."""
    if answer.kind != "resolution":
        return declined_text(answer.reason)
    if answer.complete:
        lines = [line for _, line in hints(answer, departures=False)]
        return _text_lines(
            [
                answer.sentence or "",
                *(f"  {line}" for line in lines),
                *_follow_lines(answer),
                _FETCH_LINE,
            ]
        )
    return _incomplete(answer, lead="Answered", codes=codes)


def answer_html(
    answer: AnswerView,
    /,
    *,
    codes: Sequence[str | None] | None,
) -> str:
    """The answer for a notebook, with every server string escaped."""
    head, _, rest = answer_text(answer, codes=codes).partition("\n")
    body = f"<pre>{html.escape(rest)}</pre>" if rest else ""
    return f'<div class="dfo-answer"><p>{html.escape(head)}</p>{body}</div>'


def declined_text(reason: str | None, /) -> str:
    """Why Search gave a declined answer instead of readings, and the call to make
    next."""
    if reason == _CATALOGUE_QUESTION:
        return _CATALOGUE
    why = _DECLINED_REASONS.get(
        reason or "",
        single_line(f"Search declined the question ({reason or 'no reason given'})."),
    )
    return why + _DECLINED_NEXT


def incomplete_message(
    answer: AnswerView,
    /,
    *,
    codes: Sequence[str | None] | None,
) -> str:
    """The `IncompleteAnswerError` message: every gap and the line that settles it.
    `codes` are as `answer_text` takes them."""
    return _incomplete(answer, lead="Search answered", codes=codes)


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
    """IPython's `display` in a notebook, unless `DFO_PROGRESS=0` silences it."""
    if os.environ.get("DFO_PROGRESS") == "0" or not _in_notebook():
        return None
    return importlib.import_module("IPython.display").display


def _in_notebook() -> bool:
    """Whether this process runs under an IPython kernel, without importing IPython."""
    ipython = sys.modules.get("IPython")
    get_ipython = getattr(ipython, "get_ipython", None)
    shell = get_ipython() if callable(get_ipython) else None
    return shell is not None and getattr(shell, "kernel", None) is not None


def _departure_line(departure: Departure) -> str:
    """The line that shows a departure: its text, else what the question asked for and
    what the reading shows where the server names them, with the code."""
    if departure.text:
        return departure.text
    named = []
    if departure.asked:
        named.append(f"asked for {_quote(departure.asked)}")
    if departure.shown:
        named.append(f"shows {_quote(departure.shown)}")
    if not named:
        return f"Differs: {departure.code}"
    return f"Differs: {', '.join(named)} ({departure.code})"


def _add_notices(found: dict[str, str], notices: Sequence[Notice]) -> None:
    for notice in notices:
        if (line := _note(notice)) is not None:
            found.setdefault(line, notice.code)


def _note(notice: Notice) -> str | None:
    """The line that shows a warning, None for an `info` one. A severity this
    client does not know reads as `warn`."""
    if notice.severity != "info" and notice.message:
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
    if count:
        noun = "part" if count == 1 else "parts"
        lines.append(f"  Or take the answered {noun}: answer.fetch(partial=True)")
    return _text_lines(lines)


def followable(alternative: Alternative, /) -> bool:
    """Whether an alternative names a dataset, carries an edit, or carries an
    ask to follow."""
    raw = alternative.raw
    return (
        isinstance(raw.get("edit"), Mapping)
        or alternative.dataset is not None
        or isinstance(raw.get("ask"), Mapping)
    )


def source_rows(part: Part, /) -> list[tuple[PartSource, Alternative]]:
    """A part's source rows, each with the `scope` alternative it reads."""
    by_raw = {id(each.raw): each for each in part.alternatives}
    return [(row, by_raw[id(row.raw)]) for row in part.sources]


def other_sources(part: Part, /) -> list[PartSource]:
    """The sources `follow` can read a part from in place of its own."""
    return [
        row
        for row, alternative in source_rows(part)
        if row.status == "offered" and not row.current and followable(alternative)
    ]


def _follow_lines(answer: AnswerView) -> list[str]:
    """One line per part with another source to read: their names and the call that
    follows the first, naming the part when several have one."""
    offered = [
        (index, rows)
        for index, part in enumerate(answer.parts)
        if (rows := other_sources(part))
    ]
    lines = []
    for index, rows in offered:
        lead, part = "Other sources", ""
        if len(offered) > 1:
            lead += f" for {_quote(answer.parts[index].variable_text)}"
            part = f", part={_named_part(answer, index)}"
        names = ", ".join(row.label or row.key for row in rows)
        lines.append(f"  {lead}: {names} · answer.follow({_quote(rows[0].key)}{part})")
    return lines


def _named_part(answer: AnswerView, index: int) -> str:
    """The part's words when they name it alone, else its index."""
    text = answer.parts[index].variable_text
    named = [part for part in answer.parts if part.variable_text == text]
    return _quote(text) if text and len(named) == 1 else str(index)


def _asked(parts: Sequence[Part], codes: Sequence[str | None] | None) -> str:
    """What the parts ask for: series codes when each part is checked against one,
    else parts of the question."""
    if codes and all(code is not None for code in codes):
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
    option = _quote(option_line(first)) if isinstance(first, Option) else "0"
    if not several:
        return f"answer.choose({option})"
    return f"answer.choose({option}, part={_named_part(answer, gap.part_index)})"
