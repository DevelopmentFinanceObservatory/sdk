"""Answers: what Search understood a question to ask, part by part.

An answer holds readings. `fetch` builds the dataset when the answer is
complete, and raises `IncompleteAnswerError` before any build when it has a gap.
`choose` settles a part that awaits a choice and returns a new answer, and
`follow` reads a part from another of the sources it lists.

An answer from `/v2/search/resolve` acts through `/v2`, as
`dfo._search.answer_v2` says; the rest of this text is about a `/api/v1` answer.

Every choice makes one Search request, and the new answer is Search's response.
A choice of place or source in a one-part answer posts the option's `data_query`
unchanged, a parsed input that Search binds again. Any other choice posts a
`dataset_resubmit` with one entry per part, so Search composes the sentence and
folds the parts again; a pick in a one-part answer posts one entry:

- the chosen candidate posts the ready entry its part's `reading_entries` holds
  under its spec id, unchanged, else its identity; the chosen option posts its one
  parsed part;
- any other part that carries an `entry` posts it unchanged, the entry Search built
  to reproduce the part, with its origin, what was asked and its window; the rules
  below build the entry of a part without one;
- an answered definite part posts its spec's identity and entity groups;
- a candidates part left alone posts its candidate set in the server's order;
- any other part posts its `restatement`, which Search resolves again and so keeps
  its message and its choices; a part without one is restated as a placeholder.

Every entry stands for its part, in part order, so the new answer keeps the code
each part's reading is checked against, part for part, and checks each reading
against it again. A part's code is the one a search by codes asked, else the
`source_code` its restatement names. Search answers an entry with no
restatement, so the client carries the codes itself. A reply with another number
of parts than codes breaks the contract. `follow` carries every code but the
followed part's, since the followed source can publish the quantity under
another code.

Each identity echoes its reading's assumptions: a definite part's `assumptions`,
and a candidate's entry in its part's `reading_assumptions`. Search then states
the assumptions that still hold, and the new sentence carries them. An identity
whose part carries no list posts none, and Search computes them afresh. A member
an entry echoes with another JSON type than the wire's reads as absent: a
restatement that is not an object, and `operations` or `assumptions` that are not
lists. Each list posts the items the client reads, in the read forms
`dfo._core.parse.read_requested_operation` and `read_assumption` give, so an item whose
required members are not strings, and an optional member of another type, are
left out.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar, NoReturn, override

from dfo._core.codes import (
    ANSWER_DECLINED,
    ANSWER_INCOMPLETE,
    CHOICE_INVALID,
    CONTRACT_VIOLATION,
    INVALID_ARGUMENT,
)
from dfo._core.errors import (
    IncompleteAnswerError,
    InvalidRequestError,
    SearchWarning,
    client_error,
    warn,
)
from dfo._core.json_text import thawed_json
from dfo._core.nearest import nearest
from dfo._core.parse import (
    parse_notices,
    parse_parts,
    read_assumption,
    read_items,
    read_requested_operation,
)
from dfo._core.refusals import describing, trace_id_of
from dfo._core.text import cited
from dfo._core.timeouts import CLIENT_TIMEOUT, SEARCH_TIMEOUT, CallTimeout
from dfo._core.types import (
    Alternative,
    Candidate,
    CandidatesPart,
    DefinitePart,
    Gap,
    Layout,
    NoDataPart,
    Notice,
    Option,
    Part,
    PartSource,
    PriceBasis,
    Refusal,
    Spec,
    UnsupportedPart,
    Window,
    option_line,
    shown_text,
)
from dfo._datasets.build import (
    Entities,
    Reading,
    check_strict,
    response_json,
    unit_request,
)
from dfo._datasets.dataset import Dataset
from dfo._datasets.fetch import SessionSource, fetch_members
from dfo._datasets.v2 import fetch_version
from dfo._generated import strict as _strict
from dfo._generated.error_map import GAP_KINDS
from dfo._generated.wire import DeclinedReason
from dfo._search import display as _display
from dfo._search.answer_json import (
    V2_FORMAT_VERSION,
    answer_json,
    read_versioned_answer_json,
)
from dfo._search.structured import asked_code, check_reply, code_gap

if TYPE_CHECKING:
    # The client module reads answers, so the import is for types only.
    from dfo._client.client import AsyncClient

RESOLVE_PATH = "/search/resolve"
SCHEMA_VERSION = 1
# The status of a source row that cannot answer the question.
_GREYED = "greyed"
# The status of a source row that can: the only one `follow` posts.
_OFFERED = "offered"


_DATA_METHODS = frozenset(
    {"to_pandas", "to_polars", "to_arrow", "to_rows", "save", "__arrow_c_stream__"}
)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class AsyncAnswer:
    """What Search understood a question to ask, as one reading per part.

    Attributes:
        kind: `resolution`, `catalogue` or `declined`.
        status: The parts' shared status (`definite`, `candidates`, `no_data`,
            `unsupported`), `mixed` when they differ, or the kind for a declined or
            catalogue answer. It is Search's status, so a definite answer can
            still have a gap from a series code. `complete` says whether it has
            none.
        sentence: Search's sentence for the whole answer; None for a declined or
            catalogue answer, which Search gives none.
        parts: One part per variable asked, in query order.
        specs: The readings, one per distinct spec, in query order. Empty for
            an answer from `/v2/search/resolve`, whose parts name datasets.
        datasets: The dataset ids of the parts with a reading, one per
            distinct dataset, in query order; for a `/api/v1` answer, the ids
            of `specs`.
        complete: Whether every part has a reading: each part is definite, and a
            part asked by a series code reads that code's series alone.
        gaps: The parts that stop a complete dataset, in query order. A definite
            part asked by a series code whose reading is not that code's series
            alone is one, of kind `no_data`.
        question: The question asked, when the answer came from one.
        reason: Why Search declined, for a declined answer.
        refusal: The refusal of a declined answer from `/v2/search/resolve`,
            with the requests to make next; None otherwise.
        warnings: Search's warnings for the whole answer.
        timed_out: Whether Search stopped at its time limit, by its diagnostics
            or by a part's own no-data reason `timed_out`.
        trace_id: The Search response's trace id, to quote when reporting it.
        raw: The decoded response body, untouched.
    """

    kind: str
    status: str
    sentence: str | None
    parts: tuple[Part, ...] = ()
    specs: tuple[Spec, ...] = ()
    datasets: tuple[str, ...] = ()
    complete: bool = False
    gaps: tuple[Gap, ...] = ()
    question: str | None = None
    reason: DeclinedReason | str | None = None
    refusal: Refusal | None = None
    warnings: tuple[Notice, ...] = ()
    timed_out: bool = False
    trace_id: str | None = field(default=None, compare=False)
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)
    _source: SessionSource = field(compare=False)
    # The readings `fetch` builds, one per distinct spec of the answered parts
    # (those with no gap), computed once in `answer_from_body`.
    _readings: tuple[Reading, ...] = field(default=(), compare=False)
    # The series code each part's reading is checked against, in part order,
    # None for a part checked against none; for an answer to a search by codes,
    # or one a choice or follow carried codes into. None for a question in
    # words, whose parts are checked against the codes their restatements name.
    # The gaps check each reading against these, and `to_json`, `choose` and
    # `follow` carry them on.
    _codes: tuple[str | None, ...] | None = field(default=None, compare=False)
    # The answer as `to_json` writes it, written when the answer is built, so
    # an edit to `raw` changes none of it.
    _json: str = field(compare=False)
    # Whether the answer came from `/v2/search/resolve`, so its actions go
    # through `/v2`.
    _v2: bool = field(default=False, compare=False)
    # The `/api/v1` Search input that asks what a `/v2` answer asked, which
    # `fetch` posts to narrow, convert or stack its datasets; None when none
    # does, as for an answer a choice or follow settled.
    _v1_request: Mapping[str, Any] | None = field(default=None, compare=False)
    # The session `from_json` reads through when it names no client. It is the
    # default client's, which `dfo._client.default` sets, since this layer
    # cannot import the client layer.
    _default_source: ClassVar[SessionSource | None] = None

    @override
    def __repr__(self) -> str:
        return _display.answer_text(self, codes=self._codes, v2=self._v2)

    def _repr_html_(self) -> str:
        return _display.answer_html(self, codes=self._codes, v2=self._v2)

    def __getattr__(self, name: str) -> NoReturn:
        if name in _DATA_METHODS:
            raise AttributeError(
                "an Answer holds readings, not data; call answer.fetch()", name=name
            )
        raise AttributeError(
            f"{type(self).__name__!r} object has no attribute {name!r}", name=name
        )

    def to_json(self) -> str:
        """The answer as JSON, read back by `from_json` in this or another DFO client.

        The JSON holds the question and Search's response cut to the members the
        client reads, so a web page can hold an answer and post it back with the
        reader's choice. An answer to a search by codes, or one a choice or
        follow carried codes into, also holds the codes, one per part and null
        for a part checked against none, so the answer read back checks each
        reading against the code asked for, as the live answer does. Codes that
        are distinct and none null are format 2, and codes with a null or one
        code for two parts format 3, which development-finance 0.10.0 and
        earlier refuse. An answer from `/v2/search/resolve` is format 4,
        holding the `/v2` answer whole, which a reader of formats 1 to 3
        refuses. The JSON is written when the answer is built, so an edit to
        `raw` leaves it.
        """
        return self._json

    @classmethod
    def from_json(cls, text: str | bytes, /, *, client: AsyncClient) -> AsyncAnswer:
        """Read an answer that `to_json` wrote, to choose and fetch through `client`.

        The answer reads as a fresh Search response does, with the same checks,
        and holds no more than the JSON does: `choose` posts back each part's
        spec and identity and a place option's `data_query` as the JSON gives
        them, `follow` posts a source row's `request` exactly as the JSON gives
        it, and a narrowing `fetch` posts format 4's `v1_request`. JSON from a web page can therefore send any spec, parsed input
        or `dataset_resubmit` input to Search and the build route through the
        client's key. With a public-tier
        key that costs quota, so rate-limit the routes per visitor; with a key
        beyond the public tier, keep the JSON on the server, under a random id
        the page sends back, or sign it before it leaves.

        Format 4 reads as a `/v2` answer, whatever the client's options; its
        `choose`, `follow` and `fetch` need a client built with
        `data_api="v2"`.

        Args:
            text: JSON that `to_json` wrote.
            client: The client the answer's requests go through. The
                synchronous `Answer` takes the default client when it is None.

        Raises:
            FormatError: The text is not JSON in the answer format, or its
                `codes` are not codes `search(codes=...)` takes, one per part
                (`format_invalid`).
            ContractError: The answer lacks a member the client acts on.
            InvalidRequestError: `client` is None and no default client is
                set (`invalid_argument`).
        """
        version, question, body, trace_id, codes, v1_request = (
            read_versioned_answer_json(text)
        )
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
        if version == V2_FORMAT_VERSION:
            from dfo._search.answer_v2 import answer_from_v2_body  # noqa: PLC0415 - answer_v2 imports this module

            with describing(trace_id):
                return answer_from_v2_body(
                    {name: value for name, value in body.items() if name != "trace_id"},
                    question=question,
                    source=source,
                    trace_id=trace_id,
                    codes=codes,
                    v1_request=v1_request,
                )
        with describing(trace_id):
            return answer_from_body(
                body, question=question, source=source, trace_id=trace_id, codes=codes
            )

    async def choose(
        self, option: int | str, /, *, part: int | str | None = None
    ) -> AsyncAnswer:
        """Settle a part that awaits a choice, and return Search's new answer.

        The choice makes one Search request. The new answer, its sentence and
        its assumptions are Search's response. A choice in an answer to a search
        by codes keeps the codes, part for part, so the new answer checks each
        reading against the code asked for; so does a choice in an answer to a
        question in words, for each part whose restatement names a code.

        `choose(option)` picks in the only part that awaits a choice;
        `choose(option, part=part)` names the part. A part is named by its
        index, its variable text, or a word of the question one of its options
        settles. An option is named by its index, its label, or its line as
        `print(answer)` shows it, a candidate's with its source and unit; a key
        is read without closing full stops.

        In an answer from `/v2/search/resolve`, a chosen candidate posts
        `{"base": <its dataset id>}`, which Search answers with that dataset's
        part and no model call; the new answer is this one with that part in
        place of the chosen one, and its sentence joins the parts' sentences.
        A chosen option posts its ask; an answer of one part takes the chosen
        part's place the same way, and any other answer is Search's answer
        to a new question, whole.

        Raises:
            InvalidRequestError: No part, or more than one when `part` is None,
                awaits a choice; a key is not an index or a label, or names no
                part or option; the part offers no options; or a part cannot be
                posted back (`choice_invalid`).
            ContractError: The chosen option's `data_query` is not a parsed
                input of one part. In an answer to a search by codes, also
                Search answers with another number of parts than codes
                (`contract_violation`). The error carries the answer's trace id.
        """
        if self._v2:
            from dfo._search.answer_v2 import choose_v2  # noqa: PLC0415 - answer_v2 imports this module

            with describing(self.trace_id):
                gap, chosen = self._chosen(option, part)
            return await choose_v2(self, gap.part_index, chosen)
        with describing(self.trace_id):
            request = self._choice_input(option, part)
        return await resolve(
            self._source,
            request,
            question=self.question,
            timeout=CLIENT_TIMEOUT,
            codes=_carried(self._checks()),
        )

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
        return gap, _pick(gap, option, mention=part)

    def _choice_input(
        self, option: int | str, part: int | str | None
    ) -> Mapping[str, Any]:
        """The Search input a choice posts, from `choose`'s option and part."""
        gap, chosen = self._chosen(option, part)
        if len(self.parts) == 1 and isinstance(chosen, Option):
            _option_part(chosen)
            return chosen.data_query
        read = _display.answered(self.parts, self.gaps)
        entries = [
            _entry(
                each,
                chosen if index == gap.part_index else None,
                answered=index in read,
            )
            for index, each in enumerate(self.parts)
        ]
        return {"kind": "dataset_resubmit", "entries": entries}

    async def follow(
        self, source: int | str | Alternative, /, *, part: int | str | None = None
    ) -> AsyncAnswer:
        """Read a part from another of its sources, and return Search's new answer.

        Each part lists the sources its answer can read from in `part.sources`.
        Following an offered row posts the row's `request` to Search unchanged,
        in one Search request and with no model call, and the new answer reads
        that part from the row's source; the other parts keep their answers,
        each checked against the series code it was checked against here.
        In the new answer the part's rows list the same sources, with the
        followed one `current`, so `follow` on it reads from another again.

        `follow(source)` follows a row of the only part with a row to follow,
        offered, not current and carrying a request; `follow(source,
        part=part)` names the part by its index or its variable text. A row is
        named by its `key`, such as "provenance/OECDDAC2A", its exact `label`,
        or its index in `part.sources`. An index holds only within this
        answer, since another answer can list the rows in another order, so a
        script names the row by its key. The followed part is checked against
        no code, also when this one answered a search by codes, since the
        followed source can publish the quantity under another code.

        An answer from `/v2/search/resolve` also follows any `Alternative` in
        a part's `alternatives` or its refusal's, or in a declined answer's
        `refusal.alternatives`, passed as `source`. A source row is a `scope`
        alternative on axis `source`, named by its index, its node or its
        label. An alternative that names a dataset and carries no edit posts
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
                sources; or the row is the part's current source, has a status
                other than `offered`, or carries no request; an `Alternative`
                is not one this answer offers, or carries no dataset, edit or
                ask (`choice_invalid`). No request is sent.
            ContractError: Search answers with another number of parts than
                the codes the answer carries (`contract_violation`).
        """
        if self._v2:
            from dfo._search.answer_v2 import follow_v2  # noqa: PLC0415 - answer_v2 imports this module

            return await follow_v2(self, source, part)
        if isinstance(source, Alternative):
            raise client_error(
                CHOICE_INVALID,
                "An Alternative is followed in an answer from /v2/search/resolve; "
                "name a source row of this answer by its key, label or index.",
            )
        with describing(self.trace_id):
            index, request = self._source_request(source, part)
        checks = list(self._checks())
        checks[index] = None
        return await resolve(
            self._source,
            request,
            question=self.question,
            timeout=CLIENT_TIMEOUT,
            codes=_carried(checks),
        )

    def _checks(self) -> tuple[str | None, ...]:
        """The series code each part's reading is checked against, in part order,
        None for a part checked against none."""
        if self._codes is not None:
            return self._codes
        return tuple(asked_code(part) for part in self.parts)

    def _source_request(
        self, source: int | str, part: int | str | None
    ) -> tuple[int, Any]:
        """The part `follow` reads again and the Search input it posts: a fresh
        copy of the named row's `request`, whole."""
        for key in (source,) if part is None else (source, part):
            # A bool is an int, and a caller without a type checker can pass anything.
            if isinstance(key, bool) or not isinstance(key, int | str):
                raise client_error(CHOICE_INVALID, f"{key!r} is not an index or a key.")
        index = self._sourced_part() if part is None else self._part_named(part)
        rows = self.parts[index].sources
        if not rows:
            raise client_error(CHOICE_INVALID, f"Part {index} lists no sources.")
        row = _source_row(index, rows, source)
        # The current row and a row of any status but offered are refused
        # whatever they carry, so a malformed row that holds a request beside
        # such a state posts nothing.
        named = cited(row.label or row.key)
        if row.current:
            raise client_error(
                CHOICE_INVALID, f"{named} is already the source of part {index}."
            )
        if row.status == _GREYED:
            raise client_error(
                CHOICE_INVALID,
                f"{named} cannot answer part {index} ({row.reason or 'greyed'}).",
            )
        if row.status != _OFFERED:
            raise client_error(
                CHOICE_INVALID,
                f"{named} is not offered for part {index} (status "
                f"{cited(row.status)}).",
            )
        if row.request is None:
            raise client_error(
                CHOICE_INVALID,
                f"{named} carries no request to follow in part {index}.",
            )
        return index, thawed_json(row.request)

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

    def _sourced_part(self) -> int:
        """The index of the only part with a row to follow: offered, not
        current and carrying a request."""
        listed = _display.followable_parts(self.parts)
        if len(listed) == 1:
            return listed[0]
        if not listed:
            raise client_error(
                CHOICE_INVALID, "No part of this answer has another source to follow."
            )
        raise client_error(
            CHOICE_INVALID,
            f"{len(listed)} parts of this answer have another source to follow; "
            "name the part: answer.follow(source, part=part).\n  "
            + ", ".join(
                f"{index} = {self.parts[index].variable_text or index}"
                for index in listed
            ),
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
        layout: Layout | None = None,
        party_totals: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        progress: bool | None = None,
    ) -> Dataset:
        """Build the dataset for the answer's readings.

        Each distinct spec builds once, and readings whose narrowed builds name
        one spec become one member; several members stack into one long table
        with a `part` column. Departures, skipped computations and Search's `warn`
        and `degraded` warnings arrive as one `SearchWarning`. `window`,
        `entities` and `facets` narrow every reading as `fetch` narrows one spec.

        `currency` converts every reading in one Search request before the
        build, as `fetch` converts one spec, on the identities the narrowing
        leaves: the dataset's members hold the
        converted specs and Search's sentences for them, and each warning
        Search gives a converted part arrives as a `SearchWarning`. A refused
        conversion raises even with `partial=True`.

        An answer from `/v2/search/resolve` fetches the latest version of its
        one dataset through the `/v2` data path, as `client.fetch` fetches a
        dataset id, and returns it in the frame layout.

        Deprecated: a fetch of a `/v2` answer that narrows (`window`,
        `entities`, `facets`, `party_totals`), converts (`currency`,
        `price_basis`, `base_year`), asks the `long` layout or progress, or
        stacks several datasets, reads through `/api/v1`. It asks the same
        search there and fetches that answer, and is refused when the
        `/api/v1` answer names other datasets than this one. An answer a
        choice or follow settled holds no search to ask again, so such a fetch
        of it is refused before any request. This path closes with `/api/v1`;
        fetch each dataset with `client.fetch(answer.datasets[i])` instead.

        Args:
            partial: Build the parts that have a reading when others do not. The
                dataset then lists the gaps in `missing`.
            window: Narrow every reading to `"all"`, `"latest"` or
                `(start_year, end_year)`.
            entities: Rebind the named roles of every reading to dcids, such as
                `{"destination": ["country/NGA"]}`, or to what `lookup.resolve`
                returns, such as
                `{"destination": await client.lookup.resolve("Nigeria")}`;
                each spec's `roles` lists its keys. None drops a role. Each
                reading keeps its other roles' binding, and an empty map
                narrows nothing.
            facets: Bind every reading's provenance, measurement method or
                unit. An empty map narrows nothing.
            currency: Convert every reading's amounts to this ISO 4217
                currency, such as `"EUR"`. Each spec's `unit_conversion` lists
                the currencies it converts to.
            price_basis: `"current"` (the default with `currency`) converts
                each year at its own rate, and `"constant"` converts at the
                prices of `base_year`.
            base_year: The year of constant prices, which `"constant"` needs
                and `"current"` refuses.
            strict: Raise the `SearchWarning`, and the datasets surface's
                warnings, instead of issuing them.
            layout: `long`, or `frame` for one reading's pipeline frame; None
                is `long`, and `frame` for an answer from
                `/v2/search/resolve`.
            party_totals: Keep the rows of parties the code index declares
                totals, such as the DAC total beside its members, on each party
                role a reading leaves open. False, the default, leaves them out,
                so a sum over the table counts each party once; a role a reading
                binds keeps what it binds.
            timeout: The longest the whole build waits, in seconds, downloads
                included. None waits as long as the build takes, which the
                server always ends. Left out, the client's `timeout` applies,
                else None. In the synchronous client, platform name resolution
                can run past this bound; the asynchronous client can cancel it.
            progress: Show progress; None shows it in a terminal or notebook.

        Raises:
            DeclinedError: Search declined the question or answered with the
                catalogue.
            IncompleteAnswerError: A part has no reading and `partial` is False,
                or no part has one.
            SearchWarning: `strict` is True and the reading differs from the
                question.
            DataWarning: `strict` is True and a manifest carries a warning
                above `info`.
            InvalidRequestError: For an answer from `/v2/search/resolve` read
                through `/api/v1`, the `/api/v1` answer names other datasets,
                or the answer holds no search to ask there, as after a choice
                or follow.
                `layout="frame"` with several readings;
                `strict` is not a bool or `progress` neither a bool nor None;
                `window`, `entities`, `facets` or the conversion is malformed;
                `entities` holds a match that did not resolve; or `entities`
                names a role a reading does not declare, and the message lists
                each part's roles (`invalid_argument`). No build is sent.
                Search refused the conversion of a reading
                (`rate_coverage_gap`, `recipe_not_declared`), whatever
                `partial` says, and the error's `problem` holds the refusal's
                `cause`.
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
        if self.kind != _strict.RESOLUTION_KIND:
            raise client_error(
                ANSWER_DECLINED,
                _display.declined_text(self.kind, self.reason),
                detail=self.reason or self.kind,
                trace_id=self.trace_id,
            )
        # `fetch_members` checks `strict` too. This check runs first so a bad
        # value raises before the incomplete-answer error or the warning.
        check_strict(strict)
        members = self._readings
        if self.gaps and (not partial or not (self.datasets if self._v2 else members)):
            raise self._incomplete_error()
        if self._v2 and (
            len(self.datasets) > 1
            or any(
                (
                    window is not None,
                    entities is not None,
                    facets is not None,
                    currency is not None,
                    price_basis is not None,
                    base_year is not None,
                    layout not in (None, "frame"),
                    party_totals,
                    progress is not None,
                )
            )
        ):
            v1 = await self._read_through_v1()
            return await v1.fetch(
                partial=partial,
                window=window,
                entities=entities,
                facets=facets,
                currency=currency,
                price_basis=price_basis,
                base_year=base_year,
                strict=strict,
                layout=layout,
                party_totals=party_totals,
                timeout=timeout,
                progress=progress,
            )
        if (hint := _search_warning(self)) is not None:
            if strict:
                raise hint
            warn(hint)
        session = self._source()
        if self._v2:
            from dfo._search.answer_v2 import saved_gaps  # noqa: PLC0415 - answer_v2 imports this module

            dataset = await fetch_version(
                session.transport, self.datasets[0], strict=strict, timeout=timeout
            )
            return replace(
                dataset,
                complete=not self.gaps,
                missing=saved_gaps(self.gaps),
                question=self.question,
            )
        return await fetch_members(
            session.transport,
            members,
            layout="long" if layout is None else layout,
            party_totals=party_totals,
            strict=strict,
            timeout=session.transport.call_timeout(timeout),
            progress=progress,
            cache=session.cache,
            missing=self.gaps,
            window=window,
            entities=entities,
            facets=facets,
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
            question=self.question,
        )

    async def _read_through_v1(self) -> AsyncAnswer:
        """This `/v2` answer's search asked again of `/api/v1`, for a fetch the
        `/v2` data path does not serve.

        Raises:
            InvalidRequestError: The answer holds no search to ask, or the
                `/api/v1` answer names other datasets or gaps
                (`invalid_argument`).
        """
        request = self._v1_request
        each = ", ".join(
            f"client.fetch(answer.datasets[{index}])"
            for index in range(len(self.datasets))
        )
        if request is None:
            raise client_error(
                INVALID_ARGUMENT,
                "This answer from /v2/search/resolve holds no search to ask "
                "/api/v1 for the fetch, since a choice or follow settled it or "
                f"it answers no question; fetch each dataset: {each}",
                trace_id=self.trace_id,
            )
        v1 = await resolve(
            self._source,
            request,
            question=self.question,
            timeout=CLIENT_TIMEOUT,
            codes=self._codes,
        )
        gaps = [gap.part_index for gap in self.gaps]
        if v1.datasets != self.datasets or [g.part_index for g in v1.gaps] != gaps:
            raise client_error(
                INVALID_ARGUMENT,
                f"Search at /api/v1 reads this question as {list(v1.datasets)}, "
                f"not as this answer's {list(self.datasets)}, so the fetch cannot "
                f"narrow, convert or stack them; fetch each dataset: {each}",
                trace_id=v1.trace_id,
            )
        return v1

    def _incomplete_error(self) -> IncompleteAnswerError:
        error = client_error(
            ANSWER_INCOMPLETE,
            _display.incomplete_message(self, codes=self._codes, v2=self._v2),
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


async def resolve(
    source: SessionSource,
    request: Mapping[str, Any],
    /,
    *,
    question: str | None,
    timeout: CallTimeout,
    codes: Sequence[str | None] | None = None,
) -> AsyncAnswer:
    """Post one Search input and read the answer.

    Args:
        source: Returns the session to post through.
        request: The `input` member: a raw text, parsed or `dataset_resubmit`
            input.
        question: The question the answer stands for, kept on it.
        timeout: The longest the call waits, retries included, in seconds; each
            attempt reads until then. None waits without limit, and
            `CLIENT_TIMEOUT` takes the client's `timeout`, else `SEARCH_TIMEOUT`.
            In the synchronous client, platform name resolution can run past
            this bound; the asynchronous client can cancel it.
        codes: The series code each part of `request` is checked against, in
            part order, None for a part checked against none, for a search by
            codes or a choice or follow that carries codes; `answer_from_body`
            reads the answer by them.

    Raises:
        DfoError: The response is a problem document with a string `code` but
            no `kind`, raised as the class the contract's registry maps its code to.
        ContractError: The body is not JSON (`unexpected_response`), the
            answer's kind is absent or unknown, a member the client acts on is
            missing, or a problem document's code is one the registry does not
            hold (`contract_violation`).
    """
    # The session holds its client open until the request returns.
    session = source()
    transport = session.transport
    response = await transport.request(
        "POST",
        RESOLVE_PATH,
        json={"schema_version": SCHEMA_VERSION, "input": request},
        timeout=math.inf,
        deadline=transport.deadline(
            transport.call_timeout(timeout, default=SEARCH_TIMEOUT)
        ),
    )
    body = response_json(response)
    trace_id = trace_id_of(response, body)
    if (problem := transport.success_problem(response, body)) is not None:
        raise problem
    with describing(trace_id):
        return answer_from_body(
            body, question=question, source=source, trace_id=trace_id, codes=codes
        )


def answer_from_body(
    body: object,
    /,
    *,
    question: str | None,
    source: SessionSource,
    trace_id: str | None = None,
    codes: Sequence[str | None] | None = None,
) -> AsyncAnswer:
    """Read a decoded Search response into an answer.

    `trace_id` is the trace id of the response the body came from. `codes` are
    the series codes each part is checked against, one per part in order and
    None for a part checked against none, as a search by codes asked them or a
    choice or follow carried them, and they are the authority whatever a
    restatement names. Without them, as for a question in words, a part's code
    is the `source_code` of its restatement. A definite part asked by a code whose reading is not that
    code's series alone is a gap of kind `no_data`, so `fetch` builds it only
    beside `partial=True`, and then leaves it out. A code part whose spec has no `resolved.stat_vars`, as in an
    answer development-finance 0.2.0 wrote, is such a gap too.

    Raises:
        ContractError: The body is not an object, its kind is unknown, or a member
            the client acts on is missing; or, for a search by codes, the
            parts do not match the codes one to one, or, with no question,
            Search could not read the years the client sent
            (`time_text_not_parsed`).
    """
    if not isinstance(body, Mapping):
        raise client_error(CONTRACT_VIOLATION, "The Search response is not an object")
    diagnostics = body.get("diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, Mapping) else {}
    warnings = parse_notices(diagnostics.get("warnings"))
    kind = body.get("kind")
    if kind in (_strict.DECLINED_ANSWER_KIND, _strict.CATALOGUE_ANSWER_KIND):
        reason = body.get("reason") if kind == _strict.DECLINED_ANSWER_KIND else None
        reason = reason if isinstance(reason, str) else None
        return AsyncAnswer(
            kind=kind,
            status=kind,
            sentence=None,
            question=question,
            reason=reason,
            warnings=warnings,
            trace_id=trace_id,
            raw=body,
            _source=source,
            _json=_saved(question, body, trace_id, None),
        )
    if kind is None:
        raise client_error(CONTRACT_VIOLATION, "The Search response names no kind")
    if kind != _strict.RESOLUTION_KIND:
        raise client_error(
            CONTRACT_VIOLATION,
            f"Search answered with kind {kind!r}, which this client does not know; "
            "upgrade development-finance",
        )
    status = body.get("status")
    sentence = body.get("rendered_sentence")
    parts = parse_parts(body)
    if codes is not None:
        # Only a search by codes, which asks no question, sends years as text.
        check_reply(parts, warnings, codes, years=question is None)
    sentence = (
        sentence
        if isinstance(sentence, str) and sentence
        else " ".join(part.sentence for part in parts if part.sentence)
    )
    # Search can stop at its time limit on one part without setting the flag.
    timed_out = diagnostics.get("timed_out") is True or any(
        isinstance(part, NoDataPart) and part.reason == "timed_out" for part in parts
    )
    gaps = tuple(
        gap
        for index, part in enumerate(parts)
        if (
            gap := _gap(index, part)
            or code_gap(
                index, part, codes[index] if codes is not None else asked_code(part)
            )
        )
        is not None
    )
    readings = _readings(parts, _display.answered(parts, gaps))
    return AsyncAnswer(
        kind=kind,
        status=status if isinstance(status, str) else _status(parts),
        sentence=sentence,
        parts=parts,
        specs=tuple(reading.spec for reading in readings),
        datasets=tuple(reading.spec.spec_id for reading in readings),
        complete=not gaps,
        gaps=gaps,
        question=question,
        warnings=warnings,
        timed_out=timed_out,
        trace_id=trace_id,
        raw=body,
        _source=source,
        _readings=readings,
        _codes=tuple(codes) if codes is not None else None,
        _json=_saved(question, body, trace_id, codes),
    )


def _saved(
    question: str | None,
    body: Mapping[str, Any],
    trace_id: str | None,
    codes: Sequence[str | None] | None,
) -> str:
    """The answer as `to_json` writes it."""
    return json.dumps(answer_json(question, body, trace_id, codes), ensure_ascii=False)


def _carried(codes: Sequence[str | None]) -> tuple[str | None, ...] | None:
    """The codes a new answer is checked against, or None when no part has one,
    so the new answer reads as one to a question in words."""
    return None if all(code is None for code in codes) else tuple(codes)


def _status(parts: Sequence[Part]) -> str:
    statuses = {part.status for part in parts}
    return statuses.pop() if len(statuses) == 1 else "mixed"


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


def _readings(parts: Sequence[Part], answered: frozenset[int]) -> tuple[Reading, ...]:
    """One reading per distinct spec of the answered parts, in query order.

    Parts folded onto one spec share its reading, which names each of them that
    has variable text; a part without any names nothing.
    """
    grouped: dict[Spec, list[DefinitePart]] = {}
    for index, part in enumerate(parts):
        if isinstance(part, DefinitePart) and index in answered:
            grouped.setdefault(part.spec, []).append(part)
    return tuple(
        Reading(
            tuple(part.variable_text for part in folded if part.variable_text),
            spec,
            spec.sentence,
            tuple(folded),
        )
        for spec, folded in grouped.items()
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
    if not named:
        named = [
            gap.part_index
            for gap in gaps
            if any(key in option.mentions for option in _options(gap))
        ]
    if len(named) == 1:
        return named[0]
    if not named:
        waiting = [(gap, _names_of(gap)) for gap in _display.waiting(gaps)]
        raise _unmatched(
            f"No part is named {cited(key)}",
            nearest(key, [name for _, names in waiting for name in names], _label_fold),
            "name a part by its index or its words",
            ", ".join(
                f"{gap.part_index} = {' / '.join(names)}" for gap, names in waiting
            ),
        )
    raise client_error(
        CHOICE_INVALID, f"{len(named)} parts are named {key!r}; use an index."
    )


def _pick(gap: Gap, key: int | str, *, mention: int | str | None) -> Candidate | Option:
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
    # A part named by a word its options settle offers only those options' labels.
    scope = mention if isinstance(mention, str) and mention in _mentions(gap) else None
    asked = shown_text(key)
    found = [
        choice
        for choice in choices
        if asked
        and (
            (choice.label is not None and shown_text(choice.label) == asked)
            or shown_text(option_line(choice)) == asked
        )
        and (
            scope is None or not isinstance(choice, Option) or scope in choice.mentions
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


def _source_row(index: int, rows: Sequence[PartSource], key: int | str) -> PartSource:
    """The row `key` names among a part's source rows: by index, else by `key`,
    else by exact `label`."""
    if isinstance(key, int):
        if 0 <= key < len(rows):
            return rows[key]
        raise client_error(
            CHOICE_INVALID,
            f"Source {key} is out of range; part {index} lists {len(rows)}: "
            f"{_source_list(rows)}.",
        )
    # The raw key and label, so a row whose key or label is not a string matches
    # no caller's key.
    for member in ("key", "label"):
        found = [row for row in rows if row.raw.get(member) == key]
        if len(found) == 1:
            return found[0]
        if found:
            raise client_error(
                CHOICE_INVALID,
                f"{len(found)} sources of part {index} have the {member} {cited(key)}; "
                f"name one by its key:\n  {_source_list(found, rows)}",
            )
    names = [name for row in rows for name in (row.key, row.label) if name]
    raise _unmatched(
        f"Part {index} lists no source {cited(key)}",
        nearest(key, names, _label_fold),
        "name it by its key or label",
        _source_list(rows),
    )


def _source_list(
    rows: Sequence[PartSource], every: Sequence[PartSource] | None = None
) -> str:
    """Source rows as a refusal lists them, each by its index among `every`
    (the rows themselves by default), its key and its label, as
    `0 = provenance/OECDDAC2A "OECD DAC2a" (current)`."""
    listed = rows if every is None else every
    at = {id(row): index for index, row in enumerate(listed)}
    return ", ".join(
        f"{at[id(row)]} = {row.key}"
        + (f" {cited(row.label)}" if row.label else "")
        + (" (current)" if row.current else "")
        for row in rows
    )


def _names_of(gap: Gap) -> list[str]:
    """The words that name a gap's part: its variable text, then the words its
    options settle."""
    text = gap.part.variable_text
    words = ([text] if text else []) + [
        mention for option in _options(gap) for mention in option.mentions
    ]
    return list(dict.fromkeys(words))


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


def _options(gap: Gap) -> list[Option]:
    """A gap's options of place or source, without its candidates."""
    return [option for option in gap.options if isinstance(option, Option)]


def _mentions(gap: Gap) -> set[str]:
    return {mention for option in _options(gap) for mention in option.mentions}


def _entry(
    part: Part, chosen: Candidate | Option | None, *, answered: bool
) -> dict[str, Any]:
    """The `dataset_resubmit` entry for one part, settled by `chosen` when given.

    A chosen candidate posts its ready entry, as `_picked_entry` gives it. A part
    the choice leaves posts its `entry` unchanged, the entry Search built
    to reproduce it, with its origin, what was asked and its window; a part
    without one posts the entry built from the part. Only an answered part posts
    its reading's identity. A definite part with a gap from its series code
    posts its `entry` too: the client carries the code, so the new answer checks
    the reading against it again.
    """
    if isinstance(chosen, Candidate):
        return _picked_entry(part, chosen)
    if chosen is not None:
        return {"entry_kind": "parsed", "part": _option_part(chosen)}
    built = part.raw.get("entry")
    if isinstance(built, Mapping):
        return dict(built)
    if answered and isinstance(part, DefinitePart):
        return _identity_entry(part, part.raw["spec"])
    if isinstance(part, CandidatesPart):
        return _candidates_entry(part)
    return _restated_entry(part)


def _picked_entry(part: Part, chosen: Candidate) -> dict[str, Any]:
    """The entry that picks `chosen`: the ready entry the part's `reading_entries`
    holds under its spec id, unchanged, else its identity built from the part.

    The ready entry carries what the question asked of the reading, its
    exclusions and its window, which an identity built here would lose.
    """
    by_spec = part.raw.get("reading_entries")
    ready = by_spec.get(chosen.spec.spec_id) if isinstance(by_spec, Mapping) else None
    if isinstance(ready, Mapping):
        return dict(ready)
    return _identity_entry(part, chosen.raw)


def _restated_entry(part: Part) -> dict[str, Any]:
    """A part with no reading, resolved again from its restatement when it has one.

    A placeholder loses the server's message and the part's choices, so it
    serves only a part Search gave no restatement.
    """
    restatement = part.raw.get("restatement")
    if isinstance(restatement, Mapping):
        return {"entry_kind": "parsed", "part": restatement}
    match part:
        case NoDataPart(reason):
            return _echo(
                part, entry_kind="placeholder", status="no_data", reason=reason
            )
        case UnsupportedPart(reason):
            return _echo(
                part, entry_kind="placeholder", status="unsupported", code=reason
            )
        case DefinitePart():
            raise client_error(
                CHOICE_INVALID,
                f"Part {part.variable_text!r} has a gap and no restatement to post "
                "back; search again.",
            )
    raise client_error(
        CHOICE_INVALID,
        f"Part {part.variable_text!r} has status {part.status!r}, which this client "
        "cannot post back; upgrade development-finance.",
    )


def _echo(part: Part, **members: Any) -> dict[str, Any]:
    """An entry with the members every non-parsed entry echoes from its part:
    `variable_text`, `separate` when true, and `operations` in their read forms
    when any item reads."""
    if not part.variable_text:
        raise client_error(
            CHOICE_INVALID,
            "A part without variable text cannot be posted back; search again.",
        )
    entry: dict[str, Any] = {**members, "variable_text": part.variable_text}
    if part.separate:
        entry["separate"] = True
    if operations := read_items(part.raw.get("operations"), read_requested_operation):
        entry["operations"] = operations
    return entry


def _identity(part: Part, spec: Mapping[str, Any]) -> dict[str, Any]:
    """A reading of `part` as Search takes it back: the spec's identity, its
    entity groups when it has any, and the reading's assumptions when the part
    carries them."""
    item: dict[str, Any] = {"identity": spec["definition"]["identity"]}
    groups = spec["resolved"].get("entity_groups")
    if isinstance(groups, Mapping) and groups:
        item["entity_groups"] = groups
    if (assumptions := _reading_assumptions(part, spec)) is not None:
        item["assumptions"] = assumptions
    return item


def _reading_assumptions(part: Part, spec: Mapping[str, Any]) -> list[Any] | None:
    """The assumptions one reading of `part` echoes, or None when the part holds
    no list for it. The list is a candidates part's `reading_assumptions` entry
    under the spec's id, or any other part's `assumptions`, each item in its read
    form and an item that does not read left out, so a list with none read
    echoes `[]`."""
    if isinstance(part, CandidatesPart):
        by_spec = part.raw.get("reading_assumptions")
        listed = by_spec.get(spec["spec_id"]) if isinstance(by_spec, Mapping) else None
    else:
        listed = part.raw.get("assumptions")
    return read_items(listed, read_assumption) if isinstance(listed, list) else None


def _identity_entry(part: Part, spec: Mapping[str, Any]) -> dict[str, Any]:
    return _echo(part, entry_kind="identity", **_identity(part, spec))


def _candidates_entry(part: CandidatesPart) -> dict[str, Any]:
    """The part's candidate set posted back, its `ordering` and `truncated` as
    the server sent them, each left out when the set lacks it."""
    candidate_set = part.raw["candidates"]
    echoed = {
        name: candidate_set[name]
        for name in ("ordering", "truncated")
        if name in candidate_set
    }
    return _echo(
        part,
        entry_kind="candidates",
        **echoed,
        candidates=[_identity(part, candidate.raw) for candidate in part.candidates],
    )


def _option_part(option: Option) -> Mapping[str, Any]:
    parts = option.data_query.get("parts")
    if not isinstance(parts, list) or len(parts) != 1:
        raise client_error(
            CONTRACT_VIOLATION,
            f"The option {option.label!r} does not carry a one-part parsed input",
        )
    return parts[0]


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
