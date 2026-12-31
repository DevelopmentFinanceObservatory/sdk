"""The recipes of `dfo.analysis`: the request each sends, checked against
`tests/rules/derive.json`, which both clients read, and what the client refuses."""

import copy
import json
import pickle
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from dfo import analysis as a
from dfo._core.errors import InvalidRequestError
from dfo._core.lookup_results import Match, Node, NodeMember
from dfo._core.periods import LatestYear, latest_year
from dfo._core.refs import DatasetRef, VersionRefMember
from dfo._core.types import Spec
from dfo._datasets.analysis import Recipe
from dfo._datasets.dataset import build_dataset
from tests._datasets import (
    SPEC_ID,
    VERSION,
    dataset,
    other_member,
    recorded_member,
)
from tests._replies import STRICT_CONTRACT

VECTORS = Path(__file__).parents[3] / "tests" / "rules" / "derive.json"
A, B, C = (f"spec_{letter * 32}" for letter in "abc")
FIXED = DatasetRef((VersionRefMember(A, "cv_" + "1" * 32),))
KENYA = "country/KEN"
YEARLY = a.aggregate(A, by=["provider", "period"])

# Each case of the file as a caller writes it.
RECIPES: dict[str, Recipe] = {
    "filter keep": a.filter(A, keep={"recipient": KENYA}),
    "filter keep of two ids": a.filter(A, keep={"recipient": [KENYA, "country/GHA"]}),
    "filter where": a.filter(A, where=("period", ">=", 2015)),
    "filter where of two comparisons": a.filter(
        A, where=[("period", ">=", 2015), ("value", "!=", 0.5)]
    ),
    "filter where a text value": a.filter(A, where=("crsPurpose", "=", "11220")),
    "filter where latest_year(-4)": a.filter(
        A, where=("period", ">=", latest_year(-4))
    ),
    "filter level": a.filter(A, level={"place": "Country"}),
    "filter keep, where and level": a.filter(
        A,
        level={"recipient": "Country"},
        where=("period", ">=", 2015),
        keep={"recipient": [KENYA]},
    ),
    "aggregate defaults": a.aggregate(A, by="provider"),
    "aggregate by a list": YEARLY,
    "aggregate by a level": a.aggregate(
        A, by=["period", {"role": "crsPurpose", "level": 0}]
    ),
    "aggregate over all years, by nothing": a.aggregate(
        A, by=[], period="all", operation="mean"
    ),
    "aggregate allowing sparse groups": a.aggregate(
        A, by=("provider", "period"), allow_sparse=True
    ),
    "growth defaults": a.growth(A),
    "growth over a span": a.growth(A, period=(2018, 2023)),
    "growth from a year": a.growth(A, period=(2018, None)),
    "growth to latest_year(-1)": a.growth(A, period=(None, latest_year(-1))),
    "growth as a difference": a.growth(A, operation="difference"),
    "rank defaults": a.rank(A),
    "rank at a year": a.rank(A, period=2022),
    "rank at latest_year(0)": a.rank(A, period=latest_year()),
    "rank at latest_year(-4)": a.rank(A, period=latest_year(-4)),
    "rank the mean of a span": a.rank(A, period=(2018, 2023), operation="mean"),
    "rank the last five years": a.rank(A, period=(latest_year(-4), latest_year())),
    "rank all years": a.rank(A, period="all"),
    "rank ascending, limit 3": a.rank(A, order="asc", limit=3),
    "rank without a limit": a.rank(A, limit="all"),
    "rank by one partition": a.rank(A, partition_by="recipient"),
    "rank by two partitions": a.rank(A, partition_by=["recipient", "crsPurpose"]),
    "quotient_of defaults": a.quotient_of(A, B),
    "quotient_of by a map": a.quotient_of(A, B, by={"recipient": "place"}),
    "share_of its own total": a.share_of(A, by="provider"),
    "share_of a total": a.share_of(A, B),
    "share_of a total, by a list, keyed": a.share_of(
        A, B, by=["provider", "recipient"], match="keyed"
    ),
    "share_of a total, by a map": a.share_of(A, B, by={"provider": "recipient"}),
    "sum_of defaults": a.sum_of(A, B),
    "sum_of by a list": a.sum_of(A, B, by=["recipient"]),
    "compare defaults": a.compare(A, B),
    "compare by a name": a.compare(A, B, by="recipient"),
    "join by a name": a.join(A, B, by="recipient"),
    "join by a map": a.join(A, B, by={"recipient": "place"}),
    "origin and destination in keep and where": a.filter(
        A, keep={"origin": "country/DEU"}, where=("destination", "!=", KENYA)
    ),
    "origin and destination in level": a.filter(A, level={"destination": "Country"}),
    "origin and destination in aggregate": a.aggregate(A, by=["origin", "destination"]),
    "origin in partition_by": a.rank(A, partition_by="origin"),
    "origin and destination in a pairing map": a.join(
        A, B, by={"origin": "destination"}
    ),
    "a fixed input": a.rank(FIXED),
    "a live and a fixed input of one dataset": a.compare(A, FIXED),
    "the same input twice": a.quotient_of(A, Spec(A, {})),
    "a recipe as other": a.quotient_of(
        a.aggregate(A, by=["recipient", "period"]),
        a.aggregate(B, by=["place", "period"]),
        by={"recipient": "place"},
    ),
    # The step both sides read is built twice, and sent once.
    "one recipe read twice": a.share_of(
        YEARLY.rank(limit=5),
        a.aggregate(A, by=["provider", "period"]),
        by="provider",
    ),
    "a recipe as a share of its own total": YEARLY.share_of(by="provider"),
    "three inputs": a.sum_of(A, B).quotient_of(C),
    "a chain of five steps": a.filter(
        A,
        keep={"recipient": [KENYA, "country/GHA"]},
        where=("period", ">=", 2018),
    )
    .aggregate(by=["provider", "period"])
    .growth(period=(2018, 2023))
    .rank(limit=5),
}


def cases() -> dict[str, dict[str, Any]]:
    suite = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert suite["format_version"] == 1
    found = {case["name"]: case["derive"] for case in suite["cases"]}
    assert len(found) == len(suite["cases"])
    return found


def test_each_recipe_sends_the_body_both_clients_share() -> None:
    assert {name: recipe.derive() for name, recipe in RECIPES.items()} == cases()


@pytest.mark.parametrize("name", RECIPES)
def test_each_body_is_a_dataset_the_contract_takes(name: str) -> None:
    contract = json.loads(STRICT_CONTRACT.read_text(encoding="utf-8"))
    reference = "#/components/schemas/DatasetCreateRequest"
    jsonschema.Draft202012Validator(
        {"$ref": reference, "components": contract["components"]}
    ).validate({"derive": cases()[name]})


def test_a_dataset_and_its_ref_are_read_at_the_version_they_hold() -> None:
    data = dataset()
    held = {"in0": {"dataset": SPEC_ID, "version": VERSION}}
    assert a.rank(data).derive()["inputs"] == held
    assert a.rank(data.ref).derive()["inputs"] == held
    assert a.rank(data.members[0].spec).derive()["inputs"] == {"in0": SPEC_ID}


@pytest.mark.parametrize("name", ["to_pandas", "to_arrow", "save"])
def test_a_recipe_names_the_call_that_gives_its_data(name: str) -> None:
    with pytest.raises(AttributeError, match=r"dfo\.fetch\(recipe\)"):
        getattr(a.rank(A), name)
    assert not hasattr(a.rank(A), "nothing")


KEN = Node(KENYA, "place", "Kenya", "base")
GHA = NodeMember("country/GHA", "Ghana")


def test_keep_takes_what_a_lookup_returns() -> None:
    found = Match("Kenya", "found", KEN)
    recipe = a.filter(A, keep={"recipient": [found, GHA, KEN], "provider": KEN})
    kept = [step["where"]["in"] for step in recipe.derive()["steps"]]
    assert kept == [[KENYA, "country/GHA", KENYA], [KENYA]]


@pytest.mark.parametrize(
    ("make", "names"),
    [
        (lambda: a.filter(A), "keep"),
        (lambda: a.filter(A, keep={}, where=[]), "keep"),
        (lambda: a.filter(A, keep={"recipient": []}), "keep['recipient']"),
        (
            lambda: a.filter(
                A, keep={"recipient": Match("Congo", "ambiguous", None, (KEN,))}
            ),
            KENYA,
        ),
        (lambda: a.filter(A, keep={"recipient": Match("X", "not_held")}), '"X"'),
        (lambda: a.filter(A, where=("period", 2015)), "where"),  # ty: ignore[invalid-argument-type]
        (lambda: a.filter(A, where=("value", ">", float("nan"))), "filter"),
        (lambda: a.share_of(A), "total"),
        (lambda: a.share_of(A, by="provider", match="keyed"), "keyed"),
        (lambda: a.rank(A, period=(2018,)), "period"),  # ty: ignore[invalid-argument-type]
        (lambda: a.rank(A, period="2022"), "period"),  # ty: ignore[invalid-argument-type]
        (lambda: a.growth(A, period=(18, 23)), "18"),
        (lambda: a.aggregate(A, by={"provider", "period"}), "by"),  # ty: ignore[invalid-argument-type]
        (
            lambda: a.join(A, B, by={"origin": "origin", "provider": "recipient"}),
            "twice",
        ),
        (lambda: a.rank("GDP of Kenya"), "GDP of Kenya"),
        (lambda: a.rank("https://developmentfinance.org/s/k3Qx8vTa"), "k3Qx8vTa"),
        (lambda: a.compare(A, None), "NoneType"),  # ty: ignore[invalid-argument-type]
        (
            lambda: a.rank(build_dataset([recorded_member(), other_member()])),
            "2",
        ),
        (
            lambda: a.rank(build_dataset([recorded_member(), other_member()]).ref),
            "2",
        ),
    ],
)
def test_a_malformed_calculation_is_refused_when_it_is_written(
    make: Callable[[], Recipe], names: str
) -> None:
    with pytest.raises(InvalidRequestError) as caught:
        make()
    assert caught.value.code == "invalid_argument"
    assert names in str(caught.value)


def test_recipes_that_send_one_request_are_equal() -> None:
    one = a.growth(A, period=(2018, 2023)).rank(limit=5)
    same = a.rank(a.growth(Spec(A, {}), period=(2018, 2023)), limit=5)
    assert one == same and hash(one) == hash(same)
    # JSON has one number type, so 1 and 1.0 are one request.
    whole = a.filter(A, where=("value", ">", 1))
    real = a.filter(A, where=("value", ">", 1.0))
    assert whole == real and hash(whole) == hash(real)
    assert one != a.growth(A, period=(2018, 2023)).rank()
    assert a.rank(A) != a.rank(FIXED)
    assert one != one.derive()
    assert pickle.loads(pickle.dumps(one)) == copy.deepcopy(one) == one


def test_a_recipe_keeps_what_it_was_given() -> None:
    by: list[object] = ["period", {"role": "crsPurpose", "level": 0}]
    recipe = a.aggregate(A, by=by)
    sent = recipe.derive()
    by.append("provider")
    recipe.derive()["steps"][0]["by"][1]["level"] = 3
    assert recipe.derive() == sent


def test_a_recipe_prints_the_calls_that_make_it() -> None:
    recipe = (
        a.filter(FIXED, keep={"recipient": KENYA}, where=("period", ">=", 2018))
        .growth(period=(2018, latest_year()))
        .quotient_of(a.aggregate(B, by="place"), by={"recipient": "place"})
        .share_of(by="provider")
    )
    fixed = f"{A} at cv_{'1' * 32}"
    text = repr(recipe)
    assert text.startswith(
        f"filter({fixed}, keep={{'recipient': ['country/KEN']}})"
        ".filter(where=('period', '>=', 2018))"
        ".growth(period=(2018, latest_year()))"
        f".quotient_of(aggregate({B}, by='place'), by={{'recipient': 'place'}})"
        ".share_of(by='provider')"
    )
    assert text.endswith(".share_of(by='provider')")
    own = repr(a.share_of(A, by="provider"))
    assert own == f"share_of({A}, by='provider')"
    stated = a.share_of(A, A, by="provider", match="pooled")
    assert repr(stated) == f"share_of({A}, {A}, by='provider', match='pooled')"
    assert repr(a.rank(A)) == f"rank({A})"


def test_a_live_recipes_repr_is_the_code_that_makes_it() -> None:
    names = {name: getattr(a, name) for name in a.__all__}
    names |= {"latest_year": latest_year, "LatestYear": LatestYear}
    for name, recipe in RECIPES.items():
        text = repr(recipe)
        if "cv_" in text:
            continue
        for spec in (A, B, C):
            text = text.replace(spec, repr(spec))
        assert eval(text, names) == recipe, name
