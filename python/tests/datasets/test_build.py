"""Tests for the window, entities and facets a call takes, and the roles a spec holds."""

from typing import Any

import pytest

from dfo._core.errors import InvalidRequestError
from dfo._core.types import Spec
from dfo._datasets.build import scope
from dfo._datasets.dataset import PartyTotalsLeftOut
from tests.rule_vectors import ids, vectors


@pytest.mark.parametrize(
    ("narrowing", "expected"),
    [
        ({}, None),
        ({"window": "all"}, {"window": {"kind": "all"}}),
        ({"window": "latest"}, {"window": {"kind": "latest"}}),
        (
            {"window": (2020, 2023)},
            {"window": {"kind": "range", "start_year": 2020, "end_year": 2023}},
        ),
        (
            {"window": (1000, 2200)},
            {"window": {"kind": "range", "start_year": 1000, "end_year": 2200}},
        ),
        (
            {"entities": {"recipient": ("country/NGA", "country/KEN")}},
            {"entities": {"recipient": ["country/NGA", "country/KEN"]}},
        ),
        (
            {"facets": {"provenance": "provenance/X", "unit": None}},
            {"facets": {"provenance": {"ref": "provenance/X"}, "unit": {"ref": None}}},
        ),
    ],
)
def test_a_narrowing_maps_to_a_scope(narrowing, expected) -> None:
    assert scope(**narrowing) == expected


@pytest.mark.parametrize(
    "window",
    [
        "2020",
        (2020,),
        (2020, "2023"),
        (True, 2023),
        (2023, 2020),
        (2020, 2**53),
        (-(2**53), 2020),
        (999, 2020),
        (2020, 2201),
    ],
)
def test_a_malformed_window_is_refused(window) -> None:
    with pytest.raises(InvalidRequestError, match="window") as caught:
        scope(window=window)
    assert caught.value.code == "invalid_argument"


@pytest.mark.parametrize(
    ("window", "advice"),
    [
        (2022, "; for one year use window=(2022, 2022)."),
        ("2022", "; for one year use window=(2022, 2022)."),
        ([2022], "; for one year use window=(2022, 2022)."),
        (("2022",), "; for one year use window=(2022, 2022)."),
        ("twenty", "."),
        ((0, 3000), "window years run from 1000 to 2200, not (0, 3000)."),
        ((2021, 2019), "start_year first, not (2021, 2019)."),
    ],
)
def test_a_refused_window_names_the_window_to_pass(window, advice) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        scope(window=window)
    assert caught.value.code == "invalid_argument"
    assert str(caught.value).endswith(f"{advice} [invalid_argument]")


@pytest.mark.parametrize(
    "narrowing",
    [
        {"entities": {"recipient": "country/NGA"}},
        {"entities": {"recipient": 5}},
        {"entities": {"recipient": [None]}},
        {"entities": {"recipient": [""]}},
        {"entities": {"recipient": [" \t"]}},
        {"entities": {"recipient": []}},
        {"entities": {5: ["country/NGA"]}},
        {"entities": ["recipient"]},
        {"facets": "unit"},
        {"facets": {"unit": 5}},
        {"facets": {"unit": ""}},
        {"facets": {"": "unit/USD"}},
    ],
)
def test_a_malformed_entity_or_facet_binding_is_refused(narrowing) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        scope(**narrowing)
    assert caught.value.code == "invalid_argument"


def _spec(number: int, **identity: object) -> Spec:
    spec_id = f"spec_{number:032x}"
    return Spec(spec_id, {"spec_id": spec_id, "identity": identity})


@pytest.mark.parametrize("vector", vectors("role-keys"), ids=ids("role-keys"))
def test_the_role_keys_vectors(vector: dict[str, Any]) -> None:
    if "column" in vector:
        entry = PartyTotalsLeftOut(spec_id="spec_x", role=vector["column"], entities=())
        assert entry.role_key == vector["role_key"]
        return
    spec = _spec(7, **vector["identity"])
    assert list(spec.roles.items()) == [
        (key, None if dcids is None else tuple(dcids))
        for key, dcids in vector["roles"].items()
    ]


def test_a_spec_without_an_identity_takes_no_role() -> None:
    assert Spec("spec_" + "5" * 32, {"spec_id": "spec_" + "5" * 32}).roles == {}
