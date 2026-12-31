"""Answers: what Search understood a question to ask, part by part.

An answer holds readings. `fetch` builds the dataset when the answer is
complete, and raises `IncompleteAnswerError` before any build when it has a gap.
`choose` settles a part that awaits a choice and returns a new answer, and
`follow` reads a part from another of the sources or alternatives it lists.

`dfo._search.answer_v2` reads an answer and posts what `choose` and `follow` ask.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NoReturn, override

from dfo._core.codes import (
    ANSWER_DECLINED,
    ANSWER_INCOMPLETE,
    CHOICE_INVALID,
    INVALID_ARGUMENT,
)
from dfo._core.errors import (
    IncompleteAnswerError,
    InvalidRequestError,
    SearchWarning,
    client_error,
    warn,
)
from dfo._core.nearest import nearest
from dfo._core.refusals import describing
from dfo._core.text import cited
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import (
    Alternative,
    Candidate,
    CandidatesPart,
    DefinitePart,
    Gap,
    NoDataPart,
    Notice,
    Option,
    Part,
    PriceBasis,
    Refusal,
    UnsupportedPart,
    Window,
    option_line,
    shown_text,
)
from dfo._datasets.build import (
    Entities,
    check_strict,
    unit_request,
)
from dfo._datasets.dataset import DATA_METHODS, Dataset
from dfo._datasets.edits import change_of, edited_datasets
from dfo._datasets.progress import ProgressHandler
from dfo._datasets.v2 import fetch_versions
from dfo._generated.error_map import GAP_KINDS
from dfo._http.transport import SessionSource
from dfo._search import display as _display
from dfo._search.answer_json import read_answer_json

if TYPE_CHECKING:
    # The client module reads answers, so the import is for types only.
    from dfo._client.client import AsyncClient


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class AsyncAnswer:
    """What Search understood a question to ask, as one reading per part.

    Attributes:
        kind: `resolution` or `declined`.
        status: The parts' shared status (`definite`, `candidates`, `no_data`,
            `unsupported`), `mixed` when they differ, or `declined` for a declined
            answer. It is Search's status, so a definite answer can
            still have a gap from a series code. `complete` says whether it has
            none.
        sentence: Search's sentence for the whole answer; None for a declined
            answer, which Search gives none.
        parts: One part per variable asked, in query order.
        datasets: The dataset ids of the parts with a reading, one per
            distinct dataset, in query order.
        complete: Whether every part has a reading: each part is definite, and a
            part asked by a series code reads that code's series alone.
        gaps: The parts that stop a complete dataset, in query order. A definite
            part asked by a series code whose reading is not that code's series
            alone is one, of kind `no_data`.
        question: The question asked, when the answer came from one.
        reason: Why Search declined, for a declined answer.
        refusal: The refusal of a declined answer, with the requests to make
            next; None otherwise.
        warnings: Search's warnings for the whole answer.
        timed_out: Whether Search stopped at its time limit on any part.
        trace_id: The Search response's trace id, to quote when reporting it.
        raw: The decoded response body, untouched.
    """

    kind: str
    status: str
    sentence: str | None
    parts: tuple[Part, ...] = ()
    datasets: tuple[str, ...] = ()
    complete: bool = False
    gaps: tuple[Gap, ...] = ()
    question: str | None = None
    reason: str | None = None
    refusal: Refusal | None = None
    warnings: tuple[Notice, ...] = ()
    timed_out: bool = False
    trace_id: str | None = field(default=None, compare=False)
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)
    _source: SessionSource = field(compare=False)
    # The series code each part's reading is checked against, in part order,
    # None for a part checked against none; for an answer to a search by codes,
    # or one a choice or follow carried codes into. None for a question in
    # words, whose parts are checked against none.
    # The gaps check each reading against these, and `to_json`, `choose` and
    # `follow` carry them on.
    _codes: tuple[str | None, ...] | None = field(default=None, compare=False)
    # The answer as `to_json` writes it, written when the answer is built, so
    # an edit to `raw` changes none of it.
    _json: str = field(compare=False)
    # The session `from_json` reads through when it names no client. It is the
    # default client's, which `dfo._client.default` sets, since this layer
    # cannot import the client layer.
    _default_source: ClassVar[SessionSource | None] = None

    @override
    def __repr__(self) -> str:
        return _display.answer_text(self, codes=self._codes)

    def _repr_html_(self) -> str:
        return _display.answer_html(self, codes=self._codes)

    def __getattr__(self, name: str) -> NoReturn:
        if name in DATA_METHODS:
            raise AttributeError(
                "an Answer holds readings, not data; call answer.fetch()", name=name
            )
        raise AttributeError(
            f"{type(self).__name__!r} object has no attribute {name!r}", name=name
        )

    def to_json(self) -> str:
        """The answer as JSON, read back by `from_json` in this or another DFO client.

        The JSON holds the question and Search's response whole, so a web page can hold
        an answer and post it back with the reader's choice. An answer to a search by
        codes, or one a choice or follow carried codes into, also holds the codes, one
        per part and null for a part checked against none, so the answer read back
        checks each reading against the code asked for, as the live answer does. The
        JSON is written when the answer is built, so an edit to `raw` leaves it.
        """
        return self._json

    @classmethod
    def from_json(cls, text: str | bytes, /, *, client: AsyncClient) -> AsyncAnswer:
        """Read an answer that `to_json` wrote, to choose and fetch through `client`.

        The answer reads as a fresh Search response does, with the same checks,
        and holds no more than the JSON does: `choose` and `follow` post the
        dataset ids, edits and asks the JSON gives them. JSON from a web page can
        therefore send any request of those kinds to DFO through the client's key.
        With a public-tier key that costs quota, so rate-limit the routes per
        visitor; with a key beyond the public tier, keep the JSON on the server,
        under a random id the page sends back, or sign it before it leaves.

        Args:
            text: JSON that `to_json` wrote.
            client: The client the answer's requests go through. The
                synchronous `Answer` takes the default client when it is None.

        Raises:
            FormatError: The text is not JSON in the answer format, is an answer
                from `/api/v1`, which holds nothing `/v2` can act on, or its
                `codes` are not one code or null per part (`format_invalid`).
            ContractError: The answer lacks a member the client acts on.
            InvalidRequestError: `client` is None and no default client is
                set (`invalid_argument`).
        """
        question, body, trace_id, codes = read_answer_json(text)
        if client is not None:
            source = client._current
        elif cls._default_source is not None:
            source = cls._default_source
        else:
            raise client_error(
                INVALID_ARGUMENT,
                f"{cls.__name__}.from_json needs the client its requests go "
                f"through: {cls.__name__}.from_json(text, client=client)",
            )
        from dfo._search.answer_v2 import answer_from_v2_body  # noqa: PLC0415 - answer_v2 imports this module

        with describing(trace_id):
            return answer_from_v2_body(
                {name: value for name, value in body.items() if name != "trace_id"},
                question=question,
                source=source,
                trace_id=trace_id,
                codes=codes,
            )

    async def choose(
        self, option: int | str, /, *, part: int | str | None = None
    ) -> AsyncAnswer:
        """Settle a part that awaits a choice, and return Search's new answer.

        The choice makes one Search request. A choice in an answer to a search
        by codes keeps the codes, part for part, so the new answer checks each
        reading against the code asked for.

        `choose(option)` picks in the only part that awaits a choice;
        `choose(option, part=part)` names the part. A part is named by its
        index or its variable text. An option is named by its index, its label, or its
        line as `print(answer)` shows it; a key is read without closing full stops.

        A chosen candidate posts
        `{"base": <its dataset id>}`, which Search answers with that dataset's
        part and no model call; the new answer is this one with that part in
        place of the chosen one, and its sentence joins the parts' sentences.
        A chosen option posts its ask; an answer of one part takes the chosen
        part's place the same way, and any other answer is Search's answer
        to a new question, whole.

        Raises:
            InvalidRequestError: No part, or more than one when `part` is None,
                awaits a choice; a key is not an index or a label, or names no
                part or option; or the part offers no options
                (`choice_invalid`).
            ContractError: Search described the chosen candidate with no answer
                of one part, or answered an option that asks by series codes
                with another number of parts (`contract_violation`).
        """
        from dfo._search.answer_v2 import choose_v2  # noqa: PLC0415 - answer_v2 imports this module

        with describing(self.trace_id):
            gap, chosen = self._chosen(option, part)
        return await choose_v2(self, gap.part_index, chosen)

    def _chosen(
        self, option: int | str, part: int | str | None
    ) -> tuple[Gap, Candidate | Option]:
        """The gap `choose` settles and the candidate or option it picks."""
        for key in (option,) if part is None else (option, part):
            # A bool is an int, and a caller without a type checker can pass anything.
            if isinstance(key, bool) or not isinstance(key, int | str):
                raise client_error(
                    CHOICE_INVALID, f"{key!r} is not an index or a label."
                )
        gap = self._only_choice() if part is None else self._gap_named(part)
        return gap, _pick(gap, option)

    async def follow(
        self, source: int | str | Alternative, /, *, part: int | str | None = None
    ) -> AsyncAnswer:
        """Read a part from another of its sources or alternatives, and return
        Search's new answer.

        Each part lists the sources its answer can read from in `part.sources`,
        and every alternative Search offers in `part.alternatives`.

        `follow(source)` follows a source of the only part with an offered one to
        follow; `follow(source, part=part)` names the part by its index or its
        variable text. A source is named by its `key`, its exact `label`, or its
        index in `part.sources`. An index holds only within this answer, since
        another answer can list the rows in another order, so a script names the
        row by its key. The followed part is checked against no code, also when
        this one answered a search by codes, since the followed source can publish
        the quantity under another code.

        `source` can also be any `Alternative` in a part's `alternatives` or its
        refusal's, or in a declined answer's `refusal.alternatives`. An
        alternative that names a dataset and carries no edit posts
        `{"base": <dataset id>}` to Search, with no model call; one that
        carries an `edit` posts the edit to `POST /v2/datasets` and then the
        stored dataset's id the same way. The new answer is this one with
        that part in place of the followed one. An alternative that carries
        only an `ask` posts it, and an answer of one part takes the followed
        part's place the same way; any other answer, and the answer to an
        alternative of a declined answer's refusal, is Search's answer to a
        new question, whole. An alternative the part reads already, or one not
        available, is refused.

        Raises:
            InvalidRequestError: `part` is None and no part, or more than one,
                has a row to follow; a key is not an index or a string, or
                names no part or row, or several rows; the part lists no
                sources; or the alternative is what the part reads already, is
                not available, is not one this answer offers, or carries no
                dataset, edit or ask (`choice_invalid`). No request is sent.
            ContractError: Search described the followed dataset with no answer
                of one part, or answered an ask by series codes with another
                number of parts (`contract_violation`).
        """
        from dfo._search.answer_v2 import follow_v2  # noqa: PLC0415 - answer_v2 imports this module

        return await follow_v2(self, source, part)

    def _part_named(self, key: int | str) -> int:
        """The index of the part `key` names: its index, or its variable text. A
        text that names no part is refused with the nearest name and the parts
        that list sources."""
        if isinstance(key, int):
            return _part_index(self.parts, (), key)
        named = [i for i, part in enumerate(self.parts) if part.variable_text == key]
        if len(named) == 1:
            return named[0]
        if named:
            raise client_error(
                CHOICE_INVALID, f"{len(named)} parts are named {key!r}; use an index."
            )
        listed = [
            (index, part.variable_text)
            for index, part in enumerate(self.parts)
            if part.sources and part.variable_text
        ]
        raise _unmatched(
            f"No part is named {cited(key)}",
            nearest(key, [name for _, name in listed], _label_fold),
            "name a part by its index or its words",
            ", ".join(f"{index} = {name}" for index, name in listed),
        )

    async def fetch(
        self,
        *,
        partial: bool = False,
        window: Window | None = None,
        entities: Entities | None = None,
        facets: Mapping[str, str | None] | None = None,
        currency: str | None = None,
        price_basis: PriceBasis | None = None,
        base_year: int | None = None,
        strict: bool = False,
        layout: Literal["frame"] | None = None,
        party_totals: bool | None = None,
        on_progress: ProgressHandler | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset:
        """Fetch the latest version of each of the answer's datasets.

        Several datasets stack into one table in the frame layout, with a `part`
        column that holds the words of the parts each row answers. The Dataset holds
        the departures, requested operations and assumptions of the parts it fetches,
        as the answer states them. Departures, skipped computations and Search's
        warnings above `info` arrive as one `SearchWarning`. `window`, `entities` and `facets`
        narrow every dataset as `fetch` narrows one, and `currency` converts it.

        When the call narrows, converts or states `party_totals`, each dataset is
        first edited through `POST /v2/datasets`, and every edit is stored
        before any fetch, so a refused edit builds nothing, even with
        `partial=True`. A dropped party role leaves out its group totals unless
        `party_totals` keeps them.

        Args:
            partial: Build the parts that have a reading when others do not. The
                dataset then lists the gaps in `missing`.
            window: Narrow every reading to `"all"`, `"latest"` or
                `(start_year, end_year)`.
            entities: Rebind the named roles of every reading to dcids, such as
                `{"destination": ["country/NGA"]}`. None drops a role. Each
                reading keeps its other roles' binding, and an empty map
                narrows nothing.
            facets: Bind every reading's provenance, measurement method or
                unit. An empty map narrows nothing.
            currency: Convert every reading's amounts to this ISO 4217
                currency, such as `"EUR"`.
            price_basis: `"current"` (the default with `currency`) converts
                each year at its own rate, and `"constant"` converts at the
                prices of `base_year`.
            base_year: The year of constant prices, which `"constant"` needs
                and `"current"` refuses.
            strict: Raise the `SearchWarning`, and the datasets surface's
                warnings, instead of issuing them.
            layout: `"frame"`, the one layout a fetch returns.
            party_totals: Keep the rows of parties the code index declares
                totals, such as the DAC total beside its members, on each party
                role a reading leaves open. False leaves them out, so a sum over
                the table counts each party once; a role a reading binds keeps
                what it binds. None, the default, keeps each dataset's own
                choice: one that names a recipient and says nothing of the
                provider, or the reverse, can hold the totals, and False then
                gives a row for each party it said nothing of.
            on_progress: Called with a `BuildProgress` every few seconds while DFO
                builds a dataset.
            timeout: The longest the whole build waits, in seconds, downloads
                included. None waits as long as the build takes, which the
                server always ends. Left out, the client's `timeout` applies,
                else None. In the synchronous client, platform name resolution
                can run past this bound; the asynchronous client can cancel it.

        Raises:
            DeclinedError: Search declined the question.
            IncompleteAnswerError: A part has no reading and `partial` is False,
                or no part has one.
            SearchWarning: `strict` is True and the reading differs from the
                question.
            DataWarning: `strict` is True and a dataset carries a warning
                above `info`.
            InvalidRequestError: `layout` is not `"frame"`; `strict` is not a
                bool; or `window`, `entities`, `facets` or the conversion is
                malformed (`invalid_argument`). No request is sent. DFO refused
                an edit, such as a conversion the rates do not cover
                (`rate_coverage_gap`), whatever `partial` says.
            DfoTimeoutError: `timeout` passed (`deadline_exceeded`). The build
                keeps running on the server, and the same fetch joins it.
            DfoError: The server refused a request.
        """
        # The conversion's arguments are the caller's to fix, so they are
        # checked before what the answer itself lacks.
        unit_request(
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
            facets=facets,
        )
        if self.kind != "resolution":
            raise client_error(
                ANSWER_DECLINED,
                _display.declined_text(self.reason),
                detail=self.reason or self.kind,
                trace_id=self.trace_id,
            )
        # `fetch_versions` checks `strict` too. This check runs first so a bad
        # value raises before the incomplete-answer error or the warning.
        check_strict(strict)
        if self.gaps and (not partial or not self.datasets):
            raise self._incomplete_error()
        if layout not in (None, "frame"):
            raise client_error(
                INVALID_ARGUMENT,
                f'layout is "frame", not {layout!r}. The table has a _label column '
                "of names beside each code column.",
                trace_id=self.trace_id,
            )
        change = change_of(
            window=window,
            entities=entities,
            facets=facets,
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
            party_totals=party_totals,
        )
        if (hint := _search_warning(self)) is not None:
            if strict:
                raise hint
            warn(hint)
        from dfo._search.answer_v2 import saved_gaps  # noqa: PLC0415 - answer_v2 imports this module

        # The session holds its client open until the fetch returns.
        session = self._source()
        transport = session.transport
        deadline = transport.deadline(transport.call_timeout(timeout))
        datasets: Sequence[str] = self.datasets
        if change is not None:
            datasets = await edited_datasets(
                transport, datasets, change, deadline=deadline
            )
        read = _display.answered(self.parts, self.gaps)
        fetched = [
            part
            for index, part in enumerate(self.parts)
            if index in read and isinstance(part, DefinitePart)
        ]
        # Parts that share a dataset, or whose datasets the change makes one, share a
        # member, which names each of them that has words.
        stored = dict(zip(self.datasets, datasets, strict=True))
        answered: dict[str, list[str]] = {dataset_id: [] for dataset_id in datasets}
        for part in fetched:
            if part.variable_text:
                answered[stored[part.spec.spec_id]].append(part.variable_text)
        dataset = await fetch_versions(
            transport,
            [(dataset_id, None) for dataset_id in answered],
            parts=[tuple(words) for words in answered.values()],
            strict=strict,
            on_progress=on_progress,
            deadline=deadline,
        )
        return replace(
            dataset,
            complete=not self.gaps,
            missing=saved_gaps(self.gaps),
            question=self.question,
            departures=_joined(part.departures for part in fetched),
            requested_operations=_joined(part.operations for part in fetched),
            assumptions=_joined(part.assumptions for part in fetched),
        )

    def _incomplete_error(self) -> IncompleteAnswerError:
        error = client_error(
            ANSWER_INCOMPLETE,
            _display.incomplete_message(self, codes=self._codes),
            trace_id=self.trace_id,
        )
        error.answer = self
        error.gaps = self.gaps
        return error

    def _only_choice(self) -> Gap:
        waiting = _display.waiting(self.gaps)
        if len(waiting) == 1:
            return waiting[0]
        if not waiting:
            raise client_error(
                CHOICE_INVALID, "No part of this answer awaits a choice."
            )
        raise client_error(
            CHOICE_INVALID,
            f"{len(waiting)} parts of this answer await a choice; name the part: "
            "answer.choose(option, part=part).",
        )

    def _gap_named(self, key: int | str) -> Gap:
        index = _part_index(self.parts, self.gaps, key)
        gap = next((gap for gap in self.gaps if gap.part_index == index), None)
        if gap is None:
            raise client_error(CHOICE_INVALID, f"Part {key!r} already has a reading.")
        return gap


def _joined[T](stated: Iterable[Sequence[T]]) -> tuple[T, ...]:
    """What several parts state, in their order, equal items once."""
    return tuple(dict.fromkeys(item for items in stated for item in items))


def _gap(index: int, part: Part) -> Gap | None:
    """The gap a part leaves, or None when it has a reading."""
    match part:
        case DefinitePart():
            return None
        case CandidatesPart(candidates):
            return Gap(index, part, "choice", f"{len(candidates)} readings", candidates)
        case NoDataPart(reason):
            return Gap(
                index,
                part,
                GAP_KINDS.get(reason, "no_data"),
                part.message or reason,
                part.options,
            )
        case UnsupportedPart(reason):
            return Gap(index, part, "unsupported", part.message or reason)
        case _:
            return Gap(
                index,
                part,
                "unknown",
                f"Search answered this part with status {part.status!r}, which this "
                "client does not know; upgrade development-finance.",
            )


def _part_index(
    parts: Sequence[Part],
    gaps: Sequence[Gap],
    key: int | str,
) -> int:
    if isinstance(key, int):
        if 0 <= key < len(parts):
            return key
        raise client_error(
            CHOICE_INVALID,
            f"Part {key} is out of range; the answer has {len(parts)} parts.",
        )
    named = [index for index, part in enumerate(parts) if part.variable_text == key]
    if len(named) == 1:
        return named[0]
    if not named:
        waiting = [
            (gap.part_index, name)
            for gap in _display.waiting(gaps)
            if (name := gap.part.variable_text)
        ]
        raise _unmatched(
            f"No part is named {cited(key)}",
            nearest(key, [name for _, name in waiting], _label_fold),
            "name a part by its index or its words",
            ", ".join(f"{index} = {name}" for index, name in waiting),
        )
    raise client_error(
        CHOICE_INVALID, f"{len(named)} parts are named {key!r}; use an index."
    )


def _pick(gap: Gap, key: int | str) -> Candidate | Option:
    """The candidate or option `key` names in a gap."""
    choices = gap.options
    if not choices:
        raise client_error(
            CHOICE_INVALID, f"Part {gap.part_index} offers no choice: {gap.message}"
        )
    if isinstance(key, int):
        if 0 <= key < len(choices):
            return choices[key]
        raise client_error(
            CHOICE_INVALID,
            f"Option {key} is out of range; part {gap.part_index} offers "
            f"{len(choices)}: {_option_list(gap)}.",
        )
    asked = shown_text(key)
    found = [
        choice
        for choice in choices
        if asked
        and (
            (choice.label is not None and shown_text(choice.label) == asked)
            or shown_text(option_line(choice)) == asked
        )
    ]
    if len(found) == 1:
        return found[0]
    if not found:
        lines = [line for choice in choices if (line := option_line(choice))]
        raise _unmatched(
            f"Part {gap.part_index} has no option labelled {cited(key)}",
            nearest(key, lines, _label_fold),
            "name it by index or label",
            _option_list(gap),
        )
    raise client_error(
        CHOICE_INVALID,
        f"{len(found)} options of part {gap.part_index} are labelled {key!r}; use "
        "an index.",
    )


def _unmatched(
    lead: str, near: str | None, how: str, choices: str
) -> InvalidRequestError:
    """The refusal of a key that names nothing: `lead`, then the nearest match, or
    else `how` to name one, and the valid choices on a line of their own."""
    if not choices:
        return client_error(CHOICE_INVALID, f"{lead}; {how}.")
    advice = f"{how}:" if near is None else f"did you mean {cited(near)}?"
    return client_error(CHOICE_INVALID, f"{lead}; {advice}\n  {choices}")


def _label_fold(label: str) -> str:
    """A label as it compares with a caller's: trimmed and in lower case."""
    return label.strip().lower()


def _option_list(gap: Gap) -> str:
    """A gap's options as a refusal lists them, as `0 = Congo [DRC], 1 = Congo
    [Republic]`, each as the answer prints it. A candidate the answer prints as
    nothing shows its spec id."""
    return ", ".join(
        f"{index} = {_listed(option)}" for index, option in enumerate(gap.options)
    )


def _listed(option: Candidate | Option) -> str:
    if line := option_line(option):
        return line
    return option.spec.spec_id if isinstance(option, Candidate) else ""


def _search_warning(answer: AsyncAnswer) -> SearchWarning | None:
    """One warning for how the readings to build differ from the question."""
    hints = _display.hints(answer, departures=True)
    if not hints:
        return None
    return SearchWarning(
        "Search's reading differs from your question:\n  "
        + "\n  ".join(line for _, line in hints),
        code=hints[0][0] if len(hints) == 1 else None,
        trace_id=answer.trace_id,
    )
