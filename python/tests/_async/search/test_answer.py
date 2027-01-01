"""Tests for search and answers: gaps, choices, sources, the incomplete-answer
error and fetch.

Bodies come from `tests/data-v2/`, some with members the contract allows added.
`scripts/gen_sync.py` derives `tests/_sync/search/test_answer.py` from this file,
so the sync answer passes the same tests.
"""

import copy
import json
import types
import warnings
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    DeclinedError,
    IncompleteAnswerError,
    InvalidRequestError,
    SearchWarning,
    message_of,
)
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import Assumption, CandidatesPart, RequestedOperation
from dfo._datasets.bundle import load as load_saved
from dfo._http.transport import AsyncTransport, Session
from dfo._search.answer import AsyncAnswer
from dfo._search.search import search
from tests._data import DATA
from tests._fetch_support import BASE
from tests._versions import VersionServer

pytestmark = pytest.mark.anyio

RESOLVE = f"{BASE}/search/resolve"
TWO_PARTS = "Germany's ODA and GNI from 2015 to 2022"
CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"]
# The `x-dfo-trace-id` header every Search response here carries.
TRACE = "7f3c0a5be2d94e1c8a6f0b2d4e6a8c10"


def load(name: str) -> dict[str, Any]:
    return json.loads((DATA.parent / "data-v2" / name).read_text())


class Server:
    """Serves queued Search answers, and any dataset version, and records the
    JSON each search posted."""

    def __init__(self, *bodies: object) -> None:
        self.bodies = list(bodies)
        self.posted: list[Any] = []
        self.read_timeouts: list[float | None] = []
        self.versions = VersionServer()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if str(request.url) != RESOLVE:
            return self.versions(request)
        self.posted.append(json.loads(request.content))
        self.read_timeouts.append(request.extensions["timeout"]["read"])
        return httpx2.Response(
            200, json=self.bodies.pop(0), headers={"x-dfo-trace-id": TRACE}
        )

    def fetched(self) -> list[str]:
        """The datasets whose versions were asked for, in order."""
        return [
            request.url.path.split("/")[3]
            for request in self.versions.requests
            if request.url.path.endswith("/versions")
        ]


def transport(server: Server, *, timeout: float | None = None) -> AsyncTransport:
    return AsyncTransport(
        base_url=BASE,
        api_key=False,
        timeout=timeout,
        http_transport=httpx2.MockTransport(server),
    )


async def ask(question: str, *bodies: object) -> tuple[AsyncAnswer, Server]:
    server = Server(*bodies)
    client = transport(server)
    return await search(lambda: Session(client), question), server


def dataset_of(body: Mapping[str, Any], part: int = 0) -> str:
    return body["parts"][part]["dataset"]["id"]


async def test_search_posts_the_question_and_reads_the_answer() -> None:
    wire = load("search-two-parts-candidates.json")
    answer, server = await ask(TWO_PARTS, wire)
    assert server.posted == [{"question": TWO_PARTS}]
    assert (answer.kind, answer.status, answer.question) == (
        "resolution",
        "mixed",
        TWO_PARTS,
    )
    assert not answer.complete
    assert answer.trace_id == TRACE
    (gap,) = answer.gaps
    assert (gap.part_index, gap.kind) == (1, "choice")
    assert isinstance(gap.part, CandidatesPart)
    assert gap.options == gap.part.candidates


@pytest.mark.parametrize(
    ("client_timeout", "timeout", "read"),
    [
        (None, None, None),
        (None, 90.0, 90.0),
        (None, CLIENT_TIMEOUT, 60.0),
        (100.0, CLIENT_TIMEOUT, 100.0),
        (100.0, 20.0, 20.0),
        (100.0, None, None),
    ],
    ids=["none", "call", "search-default", "client", "call-over-client", "unbounded"],
)
async def test_a_search_attempt_reads_until_the_search_deadline(
    client_timeout: float | None, timeout: CallTimeout, read: float | None
) -> None:
    server = Server(load("search-1.json"))
    client = transport(server, timeout=client_timeout)
    await search(lambda: Session(client), "ODA", timeout=timeout)
    (seen,) = server.read_timeouts
    if read is None:
        assert seen is None
    else:
        # The time left on the deadline, so short of `read` by the attempt's start-up.
        assert seen is not None
        assert read - 1.0 < seen <= read


async def test_a_dataset_several_parts_read_is_listed_once() -> None:
    wire = load("probe-resubmit-candidate-chosen.json")
    wire["parts"].append({**wire["parts"][0], "index": 2, "question": "aid"})
    answer, _ = await ask(TWO_PARTS, wire)
    assert answer.datasets == (dataset_of(wire), dataset_of(wire, 1))


async def test_a_part_that_timed_out_marks_the_answer_and_its_json_timed_out() -> None:
    wire = load("search-4.json")
    assert not (await ask("debt", wire))[0].timed_out
    wire["parts"][1]["refusal"].update(code="timed_out", action="retry")
    answer, _ = await ask("debt", wire)
    assert answer.timed_out
    client = AsyncClient._over(answer._source())
    assert AsyncAnswer.from_json(answer.to_json(), client=client).timed_out


@pytest.mark.off_contract(
    "a part status from a later version", paths=("POST /v2/search/resolve",)
)
async def test_unknown_and_unsupported_parts_are_gaps() -> None:
    wire = load("search-4.json")
    wire["parts"][0]["status"] = "partly_definite"
    wire["parts"][1]["status"] = "unsupported"
    wire["parts"][1]["refusal"]["detail"] = "No per-capita."
    answer, _ = await ask("debt", wire)
    assert [(gap.kind, gap.message) for gap in answer.gaps] == [
        (
            "unknown",
            "Search answered this part with status 'partly_definite', which this "
            "client does not know; upgrade development-finance.",
        ),
        ("unsupported", "No per-capita."),
    ]
    assert answer.datasets == ()


@pytest.mark.off_contract("an answer without parts", paths=("POST /v2/search/resolve",))
async def test_an_answer_the_client_cannot_read_carries_its_trace_id() -> None:
    with pytest.raises(ContractError) as caught:
        await ask("ODA", {**load("search-1.json"), "parts": []})
    assert (caught.value.code, caught.value.trace_id) == ("contract_violation", TRACE)


@pytest.mark.parametrize("stop", ["", "."], ids=["printed", "with full stop"])
async def test_a_candidate_matches_by_its_printed_line(stop: str) -> None:
    wire = load("search-2.json")
    reply = load("search-1.json")
    del reply["parts"][0]["alternatives"]
    answer, server = await ask("GNI of Germany", wire, reply)
    line = next(
        text.removeprefix("    [1] ")
        for text in repr(answer).splitlines()
        if text.startswith("    [1] ")
    )
    await answer.choose(line + stop)
    chosen = wire["parts"][0]["candidates"][1]["dataset"]["id"]
    assert server.posted[1] == {"base": chosen}


def offering(wire: dict[str, Any], part: int, *labels: str) -> dict[str, Any]:
    """`wire` with no-data part `part` offering one question to ask per label."""
    wire["parts"][part]["refusal"]["alternatives"] = [
        {"relation": "edit", "label": label, "ask": {"question": f"{label} {index}"}}
        for index, label in enumerate(labels)
    ]
    return wire


def one_place(*labels: str) -> dict[str, Any]:
    wire = load("probe-resubmit-unit-rate-gap.json")
    return offering(wire, 0, *(labels or ("Congo [DRC]", "Congo [Republic]")))


def two_places() -> dict[str, Any]:
    wire = load("probe-resubmit-placeholders.json")
    for part in (0, 1):
        offering(wire, part, "Congo [DRC]", "Congo [Republic]")
    return wire


@pytest.mark.parametrize("key", ["Congo [DRC].", "Congo [DRC]"], ids=["raw", "printed"])
async def test_a_label_matches_as_search_gives_it_and_as_the_answer_prints_it(
    key: str,
) -> None:
    wire = one_place("Congo [DRC].", "Congo [Republic]")
    answer, server = await ask("ODA to Congo", wire, load("probe-option-posted.json"))
    assert "    [0] Congo [DRC]\n" in repr(answer)
    await answer.choose(key)
    assert server.posted[1] == {"question": "Congo [DRC]. 0"}


@pytest.mark.parametrize(
    ("body", "call"),
    [
        (lambda: load("search-1.json"), (0, None)),
        (two_places, (0, None)),
        (lambda: load("probe-resubmit-unit-rate-gap.json"), (0, None)),
        (lambda: load("search-2.json"), (3, None)),
        (lambda: load("search-2.json"), (True, None)),
        (lambda: load("search-2.json"), ("nope", "GNI")),
        (lambda: load("search-4.json"), (0, 0)),
        (lambda: load("search-4.json"), (0, "tea")),
        (lambda: load("search-4.json"), (0, 5)),
        (two_places, (0, True)),
        (lambda: one_place("Congo [DRC]", "Congo [DRC]"), ("Congo [DRC]", 0)),
        (lambda: load("search-2.json"), (None, 0)),
        (lambda: load("search-2.json"), (None, None)),
    ],
    ids=[
        "no-gap",
        "several-gaps-unnamed",
        "no-choice-offered",
        "option-out-of-range",
        "candidate-key-a-boolean",
        "no-such-label",
        "part-has-a-reading",
        "no-such-part-name",
        "part-out-of-range",
        "part-key-a-boolean",
        "options-share-a-label",
        "option-key-none",
        "option-key-none-unnamed-part",
    ],
)
async def test_a_choice_that_cannot_be_made_raises_invalid_request(
    body: Callable[[], dict[str, Any]], call: tuple[Any, Any]
) -> None:
    answer, server = await ask("q", body())
    option, part = call
    with pytest.raises(InvalidRequestError) as caught:
        await answer.choose(option, part=part)
    assert caught.value.code == "choice_invalid"
    # A choice the caller cannot make describes the caller's input.
    assert caught.value.trace_id is None
    assert len(server.posted) == 1


@pytest.mark.parametrize(
    ("body", "call", "message"),
    [
        (
            one_place,
            ("congo [drc]", None),
            'Part 0 has no option labelled "congo [drc]"; did you mean "Congo [DRC]"?'
            "\n  0 = Congo [DRC], 1 = Congo [Republic]",
        ),
        (
            one_place,
            ("Kinshasa", None),
            'Part 0 has no option labelled "Kinshasa"; name it by index or label:'
            "\n  0 = Congo [DRC], 1 = Congo [Republic]",
        ),
        (
            one_place,
            (5, None),
            "Option 5 is out of range; part 0 offers 2: 0 = Congo [DRC], "
            "1 = Congo [Republic].",
        ),
        (
            two_places,
            (0, "ODA disbursement"),
            'No part is named "ODA disbursement"; did you mean "ODA disbursements"?'
            "\n  0 = GDP, 1 = ODA disbursements",
        ),
        (
            two_places,
            (0, "Kinshasa"),
            'No part is named "Kinshasa"; name a part by its index or its words:'
            "\n  0 = GDP, 1 = ODA disbursements",
        ),
        (
            two_places,
            (0, None),
            "2 parts of this answer await a choice; name the part: "
            "answer.choose(option, part=part).",
        ),
    ],
    ids=[
        "label-in-lower-case",
        "label-like-none",
        "option-out-of-range",
        "part-words-one-short",
        "part-words-like-none",
        "several-waiting-parts",
    ],
)
async def test_a_key_that_names_nothing_lists_the_choices_and_the_nearest(
    body: Callable[[], dict[str, Any]], call: tuple[Any, Any], message: str
) -> None:
    answer, _ = await ask("q", body())
    option, part = call
    with pytest.raises(InvalidRequestError) as caught:
        await answer.choose(option, part=part)
    assert message_of(caught.value) == message


CRS = "provenance/OECDCreditorReportingSystem"
CRS_LABEL = "OECD Creditor Reporting System (CRS)"


def sourced(*parts: int, name: str = "probe-resubmit-candidate-chosen.json") -> Any:
    """An answer whose `parts` each list the source they read, one to follow and
    one that cannot answer."""
    wire = load(name)
    for index in parts:
        part = wire["parts"][index]
        reads = {"relation": "scope", "axis": "source", "available": True}
        part["alternatives"] = [
            {
                **reads,
                "label": CRS_LABEL,
                "node": CRS,
                "active": False,
                "edit": {"base": part["dataset"]["id"], "set": {"facets": {}}},
            },
            {
                **reads,
                "label": "OECD DAC1",
                "node": "provenance/OECDDAC1",
                "available": False,
                "active": False,
                "reason": "role_not_published",
            },
            {
                **reads,
                "label": "OECD DAC2a",
                "node": "provenance/OECDDAC2A",
                "active": True,
            },
        ]
    return wire


async def test_a_source_names_the_other_measure_it_shows() -> None:
    wire = sourced(0)
    wire["parts"][0]["alternatives"][0]["about"] = "commitments"
    answer, _ = await ask("q", wire)
    assert [(r.measure_label, r.measure_differs) for r in answer.parts[0].sources] == [
        ("commitments", True),
        (None, False),
        (None, False),
    ]


@pytest.mark.parametrize(
    ("parts", "lines"),
    [
        ((), []),
        ((1,), [f'  Other sources: {CRS_LABEL} · answer.follow("{CRS}")']),
        (
            (0, 1),
            [
                f'  Other sources for "{words}": {CRS_LABEL}'
                f' · answer.follow("{CRS}", part="{words}")'
                for words in (
                    "official development assistance",
                    "gross national income",
                )
            ],
        ),
    ],
    ids=["none", "one part", "two parts"],
)
async def test_the_printed_answer_lists_the_sources_to_follow(
    parts: tuple[int, ...], lines: list[str]
) -> None:
    answer, _ = await ask("q", sourced(*parts))
    printed = str(answer).splitlines()
    assert [line for line in printed if "Other sources" in line] == lines


@pytest.mark.parametrize("source", [0, CRS, CRS_LABEL], ids=["index", "key", "label"])
async def test_follow_reads_another_source_in_the_part_that_lists_it(
    source: int | str,
) -> None:
    wire = sourced(1)
    for alternative in wire["parts"][1]["alternatives"]:
        alternative.pop("edit", None)
    other = load("search-1.json")
    dataset = {"id": dataset_of(other), "href": f"/v2/datasets/{dataset_of(other)}"}
    wire["parts"][1]["alternatives"][0]["dataset"] = dataset
    answer, server = await ask(TWO_PARTS, wire, other)
    assert [
        (r.key, r.status, r.current, r.reason) for r in answer.parts[1].sources
    ] == [
        (CRS, "offered", False, None),
        ("provenance/OECDDAC1", "greyed", False, "role_not_published"),
        ("provenance/OECDDAC2A", "offered", True, None),
    ]
    followed = await answer.follow(source)
    assert server.posted[1] == {"base": dataset["id"]}
    assert followed.datasets == (dataset_of(wire), dataset["id"])
    assert followed.question == TWO_PARTS


@pytest.mark.parametrize(
    ("body", "call", "message"),
    [
        (lambda: sourced(0), (2, None), "reads already"),
        (lambda: sourced(0), ("provenance/OECDDAC2A", 0), "reads already"),
        (lambda: sourced(0), (1, None), "role_not_published"),
        (lambda: sourced(0), (5, None), "out of range; part 0 lists 3"),
        (lambda: sourced(0), (-1, None), "out of range"),
        (
            lambda: sourced(0),
            ("provenance/Nope", None),
            f"0 = {CRS}, 1 = provenance/OECDDAC1, 2 = provenance/OECDDAC2A",
        ),
        (lambda: sourced(0), (True, None), "not an index, a key or an Alternative"),
        (lambda: sourced(0), (None, None), "not an index, a key or an Alternative"),
        (lambda: sourced(0), (0, True), "not an index or a key"),
        (lambda: sourced(0), (0, 1), "Part 1 lists no sources"),
        (lambda: sourced(0, 1), (0, None), "2 parts of this answer have another"),
        (sourced, (0, None), "No part of this answer has another"),
        (
            lambda: sourced(0, 1),
            (0, "gross national incom"),
            'did you mean "gross national income"?\n  0 = ',
        ),
    ],
    ids=[
        "current-row",
        "current-row-by-key",
        "greyed-row",
        "row-out-of-range",
        "row-negative",
        "no-such-key",
        "row-key-a-boolean",
        "row-key-none",
        "part-key-a-boolean",
        "part-lists-no-sources",
        "several-parts-list-sources",
        "no-part-lists-sources",
        "part-words-one-short",
    ],
)
async def test_a_source_that_cannot_be_followed_raises_invalid_request(
    body: Callable[[], dict[str, Any]], call: tuple[Any, Any], message: str
) -> None:
    answer, server = await ask("q", body())
    source, part = call
    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow(source, part=part)
    assert caught.value.code == "choice_invalid"
    assert message in str(caught.value)
    assert caught.value.trace_id is None
    assert len(server.posted) == 1


async def test_fetch_reads_the_transport_when_it_runs() -> None:
    first, second = Server(load("search-1.json")), Server()
    clients = [transport(first)]
    answer = await search(lambda: Session(clients[-1]), "ODA")
    clients.append(transport(second))
    with pytest.warns(SearchWarning):
        await answer.fetch()
    assert first.versions.requests == []
    assert second.fetched() == list(answer.datasets)


async def test_fetch_of_an_incomplete_answer_raises_before_any_build() -> None:
    answer, server = await ask(TWO_PARTS, load("search-two-parts-candidates.json"))
    with pytest.raises(IncompleteAnswerError) as caught:
        await answer.fetch()
    lines = repr(answer).splitlines()
    assert str(caught.value).splitlines() == [
        "Search answered 1 of 2 parts of your question.",
        *lines[1:],
        f"[answer_incomplete trace={TRACE}]",
    ]
    assert caught.value.answer is answer
    assert caught.value.gaps == answer.gaps
    assert caught.value.code == "answer_incomplete"
    assert server.fetched() == []


async def test_a_partial_fetch_builds_the_answered_parts_and_names_the_gaps() -> None:
    wire = load("search-4.json")
    answer, server = await ask("debt", wire)
    data = await answer.fetch(partial=True)
    assert server.fetched() == [dataset_of(wire)]
    assert not data.complete
    assert data.missing == answer.gaps

    nothing, server = await ask("tea", load("search-2.json"))
    with pytest.raises(IncompleteAnswerError):
        await nothing.fetch(partial=True)
    assert server.fetched() == []


def client_references(value: object) -> list[str]:
    """The transports and functions reachable through `value`'s members and the
    closures of its functions."""
    found: list[str] = []
    seen: set[int] = set()
    pending = [value]
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, AsyncTransport | httpx2.AsyncClient):
            found.append(type(item).__name__)
        elif isinstance(item, types.FunctionType):
            found.append("function")
            pending.extend(cell.cell_contents for cell in item.__closure__ or ())
        elif isinstance(item, Mapping):
            pending.extend(item.values())
        elif isinstance(item, tuple | list):
            pending.extend(item)
        elif hasattr(type(item), "__dataclass_fields__"):
            pending.extend(
                getattr(item, name) for name in type(item).__dataclass_fields__
            )
    return found


async def test_a_partial_fetch_holds_no_client_in_its_dataset() -> None:
    answer, _ = await ask(TWO_PARTS, load("search-two-parts-candidates.json"))
    # The answer itself reaches its transport, so the walk can find one.
    assert "AsyncTransport" in client_references(answer)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        data = await answer.fetch(partial=True)
    assert data.missing == answer.gaps
    assert client_references(data) == []


@pytest.mark.parametrize(
    "body", ["search-two-parts-candidates.json", "search-declined.json"]
)
async def test_a_malformed_conversion_raises_before_the_answers_own_refusal(
    body: str,
) -> None:
    answer, server = await ask("ODA", load(body))
    with warnings.catch_warnings():
        warnings.simplefilter("error", SearchWarning)
        with pytest.raises(InvalidRequestError) as caught:
            await answer.fetch(currency="eur")
    assert caught.value.code == "invalid_argument"
    assert server.versions.requests == []


@pytest.mark.parametrize("body", ["search-declined.json", "search-catalogue.json"])
async def test_fetch_of_a_declined_or_catalogue_answer_raises_declined(
    body: str,
) -> None:
    answer, server = await ask("q", load(body))
    with pytest.raises(DeclinedError) as caught:
        await answer.fetch()
    assert caught.value.detail == load(body)["refusal"]["code"]
    assert caught.value.code == "answer_declined"
    # The message ends with its next line, so the code and trace go below it.
    assert str(caught.value) == f"{answer!r}\n[answer_declined trace={TRACE}]"
    assert answer.sentence is None
    assert server.fetched() == []


async def test_differences_from_the_question_arrive_as_one_search_warning() -> None:
    answer, server = await ask(
        "top 5 donors to Ethiopia in 2022", load("search-top5.json")
    )
    with pytest.warns(SearchWarning) as caught:
        await answer.fetch()
    assert len(caught) == 1
    assert str(caught[0].message).splitlines() == [
        "Search's reading differs from your question:",
        '  Not done: rank ("top 5 donors")',
        "  You asked for a ranking. This shows the amounts behind it, because "
        "Search does not compute rankings.",
        "  Note: No aid type was named, so the answer covers official development "
        "assistance.",
        "  Note: no provider was named; the answer was resolved across every "
        "provider with data.",
    ]
    with pytest.raises(SearchWarning):
        await answer.fetch(strict=True)
    # A strict that is not a bool is refused before the warning reads it.
    with pytest.raises(InvalidRequestError) as refused:
        await answer.fetch(strict="no")  # ty: ignore[invalid-argument-type]
    assert refused.value.code == "invalid_argument"
    assert len(server.fetched()) == 1


@pytest.mark.parametrize(
    ("departure", "line"),
    [
        (
            {"code": "year_unavailable", "asked": "2015 to 2030", "served": "to 2025"},
            '  Differs: asked for "2015 to 2030", shows "to 2025" (year_unavailable)',
        ),
        (
            {"code": "measure_not_applied", "asked": "bilateral"},
            '  Differs: asked for "bilateral" (measure_not_applied)',
        ),
        (
            {"code": "stated_choice_not_applied", "asked": {"id": "source:a"}},
            "  Differs: stated_choice_not_applied",
        ),
    ],
)
async def test_a_departure_without_a_sentence_shows_what_it_names(
    departure: dict[str, Any], line: str
) -> None:
    wire = load("search-1.json")
    wire["parts"][0] |= {"departures": [departure], "steps": [], "warnings": []}
    wire.pop("warnings", None)
    answer, _ = await ask("q", wire)

    # Search's sentence cannot word it, so the answer shows it too.
    assert repr(answer).splitlines()[1:] == [line, "  Fetch: answer.fetch()"]
    with pytest.raises(SearchWarning) as caught:
        await answer.fetch(strict=True)
    assert str(caught.value).splitlines()[1] == line


async def test_a_dataset_keeps_what_its_parts_state_of_the_question(
    tmp_path: Path,
) -> None:
    """The parts fetched, each fact once, and nothing of a part left out."""
    ranked = load("search-top5.json")["parts"][0]
    ranked["assumptions"] = [
        {"code": "declared_default", "about": "how:x", "detail": "grants"},
        {
            "code": "expanded_to_children",
            "value": [{"id": "Purpose/110", "label": "Education"}],
        },
    ]
    second = copy.deepcopy(ranked)
    second["dataset"]["id"] = second["dataset"]["id"][:-1] + "0"
    second["steps"] = [{"verb": "forecast", "phrase": "by 2050", "period": 2050}]
    left_out = load("search-two-parts-candidates.json")["parts"][1]
    left_out["steps"] = [{"verb": "explain", "phrase": "why"}]
    left_out["assumptions"] = [{"code": "open_role", "detail": "unread"}]
    left_out["departures"] = [{"code": "closest_match", "detail": "unread"}]
    wire = load("search-top5.json")
    wire["parts"] = [ranked, {**second, "index": 1}, {**left_out, "index": 2}]
    wire["status"] = "mixed"

    answer, _ = await ask("top 5 donors", wire)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        data = await answer.fetch(partial=True)

    assert data.requested_operations == (
        RequestedOperation("rank", "top 5 donors", "origin"),
        RequestedOperation("forecast", "by 2050", target_year=2050),
    )
    (departure,) = data.departures
    assert (departure.code, departure.asked) == (
        "operation_not_applied",
        "top 5 donors",
    )
    assert data.assumptions == (
        Assumption("declared_default", "how:x", "grants"),
        Assumption("expanded_to_children", "", "", ("Purpose/110",)),
    )
    data.save(tmp_path / "saved.parquet")
    saved = load_saved(tmp_path / "saved.parquet")
    assert saved.requested_operations == data.requested_operations
    assert saved.departures == data.departures
    assert saved.assumptions == data.assumptions


async def test_an_answer_holds_no_data_methods() -> None:
    answer, _ = await ask("ODA", load("search-1.json"))
    with pytest.raises(AttributeError, match="holds readings, not data"):
        answer.to_pandas()  # ty: ignore[unresolved-attribute]
    assert not hasattr(answer, "__arrow_c_stream__")
    assert not hasattr(answer, "anything_else")


@pytest.mark.parametrize(
    ("question", "keywords"),
    [
        ("debt service of Kenya", {"codes": CODES}),
        ("debt service of Kenya", {"window": (2015, 2020)}),
        (None, {"entities": {"place": ["country/KEN"]}}),
        (None, {}),
        (None, {"codes": "DT.TDS.MLAT.CD"}),
    ],
    ids=[
        "question-and-codes",
        "question-and-window",
        "no-codes",
        "nothing",
        "one-string",
    ],
)
async def test_a_search_that_mixes_or_lacks_its_inputs_is_refused_before_any_request(
    question: str | None, keywords: dict[str, Any]
) -> None:
    server = Server()
    client = transport(server)
    with pytest.raises(InvalidRequestError) as refused:
        await search(lambda: Session(client), question, **keywords)
    assert refused.value.code == "invalid_argument"
    assert server.posted == []


async def test_codes_passed_as_the_question_are_refused_with_the_keyword() -> None:
    server = Server()
    client = transport(server)
    codes: Any = ["DT.TDS.MLAT.CD"]
    with pytest.raises(InvalidRequestError) as refused:
        await search(lambda: Session(client), codes)
    assert "search(codes=[...])" in str(refused.value)


async def test_codes_passed_as_the_question_beside_a_keyword_get_the_codes_hint() -> (
    None
):
    server = Server()
    client = transport(server)
    codes: Any = ["DT.TDS.MLAT.CD"]
    with pytest.raises(InvalidRequestError) as refused:
        await search(
            lambda: Session(client), codes, entities={"place": ["country/KEN"]}
        )
    assert "search(codes=[...])" in str(refused.value)
    assert "not both" not in str(refused.value)


async def test_an_answer_with_a_part_short_of_the_codes_violates_the_contract() -> None:
    wire = load("search-codes.json")
    wire["parts"].pop()
    client = transport(Server(wire))
    with pytest.raises(ContractError) as violated:
        await search(lambda: Session(client), codes=CODES)
    assert violated.value.code == "contract_violation"
