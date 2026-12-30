"""Tests for the bodies `search` posts and the reader of the answer.

The answers in `tests/data-v2/` are what `/v2` serves, and the TypeScript client's
tests read them too.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    IncompleteAnswerError,
    RateLimitError,
)
from dfo._core.parse import parse_part
from dfo._core.types import (
    CandidatesPart,
    DefinitePart,
    NoDataPart,
    Part,
    UnsupportedPart,
)
from dfo._http.transport import AsyncTransport, Session
from dfo._search.answer_v2 import answer_from_v2_body, saved_gaps
from tests._data import DATA
from tests._fetch_support import BASE, ORIGIN, json_response
from tests._v2_bodies import problem

pytestmark = pytest.mark.anyio

V2_DATA = DATA.parent / "data-v2"
ANSWERS = sorted(path.name for path in V2_DATA.glob("*.json"))
# The codes the search behind `search-codes.json` named, one per part.
CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"]
RESOLVE_V2 = f"{ORIGIN}/v2/search/resolve"
KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


def _source() -> Session:
    raise AssertionError("a reader test sends no request")


def _body(name: str) -> Any:
    return json.loads((V2_DATA / name).read_text())


@pytest.mark.parametrize("name", ANSWERS)
def test_every_generated_answer_reads(name: str) -> None:
    body = _body(name)
    answer = answer_from_v2_body(body, question=body["question"], source=_source)
    assert (answer.status, answer.sentence) == (body["status"], body.get("sentence"))
    assert len(answer.parts) == len(body["parts"])
    for part, wire in zip(answer.parts, body["parts"], strict=True):
        assert (part.status, part.variable_text, part.sentence) == (
            wire["status"],
            wire.get("question"),
            wire.get("sentence"),
        )
        match part:
            case DefinitePart(spec):
                assert spec.spec_id == wire["dataset"]["id"]
                assert spec.definition == {}
            case CandidatesPart(candidates):
                assert [c.spec.spec_id for c in candidates] == [
                    c["dataset"]["id"] for c in wire["candidates"]
                ]
            case NoDataPart(reason) | UnsupportedPart(reason):
                assert part.refusal is not None
                assert (reason, part.message) == (
                    wire["refusal"]["code"],
                    wire["refusal"].get("detail"),
                )
                assert reason == part.refusal.code
        relations = [a["relation"] for a in wire.get("alternatives", [])]
        assert [a.relation for a in part.alternatives] == relations
        settled = [a.get("settled_by") for a in wire.get("alternatives", [])]
        assert [a.settled_by for a in part.alternatives] == settled
        assert [(n.code, n.severity, n.message) for n in part.warnings] == [
            (n["code"], n["severity"], n.get("detail", ""))
            for n in wire.get("warnings", [])
        ]
        assert [(d.code, d.text, d.asked, d.shown) for d in part.departures] == [
            (d["code"], d["detail"], d.get("asked"), d.get("served"))
            for d in wire.get("departures", [])
        ]
        assert [(o.verb, o.phrase, o.over) for o in part.operations] == [
            (o["verb"], o["phrase"], o.get("over")) for o in wire.get("steps", [])
        ]
        assert [(a.kind, a.binding_ref) for a in part.assumptions] == [
            (a["code"], a["about"]) for a in wire.get("assumptions", [])
        ]
        assert all(assumption.text for assumption in part.assumptions)
    assert answer.datasets == tuple(
        dict.fromkeys(
            part.spec.spec_id
            for index, part in enumerate(answer.parts)
            if isinstance(part, DefinitePart)
            and index not in {gap.part_index for gap in answer.gaps}
        )
    )


def test_notes_read_as_the_typescript_client_reads_them() -> None:
    body = _body("search-two-parts-candidates.json")
    body["parts"][0] |= {
        "steps": [{"verb": "rank", "phrase": "in 2022", "period": 2022.0}],
        "departures": [{"detail": "It names no code."}],
    }
    part = answer_from_v2_body(body, question=body["question"], source=_source).parts[0]
    assert [step.target_year for step in part.operations] == [2022]
    assert part.departures == ()


def test_a_candidates_label_is_its_sentence() -> None:
    body = _body("search-two-parts-candidates.json")
    body["parts"][1]["candidates"][0].pop("sentence")
    answer = answer_from_v2_body(body, question=body["question"], source=_source)
    part = answer.parts[1]
    assert isinstance(part, CandidatesPart)
    stated = [each.get("sentence") for each in body["parts"][1]["candidates"]]
    assert stated[0] is None and stated[1]
    assert [candidate.label for candidate in part.candidates] == stated


def test_a_next_request_keeps_the_schema_its_body_is_written_to() -> None:
    body = _body("search-catalogue.json")
    body["refusal"]["next"].append(
        {
            "method": "POST",
            "href": "/v2/datasets",
            "body_schema": "DatasetCreateRequest",
        }
    )
    answer = answer_from_v2_body(body, question=body["question"], source=_source)
    assert answer.refusal is not None
    template = answer.refusal.next[1]
    assert (template.body, template.body_schema) == (None, "DatasetCreateRequest")


def test_a_declined_answer_keeps_its_refusal_and_next_request() -> None:
    body = _body("search-catalogue.json")
    answer = answer_from_v2_body(body, question=body["question"], source=_source)
    assert (answer.kind, answer.status, answer.reason) == (
        "declined",
        "declined",
        "catalogue_question",
    )
    assert answer.refusal is not None
    assert answer.refusal.action == "fix"
    assert [(n.method, n.href) for n in answer.refusal.next] == [
        ("GET", "/v2/graph/node?kind=source")
    ]
    assert answer.refusal.next[0].body_schema is None


def test_loose_match_keeps_its_params() -> None:
    body = _body("search-debt-stock-ken.json")
    answer = answer_from_v2_body(body, question=body["question"], source=_source)
    loose = [n for n in answer.parts[0].warnings if n.code == "loose_match"]
    assert [n.params for n in loose] == [{"label": "Outstanding external debt"}]


def test_a_warning_names_the_dataset_it_is_about() -> None:
    body = _body("search-codes.json")
    about = {"id": "spec_" + "a" * 32, "href": "/v2/datasets/spec_" + "a" * 32}
    named = {"code": "date_coverage_partial", "severity": "warn", "detail": "Cut."}
    unread = {**named, "dataset": {**about, "id": 7}}
    for holder in (body, *body["parts"]):
        holder["warnings"] = [{**named, "dataset": about}, named, unread]
    answer = answer_from_v2_body(
        body,
        question=None,
        source=_source,
        codes=["DT.TDS.MLAT.CD", "DT.TDS.DEGG.CD", "XX.NOPE.CD"],
    )
    for holder in (answer, *answer.parts):
        assert [each.spec_id for each in holder.warnings] == [about["id"], None, None]
    gaps = saved_gaps(answer.gaps)
    assert gaps
    for gap in gaps:
        saved = gap.part.raw["warnings"]
        assert [each.get("spec_id") for each in saved] == [about["id"], None, None]


async def test_a_candidates_own_warning_prints_under_it_and_is_saved() -> None:
    """The part has no warning of its own, so the candidate is the one place that
    says why it has no figures. Readings of one dataset each keep their own, and a
    severity this client does not know reads as `warn`."""
    body = _body("search-2.json")
    first, withheld, last = body["parts"][0]["candidates"]
    first["dataset"] = last["dataset"] = withheld["dataset"]
    withheld["warnings"] = [
        {
            "code": "observations_withdrawn",
            "severity": "warn",
            "detail": "The published figures are withdrawn.",
            "dataset": withheld["dataset"],
        },
        {"code": "routine", "severity": "info", "detail": "Kept out of the text."},
    ]
    last["warnings"] = [{"code": "heavier", "severity": "severe", "detail": "Unsafe."}]
    answer = answer_from_v2_body(body, question=body["question"], source=_source)

    def codes(part: Part) -> list[list[tuple[str, str | None]]]:
        assert isinstance(part, CandidatesPart)
        return [[(n.code, n.spec_id) for n in c.warnings] for c in part.candidates]

    about = ("observations_withdrawn", withheld["dataset"]["id"])
    assert codes(answer.parts[0]) == [
        [],
        [about, ("routine", None)],
        [("heavier", None)],
    ]
    assert not answer.parts[0].warnings
    (saved,) = saved_gaps(answer.gaps)
    assert codes(parse_part(saved.part.raw)) == codes(answer.parts[0])

    with pytest.raises(IncompleteAnswerError) as caught:
        await answer.fetch()
    for text in (str(answer), str(caught.value)):
        lines = text.splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("    [1] "))
        assert lines[at + 1] == "        Note: The published figures are withdrawn."
        assert lines[at + 2].startswith("    [2] ")
        assert lines[at + 3] == "        Note: Unsafe."
        assert text.count("Note: ") == 2


def test_an_answer_that_could_not_read_the_years_sent_is_refused() -> None:
    body = _body("search-codes.json")
    body["parts"][0]["warnings"] = [
        {"code": "time_text_not_parsed", "severity": "warn", "detail": "Unread."}
    ]
    with pytest.raises(ContractError, match="time_text_not_parsed"):
        answer_from_v2_body(
            body, question=None, source=_source, codes=[None] * len(body["parts"])
        )


def test_a_code_part_whose_code_name_names_another_code_is_a_gap() -> None:
    body = _body("search-codes.json")
    codes = ["DT.TDS.MLAT.CD", "DT.TDS.DEGG.CD", "XX.NOPE.CD"]
    answer = answer_from_v2_body(body, question=None, source=_source, codes=codes)
    assert [(gap.part_index, gap.kind) for gap in answer.gaps] == [
        (1, "no_data"),
        (2, "no_data"),
    ]
    assert answer.datasets == (body["parts"][0]["dataset"]["id"],)


@pytest.mark.parametrize(
    "change",
    [
        lambda name: name.update(exact=False),
        lambda name: name.pop("exact"),
        lambda name: name.update(text="DT.TDS.BLAT.CD"),
    ],
    ids=["inexact", "exactness unknown", "another code"],
)
def test_a_code_part_is_confirmed_only_by_an_exact_code_name(
    change: Callable[[dict[str, Any]], object],
) -> None:
    """The same code text with `exact` false or missing leaves a gap, so `fetch`
    asks the reader to confirm it."""
    body = _body("search-codes.json")
    exact = answer_from_v2_body(body, question=None, source=_source, codes=CODES)
    assert [gap.part_index for gap in exact.gaps] == [2]
    (name,) = [n for n in body["parts"][0]["names"] if n["kind"] == "code"]
    change(name)
    answer = answer_from_v2_body(body, question=None, source=_source, codes=CODES)
    assert [(gap.part_index, gap.kind) for gap in answer.gaps] == [
        (0, "no_data"),
        (2, "no_data"),
    ]
    assert answer.datasets == (body["parts"][1]["dataset"]["id"],)


def test_a_code_part_reads_its_names_and_not_its_tokens() -> None:
    body = _body("search-codes.json")
    part = body["parts"][0]
    part["tokens"] = [
        *part.get("tokens", []),
        {"kind": "code", "text": "DT.TDS.MLAT.CD", "segment": "byline"},
    ]
    part["names"] = [n for n in part["names"] if n["kind"] != "code"]
    answer = answer_from_v2_body(body, question=None, source=_source, codes=CODES)
    assert [gap.part_index for gap in answer.gaps] == [0, 2]


def _client(
    handler: Callable[[httpx2.Request], httpx2.Response], base_url: str = BASE
) -> AsyncClient:
    transport = AsyncTransport(
        api_key=KEY,
        base_url=base_url,
        max_retries=0,
        http_transport=httpx2.MockTransport(handler),
    )
    return AsyncClient._over(Session(transport))


async def test_a_question_posts_its_words_and_reads_the_answer() -> None:
    body = _body("search-oda-deu-ken.json")
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return json_response(200, body)

    async with _client(handler, base_url=ORIGIN) as api:
        answer = await api.search(body["question"])
    assert [(r.method, str(r.url)) for r in sent] == [("POST", RESOLVE_V2)]
    assert json.loads(sent[0].content) == {"question": body["question"]}
    assert answer.datasets == (body["parts"][0]["dataset"]["id"],)
    assert answer.complete


async def test_a_v2_problem_raises_by_its_action() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return problem("rate_limited")

    with pytest.raises(RateLimitError) as caught:
        await _client(handler).search("aid to Kenya")
    assert caught.value.retryable


async def test_a_search_by_codes_posts_a_parts_body() -> None:
    body = _body("search-codes.json")
    sent: list[Any] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return json_response(200, body)

    answer = await _client(handler).search(
        codes=CODES,
        entities={"destination": ["country/KEN"]},
        window=(2015, 2020),
    )
    assert sent == [
        {
            "parts": [
                {
                    "text": code,
                    "separate": True,
                    "entities": [
                        {
                            "text": "country/KEN",
                            "node": "country/KEN",
                            "role": "recipient",
                        }
                    ],
                    "time": "2015 to 2020",
                    "code": code,
                }
                for code in CODES
            ]
        }
    ]
    assert [gap.part_index for gap in answer.gaps] == [2]
