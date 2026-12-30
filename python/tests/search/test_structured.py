"""Tests for a search by series codes: the body it posts, and the gap a reading
that is not its code's series alone leaves.

The answers come from `tests/data-v2/search-codes.json`: two IDS codes DFO holds
exactly and one it does not hold. The inexact cases change only the first part's
code names.
"""

import json
from typing import Any

import jsonschema
import pytest

from dfo._core.errors import InvalidRequestError
from dfo._http.transport import Session
from dfo._search.answer import AsyncAnswer
from dfo._search.answer_v2 import answer_from_v2_body
from dfo._search.display import incomplete_message
from dfo._search.structured import parts_body
from tests._data import DATA
from tests._replies import STRICT_CONTRACT

CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"]
REQUEST = {
    "$ref": "#/components/schemas/AnswerRequest",
    "components": json.loads(STRICT_CONTRACT.read_text())["components"],
}


def no_session() -> Session:
    raise AssertionError("reading an answer sends no request")


def kenya(role: str) -> dict[str, str]:
    return {"text": "country/KEN", "node": "country/KEN", "role": role}


@pytest.mark.parametrize(
    ("keywords", "expected"),
    [
        ({}, {}),
        ({"variable": " debt service "}, {"text": "debt service"}),
        ({"entities": {"place": ["country/KEN"]}}, {"entities": [kenya("place")]}),
        (
            {"entities": {"origin": ["country/FRA"], "destination": [" country/KEN "]}},
            {
                "entities": [
                    {"text": "country/FRA", "node": "country/FRA", "role": "provider"},
                    kenya("recipient"),
                ]
            },
        ),
        ({"window": (2015, 2020)}, {"time": "2015 to 2020"}),
        ({"window": "latest"}, {"time": "latest"}),
        ({"window": "all"}, {}),
        (
            {"open_roles": ("origin", "destination")},
            {"open_roles": ["provider", "recipient"]},
        ),
        ({"source": "IDS"}, {"sources": [{"text": "IDS"}]}),
        (
            {"entities": {"place": (dcid for dcid in ["country/KEN"])}},
            {"entities": [kenya("place")]},
        ),
    ],
    ids=[
        "code",
        "variable",
        "place",
        "flow",
        "years",
        "latest",
        "all",
        "open",
        "source",
        "generator",
    ],
)
def test_each_keyword_fills_every_part(
    keywords: dict[str, Any], expected: dict[str, Any]
) -> None:
    built = parts_body([" DT.TDS.MLAT.CD", "dt.tds.blat.cd"], **keywords)
    assert built["parts"] == [
        {"text": code, "code": code, "separate": True, **expected}
        for code in ("DT.TDS.MLAT.CD", "dt.tds.blat.cd")
    ]
    jsonschema.Draft202012Validator(REQUEST).validate(built)


@pytest.mark.parametrize(
    "keywords",
    [
        {"codes": "DT.TDS.MLAT.CD"},
        {"codes": []},
        {"codes": ["DT.TDS.MLAT.CD", " "]},
        {"codes": ["DT.TDS.MLAT.CD", "dt.tds.mlat.cd"]},
        {"variable": ""},
        {"entities": ["country/KEN"]},
        {"entities": {"recipient": ["country/KEN"]}},
        {"entities": {"place": None}},
        {"entities": {"origin": []}},
        {"entities": {"place": "country/KEN"}},
        {"entities": {"place": {"country/KEN", "country/NGA"}}},
        {"entities": {"place": {"country/KEN": "Kenya"}.keys()}},
        {"window": (2020, 2015)},
        {"open_roles": "origin"},
        {"open_roles": ["place"]},
        {"source": 3},
    ],
    ids=[
        "codes-string",
        "codes-empty",
        "code-blank",
        "code-twice",
        "variable-empty",
        "entities-list",
        "entities-wire-word",
        "entities-none",
        "entities-empty",
        "entities-string",
        "entities-set",
        "entities-dict-view",
        "window-reversed",
        "open-roles-string",
        "open-roles-place",
        "source-number",
    ],
)
def test_a_keyword_that_breaks_its_rule_is_refused(keywords: dict[str, Any]) -> None:
    arguments = {"codes": ["DT.TDS.MLAT.CD"], **keywords}
    with pytest.raises(InvalidRequestError) as caught:
        parts_body(arguments.pop("codes"), **arguments)
    assert caught.value.code == "invalid_argument"


def test_an_empty_binding_is_refused_in_searchs_own_words() -> None:
    with pytest.raises(InvalidRequestError) as caught:
        parts_body(["DT.TDS.MLAT.CD"], entities={"origin": []})
    # `fetch` reads an empty binding as a role to drop with None, which a search
    # refuses, so its hint would send the caller to another refusal.
    assert "None" not in str(caught.value)


def read(names: list[dict[str, Any]], codes: list[str] = CODES) -> AsyncAnswer:
    """The recorded answer with its first part's code names replaced."""
    body = json.loads((DATA.parent / "data-v2/search-codes.json").read_text())
    body["parts"][0]["names"] = [{"kind": "code", **name} for name in names]
    return answer_from_v2_body(body, question=None, source=no_session, codes=codes)


MLAT = {"text": "DT.TDS.MLAT.CD", "exact": True}


@pytest.mark.parametrize(
    ("names", "gaps"),
    [
        ([MLAT], [2]),
        ([{**MLAT, "text": "dt.tds.mlat.cd"}], [2]),
        ([{**MLAT, "exact": False}], [0, 2]),
        ([{"text": "DT.TDS.MLAT.CD"}], [0, 2]),
        ([MLAT, {**MLAT, "text": "DT.TDS.MLAT.CD.X"}], [0, 2]),
        ([], [0, 2]),
    ],
    ids=["exact", "lower-case", "not-exact", "exact-left-out", "second-code", "none"],
)
def test_a_reading_that_is_not_its_codes_series_alone_is_a_gap(
    names: list[dict[str, Any]], gaps: list[int]
) -> None:
    answer = read(names)
    assert [(gap.part_index, gap.kind) for gap in answer.gaps] == [
        (index, "no_data") for index in gaps
    ]
    assert len(answer.datasets) == 3 - len(gaps)
    assert not answer.complete


def test_a_code_gap_names_the_asked_code_and_the_codes_the_part_holds() -> None:
    answer = read([{**MLAT, "exact": False}, {**MLAT, "text": "DT.X"}])
    message = answer.gaps[0].message
    assert '"DT.TDS.MLAT.CD" (not exact)' in message
    assert '"DT.X"' in message
    assert "client.fetch(answer.parts[0].spec.spec_id)" in message
    lines = incomplete_message(answer, codes=CODES).splitlines()
    assert lines[0] == "Search answered 1 of 3 series codes."
    assert lines[1].startswith('  missing  "DT.TDS.MLAT.CD": ')
    assert "names no series code" in read([]).gaps[0].message
