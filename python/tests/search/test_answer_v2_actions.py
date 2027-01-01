"""Tests for the actions on an answer from `/v2/search/resolve`: `choose`,
`follow`, `fetch`, and `to_json` and `from_json` at format 4.

The answers are the generated fixtures in `tests/data-v2/`. Route 5
(`POST /v2/datasets`) is served from the contract's own example of a scope
alternative's edit. Every request body the client sends and every body the mock
answers is checked against the strict contract.
"""

import copy
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import jsonschema
import pyarrow.parquet as pq
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import (
    ContractError,
    InvalidRequestError,
    SearchWarning,
)
from dfo._core.types import (
    Alternative,
    CandidatesPart,
    DefinitePart,
    FormatError,
    NoDataPart,
)
from dfo._datasets.bundle import load
from dfo._datasets.dataset import Provenance
from dfo._http.transport import AsyncTransport, Session
from dfo._search.answer import AsyncAnswer
from dfo._search.answer_v2 import answer_from_v2_body, replace_part
from tests._async.datasets.test_v2 import FIRST_EDIT, EditServer, v2_client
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
from tests._replies import STRICT_CONTRACT
from tests._versions import FILE, VersionServer, facts

pytestmark = pytest.mark.anyio

V2_DATA = DATA.parent / "data-v2"
V2 = f"{ORIGIN}/v2"
RESOLVE = f"{V2}/search/resolve"
DATASETS = f"{V2}/datasets"
KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"
SCHEMAS = json.loads(STRICT_CONTRACT.read_text())["components"]
# The dataset an edit stores, as route 5 names it.
EDITED = "spec_8e410000000000000000000000000001"
# The request schema of each `/v2` route a test posts to.
REQUESTS = {
    RESOLVE: "AnswerRequest",
    DATASETS: "DatasetCreateRequest",
}


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


def fixture(name: str) -> dict[str, Any]:
    return json.loads((V2_DATA / name).read_text())


def conforms(value: object, schema: str) -> None:
    """Check `value` against a schema of the strict contract."""
    jsonschema.Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": SCHEMAS}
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
    generated answer, moved to `dataset` and to index 0, its question the
    dataset's id."""
    part = copy.deepcopy(dict(like["parts"][index]))
    part["index"] = 0
    part["dataset"] = {"id": dataset, "href": f"/v2/datasets/{dataset}"}
    part["question"] = dataset
    part.pop("alternatives", None)
    body = {
        "release": like["release"],
        "question": dataset,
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
        max_retries=0,
        http_transport=httpx2.MockTransport(server),
    )
    return AsyncClient._over(Session(transport))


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
    # The part keeps the words it was asked by.
    assert got.parts[1].variable_text == answer.parts[1].variable_text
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
    stored = {
        "id": EDITED,
        "kind": "base",
        "sentence": "Aid in constant dollars.",
        "latest_version": None,
        "links": {"versions": f"/v2/datasets/{EDITED}/versions"},
    }
    conforms(stored, "Dataset")
    server = Server(json_response(201, stored), served(described(EDITED, asked, 0)))
    answer = read(asked, server)

    got = await answer.follow(answer.parts[0].alternatives[0])

    assert server.calls() == [f"POST {DATASETS}", f"POST {RESOLVE}"]
    assert server.body(0) == asked["parts"][0]["alternatives"][0]["edit"]
    assert server.body(1) == {"base": EDITED}
    sent_conform(server)
    assert got.datasets == (EDITED,)


async def test_following_an_ask_reads_its_one_part_answer_in_place() -> None:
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
    assert got.question == answer.question
    assert got.raw["parts"] == [asked["parts"][0], {**reply["parts"][0], "index": 1}]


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


def with_part_option(body: dict[str, Any], index: int) -> dict[str, Any]:
    """`body` with an option on its no-data part `index` whose ask is one part."""
    asked = copy.deepcopy(body)
    asked["parts"][index]["refusal"]["alternatives"] = [
        {
            "relation": "edit",
            "label": "Congo Republic",
            "ask": {"parts": [{"text": "population", "code": "SP.POP.TOTL"}]},
        }
    ]
    return asked


async def test_choosing_an_option_replaces_that_part_and_keeps_the_others() -> None:
    """The review's two-part case: an option chosen on part 1 keeps part 0's
    reading, and the reply's one part takes part 1's place."""
    asked = with_part_option(fixture("search-4.json"), 1)
    reply = described(
        fixture("search-1.json")["parts"][0]["dataset"]["id"],
        fixture("search-1.json"),
        0,
    )
    server = Server(served(reply))
    answer = read(asked, server)

    got = await answer.choose(0, part=1)

    assert server.body(0) == {"parts": [{"text": "population", "code": "SP.POP.TOTL"}]}
    sent_conform(server)
    assert got.raw["parts"][0] == asked["parts"][0]
    assert got.raw["parts"][1] == {**reply["parts"][0], "index": 1}
    assert got.question == answer.question
    # The ask names a code that the reply's part does not, so that part is a gap.
    assert got._codes == (None, "SP.POP.TOTL")
    assert [gap.part_index for gap in got.gaps] == [1]
    conforms(got.raw, "Answer")


async def test_an_option_ask_answered_with_several_parts_is_a_new_answer() -> None:
    asked = copy.deepcopy(fixture("search-4.json"))
    asked["parts"][1]["refusal"]["alternatives"] = [
        {"relation": "edit", "label": "Both", "ask": {"question": "aid and debt"}}
    ]
    reply = fixture("probe-resubmit-candidate-chosen.json")
    server = Server(served(reply))
    answer = read(asked, server)

    got = await answer.choose(0, part=1)

    assert got.raw == reply
    assert got.question == "aid and debt"
    assert len(server.requests) == 1


async def test_an_ask_of_two_coded_parts_answered_with_one_is_a_violation() -> None:
    asked = with_part_option(fixture("search-4.json"), 1)
    alternative = asked["parts"][1]["refusal"]["alternatives"][0]
    alternative["ask"] = {
        "parts": [
            {"text": "population", "code": "SP.POP.TOTL"},
            {"text": "debt", "code": "DT.TDS.DECT.CD"},
        ]
    }
    reply = described(EDITED, fixture("search-1.json"), 0)
    server = Server(served(reply))
    answer = read(asked, server)

    with pytest.raises(ContractError) as caught:
        await answer.choose(0, part=1)

    assert caught.value.code == "contract_violation"


async def test_a_code_ask_answered_with_another_number_of_parts_is_a_violation() -> (
    None
):
    asked = with_part_option(fixture("search-4.json"), 1)
    server = Server(served(fixture("probe-resubmit-candidate-chosen.json")))
    answer = read(asked, server)

    with pytest.raises(ContractError) as caught:
        await answer.choose(0, part=1)

    assert caught.value.code == "contract_violation"


async def test_an_option_asked_by_code_is_checked_against_its_code() -> None:
    asked = with_part_option(fixture("search-4.json"), 1)
    reply = described(
        fixture("search-1.json")["parts"][0]["dataset"]["id"],
        fixture("search-1.json"),
        0,
    )
    server = Server(served(reply))
    answer = answer_from_v2_body(
        asked,
        question=None,
        source=client(server)._current,
        codes=["DT.TDS.DECT.CD", "XX.NOPE.CD"],
    )

    got = await answer.choose(0, part=1)

    assert got._codes == ("DT.TDS.DECT.CD", "SP.POP.TOTL")


@pytest.mark.parametrize("exact", [False, True])
async def test_an_option_asked_by_code_in_an_answer_to_words_checks_the_reply(
    exact: bool,
) -> None:
    """The review's probe: a question in words carries no codes, and the
    option's ask names one, so the reply is checked against it."""
    asked = with_part_option(fixture("search-4.json"), 1)
    reply = described(EDITED, fixture("search-1.json"), 0)
    reply["parts"][0]["names"] = [
        {"kind": "code", "text": "SP.POP.TOTL", "exact": exact}
    ]
    server = Server(served(reply))
    answer = AsyncAnswer.from_json(
        json.dumps({"format_version": 4, "question": "q", "answer": asked}),
        client=client(server),
    )

    got = await answer.choose(0, part=1)

    assert server.body(0) == {"parts": [{"text": "population", "code": "SP.POP.TOTL"}]}
    assert [gap.part_index for gap in got.gaps] == ([] if exact else [1])
    assert got.complete is exact
    revived = AsyncAnswer.from_json(got.to_json(), client=client(Server()))
    assert [gap.part_index for gap in revived.gaps] == ([] if exact else [1])


async def test_an_alternative_binds_to_its_own_part_over_an_equal_earlier_one() -> None:
    asked = copy.deepcopy(fixture("search-4.json"))
    source = fixture("search-1.json")
    reading = source["parts"][0]["alternatives"][0]
    for part in asked["parts"]:
        part["alternatives"] = [copy.deepcopy(reading)]
    conforms(asked, "Answer")
    dataset = reading["dataset"]["id"]
    server = Server(
        served(described(dataset, source, 0)), served(described(dataset, source, 0))
    )
    answer = read(asked, server)
    supplied = answer.parts[1].alternatives[0]
    assert supplied == answer.parts[0].alternatives[0]

    got = await answer.follow(supplied)

    assert server.body(0) == {"base": dataset}
    assert got.raw["parts"][0] == asked["parts"][0]
    assert got.raw["parts"][1]["status"] == "definite"
    copied = copy.deepcopy(supplied)
    with pytest.raises(InvalidRequestError, match="part 0 and part 1") as caught:
        await answer.follow(copied)
    assert caught.value.code == "choice_invalid"
    assert len(server.requests) == 1
    named = await answer.follow(copied, part=1)
    assert named.raw["parts"][0] == asked["parts"][0]


async def test_follow_posts_the_stored_action_over_an_equal_looking_copy() -> None:
    """An alternative whose object differs is another alternative: Python
    equality includes it, so a lookalike with another edit is refused."""
    asked = with_unit_edit(fixture("search-oda-deu-ken.json"))
    server = Server()
    answer = read(asked, server)
    stored = answer.parts[0].alternatives[0]
    forged = replace(stored, raw={**stored.raw, "edit": {"base": EDITED}})
    assert forged != stored

    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow(forged)

    assert caught.value.code == "choice_invalid"
    assert server.requests == []


async def test_alternative_equality_reads_raw_as_canonical_json() -> None:
    """A raw with its members in another order is the same alternative; one
    whose member is `1` for `true` is another, as in TypeScript."""
    asked = with_unit_edit(fixture("search-oda-deu-ken.json"))
    server = Server()
    answer = read(asked, server)
    stored = answer.parts[0].alternatives[0]
    reordered = replace(stored, raw=dict(reversed(list(stored.raw.items()))))
    assert reordered == stored
    assert hash(reordered) == hash(stored)
    assert stored.raw["available"] is True
    other = replace(stored, raw={**stored.raw, "available": 1})
    assert other != stored

    with pytest.raises(InvalidRequestError) as caught:
        await answer.follow(other)

    assert caught.value.code == "choice_invalid"
    assert server.requests == []


async def test_an_answer_a_choice_settled_fetches_both_datasets() -> None:
    asked = fixture("search-two-parts-candidates.json")
    chosen = fixture("probe-resubmit-candidate-chosen.json")
    candidate = asked["parts"][1]["candidates"][0]["dataset"]["id"]
    server = Server(served(described(candidate, chosen, 1)))
    answer = read(asked, server)

    got = await answer.choose(0)

    assert len(got.datasets) == 2
    versions = VersionServer()
    revived = AsyncAnswer.from_json(got.to_json(), client=v2_client(versions))
    data = await revived.fetch()
    assert tuple(member.spec.spec_id for member in data.members) == got.datasets


def test_replace_part_keeps_every_other_part() -> None:
    asked = fixture("search-two-parts-candidates.json")
    reply = described("spec_" + "1" * 32, fixture("search-1.json"), 0)
    replaced = replace_part(asked, 1, reply)
    assert replaced["parts"][0] == asked["parts"][0]
    assert replaced["parts"][1]["dataset"]["id"] == "spec_" + "1" * 32
    assert replaced["parts"][1]["index"] == 1
    assert replaced["status"] == "definite"
    assert "sentence" not in replaced
    assert asked["parts"][1]["status"] == "candidates"


@pytest.mark.parametrize(
    ("kept", "reply_release", "release", "as_of"),
    [
        ([0, 1], "a" * 64, "a" * 64, "2026-12-14"),
        ([1], "b" * 64, "b" * 64, "2026-12-15"),
    ],
    ids=["same release", "only part replaced"],
)
def test_replace_part_reads_release_and_day_from_the_parts(
    kept: list[int], reply_release: str, release: str | None, as_of: str | None
) -> None:
    """The top-level `release` is the shared one, and `as_of` holds only when
    every part was read on that day."""
    whole = fixture("search-two-parts-candidates.json")
    asked = {
        **whole,
        "release": "a" * 64,
        "as_of": "2026-12-14",
        "parts": [whole["parts"][index] for index in kept],
    }
    reply = {
        **described("spec_" + "1" * 32, fixture("search-1.json"), 0),
        "release": reply_release,
        "as_of": "2026-12-14" if reply_release == "a" * 64 else "2026-12-15",
    }

    replaced = replace_part(asked, len(kept) - 1, reply)

    assert replaced.get("release") == release
    assert replaced.get("as_of") == as_of
    conforms(replaced, "Answer")


def test_replace_part_refuses_a_reply_read_against_another_release() -> None:
    """Parts of two releases cannot share one answer, whose `release` is
    required."""
    whole = fixture("search-two-parts-candidates.json")
    asked = {**whole, "release": "a" * 64, "as_of": "2026-12-14"}
    reply = {
        **described("spec_" + "1" * 32, fixture("search-1.json"), 0),
        "release": "r" * 64,
        "as_of": "2026-12-15",
    }

    with pytest.raises(InvalidRequestError) as caught:
        replace_part(asked, 1, reply)

    assert caught.value.code == "choice_invalid"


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


async def test_fetch_refuses_another_layout_unsent() -> None:
    server = Server()
    answer = read(fixture("search-oda-deu-ken.json"), server)

    with pytest.raises(InvalidRequestError) as caught:
        await answer.fetch(layout="long")  # ty: ignore[invalid-argument-type]

    assert caught.value.code == "invalid_argument"
    assert server.requests == []


async def test_fetch_stacks_every_dataset_of_an_answer() -> None:
    server = VersionServer()
    answer = answer_from_v2_body(
        fixture("probe-resubmit-candidate-chosen.json"),
        question="aid and debt",
        source=v2_client(server)._current,
    )
    assert len(answer.datasets) == 2
    assert repr(answer).splitlines()[-1] == "  Fetch: answer.fetch()"

    data = await answer.fetch()

    assert tuple(member.spec.spec_id for member in data.members) == answer.datasets
    assert data.sources == tuple(f"The source of {one}" for one in answer.datasets)
    assert data.question == "aid and debt"
    asked = [(part.variable_text,) for part in answer.parts]
    assert [member.parts for member in data.members] == asked
    assert data.to_arrow().column("part").to_pylist() == [
        words for (words,) in asked for _ in range(2)
    ]


async def test_members_that_answer_the_same_words_are_told_apart_by_sentence() -> None:
    body = fixture("probe-resubmit-candidate-chosen.json")
    body["parts"] = [{**part, "question": "aid"} for part in body["parts"]]
    answer = answer_from_v2_body(
        body, question=None, source=v2_client(VersionServer())._current
    )

    data = await answer.fetch()

    assert [member.parts for member in data.members] == [("aid",), ("aid",)]
    labels = list(dict.fromkeys(data.to_arrow().column("part").to_pylist()))
    assert labels == [member.sentence for member in data.members]
    assert len(set(labels)) == 2


@pytest.mark.parametrize("second", ["education ODA", None])
async def test_parts_that_share_a_dataset_share_a_member_that_names_them(
    second: str | None, tmp_path: Path
) -> None:
    """In query order, a part without words adding none, and a file and a
    provenance record keep them."""
    body = fixture("probe-resubmit-candidate-chosen.json")
    health, debt = body["parts"]
    folded = {**health, "index": 2}
    folded.pop("question", None)
    if second is not None:
        folded["question"] = second
    body["parts"] = [{**health, "question": "health ODA"}, debt, folded]
    answer = answer_from_v2_body(
        body, question=None, source=v2_client(VersionServer())._current
    )

    data = await answer.fetch()

    named = ("health ODA",) if second is None else ("health ODA", second)
    assert [member.parts for member in data.members] == [named, (debt["question"],)]
    labels = ["; ".join(named), debt["question"]]
    assert list(dict.fromkeys(data.to_arrow().column("part").to_pylist())) == labels
    path = tmp_path / "saved.parquet"
    data.save(path)
    loaded = load(path)
    assert loaded.members == data.members
    assert loaded.provenance == data.provenance
    assert Provenance.from_json(data.provenance.to_json()) == data.provenance


async def test_datasets_an_edit_makes_one_share_a_member() -> None:
    class OneEdit(EditServer):
        def dataset(self, spec_id: str) -> dict[str, Any]:
            return super().dataset(FIRST_EDIT)

    answer = answer_from_v2_body(
        fixture("probe-resubmit-candidate-chosen.json"),
        question=None,
        source=v2_client(OneEdit())._current,
    )

    data = await answer.fetch(window=(2015, 2020))

    (member,) = data.members
    assert member.parts == tuple(part.variable_text for part in answer.parts)


@pytest.mark.parametrize(
    ("damaged", "pointer"),
    [
        ([], "/dfo.version_parts"),
        ([["a"], "b"], "/dfo.version_parts/1"),
        ([["a"], [""]], "/dfo.version_parts/1/0"),
    ],
)
async def test_a_saved_file_with_damaged_parts_is_refused(
    damaged: list[Any], pointer: str, tmp_path: Path
) -> None:
    answer = answer_from_v2_body(
        fixture("probe-resubmit-candidate-chosen.json"),
        question=None,
        source=v2_client(VersionServer())._current,
    )
    path = tmp_path / "saved.parquet"
    (await answer.fetch()).save(path)
    table = pq.read_table(path)
    metadata = {
        **table.schema.metadata,
        b"dfo.version_parts": json.dumps(damaged).encode(),
    }
    pq.write_table(table.replace_schema_metadata(metadata), path)

    with pytest.raises(FormatError) as caught:
        load(path)
    assert (caught.value.reason, caught.value.pointer) == ("format_invalid", pointer)


async def test_a_narrowed_fetch_edits_every_dataset_before_it_builds() -> None:
    server = EditServer()
    answer = answer_from_v2_body(
        fixture("probe-resubmit-candidate-chosen.json"),
        question=None,
        source=v2_client(server)._current,
    )

    data = await answer.fetch(window=(2015, 2020), party_totals=True)

    window = {"kind": "range", "from": 2015, "to": 2020}
    assert server.edits == [
        {"base": dataset, "set": {"window": window, "party_totals": "kept"}}
        for dataset in answer.datasets
    ]
    assert [request.url.path for request in server.requests[:3]] == [
        "/v2/datasets",
        "/v2/datasets",
        f"/v2/datasets/{FIRST_EDIT}/versions",
    ]
    assert len(data.members) == 2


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
        {"status": 7},
        {"parts": [{"question": "aid"}]},
    ],
    ids=["no parts", "parts null", "status not a string", "part without status"],
)
def test_a_malformed_answer_is_a_contract_violation(change: dict[str, Any]) -> None:
    body = {**fixture("search-oda-deu-ken.json"), **change}
    with pytest.raises(ContractError) as caught:
        answer_from_v2_body(body, question=None, source=client(Server())._current)
    assert caught.value.code == "contract_violation"


def test_an_unlisted_answer_status_reads_as_mixed() -> None:
    body = {**fixture("search-oda-deu-ken.json"), "status": "partial"}
    answer = answer_from_v2_body(body, question=None, source=client(Server())._current)
    assert answer.status == "mixed"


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
    derive = {
        "method": "POST",
        "href": "/v2/datasets",
        "body_schema": "DatasetCreateRequest",
    }
    others = [
        {"method": "GET", "href": "/v2/datasets"},
        {
            "method": "POST",
            "href": "/v2/datasets",
            "body": {"spec_id": candidate},
        },
    ]
    stepped = copy.deepcopy(asked)
    stepped["parts"][1]["steps"] = [{"verb": "rank", "phrase": "top 5"}]
    stepped["warnings"] = [kept]
    stepped["next"] = [derive, *others]
    description = {**described(candidate, chosen, 1), "warnings": [kept, added]}
    server = Server(served(description))
    answer = read(stepped, server)

    got = await answer.choose(0)

    assert got.raw["warnings"] == [kept, added]
    assert [notice.code for notice in got.warnings] == ["kept", "added"]
    assert got.raw["next"] == others
    conforms(got.raw, "Answer")
