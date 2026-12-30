"""Every `dfo.analysis` operation against the DFO API at `DFO_BASE_URL`, its `/v2`, and
against pandas.

Each live test fetches the dataset DFO computed, reads the versions its facts say it was
computed from, fetches those versions, computes the figure again from their rows, and
compares every row to a relative tolerance of 1e-9. The functions that compute it again
are checked on small tables without the network.

    DFO_BASE_URL=http://localhost:8000 uv run pytest -m live tests/e2e/test_compute_live.py

`DFO_E2E_DIR` names a directory shared with the TypeScript run. This one writes
`compute-python.json` there: `inputs`, the dataset id of each input, and `recipes`, the
`dataset` and `rows_sha256` of each recipe by name. When `compute-typescript.json` exists,
the recipes start from the inputs it names, and the ids and digests must be equal.

`DFO_E2E_ID_TOKEN`, when set, is a Google ID token the client sends, for a target Cloud
Run keeps private. The card and the pin need an account key in `DFO_API_KEY`, and skip
without one.
"""

import json
import math
import os
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import dfo
from dfo import Client, Dataset, analysis
from dfo.types import Recipe, VersionRefMember
from tests.e2e.cloud_run import id_token_headers

FIRST, LAST = 2018, 2023
SPAN = f"{FIRST}/{LAST}"
WINDOW = (FIRST, LAST)
RANKED = 2022
DONORS = ("DEU", "FRA", "GBR", "JPN", "USA")

PERIOD = "time_period"
# The frame's column for each word a step uses.
COLUMNS = {
    "provider": "financingProvider",
    "recipient": "financingRecipient",
    "place": "observationAbout",
}

# Rows as amounts by their key: the ids of some roles, then the period.
type Rows = pd.Series
type Frames = Mapping[str, pd.DataFrame]


# The figures, computed again.


def rows(frame: pd.DataFrame, *roles: str) -> Rows:
    """The sum of `value` for each combination of `roles` and period, over every other
    column, group totals left out."""
    kept = frame.dropna(subset=["value"])
    for column in [name for name in kept.columns if name.endswith("_party_kind")]:
        kept = kept[kept[column] != "total"]
    keys = [*(COLUMNS[role] for role in roles), PERIOD]
    return kept.groupby(keys)["value"].sum()


def only(lines: Rows, member: str) -> Rows:
    """The rows whose first key is `member`, without that key."""
    return lines.xs(member, level=0)


def over_all_years(lines: Rows) -> Rows:
    """Each line's sum over its years, by the line's members alone."""
    return lines.groupby(level=_members(lines)).sum()


def largest(lines: Rows, limit: int) -> Rows:
    """The `limit` largest rows, and every row tied with the last of them."""
    return lines.nlargest(limit, keep="all")


def in_year(lines: Rows, year: str) -> Rows:
    return lines[lines.index.get_level_values(PERIOD) == year]


def change(lines: Rows, *, relative: bool) -> Rows:
    """Each line's change from FIRST to LAST: a fraction when `relative`, else an
    amount."""
    start, end = (in_year(lines, str(year)).droplevel(PERIOD) for year in (FIRST, LAST))
    return (end / start - 1 if relative else end - start).dropna()


def pooled_shares(lines: Rows) -> Rows:
    """Each row as a percentage of its year's sum."""
    return 100 * lines / lines.groupby(level=PERIOD).transform("sum")


def _members(lines: Rows) -> list[Any]:
    return [name for name in lines.index.names if name != PERIOD]


def same(computed: Rows, expected: Rows) -> None:
    """Every key on both sides, each with values equal to a relative 1e-9."""
    left, right = (
        {key: float(value) for key, value in side.items()}
        for side in (computed, expected)
    )
    assert left.keys() == right.keys()
    assert right, "the check has no rows"
    apart = {
        key: (left[key], right[key])
        for key in right
        if not math.isclose(left[key], right[key], rel_tol=1e-9)
    }
    assert not apart


# The recipes, one check each.


@dataclass(frozen=True)
class Case:
    """A recipe over named inputs, and the check of its result against their rows."""

    recipe: Callable[[Mapping[str, str]], Recipe]
    check: Callable[[pd.DataFrame, Frames], None]


def _one_period(frame: pd.DataFrame, period: str) -> None:
    assert set(frame[PERIOD]) == {period}


def _by_recipient(name: str) -> Callable[[pd.DataFrame, Frames], None]:
    return lambda result, inputs: same(
        rows(result, "recipient"), rows(inputs[name], "recipient")
    )


def _aggregate_all(result: pd.DataFrame, inputs: Frames) -> None:
    expected = over_all_years(rows(inputs["donors"], "provider"))
    same(over_all_years(rows(result, "provider")), expected)
    assert len(result) == len(expected)


def _rank_year(result: pd.DataFrame, inputs: Frames) -> None:
    _one_period(result, str(RANKED))
    ranked = in_year(rows(inputs["donors"], "provider"), str(RANKED))
    same(rows(result, "provider"), largest(ranked, 3))


def _rank_latest(result: pd.DataFrame, inputs: Frames) -> None:
    # DFO settles the latest year by how many lines have it, so the result states it.
    (year,) = set(result[PERIOD])
    ranked = in_year(rows(inputs["donors"], "provider"), year)
    same(rows(result, "provider"), largest(ranked, 3))


def _rank_span(result: pd.DataFrame, inputs: Frames) -> None:
    _one_period(result, SPAN)
    ranked = over_all_years(rows(inputs["donors"], "provider"))
    same(over_all_years(rows(result, "provider")), largest(ranked, 2))


def _growth(*, relative: bool) -> Callable[[pd.DataFrame, Frames], None]:
    def check(result: pd.DataFrame, inputs: Frames) -> None:
        _one_period(result, SPAN)
        expected = change(rows(inputs["aid"], "recipient"), relative=relative)
        same(rows(result, "recipient").droplevel(PERIOD), expected)

    return check


def _share_pooled(result: pd.DataFrame, inputs: Frames) -> None:
    computed = rows(result, "provider")
    same(computed, pooled_shares(rows(inputs["donors"], "provider")))
    for total in computed.groupby(level=PERIOD).sum():
        assert math.isclose(total, 100, rel_tol=1e-9)


def _share_of_total(result: pd.DataFrame, inputs: Frames) -> None:
    german = only(rows(inputs["donors"], "provider"), "country/DEU")
    same(rows(result), (100 * german / rows(inputs["donors"])).dropna())


def _quotient(result: pd.DataFrame, inputs: Frames) -> None:
    aid = only(rows(inputs["aid"], "recipient"), "country/KEN")
    same(rows(result), (aid / rows(inputs["people"])).dropna())


def _two_sides(sign: int) -> Callable[[pd.DataFrame, Frames], None]:
    def check(result: pd.DataFrame, inputs: Frames) -> None:
        aid = rows(inputs["aid"], "recipient")
        kenya, ghana = only(aid, "country/KEN"), only(aid, "country/GHA")
        same(rows(result), (kenya + sign * ghana).dropna())

    return check


def _join(result: pd.DataFrame, inputs: Frames) -> None:
    aid = only(rows(inputs["aid"], "recipient"), "country/KEN")
    people = rows(inputs["people"])
    # `stat_var` tells the sides apart.
    (population,) = set(inputs["people"]["stat_var"])
    is_people = result["stat_var"] == population
    years = aid.index.intersection(people.index)
    same(rows(result[is_people]), people[years])
    same(rows(result[~is_people]), aid[years])


def _to(place: str, data: str) -> Recipe:
    return analysis.filter(data, keep={"recipient": [f"country/{place}"]})


def _summed_to(place: str, data: str) -> Recipe:
    """The rows to `place` summed by provider. A recipient column left in would set
    Kenya against Ghana, and DFO refuses two sides with no member in common."""
    return _to(place, data).aggregate(by="provider")


CASES = {
    "aggregate": Case(
        lambda ids: analysis.aggregate(ids["donors"], by="recipient"),
        _by_recipient("donors"),
    ),
    "aggregate_variables": Case(
        lambda ids: analysis.aggregate(ids["purposes"], by="recipient"),
        _by_recipient("purposes"),
    ),
    "aggregate_all_years": Case(
        lambda ids: analysis.aggregate(ids["donors"], by="provider", period="all"),
        _aggregate_all,
    ),
    "rank_year": Case(
        lambda ids: analysis.rank(ids["donors"], period=RANKED, limit=3), _rank_year
    ),
    "rank_latest": Case(
        lambda ids: analysis.rank(ids["donors"], period=dfo.latest_year(), limit=3),
        _rank_latest,
    ),
    "rank_span": Case(
        lambda ids: analysis.rank(
            ids["donors"], period=WINDOW, operation="sum", limit=2
        ),
        _rank_span,
    ),
    "growth": Case(
        lambda ids: analysis.growth(ids["aid"], period=WINDOW), _growth(relative=True)
    ),
    "growth_difference": Case(
        lambda ids: analysis.growth(ids["aid"], period=WINDOW, operation="difference"),
        _growth(relative=False),
    ),
    "share_pooled": Case(
        lambda ids: analysis.share_of(ids["donors"], by="provider"), _share_pooled
    ),
    "share_of_total": Case(
        lambda ids: analysis.filter(
            ids["donors"], keep={"provider": ["country/DEU"]}
        ).share_of(ids["donors"]),
        _share_of_total,
    ),
    "quotient": Case(
        lambda ids: _to("KEN", ids["aid"]).quotient_of(
            ids["people"], by={"recipient": "place"}
        ),
        _quotient,
    ),
    "compare": Case(
        lambda ids: _summed_to("KEN", ids["aid"]).compare(
            _summed_to("GHA", ids["aid"]), by="provider"
        ),
        _two_sides(-1),
    ),
    "sum_of": Case(
        lambda ids: _summed_to("KEN", ids["aid"]).sum_of(
            _summed_to("GHA", ids["aid"]), by="provider"
        ),
        _two_sides(1),
    ),
    "join": Case(
        lambda ids: _to("KEN", ids["aid"]).join(
            ids["people"], by={"recipient": "place"}
        ),
        _join,
    ),
}


# The live run.


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)
    monkeypatch.setenv("DFO_PROGRESS", "0")


@pytest.fixture(scope="module")
def client() -> Iterator[Client]:
    url = os.environ.get("DFO_BASE_URL")
    if not url:
        pytest.fail("DFO_BASE_URL is unset; the live run needs a deployed API")
    key = os.environ.get("DFO_API_KEY") or False
    with Client(api_key=key, base_url=url, headers=id_token_headers()) as client:
        yield client


def _shared(language: str) -> Path | None:
    directory = os.environ.get("DFO_E2E_DIR")
    return Path(directory) / f"compute-{language}.json" if directory else None


@pytest.fixture(scope="module")
def typescript() -> dict[str, Any] | None:
    """What the TypeScript run wrote, if it ran."""
    path = _shared("typescript")
    return json.loads(path.read_text()) if path and path.exists() else None


@pytest.fixture(scope="module")
def inputs(client: Client, typescript: dict[str, Any] | None) -> dict[str, str]:
    """The dataset id of each input. A bound window and bound parties settle what a
    search leaves open, so a second run gets the same ids."""
    if typescript:
        return typescript["inputs"]

    def flow(question: str, donors: tuple[str, ...], places: tuple[str, ...]) -> str:
        (dataset,) = client.search(question).datasets
        entities = {
            "provider": [f"country/{code}" for code in donors],
            "recipient": [f"country/{code}" for code in places],
        }
        return client.edit(
            dataset, window=WINDOW, entities=entities, party_totals=False
        )

    (people,) = client.search("Total population of Kenya, 2018 to 2023").datasets
    return {
        "aid": flow(
            "ODA disbursements from Germany to Kenya, Ghana and Nigeria, 2018 to 2023",
            ("DEU",),
            ("KEN", "GHA", "NGA"),
        ),
        "donors": flow(
            "ODA disbursements to Ethiopia from Germany, France, the United Kingdom, "
            "Japan and the United States, 2018 to 2023",
            DONORS,
            ("ETH",),
        ),
        "people": client.edit(people, window=WINDOW),
        "purposes": flow(
            "CRS ODA disbursements from Germany to Kenya for basic health care, "
            "primary education and basic drinking water supply, 2018 to 2023",
            ("DEU",),
            ("KEN",),
        ),
    }


@pytest.fixture(scope="module")
def recorded(inputs: dict[str, str]) -> Iterator[dict[str, dict[str, str]]]:
    """The dataset and digest of each recipe, written to `DFO_E2E_DIR` at the end."""
    recipes: dict[str, dict[str, str]] = {}
    yield recipes
    if recipes and (path := _shared("python")):
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"inputs": inputs, "recipes": recipes}, indent=2)
        path.write_text(text + "\n")


def _member(data: Dataset) -> VersionRefMember:
    (member,) = data.ref.members
    assert isinstance(member, VersionRefMember)
    return member


def _input_frames(
    client: Client,
    recipe: Recipe,
    ids: Mapping[str, str],
    facts: Mapping[str, Any],
) -> dict[str, pd.DataFrame]:
    """The rows of each version the facts name, under the input's name in `ids`."""
    names = {dataset: name for name, dataset in ids.items()}
    frames = {}
    for wire_name, dataset in recipe.derive()["inputs"].items():
        ref = dfo.DatasetRef((VersionRefMember(dataset, facts["inputs"][wire_name]),))
        frames[names[dataset]] = client.fetch(ref).to_pandas()
    return frames


@pytest.mark.live
def test_the_variables_of_one_input_are_several(
    client: Client, inputs: dict[str, str]
) -> None:
    frame = client.fetch(inputs["purposes"]).to_pandas()
    assert frame["stat_var"].nunique() > 1


@pytest.mark.live
@pytest.mark.parametrize("name", CASES)
def test_a_recipe_gives_the_figures_pandas_does(
    name: str,
    client: Client,
    inputs: dict[str, str],
    recorded: dict[str, dict[str, str]],
    typescript: dict[str, Any] | None,
) -> None:
    case = CASES[name]
    recipe = case.recipe(inputs)

    data = client.fetch(recipe)

    member = _member(data)
    path = f"/datasets/{member.dataset}/versions/{member.version}"
    facts = client.request("GET", path).json()
    recorded[name] = {"dataset": member.dataset, "rows_sha256": facts["rows_sha256"]}
    case.check(data.to_pandas(), _input_frames(client, recipe, inputs, facts))
    if typescript:
        assert recorded[name] == typescript["recipes"][name]


needs_key = pytest.mark.skipif(
    not os.environ.get("DFO_API_KEY"),
    reason="DFO_API_KEY is unset, and this needs an account key",
)


@pytest.mark.live
@needs_key
def test_a_card_draws_a_result(client: Client, inputs: dict[str, str]) -> None:
    data = client.fetch(CASES["share_pooled"].recipe(inputs))
    assert client.cards.line(data).id.startswith("comp_")


@pytest.mark.live
@needs_key
def test_a_result_is_pinned(client: Client, inputs: dict[str, str]) -> None:
    data = client.fetch(CASES["rank_year"].recipe(inputs))
    assert client.pin(data).pinned


# The checks themselves, on small tables.


def _flows(*cells: tuple[str, str, int | str, float], **more: object) -> pd.DataFrame:
    frame = pd.DataFrame(
        [(f"country/{a}", f"country/{b}", str(year), v) for a, b, year, v in cells],
        columns=[COLUMNS["provider"], COLUMNS["recipient"], PERIOD, "value"],
    )
    return frame.assign(**{"stat_var": "aid", **more})


def _population(*cells: tuple[str, int, float]) -> pd.DataFrame:
    return pd.DataFrame(
        [(f"country/{place}", str(year), v, "people") for place, year, v in cells],
        columns=[COLUMNS["place"], PERIOD, "value", "stat_var"],
    )


AID = _flows(
    ("DEU", "KEN", FIRST, 10),
    ("DEU", "KEN", RANKED, 30),
    ("DEU", "KEN", LAST, 15),
    ("DEU", "GHA", FIRST, 8),
    ("DEU", "GHA", LAST, 4),
    ("DEU", "NGA", LAST, 1),
)
GIVEN = _flows(
    ("DEU", "ETH", RANKED, 40),
    ("FRA", "ETH", RANKED, 20),
    ("GBR", "ETH", RANKED, 20),
    ("JPN", "ETH", RANKED, 20),
    ("USA", "ETH", RANKED, 100),
    ("USA", "ETH", LAST, 5),
    ("DEU", "ETH", LAST, 15),
)
PEOPLE = _population(("KEN", FIRST, 5), ("KEN", LAST, 3))
# Two variables of one flow, and a group total beside its member.
VARIABLES = pd.concat(
    [
        _flows(("DEU", "KEN", FIRST, 1), financingProvider_party_kind="party"),
        _flows(("DEU", "KEN", FIRST, 2), stat_var="more"),
        _flows(("G7", "KEN", FIRST, 90), financingProvider_party_kind="total"),
    ]
)
SMALL = {"aid": AID, "donors": GIVEN, "people": PEOPLE, "purposes": VARIABLES}


def _amounts(*cells: tuple[int | str, float]) -> pd.DataFrame:
    return pd.DataFrame([(str(p), v) for p, v in cells], columns=[PERIOD, "value"])


ANSWERS = {
    "aggregate": _flows(("", "ETH", RANKED, 200), ("", "ETH", LAST, 20)),
    "aggregate_variables": _flows(("", "KEN", FIRST, 3)),
    "aggregate_all_years": _flows(
        ("DEU", "", SPAN, 55),
        ("FRA", "", SPAN, 20),
        ("GBR", "", SPAN, 20),
        ("JPN", "", SPAN, 20),
        ("USA", "", SPAN, 105),
    ),
    # Three share the third place, so five rows come back.
    "rank_year": GIVEN[GIVEN[PERIOD] == str(RANKED)],
    "rank_latest": GIVEN[GIVEN[PERIOD] == str(LAST)],
    "rank_span": _flows(("USA", "ETH", SPAN, 105), ("DEU", "ETH", SPAN, 55)),
    # Nigeria has no first year, so it has no growth.
    "growth": _flows(("DEU", "KEN", SPAN, 0.5), ("DEU", "GHA", SPAN, -0.5)),
    "growth_difference": _flows(("DEU", "KEN", SPAN, 5), ("DEU", "GHA", SPAN, -4)),
    "share_pooled": _flows(
        ("DEU", "", RANKED, 20),
        ("FRA", "", RANKED, 10),
        ("GBR", "", RANKED, 10),
        ("JPN", "", RANKED, 10),
        ("USA", "", RANKED, 50),
        ("DEU", "", LAST, 75),
        ("USA", "", LAST, 25),
    ),
    "share_of_total": _amounts((RANKED, 20), (LAST, 75)),
    "quotient": _amounts((FIRST, 2), (LAST, 5)),
    # Ghana has no amount in 2022.
    "compare": _amounts((FIRST, 2), (LAST, 11)),
    "sum_of": _amounts((FIRST, 18), (LAST, 19)),
    "join": pd.concat(
        [PEOPLE, _flows(("DEU", "KEN", FIRST, 10), ("DEU", "KEN", LAST, 15))]
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_a_check_accepts_the_figure_worked_by_hand(name: str) -> None:
    CASES[name].check(ANSWERS[name], SMALL)


@pytest.mark.parametrize("name", CASES)
def test_a_check_refuses_a_wrong_value_and_a_missing_row(name: str) -> None:
    check, answer = CASES[name].check, ANSWERS[name].reset_index(drop=True)
    wrong = answer.assign(value=answer["value"].astype(float))
    wrong.loc[0, "value"] *= 1 + 1e-6

    with pytest.raises(AssertionError):
        check(wrong, SMALL)
    with pytest.raises(AssertionError):
        check(answer.drop(index=0), SMALL)


@pytest.mark.parametrize("name", CASES)
def test_a_recipe_reads_the_inputs_its_check_does(name: str) -> None:
    ids = {each: f"spec_{at:032x}" for at, each in enumerate(SMALL)}
    read = CASES[name].recipe(ids).derive()["inputs"].values()
    used = {each: SMALL[each] for each, dataset in ids.items() if dataset in read}
    CASES[name].check(ANSWERS[name], used)
