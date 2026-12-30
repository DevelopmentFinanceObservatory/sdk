"""The live journey: thirteen steps against the DFO API at `DFO_BASE_URL`, its `/v2`.

Marked `live` and deselected by default; run it with `pytest -m live`. Each step
asserts on what the wire carries: codes, ids, digests, row counts and years. The place
choice skips with what the server served when it offers no option. The client sends no
key, so step 13 checks that a pin asks for one.

`DFO_E2E_DIR` names a directory shared with the TypeScript journey: step 10
writes the ref it fetched there as `ref-python.json` and its provenance as
`provenance-python.json`, and reads back `ref-typescript.json` and
`provenance-typescript.json` when they exist.

`DFO_E2E_ID_TOKEN`, when set, is a Google ID token the client sends, for a target
Cloud Run keeps private.
"""

import json
import os
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from referencing import Registry, Resource

import dfo
from dfo import Answer, Client, Dataset, DatasetRef, Provenance, analysis
from dfo.errors import (
    AuthenticationError,
    IncompleteAnswerError,
    InvalidRequestError,
    NotFoundError,
)
from dfo.types import VersionRefMember
from tests._data import CONTRACT
from tests.e2e.cloud_run import id_token_headers

pytestmark = pytest.mark.live

DEFINITE = "ODA disbursements from Germany to Nigeria for basic health care"
# The step needs a question Search reads several ways.
CANDIDATES = "government education spending Kenya"
MIXED = "debt service of Kenya and the price of tea in Kenya"
SEVERAL = (
    "ODA disbursements for health and for education from Germany to Kenya, "
    "and GDP of Kenya"
)
PLACE = "ODA disbursements from Germany to Congo"
# A flow Search reads in US dollars that converts to euros at constant prices.
CONVERTED = "bilateral ODA from Germany to Kenya 2015 to 2022"
# Two IDS codes DFO holds as their series alone, and one no source holds.
CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"]
FRAME_COLUMNS = {"stat_var", "time_period", "value", "unit"}
WINDOW = (2020, 2023)
UNKNOWN_VERSION = "cv_" + "0" * 32

SPEC_ID = re.compile(r"spec_[0-9a-f]{32}")
CONTENT_VERSION = re.compile(r"cv_[0-9a-f]{32}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


@pytest.fixture(scope="module")
def base_url() -> str:
    url = os.environ.get("DFO_BASE_URL")
    if not url:
        pytest.fail("DFO_BASE_URL is unset; the live journey needs a deployed API")
    return url


@pytest.fixture(scope="module")
def client(base_url: str) -> Iterator[Client]:
    with Client(api_key=False, base_url=base_url, headers=id_token_headers()) as client:
        yield client


@pytest.fixture(scope="module")
def definite(client: Client) -> Answer:
    return client.search(DEFINITE)


@pytest.fixture(scope="module")
def dataset(definite: Answer) -> Dataset:
    return definite.fetch()


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)
    monkeypatch.setenv("DFO_PROGRESS", "0")


def _facts(client: Client, dataset: str, version: str) -> dict[str, Any]:
    """What the server says of a stored version."""
    path = f"/datasets/{dataset}/versions/{version}"
    return client.request("GET", path).json()


def _definition(client: Client, dataset: str) -> dict[str, Any]:
    """What the server says a dataset holds. A version's sentence is its title, which
    states no years and no unit, so they are read here."""
    return client.request("GET", f"/datasets/{dataset}").json()["definition"]


def _version(data: Dataset) -> tuple[str, str]:
    """The dataset and version ids the one member of `data.ref` names."""
    (member,) = data.ref.members
    assert isinstance(member, VersionRefMember)
    return member.dataset, member.version


def _wire_parts(answer: Answer) -> list[Mapping[str, Any]]:
    return answer.raw["parts"]


def _versions(members: Any) -> list[tuple[str, str, str]]:
    return [(m.spec.spec_id, m.content_version, m.digest) for m in members]


def _values(data: Dataset) -> list[tuple[str, float]]:
    """Each row's period and value, in an order both sides of a comparison share."""
    rows = data.to_arrow().select(["time_period", "value"]).to_pylist()
    return sorted((row["time_period"], row["value"]) for row in rows)


def test_01_search_answers_definite(definite: Answer) -> None:
    (part,) = _wire_parts(definite)
    assert definite.raw["status"] == part["status"] == definite.status == "definite"
    assert definite.sentence == definite.raw["sentence"]
    assert SPEC_ID.fullmatch(part["dataset"]["id"])
    assert definite.datasets == (part["dataset"]["id"],)


def test_02_fetch_reads_back_by_ref(
    client: Client, definite: Answer, dataset: Dataset
) -> None:
    (member,) = dataset.members
    dataset_id, version = _version(dataset)
    facts = _facts(client, dataset_id, version)
    assert (dataset_id,) == definite.datasets
    assert (facts["dataset"]["id"], facts["id"]) == (dataset_id, version)
    assert (member.spec.spec_id, member.content_version) == (dataset_id, version)
    assert CONTENT_VERSION.fullmatch(version)
    digests = {file.get("sha256") for file in facts["files"].values()}
    assert member.digest.removeprefix("sha256:") in digests
    assert 0 < len(dataset) == facts["coverage"]["rows"]
    assert set(dataset.to_arrow().column_names) >= FRAME_COLUMNS
    assert member.sentence == facts["sentence"]

    ref = DatasetRef.from_json(dataset.ref.to_json())
    assert ref == dataset.ref

    # The ref is read again from the server, its bytes checked against the
    # digest the version's facts name.
    again = client.fetch(ref)
    assert _versions(again.members) == _versions(dataset.members)
    assert len(again) == len(dataset)


def test_03_candidates_raise_and_a_choice_fetches(client: Client) -> None:
    answer = client.search(CANDIDATES)
    (part,) = _wire_parts(answer)
    assert part["status"] == "candidates"
    ids = [candidate["dataset"]["id"] for candidate in part["candidates"]]
    assert len(ids) >= 2

    with pytest.raises(IncompleteAnswerError) as caught:
        answer.fetch()
    assert caught.value.code == "answer_incomplete"
    numbered = re.findall(r"^ +\[(\d+)\] ", str(caught.value), re.MULTILINE)
    assert numbered == [str(i) for i in range(len(ids))]

    data = answer.choose(0).fetch()
    assert len(data) > 0
    assert [m.spec.spec_id for m in data.members] == [ids[0]]


def test_04_a_mixed_answer_raises_then_fetches_partial(client: Client) -> None:
    answer = client.search(MIXED)
    statuses = [part["status"] for part in _wire_parts(answer)]
    assert len(statuses) == 2
    assert statuses.count("definite") == 1
    answered = statuses.index("definite")

    with pytest.raises(IncompleteAnswerError) as caught:
        answer.fetch()
    assert caught.value.code == "answer_incomplete"

    data = answer.fetch(partial=True)
    (member,) = data.members
    assert member.spec.spec_id == _wire_parts(answer)[answered]["dataset"]["id"]
    assert data.complete is False
    assert [gap.part_index for gap in data.missing] == [1 - answered]
    assert len(data) > 0


def test_05_several_readings_stack_into_one_dataset(client: Client) -> None:
    answer = client.search(SEVERAL)
    parts = _wire_parts(answer)
    assert {part["status"] for part in parts} == {"definite"}
    distinct = list(dict.fromkeys(part["dataset"]["id"] for part in parts))
    assert len(distinct) >= 2

    data = answer.fetch()
    table = data.to_arrow()
    assert table.column_names[0] == "part"
    assert [m.spec.spec_id for m in data.members] == distinct
    asked = [
        tuple(part["question"] for part in parts if part["dataset"]["id"] == each)
        for each in distinct
    ]
    assert [m.parts for m in data.members] == asked
    labels = ["; ".join(m.parts) for m in data.members]
    counts = Counter(table.column("part").to_pylist())
    assert list(counts) == labels
    assert all(counts.values())
    assert sum(counts.values()) == len(data)


def test_06_a_calculation_is_a_dataset_of_its_own(
    client: Client, dataset: Dataset
) -> None:
    dataset_id, version = _version(dataset)
    last = max(period for period, _ in _values(dataset))
    data = client.fetch(
        analysis.filter(dataset.ref, where=("period", ">=", int(last) - 2))
    )
    expected = [row for row in _values(dataset) if int(row[0]) >= int(last) - 2]
    assert _values(data) == expected

    computed_id, computed_version = _version(data)
    assert SPEC_ID.fullmatch(computed_id)
    assert computed_id != dataset_id
    # The calculation read the exact version its input ref names.
    inputs = _facts(client, computed_id, computed_version)["inputs"]
    assert list(inputs.values()) == [version]

    again = client.fetch(DatasetRef.from_json(data.ref.to_json()))
    assert _versions(again.members) == _versions(data.members)


def test_07_a_place_choice_answers_definite(client: Client) -> None:
    answer = client.search(PLACE)
    (gap,) = answer.gaps
    assert gap.kind == "choice"
    if not gap.options:
        refusal = _wire_parts(answer)[gap.part_index]["refusal"]
        pytest.skip(
            f"Search offers no option for the place choice: {refusal['code']}, "
            f"{refusal['detail']}"
        )
    # An option is the reading of one of the two countries, named in its sentence.
    (option,) = [
        each.label or ""
        for each in gap.options
        if "Democratic Republic of the Congo" in (each.label or "")
    ]
    chosen = answer.choose(option, part=gap.part_index)
    assert chosen.status == "definite"
    (part,) = _wire_parts(chosen)
    assert "country/COD" in [name.get("node") for name in part["names"]]


def test_08_a_window_narrows_to_a_new_spec(client: Client, definite: Answer) -> None:
    data = client.fetch(definite.datasets[0], window=WINDOW)
    (member,) = data.members
    dataset_id, version = _version(data)
    assert SPEC_ID.fullmatch(dataset_id)
    assert dataset_id != definite.datasets[0]
    assert len(data) == _facts(client, dataset_id, version)["coverage"]["rows"] > 0
    years = {int(period) for period, _ in _values(data)}
    assert years
    assert years <= set(range(WINDOW[0], WINDOW[1] + 1))
    assert _definition(client, dataset_id)["window"] == {
        "kind": "range",
        "from": WINDOW[0],
        "to": WINDOW[1],
    }
    assert member.sentence == _facts(client, dataset_id, version)["sentence"]


def test_09_refusals_carry_their_codes(
    client: Client, definite: Answer, dataset: Dataset
) -> None:
    dataset_id, _ = _version(dataset)
    with pytest.raises(NotFoundError) as unknown:
        client.fetch(DatasetRef((VersionRefMember(dataset_id, UNKNOWN_VERSION),)))
    assert unknown.value.code == "version_unknown"

    with pytest.raises(InvalidRequestError) as malformed:
        client.fetch(definite.datasets[0], facets={"colour": "red"})
    assert malformed.value.code == "request_invalid"


def test_10_a_ref_crosses_languages(client: Client, dataset: Dataset) -> None:
    directory = os.environ.get("DFO_E2E_DIR")
    if not directory:
        pytest.skip("DFO_E2E_DIR is unset, so no ref is shared with TypeScript")
    shared = Path(directory)
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "ref-python.json").write_text(dataset.ref.to_json())
    (shared / "provenance-python.json").write_text(dataset.provenance.to_json())

    other = shared / "ref-typescript.json"
    if not other.exists():
        pytest.skip(f"wrote ref-python.json; {other} does not exist yet")
    ref = DatasetRef.from_json(other.read_text())
    data = client.fetch(ref)
    assert data.ref == ref
    # The provenance TypeScript wrote beside its ref names the same versions.
    provenance = shared / "provenance-typescript.json"
    if not provenance.exists():
        pytest.skip(f"read ref-typescript.json; {provenance} does not exist yet")
    assert Provenance.from_json(provenance.read_text()).ref == ref


def test_11_a_search_by_codes_answers_each_code_held_and_names_the_rest(
    client: Client,
) -> None:
    answer = client.search(
        codes=CODES, entities={"destination": ["country/KEN"]}, window=(2015, 2020)
    )
    parts = _wire_parts(answer)
    assert [part["status"] for part in parts] == ["definite", "definite", "no_data"]
    for part, code in zip(parts[:2], CODES, strict=False):
        assert part["question"] == code
        named = [name for name in part["names"] if name["kind"] == "code"]
        assert [(name["text"], name["exact"]) for name in named] == [(code, True)]
    (gap,) = answer.gaps
    assert (gap.part_index, gap.kind) == (2, "no_data")
    assert parts[2]["refusal"]["code"] == "source_code_not_held"

    with pytest.raises(IncompleteAnswerError):
        answer.fetch()
    data = answer.fetch(partial=True)
    assert [m.parts for m in data.members] == [(CODES[0],), (CODES[1],)]
    assert [gap.part_index for gap in data.missing] == [2]
    years = {int(period) for period, _ in _values(data)}
    assert years
    assert years <= set(range(2015, 2021))


def _provenance_validator() -> jsonschema.Draft202012Validator:
    """The contract's provenance schema, with the schemas it refers to by `$id`."""
    schemas = [
        json.loads((CONTRACT / name).read_text())
        for name in (
            "provenance.schema.json",
            "actions.schema.json",
            "dataset-ref.schema.json",
            "saved-file.schema.json",
            "stored-versions.schema.json",
        )
    ]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas
    )
    return jsonschema.Draft202012Validator(schemas[0], registry=registry)


def test_12_provenance_reads_back_and_states_each_members_retention(
    client: Client, dataset: Dataset
) -> None:
    text = dataset.provenance.to_json()
    _provenance_validator().validate(json.loads(text))
    provenance = Provenance.from_json(text)
    assert provenance == dataset.provenance
    assert provenance.ref == dataset.ref

    # Each member's retention is the one its version's facts serve, which give an
    # `expires_at` to a temporary version alone.
    (member,) = provenance.members
    facts = _facts(client, *_version(dataset))
    expires = facts.get("expires_at")
    held_until = None if expires is None else datetime.fromisoformat(expires).date()
    pinned = facts["retention"] == "permanent"
    assert (member.pinned, member.held_until) == (pinned, held_until)
    assert (provenance.pinned, provenance.held_until) == (
        member.pinned,
        member.held_until,
    )


def test_13_a_conversion_fetches_rows_in_the_currency_asked_for(
    client: Client, tmp_path: Path
) -> None:
    answer = client.search(CONVERTED)
    (dataset_id,) = answer.datasets
    data = answer.fetch(currency="EUR", price_basis="constant", base_year=2022)
    (member,) = data.members
    assert member.spec.spec_id != dataset_id
    assert _definition(client, member.spec.spec_id)["unit"] == {
        "currency": "EUR",
        "prices": "constant",
        "base_year": 2022,
    }
    (unit,) = set(data.to_arrow()["unit_label"].to_pylist())
    assert "2022 euros" in unit

    path = tmp_path / "converted.parquet"
    data.save(path)
    saved = dfo.load(path)
    assert saved.ref == data.ref
    assert saved.members[0].sentence == member.sentence
    again = client.fetch(saved.ref)
    assert _versions(again.members) == _versions(data.members)

    # A pin belongs to an account, and this client sends no key.
    with pytest.raises(AuthenticationError):
        client.pin(data)

    with pytest.raises(InvalidRequestError) as caught:
        answer.fetch(currency="EUR", price_basis="constant", base_year=1900)
    assert caught.value.code == "rate_coverage_gap"
