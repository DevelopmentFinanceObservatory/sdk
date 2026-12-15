"""Tests for the actions on an answer from `/v2/search/resolve`: `choose`,
`follow`, `fetch`, and `to_json` and `from_json` at format 4.

The answers are the generated fixtures in `tests/data-v2/`. Route 5
(`POST /v2/datasets`) is served from the contract's own example of a scope
alternative's edit. With `DFO_V2_OPENAPI` naming the packaged `/v2` contract,
every request body the client sends and every body the mock answers is
checked against it.
"""

import copy
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx2
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import ContractError, InvalidRequestError, SearchWarning
from dfo._core.types import Alternative, CandidatesPart, DefinitePart, NoDataPart
from dfo._datasets.bundle import load
from dfo._datasets.cache import Cache
from dfo._datasets.dataset import Provenance
from dfo._datasets.fetch import Session
from dfo._http.transport import AsyncTransport
from dfo._search.answer import AsyncAnswer
from dfo._search.answer_v2 import answer_from_v2_body
from tests._async.datasets.test_v2 import FILE, facts
from tests._data import DATA
from tests._fetch_support import (
    BASE,
    ORIGIN,
    SIGNED,
    Server,
    json_response,
    parquet,
    redirect,
)

pytestmark = pytest.mark.anyio

V2_DATA = DATA.parent / "data-v2"
V2 = f"{ORIGIN}/v2"
RESOLVE = f"{V2}/search/resolve"
DATASETS = f"{V2}/datasets"
KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"
OPENAPI = os.environ.get("DFO_V2_OPENAPI")
# The dataset an edit stores, as route 5 names it.
EDITED = "spec_8e410000000000000000000000000001"
# The request schema of each `/v2` route a test posts to.
REQUESTS = {
    RESOLVE: "AnswerRequest",
    DATASETS: "DatasetCreateRequest",
}


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DFO_DATA_API", "DFO_V2_BASE_URL", "DFO_SEARCH_API", "DFO_OFFLINE"):
        monkeypatch.delenv(name, raising=False)


def fixture(name: str) -> dict[str, Any]:
    return json.loads((V2_DATA / name).read_text())


def conforms(value: object, schema: str) -> None:
    """Check `value` against a schema of the packaged `/v2` contract, when
    `DFO_V2_OPENAPI` names it."""
    if OPENAPI is None:
        return
    jsonschema = pytest.importorskip("jsonschema")
    contract = json.loads(Path(OPENAPI).read_text())
    jsonschema.Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": contract["components"]}
    ).validate(value)


def sent_conform(server: Server) -> None:
    """Every request body the client sent is one its route takes."""
    for request in server.requests:
        url = str(request.url.copy_with(query=None))
        if url in REQUESTS:
            conforms(json.loads(request.content), REQUESTS[url])


def served(body: Mapping[str, Any]) -> Any:
    conforms(body, "Answer")
    return json_response(200, body)


def described(dataset: str, like: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Route 4's one-part answer for `{"base": dataset}`: part `index` of a
    generated answer, moved to `dataset` and to index 0."""
    part = copy.deepcopy(dict(like["parts"][index]))
    part["index"] = 0
    part["dataset"] = {"id": dataset, "href": f"/v2/datasets/{dataset}"}
    part.pop("alternatives", None)
    body = {
        "release": like["release"],
        "question": part["sentence"],
        "status": part["status"],
        "sentence": part["sentence"],
        "parts": [part],
    }
    if "as_of" in like:
        body["as_of"] = like["as_of"]
    return body


def client(server: Server) -> AsyncClient:
    transport = AsyncTransport(
        api_key=KEY,
        base_url=BASE,
        data_api="v2",
        search_api="v2",
        max_retries=0,
        http_transport=httpx2.MockTransport(server),
    )
    return AsyncClient._over(Session(transport, Cache(None, enabled=False)))


def read(body: Mapping[str, Any], server: Server) -> AsyncAnswer:
    """`body` read as `search` reads it, acting through `server`."""
    conforms(body, "Answer")
    return answer_from_v2_body(
        body, question=body.get("question"), source=client(server)._current
    )


async def test_choosing_a_candidate_describes_its_dataset_in_place() -> None:
    asked = fixture("search-two-parts-candidates.json")
    chosen = fixture("probe-resubmit-candidate-chosen.json")
    candidate = asked["parts"][1]["candidates"][0]["dataset"]["id"]
    server = Server(served(described(candidate, chosen, 1)))
    answer = read(asked, server)
    assert isinstance(answer.parts[1], CandidatesPart)

    got = await answer.choose(0)

    assert server.calls() == [f"POST {RESOLVE}"]
    assert server.body(0) == {"base": candidate}
    sent_conform(server)
    assert got.raw["parts"][0] == asked["parts"][0]
    assert [type(part) for part in got.parts] == [DefinitePart, DefinitePart]
    assert got.datasets == (asked["parts"][0]["dataset"]["id"], candidate)
    assert got.complete
    assert got.status == "definite"
    assert got.question == answer.question
    assert got.sentence == " ".join(part.sentence or "" for part in got.parts)
    conforms(got.raw, "Answer")


async def test_a_chosen_answer_round_trips_format_4_and_chooses_again() -> None:
    asked = fixture("search-two-parts-candidates.json")
    chosen = fixture("probe-resubmit-candidate-chosen.json")
    candidate = asked["parts"][1]["candidates"][1]["dataset"]["id"]
    server = Server(served(described(candidate, chosen, 1)))
    answer = read(asked, server)

    saved = json.loads(answer.to_json())
    assert saved == {
        "format_version": 4,
        "question": asked["question"],
        "answer": asked,
    }
    revived = AsyncAnswer.from_json(answer.to_json(), client=client(server))
    assert revived == answer
    assert repr(revived) == repr(answer)

    got = await revived.choose(1, part=1)

    assert server.body(0) == {"base": candidate}
    again = AsyncAnswer.from_json(got.to_json(), client=client(Server()))
    assert again.datasets == got.datasets
    assert json.loads(again.to_json())["answer"] == got.raw


def test_format_4_carries_codes_one_per_part() -> None:
    body = fixture("search-codes.json")
    codes = ["DT.TDS.MLAT.CD", None, "XX.NOPE.CD"]
    text = json.dumps(
        {"format_version": 4, "question": None, "answer": body, "codes": codes}
    )
    revived = AsyncAnswer.from_json(text, client=client(Server()))
    assert json.loads(revived.to_json())["codes"] == codes
    assert [gap.part_index for gap in revived.gaps] == [2]


async def test_following_a_measure_alternative_describes_its_dataset() -> None:
    asked = fixture("search-1.json")
    measure = asked["parts"][0]["alternatives"][0]
    dataset = measure["dataset"]["id"]
    server = Server(served(described(dataset, asked, 0)))
    answer = read(asked, server)
    (alternative, *_) = answer.parts[0].alternatives

    got = await answer.follow(alternative)

    assert server.body(0) == {"base": dataset}
    sent_conform(server)
    assert got.datasets == (dataset,)


async def test_following_a_reading_on_a_no_data_part_describes_its_dataset() -> None:
    asked = copy.deepcopy(fixture("search-4.json"))
    reading = fixture("search-1.json")["parts"][0]["alternatives"][0]
    asked["parts"][1]["alternatives"] = [reading]
    conforms(asked, "Answer")
    dataset = reading["dataset"]["id"]
    server = Server(served(described(dataset, fixture("search-1.json"), 0)))
    answer = read(asked, server)
    part = answer.parts[1]
    assert isinstance(part, NoDataPart)
    assert part.refusal is not None
    assert part.refusal.alternatives == ()

    await answer.follow(part.alternatives[0])

    assert server.body(0) == {"base": dataset}


def with_unit_edit(body: dict[str, Any]) -> dict[str, Any]:
    """`body` with the contract example's constant-dollar scope alternative on
    its first part, its edit based on that part's dataset."""
    edited = copy.deepcopy(body)
    part = edited["parts"][0]
    part["alternatives"] = [
        {
            "relation": "scope",
            "axis": "unit",
            "label": "Constant 2022 US dollars",
            "active": False,
            "available": True,
            "edit": {
                "base": part["dataset"]["id"],
                "set": {
                    "unit": {"currency": "USD", "prices": "constant", "base_year": 2022}
                },
            },
        },
        {
            "relation": "scope",
            "axis": "unit",
            "label": "Current US dollars",
            "active": True,
            "available": True,
        },
    ]
    return edited


async def test_following_an_edit_stores_it_then_describes_the_new_dataset() -> None:
    asked = with_unit_edit(fixture("search-oda-deu-ken.json"))
    stored = {"id": EDITED, "kind": "base", "sentence": "Aid in constant dollars."}
    conforms(stored, "Dataset")
    server = Server(json_response(201, stored), served(described(EDITED, asked, 0)))
    answer = read(asked, server)

    got = await answer.follow(answer.parts[0].alternatives[0])

    assert server.calls() == [f"POST {DATASETS}", f"POST {RESOLVE}"]
    assert server.body(0) == asked["parts"][0]["alternatives"][0]["edit"]
    assert server.body(1) == {"base": EDITED}
    sent_conform(server)
    assert got.datasets == (EDITED,)


async def test_following_an_ask_posts_it_and_returns_the_new_answer() -> None:
    asked = copy.deepcopy(fixture("search-4.json"))
    refusal = asked["parts"][1]["refusal"]
    refusal["alternatives"] = [
        {"relation": "edit", "label": "Ask for ODA", "ask": {"question": "ODA"}}
    ]
    reply = fixture("probe-option-posted.json")
    server = Server(served(reply))
    answer = read(asked, server)
    part = answer.parts[1]
    assert isinstance(part, NoDataPart)
    assert part.refusal is not None

    got = await answer.follow(part.refusal.alternatives[0])

    assert server.body(0) == {"question": "ODA"}
    sent_conform(server)
    assert got.question == "ODA"
    assert got.raw == reply


async def test_choosing_a_no_data_option_posts_its_ask() -> None:
    asked = copy.deepcopy(fixture("search-4.json"))
    asked["parts"][1]["refusal"]["alternatives"] = [
        {"relation": "edit", "label": "Ask for ODA", "ask": {"question": "ODA"}}
    ]
    server = Server(served(fixture("probe-option-posted.json")))
    answer = read(asked, server)

    await answer.choose(0, part=1)

    assert server.body(0) == {"question": "ODA"}
    sent_conform(server)


@pytest.mark.parametrize(
    ("alternative", "message"),
    [
        (1, "reads already"),
        (
            {"relation": "scope", "axis": "source", "label": "OECD CRS"},
            "not an alternative",
        ),
    ],
)
async def test_an_alternative_that_cannot_be_followed_sends_nothing(
    alternative: int | dict[str, Any], message: str
) -> None:
    asked = with_unit_edit(fixture("search-oda-deu-ken.json"))
    server = Server()
    answer = read(asked, server)
    given = (
        answer.parts[0].alternatives[alternative]
        if isinstance(alternative, int)
        else Alternative(
            relation="scope", label="OECD CRS", axis="source", raw=alternative
        )
    )
    with pytest.raises(InvalidRequestError, match=message) as caught:
        await answer.follow(given)
    assert caught.value.code == "choice_invalid"
    assert server.requests == []


async def test_fetch_reads_the_one_dataset_through_the_v2_version_path() -> None:
    asked = fixture("search-oda-deu-ken.json")
    dataset = asked["parts"][0]["dataset"]["id"]
    server = Server(
        json_response(200, facts(dataset=dataset)), redirect(), parquet(FILE)
    )
    answer = read(asked, server)

    with pytest.warns(SearchWarning, match="bilateral"):
        got = await answer.fetch()

    assert server.calls() == [
        f"POST {DATASETS}/{dataset}/versions",
        f"GET {DATASETS}/{dataset}/versions/{facts()['id']}/data",
        f"GET {SIGNED.split('?')[0]}",
    ]
    assert server.body(0) == {}
    (member,) = got.members
    assert member.spec.spec_id == dataset
    assert got.complete
    assert got.question == answer.question


@pytest.mark.parametrize(
    "options",
    [
        {"window": "latest"},
        {"entities": {"destination": ["country/NGA"]}},
        {"facets": {}},
        {"currency": "EUR"},
        {"layout": "long"},
        {"party_totals": True},
        {"progress": False},
    ],
    ids=lambda options: next(iter(options)),
)
async def test_fetch_refuses_what_has_no_v2_form_before_any_request(
    options: dict[str, Any],
) -> None:
    server = Server()
    answer = read(fixture("search-oda-deu-ken.json"), server)
    with pytest.raises(InvalidRequestError, match=next(iter(options))) as caught:
        await answer.fetch(**options)
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_fetch_of_several_datasets_names_one_fetch_each() -> None:
    server = Server()
    answer = read(fixture("probe-resubmit-candidate-chosen.json"), server)
    assert len(answer.datasets) == 2
    assert repr(answer).splitlines()[-1] == (
        "  Fetch each dataset: client.fetch(answer.datasets[0]), "
        "client.fetch(answer.datasets[1])"
    )
    with pytest.raises(InvalidRequestError, match=r"answer\.datasets\[1\]") as caught:
        await answer.fetch()
    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_a_partial_fetch_saves_gaps_that_load() -> None:
    asked = fixture("search-codes.json")
    dataset = asked["parts"][0]["dataset"]["id"]
    server = Server(
        json_response(200, facts(dataset=dataset)), redirect(), parquet(FILE)
    )
    # Part 0 and the no-data part, so one dataset is fetched and one gap left.
    answer = answer_from_v2_body(
        {**asked, "parts": [asked["parts"][0], asked["parts"][2]]},
        question=None,
        source=client(server)._current,
        codes=["DT.TDS.MLAT.CD", "XX.NOPE.CD"],
    )
    assert [gap.part_index for gap in answer.gaps] == [1]

    got = await answer.fetch(partial=True)

    assert got.missing == answer.gaps

    def read_back(gaps: Any) -> list[tuple[Any, ...]]:
        return [
            (gap.part_index, gap.kind, gap.message, gap.part.status, gap.part.reason)
            for gap in gaps
        ]

    assert read_back(load(got.to_bytes()).missing) == read_back(got.missing)
    provenance = Provenance.from_json(got.provenance.to_json())
    assert read_back(provenance.missing) == read_back(got.missing)


@pytest.mark.parametrize(
    "change",
    [
        {"parts": []},
        {"parts": None},
        {"status": "maybe"},
        {"parts": [{"question": "aid"}]},
    ],
    ids=["no parts", "parts null", "unknown status", "part without status"],
)
def test_a_malformed_answer_is_a_contract_violation(change: dict[str, Any]) -> None:
    body = {**fixture("search-oda-deu-ken.json"), **change}
    with pytest.raises(ContractError) as caught:
        answer_from_v2_body(body, question=None, source=client(Server())._current)
    assert caught.value.code == "contract_violation"


def test_format_4_keeps_the_trace_id() -> None:
    asked = fixture("search-two-parts-candidates.json")
    answer = answer_from_v2_body(
        asked,
        question=asked["question"],
        source=client(Server())._current,
        trace_id="trace-4f8Kq2",
    )
    revived = AsyncAnswer.from_json(answer.to_json(), client=client(Server()))
    assert revived.trace_id == "trace-4f8Kq2"
    assert revived.raw == asked
    assert revived.to_json() == answer.to_json()


def test_a_declined_answer_saves_no_codes() -> None:
    declined = fixture("search-declined.json")
    answer = answer_from_v2_body(
        declined,
        question=None,
        source=client(Server())._current,
        codes=["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
    )
    assert "codes" not in json.loads(answer.to_json())
    revived = AsyncAnswer.from_json(answer.to_json(), client=client(Server()))
    assert revived.kind == "declined"


async def test_a_chosen_candidate_is_checked_against_no_code() -> None:
    asked = fixture("search-two-parts-candidates.json")
    chosen = fixture("probe-resubmit-candidate-chosen.json")
    candidate = asked["parts"][1]["candidates"][0]["dataset"]["id"]
    server = Server(served(described(candidate, chosen, 1)))
    answer = answer_from_v2_body(
        asked,
        question=None,
        source=client(server)._current,
        codes=[None, "DT.TDS.MLAT.CD"],
    )

    got = await answer.choose(0)

    assert got.complete
    assert got._codes == (None, None)


async def test_a_part_in_place_keeps_both_answers_warnings_and_drops_its_next() -> None:
    asked = fixture("search-two-parts-candidates.json")
    chosen = fixture("probe-resubmit-candidate-chosen.json")
    candidate = asked["parts"][1]["candidates"][0]["dataset"]["id"]
    kept = {"code": "kept", "severity": "warn", "detail": "Of the question."}
    added = {"code": "added", "severity": "warn", "detail": "Of the dataset."}
    run_steps = {"tool": "run_steps", "method": "POST", "href": "/v2/datasets"}
    other = {"method": "GET", "href": "/v2/datasets"}
    stepped = copy.deepcopy(asked)
    stepped["parts"][1]["steps"] = [{"verb": "rank", "phrase": "top 5"}]
    stepped["warnings"] = [kept]
    stepped["next"] = [run_steps, other]
    description = {**described(candidate, chosen, 1), "warnings": [kept, added]}
    server = Server(served(description))
    answer = read(stepped, server)

    got = await answer.choose(0)

    assert got.raw["warnings"] == [kept, added]
    assert [notice.code for notice in got.warnings] == ["kept", "added"]
    assert got.raw["next"] == [other]
    conforms(got.raw, "Answer")
