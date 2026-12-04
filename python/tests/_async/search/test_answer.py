"""Tests for search and answers: gaps, choices, the incomplete-answer error and fetch.

Bodies come from dev (`tests/data/`); the place-choice ones add the `no_data.options`
the server's next build carries. `scripts/gen_sync.py` derives
`tests/_sync/search/test_answer.py` from this file, so the sync answer passes the
same tests.
"""

import copy
import json
import types
import warnings
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
import pytest

import dfo._search.answer as answer_module
from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    DeclinedError,
    DfoError,
    IncompleteAnswerError,
    InvalidRequestError,
    RateLimitError,
    SearchWarning,
    ServerError,
    message_of,
)
from dfo._core.parse import parse_assumptions
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import CandidatesPart, DefinitePart
from dfo._datasets.build import Reading
from dfo._datasets.dataset import build_dataset
from dfo._datasets.fetch import Session
from dfo._http.transport import AsyncTransport
from dfo._search.answer import AsyncAnswer, answer_from_body
from dfo._search.answer_json import read_answer_json
from dfo._search.search import search
from tests._data import CONTRACT, load
from tests._datasets import recorded_member

pytestmark = pytest.mark.anyio

BASE = "https://api.example.org/api"
RESOLVE = f"{BASE}/search/resolve"
TWO_PARTS = "Germany's ODA and GNI from 2015 to 2022"
# The `x-dfo-trace-id` header every Search response here carries.
TRACE = "7f3c0a5be2d94e1c8a6f0b2d4e6a8c10"


class Server:
    """Serves queued JSON bodies and records the JSON each request posted."""

    def __init__(self, *bodies: object) -> None:
        self.bodies = list(bodies)
        self.posted: list[Any] = []
        self.urls: list[str] = []
        self.read_timeouts: list[float | None] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.posted.append(json.loads(request.content))
        self.urls.append(str(request.url))
        self.read_timeouts.append(request.extensions["timeout"]["read"])
        return httpx2.Response(
            200, json=self.bodies.pop(0), headers={"x-dfo-trace-id": TRACE}
        )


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


def with_options(part: dict[str, Any]) -> dict[str, Any]:
    """An entity_ambiguous part with the options the server's next build carries."""
    part = copy.deepcopy(part)
    no_data = part["no_data"]
    base = no_data.pop("data_query")
    options = []
    for group in no_data["ambiguous_entities"]:
        for candidate in group["candidates"]:
            query = copy.deepcopy(base)
            for entity in query["parts"][0]["entities"]:
                if entity["text"] == group["text"]:
                    entity["dcid"] = candidate["ref"]
            options.append(
                {
                    "mentions": [group["text"]],
                    "label": candidate["label"],
                    "data_query": query,
                }
            )
    no_data["options"] = options
    return part


def summary(answer: AsyncAnswer) -> dict[str, Any]:
    """The answer as a contract scenario's `expect.answer` states it."""
    return {
        "kind": answer.kind,
        "status": answer.status,
        "complete": answer.complete,
        "specs": len(answer.specs),
        "gaps": [(g.part_index, g.kind, len(g.options)) for g in answer.gaps],
    }


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any, Any]]:
    """Calls to a fake `fetch_members`, which returns the string "dataset"."""
    calls: list[tuple[Any, Any, Any]] = []

    async def fetch_members(transport: object, members: object, **options: Any) -> str:
        calls.append((transport, members, options))
        return "dataset"

    monkeypatch.setattr(answer_module, "fetch_members", fetch_members)
    return calls


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "search-1.json",
            {
                "kind": "resolution",
                "status": "definite",
                "complete": True,
                "specs": 1,
                "gaps": [],
            },
        ),
        (
            "search-2.json",
            {
                "kind": "resolution",
                "status": "candidates",
                "complete": False,
                "specs": 0,
                "gaps": [(0, "choice", 3)],
            },
        ),
        (
            "search-3.json",
            {
                "kind": "resolution",
                "status": "no_data",
                "complete": False,
                "specs": 0,
                "gaps": [(0, "choice", 0)],
            },
        ),
        (
            "search-4.json",
            {
                "kind": "resolution",
                "status": "mixed",
                "complete": False,
                "specs": 1,
                "gaps": [(1, "not_understood", 0)],
            },
        ),
        (
            "search-two-parts-candidates.json",
            {
                "kind": "resolution",
                "status": "mixed",
                "complete": False,
                "specs": 1,
                "gaps": [(1, "choice", 3)],
            },
        ),
        (
            "search-two-places.json",
            {
                "kind": "resolution",
                "status": "no_data",
                "complete": False,
                "specs": 0,
                "gaps": [(0, "choice", 0), (1, "choice", 0)],
            },
        ),
        (
            "search-declined.json",
            {
                "kind": "declined",
                "status": "declined",
                "complete": False,
                "specs": 0,
                "gaps": [],
            },
        ),
        (
            "search-catalogue.json",
            {
                "kind": "catalogue",
                "status": "catalogue",
                "complete": False,
                "specs": 0,
                "gaps": [],
            },
        ),
    ],
)
async def test_search_posts_the_question_and_reads_the_answer(
    body: str, expected: dict[str, Any]
) -> None:
    wire = load(body)
    question = wire["query_echo"]["raw_query"]
    answer, server = await ask(question, wire)
    assert server.urls == [RESOLVE]
    assert server.posted == [
        {"schema_version": 1, "input": {"kind": "raw_text", "query": question}}
    ]
    assert summary(answer) == expected
    assert answer.question == question
    if wire["kind"] == "resolution":
        assert answer.sentence == wire["rendered_sentence"]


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


async def test_a_candidates_gap_offers_its_candidates_as_options() -> None:
    answer, _ = await ask("GNI", load("search-2.json"))
    (gap,) = answer.gaps
    assert isinstance(gap.part, CandidatesPart)
    assert gap.options == gap.part.candidates
    assert all(a is b for a, b in zip(gap.options, gap.part.candidates, strict=True))


async def test_specs_hold_one_spec_per_distinct_spec_id() -> None:
    wire = load("search-two-parts-candidates.json")
    folded = copy.deepcopy(wire["parts"][0])
    folded["variable_text"] = "aid"
    wire["parts"][1] = folded
    answer, _ = await ask(TWO_PARTS, wire)
    assert [spec.spec_id for spec in answer.specs] == [
        wire["parts"][0]["spec"]["spec_id"]
    ]


async def test_a_timed_out_answer_keeps_each_no_data_parts_gap_kind() -> None:
    wire = load("search-4.json")
    wire["diagnostics"]["timed_out"] = True
    answer, _ = await ask("debt", wire)
    assert [(gap.part_index, gap.kind) for gap in answer.gaps] == [
        (1, "not_understood")
    ]
    assert answer.timed_out


async def test_a_part_that_timed_out_marks_the_answer_and_its_json_timed_out() -> None:
    wire = load("search-4.json")
    wire["diagnostics"]["timed_out"] = False
    wire["parts"][1]["no_data"]["reason"] = "timed_out"
    answer, _ = await ask("debt", wire)
    assert answer.timed_out
    question, body, trace_id, _ = read_answer_json(answer.to_json())
    revived = answer_from_body(
        body, question=question, source=answer._source, trace_id=trace_id
    )
    assert revived.timed_out


async def test_unknown_and_unsupported_parts_are_gaps() -> None:
    wire = load("search-4.json")
    wire["parts"][0]["status"] = "partly_definite"
    wire["parts"][1] = {
        **wire["parts"][1],
        "status": "unsupported",
        "unsupported": {"code": "unit_request_unsupported", "detail": "No per-capita."},
    }
    answer, _ = await ask("debt", wire)
    assert [(gap.kind, gap.message) for gap in answer.gaps] == [
        (
            "unknown",
            "Search answered this part with status 'partly_definite', which this "
            "client does not know; upgrade development-finance.",
        ),
        ("unsupported", "No per-capita."),
    ]
    assert answer.specs == ()


@pytest.mark.parametrize(
    ("body_trace", "trace_id"),
    [("body-trace", "body-trace"), ("", TRACE), (7, TRACE)],
    ids=["body-outranks-header", "empty-reads-absent", "not-a-string-reads-absent"],
)
async def test_an_unknown_answer_kind_raises_contract_error(
    body_trace: object, trace_id: str
) -> None:
    wire = load("search-1.json")
    wire["kind"] = "essay"
    wire["trace_id"] = body_trace
    with pytest.raises(ContractError) as caught:
        await ask("ODA", wire)
    assert (caught.value.code, caught.value.pointer) == ("contract_violation", None)
    assert caught.value.trace_id == trace_id


@pytest.mark.parametrize(
    ("code", "error", "raised"),
    [
        ("query_too_long", InvalidRequestError, "query_too_long"),
        ("service_unavailable", ServerError, "service_unavailable"),
        ("rate_limited", RateLimitError, "rate_limited"),
        ("a_code_from_the_future", ContractError, "contract_violation"),
        ("query\ntoo_long", ContractError, "contract_violation"),
    ],
)
async def test_a_problem_document_with_a_success_status_raises_its_error(
    code: str, error: type[DfoError], raised: str
) -> None:
    problem = {"title": "Too long", "code": code, "trace_id": "t-1"}
    with pytest.raises(error) as caught:
        await ask("ODA", problem)
    assert (caught.value.code, caught.value.trace_id) == (raised, "t-1")


async def test_a_part_without_its_payload_names_the_member_missing() -> None:
    wire = load("search-two-parts-candidates.json")
    del wire["parts"][1]["candidates"]["specs"][2]["definition"]
    with pytest.raises(ContractError) as caught:
        await ask(TWO_PARTS, wire)
    assert (caught.value.code, caught.value.pointer) == (
        "contract_violation",
        "/parts/1/candidates/specs/2/definition",
    )
    assert caught.value.trace_id == TRACE


AID_TYPE = {
    "kind": "declared_default",
    "binding_ref": "how:dac2aAidType",
    "text": "official development assistance",
    "refs": ["DAC2aAidType206"],
}


def picked(part: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Search's answer to a pick of candidate `index`: that reading, definite,
    with a sentence of its own."""
    spec = copy.deepcopy(part["candidates"]["specs"][index])
    sentence = spec["resolved"]["rendered_sentence"] + " Assumed: one reading."
    spec["resolved"]["rendered_sentence"] = sentence
    return {
        "kind": "resolution",
        "status": "definite",
        "rendered_sentence": sentence,
        "parts": [
            {
                "status": "definite",
                "variable_text": part["variable_text"],
                "spec": spec,
                "assumptions": [AID_TYPE],
            }
        ],
        "diagnostics": {},
    }


def identity_entry(
    part: Mapping[str, Any], index: int, **echoed: Any
) -> dict[str, Any]:
    """The dataset_resubmit entry a pick of candidate `index` posts."""
    spec = part["candidates"]["specs"][index]
    return {
        "entry_kind": "identity",
        "identity": spec["definition"]["identity"],
        "variable_text": part["variable_text"],
        **echoed,
    }


@pytest.mark.parametrize(
    ("reading_assumptions", "echoed"),
    [
        (None, {}),
        ({}, {}),
        ({1: [AID_TYPE]}, {"assumptions": [AID_TYPE]}),
        ({1: []}, {"assumptions": []}),
    ],
)
async def test_a_pick_in_a_one_part_answer_asks_search_for_the_reading(
    reading_assumptions: dict[int, Any] | None, echoed: dict[str, Any]
) -> None:
    wire = load("search-2.json")
    part = wire["parts"][0]
    specs = part["candidates"]["specs"]
    if reading_assumptions is not None:
        part["reading_assumptions"] = {
            specs[index]["spec_id"]: items
            for index, items in reading_assumptions.items()
        }
    answer, server = await ask(
        "GNI of Germany from 2015 to 2022", wire, picked(part, 1), picked(part, 1)
    )
    assert answer.parts[0].candidates[1].assumptions == tuple(
        parse_assumptions(echoed.get("assumptions"))
    )
    chosen = await answer.choose(1)
    by_label = await answer.choose(answer.parts[0].candidates[1].label)
    request = {
        "schema_version": 1,
        "input": {
            "kind": "dataset_resubmit",
            "entries": [identity_entry(part, 1, **echoed)],
        },
    }
    assert server.posted[1:] == [request, request]
    assert chosen == by_label
    assert summary(chosen) == {
        "kind": "resolution",
        "status": "definite",
        "complete": True,
        "specs": 1,
        "gaps": [],
    }
    assert chosen.sentence == picked(part, 1)["rendered_sentence"]
    (definite,) = chosen.parts
    assert isinstance(definite, DefinitePart)
    assert definite.spec.spec_id == specs[1]["spec_id"]
    assert definite.assumptions == parse_assumptions([AID_TYPE])


async def test_a_candidate_choice_beside_a_definite_part_posts_dataset_resubmit() -> (
    None
):
    answer, server = await ask(
        TWO_PARTS,
        load("search-two-parts-candidates.json"),
        load("probe-resubmit-candidate-chosen.json"),
    )
    chosen = await answer.choose(0, part="gross national income")
    recorded = load("probe-resubmit-candidate-chosen.request.json")
    del recorded["input"]["raw_query"]  # echo only; the client posts none
    assert server.posted[1] == recorded
    assert summary(chosen) == {
        "kind": "resolution",
        "status": "definite",
        "complete": True,
        "specs": 2,
        "gaps": [],
    }
    assert chosen.specs[1] == answer.parts[1].candidates[0].spec


async def test_a_place_choice_in_a_one_part_answer_posts_the_option_unchanged() -> None:
    wire = load("search-3.json")
    wire["parts"][0] = with_options(wire["parts"][0])
    answer, server = await ask(
        "ODA disbursements from Germany to Congo",
        wire,
        load("probe-option-posted.json"),
    )
    assert summary(answer)["gaps"] == [(0, "choice", 2)]
    chosen = await answer.choose("Congo [DRC]", part="Congo")
    assert server.posted[1] == load("probe-option-posted.request.json")
    assert summary(chosen)["status"] == "definite"
    assert chosen.complete


@pytest.mark.parametrize("key", ["Congo [DRC].", "Congo [DRC]"], ids=["raw", "printed"])
async def test_a_label_matches_as_search_gives_it_and_as_the_answer_prints_it(
    key: str,
) -> None:
    wire = load("search-3.json")
    wire["parts"][0] = with_options(wire["parts"][0])
    option = wire["parts"][0]["no_data"]["options"][0]
    option["label"] += "."
    answer, server = await ask(
        "ODA disbursements from Germany to Congo",
        wire,
        load("probe-option-posted.json"),
    )
    assert "    [0] Congo [DRC]\n" in repr(answer)
    await answer.choose(key, part="Congo")
    assert server.posted[1]["input"] == option["data_query"]


@pytest.mark.parametrize(
    "form", ["label", "line", "line with full stop", "line ending in its source's stop"]
)
async def test_a_candidate_matches_by_its_label_or_its_printed_line(form: str) -> None:
    wire = load("search-2.json")
    part = wire["parts"][0]
    if form == "line ending in its source's stop":
        resolved = part["candidates"]["specs"][1]["resolved"]
        resolved["facets"]["provenance"]["label"] += "."
        form = "line"
    answer, server = await ask("GNI of Germany", wire, picked(part, 1))
    candidate = answer.parts[0].candidates[1]
    line = next(
        text.removeprefix("    [1] ")
        for text in repr(answer).splitlines()
        if text.startswith("    [1] ")
    )
    assert line != candidate.label
    key = {"label": candidate.label, "line": line, "line with full stop": line + "."}
    await answer.choose(key[form])
    assert server.posted[1]["input"]["entries"] == [identity_entry(part, 1)]


@pytest.mark.parametrize("data_query", [None, {"parts": []}])
async def test_a_place_option_without_a_one_part_query_raises_before_posting(
    data_query: dict[str, Any] | None,
) -> None:
    wire = load("search-3.json")
    wire["parts"][0] = with_options(wire["parts"][0])
    option = wire["parts"][0]["no_data"]["options"][0]
    if data_query is None:
        del option["data_query"]
    else:
        option["data_query"] = data_query
    answer, server = await ask("ODA disbursements from Germany to Congo", wire)
    with pytest.raises(ContractError) as caught:
        await answer.choose(0)
    assert caught.value.code == "contract_violation"
    # The option belongs to the answer, so the error carries its response's trace.
    assert caught.value.trace_id == TRACE
    assert len(server.posted) == 1


async def test_a_place_choice_beside_a_definite_part_posts_its_parsed_part() -> None:
    wire = load("search-1.json")
    wire["parts"].append(with_options(load("search-3.json")["parts"][0]))
    wire["status"] = "mixed"
    answer, server = await ask("ODA", wire, load("probe-resubmit-option-chosen.json"))
    chosen = await answer.choose(0, part="Congo")
    assert server.posted[1] == load("probe-resubmit-option-chosen.request.json")
    assert summary(chosen) == {
        "kind": "resolution",
        "status": "definite",
        "complete": True,
        "specs": 2,
        "gaps": [],
    }


async def test_parts_left_alone_post_their_restatement_or_a_placeholder() -> None:
    wire = load("search-4.json")
    wire["parts"][0] = with_options(load("search-3.json")["parts"][0])
    answer, server = await ask("debt", wire, load("search-3.json"))
    await answer.choose("Congo [Republic]", part=0)
    entries = server.posted[1]["input"]["entries"]
    assert entries[0]["entry_kind"] == "parsed"
    assert entries[0]["part"]["entities"][1]["dcid"] == "country/COG"
    assert entries[1] == {
        "entry_kind": "placeholder",
        "status": "no_data",
        "reason": "variable_not_resolved",
        "variable_text": "price of tea",
    }

    places = load("search-two-places.json")
    places["parts"][1] = with_options(places["parts"][1])
    answer, server = await ask("places", places, load("search-3.json"))
    await answer.choose(0, part=1)
    first = server.posted[1]["input"]["entries"][0]
    assert first == {"entry_kind": "parsed", "part": places["parts"][0]["restatement"]}


def beside_a_candidates_part(part: dict[str, Any]) -> dict[str, Any]:
    """search-2.json's candidates part, with `part` after it."""
    wire = load("search-2.json")
    wire["parts"].append(part)
    wire["status"] = "mixed"
    return wire


def without_variable_text() -> dict[str, Any]:
    part = load("search-4.json")["parts"][1]
    del part["variable_text"]
    return beside_a_candidates_part(part)


def unknown_without_restatement() -> dict[str, Any]:
    return beside_a_candidates_part({"status": "pondering", "variable_text": "tea"})


def second_place_with_options() -> dict[str, Any]:
    wire = load("search-two-places.json")
    wire["parts"][1] = with_options(wire["parts"][1])
    return wire


def options_sharing_a_label() -> dict[str, Any]:
    wire = load("search-3.json")
    wire["parts"][0] = with_options(wire["parts"][0])
    options = wire["parts"][0]["no_data"]["options"]
    options[1]["label"] = options[0]["label"]
    return wire


@pytest.mark.parametrize(
    ("body", "call"),
    [
        (lambda: load("search-1.json"), (0, None)),
        (lambda: load("search-two-places.json"), (0, None)),
        (lambda: load("search-3.json"), (0, None)),
        (lambda: load("search-2.json"), (3, None)),
        (lambda: load("search-2.json"), (True, None)),
        (lambda: load("search-2.json"), ("nope", "GNI")),
        (lambda: load("search-4.json"), (0, 0)),
        (lambda: load("search-4.json"), (0, "tea")),
        (lambda: load("search-4.json"), (0, 5)),
        (second_place_with_options, (0, True)),
        (without_variable_text, (0, 0)),
        (unknown_without_restatement, (0, 0)),
        (options_sharing_a_label, ("Congo [DRC]", 0)),
        (options_sharing_a_label, (False, 0)),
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
        "part-without-variable-text",
        "unknown-status-without-restatement",
        "options-share-a-label",
        "option-key-a-boolean",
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


def one_place() -> dict[str, Any]:
    wire = load("search-3.json")
    wire["parts"][0] = with_options(wire["parts"][0])
    return wire


def two_places() -> dict[str, Any]:
    wire = load("search-two-places.json")
    wire["parts"] = [with_options(part) for part in wire["parts"]]
    return wire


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
            (0, "Cong"),
            'No part is named "Cong"; did you mean "Congo"?'
            "\n  0 = GDP / Congo, 1 = ODA disbursements / Congo",
        ),
        (
            two_places,
            (0, "Kinshasa"),
            'No part is named "Kinshasa"; name a part by its index or its words:'
            "\n  0 = GDP / Congo, 1 = ODA disbursements / Congo",
        ),
    ],
    ids=[
        "label-in-lower-case",
        "label-like-none",
        "option-out-of-range",
        "part-word-one-short",
        "part-word-like-none",
    ],
)
async def test_a_key_that_names_nothing_lists_the_choices_and_the_nearest(
    body: Callable[[], dict[str, Any]], call: tuple[Any, Any], message: str
) -> None:
    answer, _ = await ask("q", body())
    option, part = call
    with pytest.raises(InvalidRequestError) as caught:
        await answer.choose(option, part=part)
    assert caught.value.code == "choice_invalid"
    assert message_of(caught.value) == message


async def test_several_waiting_parts_name_the_keyword_that_picks_one() -> None:
    answer, _ = await ask("q", load("search-two-places.json"))
    with pytest.raises(InvalidRequestError) as caught:
        await answer.choose(0)
    assert caught.value.code == "choice_invalid"
    assert "answer.choose(option, part=part)" in str(caught.value)


def sources_offered(index: int) -> dict[str, Any]:
    """The Search response at `index` of `search-sources-offered`: 0 is a
    one-part answer whose part 0 reads DAC2a and offers the CRS and IATI, 2 a
    two-part answer whose parts both list sources."""
    record = json.loads(
        (CONTRACT / "scenarios/search-sources-offered.json").read_text()
    )
    return copy.deepcopy(record["exchanges"][index]["response"]["json"])


def offered_row_without_request() -> dict[str, Any]:
    wire = sources_offered(0)
    del wire["parts"][0]["sources"][0]["request"]
    return wire


def current_row_with_request() -> dict[str, Any]:
    wire = sources_offered(0)
    rows = wire["parts"][0]["sources"]
    rows[2]["request"] = rows[0]["request"]
    return wire


def greyed_row_with_request() -> dict[str, Any]:
    wire = sources_offered(0)
    rows = wire["parts"][0]["sources"]
    rows[1]["request"] = rows[0]["request"]
    return wire


def row_of_an_unknown_status() -> dict[str, Any]:
    """The CRS row, with its request, at a status this client does not know."""
    wire = sources_offered(0)
    wire["parts"][0]["sources"][0]["status"] = "pending"
    return wire


def rows_sharing_a_key() -> dict[str, Any]:
    wire = sources_offered(0)
    rows = wire["parts"][0]["sources"]
    rows[4]["key"] = rows[0]["key"]
    return wire


def rows_sharing_a_label() -> dict[str, Any]:
    wire = sources_offered(0)
    rows = wire["parts"][0]["sources"]
    rows[4]["label"] = rows[0]["label"]
    return wire


CRS = "provenance/OECDCreditorReportingSystem"


@pytest.mark.parametrize(
    "source",
    [0, CRS, "OECD Creditor Reporting System (CRS)"],
    ids=["index", "key", "label"],
)
async def test_follow_posts_the_rows_request_unchanged(source: int | str) -> None:
    first = sources_offered(0)
    answer, server = await ask("ODA to Kenya in 2022", first, sources_offered(1))
    rows = answer.parts[0].sources
    assert [(row.key, row.status, row.current) for row in rows[:3]] == [
        (CRS, "offered", False),
        ("provenance/OECDDAC1", "greyed", False),
        ("provenance/OECDDAC2A", "offered", True),
    ]
    assert rows[1].reason == "role_not_published"
    followed = await answer.follow(source)
    assert server.posted[1] == {
        "schema_version": 1,
        "input": first["parts"][0]["sources"][0]["request"],
    }
    assert [row.key for row in followed.parts[0].sources if row.current] == [CRS]
    assert followed.question == "ODA to Kenya in 2022"


@pytest.mark.parametrize(
    ("body", "call"),
    [
        (lambda: sources_offered(0), (2, None)),
        (lambda: sources_offered(0), ("provenance/OECDDAC2A", 0)),
        (lambda: sources_offered(0), (1, None)),
        (lambda: sources_offered(0), (5, None)),
        (lambda: sources_offered(0), (-1, None)),
        (lambda: sources_offered(0), ("provenance/Nope", None)),
        (lambda: sources_offered(0), (True, None)),
        (lambda: sources_offered(0), (None, None)),
        (lambda: sources_offered(0), (0, True)),
        (lambda: sources_offered(0), (0, 1)),
        (lambda: sources_offered(2), (0, None)),
        (lambda: load("search-1.json"), (0, None)),
        (lambda: load("search-1.json"), (0, 0)),
        (offered_row_without_request, (0, None)),
        (rows_sharing_a_key, (CRS, None)),
        (rows_sharing_a_label, ("OECD Creditor Reporting System (CRS)", None)),
        (lambda: load_scenario_answer("choose-option-beside-definite"), (0, None)),
        (current_row_with_request, (2, None)),
        (greyed_row_with_request, (1, None)),
        (row_of_an_unknown_status, (CRS, 0)),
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
        "part-out-of-range",
        "several-parts-list-sources",
        "no-part-lists-sources",
        "part-lists-no-sources",
        "row-without-request",
        "rows-share-a-key",
        "rows-share-a-label",
        "no-part-has-a-row-to-follow",
        "current-row-with-request",
        "greyed-row-with-request",
        "row-of-an-unknown-status-in-a-named-part",
    ],
)
async def test_a_source_that_cannot_be_followed_raises_invalid_request(
    body: Callable[[], dict[str, Any]], call: tuple[Any, Any]
) -> None:
    answer, server = await ask("q", body())
    source, part = call
    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow(source, part=part)
    assert caught.value.code == "choice_invalid"
    assert caught.value.trace_id is None
    assert len(server.posted) == 1


async def test_a_choice_beside_a_followed_part_posts_its_entry_unchanged() -> None:
    """The followed part's `entry` carries its `origin`, which an identity entry
    built from the part would lose."""
    record = json.loads(
        (CONTRACT / "scenarios/choose-beside-followed-source.json").read_text()
    )
    bodies = [exchange["response"]["json"] for exchange in record["exchanges"]]
    answer, server = await ask("q", *bodies)
    followed = await answer.follow(CRS, part=1)
    await followed.choose(0, part=0)
    posted = server.posted[2]["input"]["entries"][1]
    assert posted == bodies[1]["parts"][1]["entry"]
    assert "origin" in posted


async def test_a_part_word_that_names_no_part_lists_the_sourced_parts() -> None:
    answer, _ = await ask("q", sources_offered(2))
    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow(0, part="gross OD")
    assert caught.value.code == "choice_invalid"
    assert message_of(caught.value) == (
        'No part is named "gross OD"; did you mean "gross ODA"?'
        "\n  0 = gross ODA, 1 = net ODA"
    )


async def test_a_key_that_names_no_row_lists_the_rows_and_the_nearest() -> None:
    answer, _ = await ask("q", sources_offered(0))
    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow("provenance/OECDDAC2")
    assert message_of(caught.value) == (
        'Part 0 lists no source "provenance/OECDDAC2"; did you mean '
        '"provenance/OECDDAC1"?\n  0 = provenance/OECDCreditorReportingSystem '
        '"OECD Creditor Reporting System (CRS)", 1 = provenance/OECDDAC1 "OECD DAC1", '
        '2 = provenance/OECDDAC2A "OECD DAC2a" (current), '
        '3 = provenance/OECDDAC2B "OECD DAC2b", '
        '4 = dataset/InternationalAidTransparencyInitiative "IATI"'
    )


async def test_a_label_two_rows_share_lists_them_by_key_and_label() -> None:
    answer, server = await ask("q", rows_sharing_a_label())
    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow("OECD Creditor Reporting System (CRS)")
    assert message_of(caught.value) == (
        '2 sources of part 0 have the label "OECD Creditor Reporting System (CRS)"; '
        "name one by its key:\n  0 = provenance/OECDCreditorReportingSystem "
        '"OECD Creditor Reporting System (CRS)", '
        "4 = dataset/InternationalAidTransparencyInitiative "
        '"OECD Creditor Reporting System (CRS)"'
    )
    assert len(server.posted) == 1


def load_scenario_answer(name: str) -> dict[str, Any]:
    """The first Search response the scenario `name` records."""
    record = json.loads((CONTRACT / f"scenarios/{name}.json").read_text())
    return copy.deepcopy(record["exchanges"][0]["response"]["json"])


async def test_follow_without_a_part_picks_the_only_part_with_a_row_to_follow() -> None:
    """Part 0 lists only its current row, so the only row to follow is part
    1's, though both parts list sources."""
    first = sources_offered(2)
    gross = first["parts"][0]
    gross["sources"] = [row for row in gross["sources"] if row["current"]]
    answer, server = await ask("q", first, sources_offered(3))
    await answer.follow(CRS)
    posted = server.posted[1]["input"]
    assert posted == first["parts"][1]["sources"][0]["request"]


async def test_several_parts_with_a_row_to_follow_are_listed() -> None:
    answer, _ = await ask("q", sources_offered(2))
    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow(CRS)
    assert message_of(caught.value) == (
        "2 parts of this answer have another source to follow; name the part: "
        "answer.follow(source, part=part).\n  0 = gross ODA, 1 = net ODA"
    )


async def test_a_rows_request_is_a_read_only_copy_and_follow_posts_it_whole() -> None:
    first = sources_offered(0)
    sent = copy.deepcopy(first["parts"][0]["sources"][0]["request"])
    answer, server = await ask("q", first, sources_offered(1))
    row = answer.parts[0].sources[0]
    assert row.request is not None
    with pytest.raises(TypeError):
        row.request["kind"] = "tampered"  # type: ignore[index]  # the edit under test
    entries = row.request["entries"]
    with pytest.raises((TypeError, AttributeError)):
        entries.append({})
    # The decoded body is the client's own; an edit to it leaves the request.
    answer.parts[0].raw["sources"][0]["request"]["kind"] = "tampered"
    await answer.follow(CRS)
    assert server.posted[1]["input"] == sent


def swap_rows(rows: list[dict[str, Any]]) -> None:
    """Swaps the CRS row and the IATI row of a part's sources."""
    rows[0], rows[4] = rows[4], rows[0]


def swap_keys(rows: list[dict[str, Any]]) -> None:
    """Swaps the keys of the CRS row and the IATI row."""
    rows[0]["key"], rows[4]["key"] = rows[4]["key"], rows[0]["key"]


def edit_request(rows: list[dict[str, Any]]) -> None:
    """Edits a nested member of the CRS row's request."""
    rows[0]["request"]["entries"][0]["variable_text"] = "edited"


@pytest.mark.parametrize("revived", [False, True], ids=["live", "revived"])
@pytest.mark.parametrize(
    "edit", [swap_rows, swap_keys, edit_request], ids=["rows", "keys", "request"]
)
@pytest.mark.parametrize("source", [0, CRS], ids=["index", "key"])
async def test_an_answer_keeps_the_rows_it_shows_once_its_body_is_edited(
    revived: bool,
    edit: Callable[[list[dict[str, Any]]], None],
    source: int | str,
) -> None:
    first = sources_offered(0)
    sent = copy.deepcopy(first["parts"][0]["sources"][0]["request"])
    answer, server = await ask("q", first, sources_offered(1))
    if revived:
        question, body, trace_id, _ = read_answer_json(answer.to_json())
        answer = answer_from_body(
            body, question=question, source=answer._source, trace_id=trace_id
        )
    assert answer.parts[0].sources[0].key == CRS
    saved = answer.to_json()
    edit(answer.raw["parts"][0]["sources"])
    assert answer.to_json() == saved
    await answer.follow(source)
    assert server.posted[1]["input"] == sent


async def test_a_resubmit_echoes_a_parts_separate_flag_and_operations() -> None:
    definite = load("search-1.json")["parts"][0]
    definite["separate"] = True
    operations = [{"verb": "share", "phrase": "as a share of GNI"}]
    definite["operations"] = operations
    answer, server = await ask(
        "q", beside_a_candidates_part(definite), load("search-1.json")
    )
    await answer.choose(0, part=0)
    entry = server.posted[1]["input"]["entries"][1]
    assert (entry["entry_kind"], entry["separate"], entry["operations"]) == (
        "identity",
        True,
        operations,
    )


async def test_a_resubmit_omits_a_candidate_sets_absent_ordering_and_truncated() -> (
    None
):
    wire = load("search-2.json")
    unchosen = copy.deepcopy(wire["parts"][0])
    unchosen["variable_text"] = "aid"
    del unchosen["candidates"]["ordering"], unchosen["candidates"]["truncated"]
    answer, server = await ask("q", beside_a_candidates_part(unchosen), wire)
    await answer.choose(0, part=0)
    entry = server.posted[1]["input"]["entries"][1]
    assert entry["entry_kind"] == "candidates"
    assert "ordering" not in entry
    assert "truncated" not in entry


REFUSED_SIBLING_ENTRY = {
    "entry_kind": "placeholder",
    "variable_text": "price of tea",
    "status": "no_data",
    "reason": "variable_not_resolved",
    "restatement": {"variable_text": "price of tea", "entities": []},
    "form": {"variable_text": "price of tea", "time_text": "since 2015"},
    "bound_roles": ["observationAbout"],
    "direction_readings": [{"Kenya": "destination"}],
    "untold_groups": [["origin"]],
}


@pytest.mark.parametrize("ready", [True, False], ids=["ready", "none-for-the-pick"])
async def test_a_pick_posts_its_ready_entry_and_every_other_part_its_entry(
    ready: bool,
) -> None:
    """A pick posts the entry `reading_entries` holds for the picked spec, else
    the identity built from the part; a refused sibling's placeholder entry goes
    back whole, the members this client does not read included."""
    wire = load("search-2.json")
    part = wire["parts"][0]
    specs = part["candidates"]["specs"]
    ready_entry = identity_entry(
        part, 1, asked={"window": "named", "excluded_datasets": ["IATI"]}
    )
    picked_spec = specs[1 if ready else 0]["spec_id"]
    part["reading_entries"] = {picked_spec: ready_entry}
    sibling = load("search-4.json")["parts"][1]
    sibling["entry"] = REFUSED_SIBLING_ENTRY
    wire["parts"].append(sibling)
    wire["status"] = "mixed"
    answer, server = await ask("q", wire, load("search-1.json"))
    await answer.choose(1, part=0)
    picked = ready_entry if ready else identity_entry(part, 1)
    assert server.posted[1]["input"]["entries"] == [picked, REFUSED_SIBLING_ENTRY]


def definite_with(member: str, value: object) -> dict[str, Any]:
    """search-1.json's definite part, with `member` set to `value`, beside a
    candidates part."""
    part = load("search-1.json")["parts"][0]
    target = part["spec"]["resolved"] if member == "entity_groups" else part
    target[member] = value
    return beside_a_candidates_part(part)


def no_data_restated_as(restatement: object) -> dict[str, Any]:
    part = load("search-4.json")["parts"][1]
    part["restatement"] = restatement
    return beside_a_candidates_part(part)


@pytest.mark.parametrize(
    ("body", "member", "entry_kind"),
    [
        (
            lambda: definite_with("operations", {"verb": "share"}),
            "operations",
            "identity",
        ),
        (lambda: definite_with("assumptions", {}), "assumptions", "identity"),
        (lambda: definite_with("entity_groups", ["x"]), "entity_groups", "identity"),
        (lambda: no_data_restated_as("debt"), "part", "placeholder"),
    ],
    ids=[
        "operations-object",
        "assumptions-object",
        "entity-groups-array",
        "restatement-string",
    ],
)
async def test_a_resubmit_reads_a_member_of_another_json_type_as_absent(
    body: Callable[[], dict[str, Any]], member: str, entry_kind: str
) -> None:
    answer, server = await ask("q", body(), load("search-1.json"))
    await answer.choose(0, part=0)
    entry = server.posted[1]["input"]["entries"][1]
    assert entry["entry_kind"] == entry_kind
    assert member not in entry


async def test_fetch_builds_one_member_per_distinct_spec(
    fetched: list[tuple[Any, Any, Any]],
) -> None:
    wire = load("probe-resubmit-candidate-chosen.json")
    folded = copy.deepcopy(wire["parts"][0])
    folded["variable_text"] = "aid"
    wire["parts"].append(folded)
    unnamed = copy.deepcopy(folded)
    unnamed["variable_text"] = ""
    wire["parts"].append(unnamed)
    answer, _ = await ask(TWO_PARTS, wire)
    converted = await answer.fetch(
        layout="long",
        party_totals=True,
        timeout=10.0,
        currency="EUR",
        price_basis="constant",
        base_year=2022,
    )
    assert converted == "dataset"
    ((transport_used, members, options),) = fetched
    oda, gni = wire["parts"][0]["spec"], wire["parts"][1]["spec"]
    assert [(m.parts, m.spec.spec_id, m.sentence) for m in members] == [
        (
            # The part without variable text names nothing.
            ("official development assistance", "aid"),
            oda["spec_id"],
            oda["resolved"]["rendered_sentence"],
        ),
        (
            ("gross national income",),
            gni["spec_id"],
            gni["resolved"]["rendered_sentence"],
        ),
    ]
    assert options == {
        "layout": "long",
        "party_totals": True,
        "strict": False,
        "timeout": 10.0,
        "progress": None,
        "cache": None,
        "missing": (),
        "window": None,
        "entities": None,
        "facets": None,
        "currency": "EUR",
        "price_basis": "constant",
        "base_year": 2022,
        "question": "Germany's ODA and GNI from 2015 to 2022",
    }
    assert isinstance(transport_used, AsyncTransport)
    assert [len(m.answer_parts) for m in members] == [3, 1]
    assert all(isinstance(m, Reading) for m in members)


async def test_fetch_reads_the_transport_when_it_runs(
    fetched: list[tuple[Any, Any, Any]],
) -> None:
    clients = [transport(Server(load("search-1.json")))]
    answer = await search(lambda: Session(clients[-1]), "ODA")
    clients.append(transport(Server()))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        await answer.fetch()
    assert fetched[0][0] is clients[1]


async def test_fetch_of_an_incomplete_answer_raises_before_any_build(
    fetched: list[tuple[Any, Any, Any]],
) -> None:
    answer, _ = await ask(TWO_PARTS, load("search-two-parts-candidates.json"))
    with pytest.raises(IncompleteAnswerError) as caught:
        await answer.fetch()
    assert str(caught.value) == "\n".join(
        [
            "Search answered 1 of 2 parts of your question.",
            '  answered "official development assistance": Germany\'s gross '
            "disbursements for official development assistance, 2015 to 2022. "
            "Current US dollars · OECD DAC1.",
            '  missing  "gross national income": 3 readings',
            "    [0] Germany's primary income for gross of fixed capital "
            "consumption, 2015 to 2022 · OECD DAC1 · Current US dollars",
            "    [1] Germany's gross national income based on purchasing power "
            "parity in international dollars, 2015 to 2022 · World Development "
            "Indicators",
            "    [2] Germany's gross national income based on purchasing power "
            "parity per capita in international dollars, 2015 to 2022 · World "
            "Development Indicators",
            "  Choose: answer.choose(0).fetch()",
            "  Or take the answered part: answer.fetch(partial=True)",
            f"[answer_incomplete trace={TRACE}]",
        ]
    )
    assert caught.value.answer is answer
    assert caught.value.gaps == answer.gaps
    assert caught.value.code == "answer_incomplete"
    assert fetched == []


async def test_a_partial_fetch_builds_the_answered_parts_and_names_the_gaps(
    fetched: list[tuple[Any, Any, Any]],
) -> None:
    answer, _ = await ask("debt", load("search-4.json"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        await answer.fetch(partial=True)
    ((_, members, options),) = fetched
    assert [m.parts for m in members] == [("debt service",)]
    assert options["missing"] == answer.gaps

    nothing, _ = await ask("tea", load("search-3.json"))
    with pytest.raises(IncompleteAnswerError):
        await nothing.fetch(partial=True)
    assert len(fetched) == 1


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


async def test_a_partial_fetch_holds_no_client_in_its_dataset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fetch_members(
        transport: object, members: object, **options: Any
    ) -> object:
        return build_dataset(
            [recorded_member()],
            layout="long",
            complete=False,
            missing=options["missing"],
            stale=False,
        )

    monkeypatch.setattr(answer_module, "fetch_members", fetch_members)
    answer, _ = await ask(TWO_PARTS, load("search-two-parts-candidates.json"))
    # The answer itself reaches its transport, so the walk can find one.
    assert "AsyncTransport" in client_references(answer)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        data = await answer.fetch(partial=True)
    assert data.missing == answer.gaps
    assert client_references(data) == []


async def test_a_refused_conversion_raises_its_code_under_partial() -> None:
    wire = load("search-oda-deu-ken.json")
    wire["parts"].append(load("search-two-parts-candidates.json")["parts"][1])
    wire["status"] = "mixed"
    refused = load("probe-resubmit-unit-rate-gap.json")
    # The body's top-level trace id names the response; `diagnostics.trace_id`
    # is not read.
    refused["trace_id"] = "top-trace"
    answer, server = await ask("ODA", wire, refused)
    assert [gap.part_index for gap in answer.gaps] == [1]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        with pytest.raises(InvalidRequestError) as caught:
            await answer.fetch(
                partial=True, currency="EUR", price_basis="constant", base_year=1900
            )
    assert caught.value.code == "rate_coverage_gap"
    assert caught.value.trace_id == "top-trace"
    assert caught.value.problem is not None
    assert caught.value.problem["code"] == "rate_coverage_gap"
    assert caught.value.problem["cause"] == refused["parts"][0]["no_data"]["cause"]
    # Only the part with a reading converts.
    posted = load("probe-resubmit-unit-rate-gap.request.json")
    # The entry echoes the part's assumptions, which state none.
    posted["input"]["entries"][0]["assumptions"] = []
    assert server.posted[1] == posted
    assert len(server.posted) == 2


async def test_a_conversion_echoes_the_parts_operations_and_assumptions() -> None:
    record = json.loads(
        (CONTRACT / "scenarios" / "search-warning-top5.json").read_text()
    )
    wire = record["exchanges"][0]["response"]["json"]
    (held,) = wire["parts"]
    assert held["operations"] and held["assumptions"]
    answer, server = await ask(
        "top 5 donors", wire, load("probe-resubmit-unit-rate-gap.json")
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SearchWarning)
        with pytest.raises(InvalidRequestError):
            await answer.fetch(currency="EUR", price_basis="constant", base_year=1900)
    # The ranking and the declared ODA default go with the converted reading.
    (entry,) = server.posted[1]["input"]["entries"]
    assert (entry["variable_text"], entry["operations"], entry["assumptions"]) == (
        "aid",
        held["operations"],
        held["assumptions"],
    )
    assert "separate" not in entry


@pytest.mark.parametrize(
    "body", ["search-two-parts-candidates.json", "search-declined.json"]
)
async def test_a_malformed_conversion_raises_before_the_answers_own_refusal(
    body: str, fetched: list[tuple[Any, Any, Any]]
) -> None:
    answer, server = await ask("ODA", load(body))
    with warnings.catch_warnings():
        warnings.simplefilter("error", SearchWarning)
        with pytest.raises(InvalidRequestError) as caught:
            await answer.fetch(currency="eur")
    assert caught.value.code == "invalid_argument"
    assert len(server.posted) == 1
    assert fetched == []


async def test_an_answer_read_back_keeps_each_specs_conversion_offer() -> None:
    answer, _ = await ask("ODA", load("search-oda-deu-ken.json"))
    offer = answer.specs[0].unit_conversion
    assert offer is not None
    async with AsyncClient(base_url=BASE, api_key=False, cache=False) as client:
        revived = AsyncAnswer.from_json(answer.to_json(), client=client)
    assert revived.specs[0].unit_conversion == offer


async def test_fetch_narrows_every_reading_and_refuses_a_role_one_lacks() -> None:
    wire = load("probe-resubmit-candidate-chosen.json")
    answer, server = await ask(TWO_PARTS, wire)
    with pytest.raises(InvalidRequestError) as caught:
        await answer.fetch(entities={"origin": ["country/FRA"]})
    assert caught.value.code == "invalid_argument"
    assert str(caught.value) == (
        'entities names "origin", a role "gross national income" does not '
        "declare. Each part's roles:\n"
        '  "official development assistance": origin, destination\n'
        '  "gross national income": place\n[invalid_argument]'
    )
    # The refusal comes before any build: only the search was posted.
    assert len(server.posted) == 1


async def test_fetch_passes_its_narrowing_to_every_reading(
    fetched: list[tuple[Any, Any, Any]],
) -> None:
    answer, _ = await ask(TWO_PARTS, load("probe-resubmit-candidate-chosen.json"))
    await answer.fetch(window=(2020, 2022), entities={}, facets={"unit": None})
    ((_, members, options),) = fetched
    assert len(members) == len(answer.specs)
    assert (options["window"], options["entities"], options["facets"]) == (
        (2020, 2022),
        {},
        {"unit": None},
    )


@pytest.mark.parametrize("body", ["search-declined.json", "search-catalogue.json"])
async def test_fetch_of_a_declined_or_catalogue_answer_raises_declined(
    body: str, fetched: list[tuple[Any, Any, Any]]
) -> None:
    answer, _ = await ask("q", load(body))
    with pytest.raises(DeclinedError) as caught:
        await answer.fetch()
    assert caught.value.detail == load(body).get("reason", "catalogue")
    assert caught.value.code == "answer_declined"
    # The message ends with its next line, so the code and trace go below it.
    assert str(caught.value) == f"{answer!r}\n[answer_declined trace={TRACE}]"
    assert answer.sentence is None
    assert fetched == []


async def test_differences_from_the_question_arrive_as_one_search_warning(
    fetched: list[tuple[Any, Any, Any]],
) -> None:
    answer, _ = await ask("top 5 donors to Ethiopia in 2022", load("search-top5.json"))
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
    assert len(fetched) == 1


async def test_an_answer_holds_no_data_methods() -> None:
    answer, _ = await ask("ODA", load("search-1.json"))
    with pytest.raises(AttributeError, match="holds readings, not data"):
        answer.to_pandas()  # ty: ignore[unresolved-attribute]
    assert not hasattr(answer, "__arrow_c_stream__")
    assert not hasattr(answer, "anything_else")


CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"]


async def ask_codes(*bodies: object, **keywords: Any) -> tuple[AsyncAnswer, Server]:
    server = Server(*bodies)
    client = transport(server)
    answer = await search(lambda: Session(client), **keywords)
    return answer, server


def with_inexact_first_code(body: dict[str, Any]) -> dict[str, Any]:
    """The recorded reply with its first part's code no longer exact."""
    (entry,) = body["parts"][0]["spec"]["resolved"]["stat_vars"]["source_codes"]
    entry["exact"] = False
    return body


@pytest.mark.parametrize("inexact", [False, True], ids=["exact", "inexact"])
async def test_a_search_by_codes_posts_one_part_per_code_and_builds_the_exact_ones(
    inexact: bool, fetched: list[tuple[Any, Any, Any]]
) -> None:
    body = load("search-codes.json")
    answer, server = await ask_codes(
        with_inexact_first_code(body) if inexact else body,
        codes=CODES,
        entities={"destination": ["country/KEN"]},
        window=(2015, 2020),
    )
    assert server.posted == [load("search-codes.request.json")]
    assert answer.question is None
    gaps = [0, 2] if inexact else [2]
    assert [gap.part_index for gap in answer.gaps] == gaps
    assert [gap.kind for gap in answer.gaps] == ["no_data"] * len(gaps)
    with pytest.raises(IncompleteAnswerError):
        await answer.fetch()
    assert fetched == []
    await answer.fetch(partial=True)
    ((_, members, options),) = fetched
    assert [member.parts for member in members] == [
        (code,) for index, code in enumerate(CODES) if index not in gaps
    ]
    assert options["missing"] == answer.gaps


def with_missing_echo(body: dict[str, Any]) -> dict[str, Any]:
    """The reply with its first part inexact and its restatement naming no code."""
    del with_inexact_first_code(body)["parts"][0]["restatement"]["source_code"]
    return body


def with_incorrect_echo(body: dict[str, Any]) -> dict[str, Any]:
    """The reply with its first part reading another code exactly, which its
    restatement names in place of the code asked."""
    part = body["parts"][0]
    (entry,) = part["spec"]["resolved"]["stat_vars"]["source_codes"]
    entry["code"] = part["restatement"]["source_code"] = "DT.TDS.BLAT.CD"
    return body


ECHOES = [with_inexact_first_code, with_missing_echo, with_incorrect_echo]
ECHO_IDS = ["echoed", "missing-echo", "incorrect-echo"]


@pytest.mark.parametrize("edit", ECHOES, ids=ECHO_IDS)
async def test_the_asked_code_decides_a_gap_live_and_through_json(
    edit: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    answer, _ = await ask_codes(edit(load("search-codes.json")), codes=CODES)
    stored = json.loads(answer.to_json())
    assert (stored["format_version"], stored["codes"]) == (2, CODES)
    async with AsyncClient(base_url=BASE, api_key=False, cache=False) as client:
        revived = AsyncAnswer.from_json(json.dumps(stored), client=client)
    for read in (answer, revived):
        assert [(gap.part_index, gap.kind) for gap in read.gaps] == [
            (0, "no_data"),
            (2, "no_data"),
        ]
        assert not read.complete
        assert [spec.spec_id for spec in read.specs] == [
            answer.parts[1].spec.spec_id  # ty: ignore[unresolved-attribute]
        ]
    assert json.loads(revived.to_json()) == stored


@pytest.mark.parametrize("written_by", ["0.3", "0.2.0"])
async def test_an_answer_by_codes_keeps_its_gaps_through_json(written_by: str) -> None:
    answer, _ = await ask_codes(
        with_inexact_first_code(load("search-codes.json")), codes=CODES
    )
    stored = json.loads(answer.to_json())
    if written_by == "0.2.0":
        # development-finance 0.2.0 cut `resolved.stat_vars` from answer JSON and
        # wrote no `codes`, so no code part of its answers is known to be its
        # code's series alone.
        del stored["codes"]
        stored["format_version"] = 1
        for part in stored["answer"]["parts"]:
            if "spec" in part:
                del part["spec"]["resolved"]["stat_vars"]
    async with AsyncClient(base_url=BASE, api_key=False, cache=False) as client:
        revived = AsyncAnswer.from_json(json.dumps(stored), client=client)
    if written_by == "0.3":
        assert revived.gaps == answer.gaps
    else:
        assert [(gap.part_index, gap.kind) for gap in revived.gaps] == [
            (0, "no_data"),
            (1, "no_data"),
            (2, "no_data"),
        ]


async def test_a_live_code_part_without_stat_vars_is_a_gap() -> None:
    body = load("search-codes.json")
    for part in body["parts"]:
        if "spec" in part:
            del part["spec"]["resolved"]["stat_vars"]
    answer, _ = await ask_codes(body, codes=CODES)
    assert [gap.part_index for gap in answer.gaps] == [0, 1, 2]


@pytest.mark.parametrize("entry", [False, True], ids=["no-entry", "beside-its-entry"])
async def test_a_choice_beside_a_code_gap_keeps_the_code_part_gapped(
    entry: bool,
) -> None:
    # A code-gapped part without an entry posts its restatement, which Search
    # answers with its code. One with an entry posts the entry, which Search
    # answers with no restatement, and the client carries the code itself.
    body = load("search-two-parts-candidates.json")
    body["parts"][0] = with_inexact_first_code(load("search-codes.json"))["parts"][0]
    reply = with_inexact_first_code(load("probe-resubmit-code-part.json"))
    if entry:
        body["parts"][0]["entry"] = {"entry_kind": "identity", "variable_text": "x"}
        del reply["parts"][0]["restatement"]
    answer, server = await ask(TWO_PARTS, body, reply)
    assert [(gap.part_index, gap.kind) for gap in answer.gaps] == [
        (0, "no_data"),
        (1, "choice"),
    ]
    chosen = await answer.choose(0)
    expected = load("probe-resubmit-code-part.request.json")
    if entry:
        expected["input"]["entries"][0] = body["parts"][0]["entry"]
    assert server.posted[1] == expected
    assert [(gap.part_index, gap.kind) for gap in chosen.gaps] == [(0, "no_data")]
    assert len(chosen.specs) == 1


ENTRY = {"entry_kind": "identity", "variable_text": "posted"}


def answered_by_entries(body: dict[str, Any]) -> dict[str, Any]:
    """The reply as Search gives it to a `dataset_resubmit`: each part carries
    an entry and no restatement, so no part names the code it was asked by."""
    for part in body["parts"]:
        part.pop("restatement", None)
        part["entry"] = ENTRY
    return body


def offering_a_source(body: dict[str, Any]) -> dict[str, Any]:
    """The reply with its first part listing its current source and one offered
    row, whose request posts every part's entry."""
    request = {"kind": "dataset_resubmit", "entries": [ENTRY] * len(body["parts"])}
    body["parts"][0]["sources"] = [
        {"key": "provenance/A", "status": "offered", "current": True},
        {"key": "provenance/B", "status": "offered", "request": request},
    ]
    return body


def with_inexact_second_code(body: dict[str, Any]) -> dict[str, Any]:
    (entry,) = body["parts"][1]["spec"]["resolved"]["stat_vars"]["source_codes"]
    entry["exact"] = False
    return body


def last_part_awaiting_a_choice(body: dict[str, Any]) -> dict[str, Any]:
    candidates = load("search-two-parts-candidates.json")["parts"][1]
    body["parts"][2] = {**candidates, "entry": ENTRY}
    return body


async def test_following_a_part_checks_only_the_other_parts_against_their_codes() -> (
    None
):
    first = offering_a_source(with_inexact_second_code(load("search-codes.json")))
    # The followed source reads part 0 from another series, and the reply
    # restates no part, so only the codes the client carries keep part 1's gap.
    followed_reply = last_part_awaiting_a_choice(
        answered_by_entries(
            with_inexact_first_code(with_inexact_second_code(load("search-codes.json")))
        )
    )
    chosen_reply = answered_by_entries(
        with_inexact_first_code(with_inexact_second_code(load("search-codes.json")))
    )
    answer, server = await ask_codes(first, followed_reply, chosen_reply, codes=CODES)
    assert [gap.part_index for gap in answer.gaps] == [1, 2]

    followed = await answer.follow(1)
    assert server.posted[1]["input"] == first["parts"][0]["sources"][1]["request"]
    assert [(gap.part_index, gap.kind) for gap in followed.gaps] == [
        (1, "no_data"),
        (2, "choice"),
    ]
    stored = json.loads(followed.to_json())
    assert (stored["format_version"], stored["codes"]) == (3, [None, *CODES[1:]])
    async with AsyncClient(base_url=BASE, api_key=False, cache=False) as client:
        revived = AsyncAnswer.from_json(json.dumps(stored), client=client)
    assert revived.gaps == followed.gaps

    chosen = await followed.choose(0)
    assert server.posted[2]["input"]["entries"][:2] == [ENTRY, ENTRY]
    assert [(gap.part_index, gap.kind) for gap in chosen.gaps] == [
        (1, "no_data"),
        (2, "no_data"),
    ]
    assert [spec.spec_id for spec in chosen.specs] == [
        chosen_reply["parts"][0]["spec"]["spec_id"]
    ]


async def test_following_a_part_of_a_question_keeps_the_codes_its_siblings_restate() -> (
    None
):
    first = offering_a_source(with_inexact_second_code(load("search-codes.json")))
    del first["parts"][2]
    reply = answered_by_entries(with_inexact_second_code(load("search-codes.json")))
    del reply["parts"][2]
    answer, _ = await ask("debt service", first, reply)
    assert [gap.part_index for gap in answer.gaps] == [1]
    followed = await answer.follow(1)
    assert [gap.part_index for gap in followed.gaps] == [1]
    assert json.loads(followed.to_json())["codes"] == [None, CODES[1]]


def with_candidates_second(body: dict[str, Any]) -> dict[str, Any]:
    """The reply with its second part awaiting a choice of reading."""
    body["parts"][1] = load("search-two-parts-candidates.json")["parts"][1]
    return body


@pytest.mark.parametrize("edit", ECHOES, ids=ECHO_IDS)
async def test_a_choice_in_an_answer_by_codes_keeps_the_codes(
    edit: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    first = with_candidates_second(load("search-codes.json"))
    answer, _ = await ask_codes(first, edit(load("search-codes.json")), codes=CODES)
    chosen = await answer.choose(0)
    assert [(gap.part_index, gap.kind) for gap in chosen.gaps] == [
        (0, "no_data"),
        (2, "no_data"),
    ]
    assert not chosen.complete
    assert len(chosen.specs) == 1
    assert json.loads(chosen.to_json())["codes"] == CODES


async def test_a_choice_answered_with_a_part_short_violates_the_contract() -> None:
    first = with_candidates_second(load("search-codes.json"))
    answer, _ = await ask_codes(
        first, without_last_part(load("search-codes.json")), codes=CODES
    )
    with pytest.raises(ContractError) as violated:
        await answer.choose(0)
    assert violated.value.code == "contract_violation"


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


def without_last_part(body: dict[str, Any]) -> dict[str, Any]:
    body["parts"].pop()
    return body


def time_text_not_parsed(body: dict[str, Any]) -> dict[str, Any]:
    body["parts"][1]["warnings"].append(
        {"code": "time_text_not_parsed", "severity": "warn", "message": "unread"}
    )
    return body


@pytest.mark.parametrize(
    "edit", [without_last_part, time_text_not_parsed], ids=["parts", "years"]
)
async def test_an_answer_that_does_not_read_the_codes_as_sent_violates_the_contract(
    edit: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    with pytest.raises(ContractError) as violated:
        await ask_codes(edit(load("search-codes.json")), codes=CODES)
    assert violated.value.code == "contract_violation"
