"""`StoredVersions`, its saved form, and the spec ids of a check."""

import asyncio
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import jsonschema
import pytest

from dfo._core.errors import InvalidRequestError
from dfo._core.refs import DatasetRef, member_version
from dfo._core.types import FormatError, Spec
from dfo._datasets.bundle import load as load_saved
from dfo._datasets.stored_versions import StoredVersions, spec_ids
from dfo._http.hooks import async_each
from tests._data import CONTRACT, DATA
from tests.datasets.test_bundle import CSV_BUNDLE, extracted

A = "spec_" + "a" * 32
B = "spec_" + "b" * 32
C = "spec_" + "c" * 32
V1 = "cv_" + "1" * 32
V2 = "cv_" + "2" * 32
OPS = "ops_" + "a" * 32

# The text both clients write for `{A: V1, B: None}`, byte for byte; the
# TypeScript test pins the same string.
SAVED_TEXT = (
    '{"format_version":2,"heads":['
    '{"spec_id":"spec_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
    '"content_version":"cv_11111111111111111111111111111111"},'
    '{"spec_id":"spec_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","content_version":null}]}'
)


def _spec(spec_id: str) -> Spec:
    return Spec(spec_id, {"schema_version": 1, "spec_id": spec_id})


def _example_ref(name: str) -> DatasetRef:
    example = json.loads((CONTRACT / "refs" / f"{name}.json").read_text())
    return DatasetRef.from_json(json.dumps(example["ref"]))


def test_to_json_writes_the_saved_form_sorted_and_reads_back() -> None:
    found = StoredVersions({B: None, A: V1})
    text = found.to_json()
    schema = json.loads((CONTRACT / "stored-versions.schema.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(json.loads(text))
    assert [head["spec_id"] for head in json.loads(text)["heads"]] == [A, B]
    assert StoredVersions.from_json(text) == found
    assert StoredVersions.from_json(json.loads(text)) == found
    assert hash(StoredVersions.from_json(text.encode())) == hash(found)
    assert StoredVersions.from_json(MappingProxyType(json.loads(text))) == found


def test_to_json_writes_the_text_both_clients_write() -> None:
    assert StoredVersions({B: None, A: V1}).to_json() == SAVED_TEXT


@pytest.mark.parametrize(
    "heads",
    [
        {},
        {f"spec_{index:032x}": None for index in range(65)},
        {"spec_A": V1},
        {A: "ocv_" + "1" * 32},
        {A: 1},
        [(A, V1)],
    ],
    ids=["empty", "65", "bad-id", "bad-version", "number", "not-mapping"],
)
def test_the_constructor_refuses_heads_from_json_would_refuse(heads: Any) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        StoredVersions(heads)
    assert caught.value.code == "invalid_argument"


def test_the_constructor_takes_64_heads() -> None:
    heads = {f"spec_{index:032x}": None for index in range(64)}
    assert len(StoredVersions(heads).heads) == 64


def test_the_repr_counts_the_specs_and_the_stored_versions() -> None:
    assert repr(StoredVersions({A: V1, B: None})) == (
        "StoredVersions(2 specs, 1 with a stored version)"
    )


@pytest.mark.parametrize(
    ("built", "changed"),
    [
        ({A: V1, B: None}, []),
        ({A: V2, B: None}, [A]),
        ({A: None, B: None}, [A]),
        ({A: V1, B: V2}, [B]),
        ({A: V1}, [B]),
        ({A: V1, B: None, C: V1}, []),
    ],
    ids=["same", "other-version", "was-null", "now-null", "not-listed", "extra"],
)
def test_changed_since_names_each_spec_whose_head_differs(
    built: dict[str, str | None], changed: list[str]
) -> None:
    now = StoredVersions({A: V1, B: None})
    assert now.changed_since(StoredVersions(built)) == changed


def test_a_check_of_the_v1_api_is_refused_naming_it() -> None:
    record = {"format_version": 1, "heads": [{"spec_id": A, "content_version": V1}]}
    with pytest.raises(FormatError, match=r"/api/v1.*save a new check") as caught:
        StoredVersions.from_json(json.dumps(record))
    assert caught.value.pointer == "/format_version"


def test_async_each_bounds_its_calls_and_raises_the_first_failure_alone() -> None:
    running, most, started = 0, 0, []

    async def call(item: int) -> int:
        nonlocal running, most
        started.append(item)
        running += 1
        most = max(most, running)
        await asyncio.sleep(0)
        running -= 1
        if item == 99:
            raise KeyError(item)
        return item * 2

    assert asyncio.run(async_each(range(9), call, limit=3)) == [
        item * 2 for item in range(9)
    ]
    assert most == 3
    started.clear()
    with pytest.raises(KeyError):
        asyncio.run(async_each([99, *range(9)], call, limit=3))
    assert len(started) < 10


def test_changed_since_refuses_saved_text() -> None:
    now = StoredVersions({A: V1})
    with pytest.raises(InvalidRequestError, match="from_json") as caught:
        now.changed_since(now.to_json())  # ty: ignore[invalid-argument-type]
    assert caught.value.code == "invalid_argument"


def _saved(**changes: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "format_version": 2,
        "heads": [
            {"spec_id": A, "content_version": V1},
            {"spec_id": B, "content_version": None},
        ],
    }
    return record | changes


@pytest.mark.parametrize(
    ("record", "pointer"),
    [
        (_saved(format_version=3), "/format_version"),
        (_saved(format_version=True), "/format_version"),
        (_saved(heads=[]), "/heads"),
        (_saved(extra=1), "/extra"),
        (_saved(heads=[{"spec_id": A}]), "/heads/0/content_version"),
        (
            _saved(heads=[{"spec_id": A, "content_version": V1, "x": 1}]),
            "/heads/0/x",
        ),
        (
            _saved(heads=[{"spec_id": "ops_a", "content_version": None}]),
            "/heads/0/spec_id",
        ),
        (
            _saved(heads=[{"spec_id": A, "content_version": "ocv_" + "1" * 32}]),
            "/heads/0/content_version",
        ),
        (
            _saved(
                heads=[
                    {"spec_id": A, "content_version": V1},
                    {"spec_id": A, "content_version": V2},
                ]
            ),
            "/heads/1/spec_id",
        ),
    ],
)
def test_from_json_refuses_a_record_that_breaks_the_format(
    record: dict[str, Any], pointer: str
) -> None:
    with pytest.raises(FormatError) as caught:
        StoredVersions.from_json(json.dumps(record))
    assert (caught.value.code, caught.value.pointer) == ("format_invalid", pointer)


def test_spec_ids_reads_each_spec_once_sorted() -> None:
    assert spec_ids([_spec(B), _spec(OPS), _spec(A), _spec(B)]) == [OPS, A, B]


def test_a_dataset_names_the_specs_its_ref_names() -> None:
    data = load_saved(DATA / "saved-python.parquet")
    expected = [
        "spec_7a02b6facd2dc17b5d0d7c35c11bf5d2",
        "spec_b5673e60c045b10f8beeed2ce50dbd18",
    ]
    assert spec_ids([data]) == expected
    assert spec_ids([data.ref]) == expected


def test_a_dataset_that_names_no_version_is_refused(tmp_path: Path) -> None:
    data = load_saved(extracted(CSV_BUNDLE, tmp_path / "bundle"))
    with pytest.raises(InvalidRequestError) as caught:
        spec_ids([data])
    assert caught.value.code == "ref_unavailable"


def test_a_check_names_a_computed_frame_itself() -> None:
    ref = _example_ref("ref-derived-member")
    (member,) = ref.members
    assert spec_ids([ref, _spec(OPS)]) == sorted([member_version(member)[0], OPS])


def test_a_check_names_64_specs_and_refuses_65() -> None:
    specs = [_spec(f"spec_{index:032x}") for index in range(65)]
    assert len(spec_ids(specs[:64])) == 64
    with pytest.raises(InvalidRequestError) as caught:
        spec_ids(specs)
    assert caught.value.code == "invalid_argument"


@pytest.mark.parametrize(
    "target",
    [
        _spec("spec_A"),
        _spec("ops_A"),
    ],
    ids=["spec-bad-id", "ops-bad-id"],
)
def test_a_target_that_names_no_spec_id_is_refused(target: Any) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        spec_ids([target])
    assert caught.value.code == "invalid_argument"


@pytest.mark.parametrize(
    "targets",
    [_spec(A), "spec_" + "a" * 32, [A], [None], {"spec": A}],
    ids=["one-target", "text", "id", "none", "mapping"],
)
def test_spec_ids_refuses_what_is_not_a_list_of_targets(targets: object) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        spec_ids(targets)
    assert caught.value.code == "invalid_argument"
