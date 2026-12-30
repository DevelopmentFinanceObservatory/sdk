"""`scripts/release_preflight.py` sends its ID token to the API's origin only,
and each check fails on the answers it exists to catch."""

import dataclasses
import sys
from types import SimpleNamespace

import httpx2
import pyarrow as pa
import pytest
import release_preflight
from release_preflight import (
    DONOR,
    DONOR_KIND,
    RECIPIENT,
    PreflightError,
    check_deployment,
    check_follow,
    check_names,
    check_partitioned_rank,
    check_party_totals,
    check_share,
    on_origin,
    request_headers,
)
from sync_contract import FetchError

import dfo
from dfo import DatasetRef, Spec
from dfo.errors import NotFoundError
from dfo.types import (
    DefinitePart,
    Match,
    NoDataPart,
    Node,
    Part,
    PartSource,
    Recipe,
    VersionRefMember,
)

TOKEN = {"X-Serverless-Authorization": "Bearer id-token"}


def test_a_redirect_off_the_api_origin_carries_no_id_token() -> None:
    seen: list[tuple[str, str | None]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(
            (str(request.url), request.headers.get("X-Serverless-Authorization"))
        )
        if request.url.host == "api.example":
            return httpx2.Response(
                302, headers={"location": "https://storage.example/file?sig=1"}
            )
        return httpx2.Response(200, content=b"bytes")

    hook = on_origin(httpx2.URL("https://api.example/v2"), TOKEN)
    with httpx2.Client(
        transport=httpx2.MockTransport(answer),
        headers=TOKEN,
        follow_redirects=True,
        event_hooks={"request": [hook]},
    ) as http:
        http.get("https://api.example/v2/datasets/spec_a/versions/cv_a/data")
    assert seen == [
        (
            "https://api.example/v2/datasets/spec_a/versions/cv_a/data",
            "Bearer id-token",
        ),
        ("https://storage.example/file?sig=1", None),
    ]


def test_every_request_names_the_release_check_and_the_sdk_version() -> None:
    seen: list[str | None] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("User-Agent"))
        return httpx2.Response(200)

    expected = f"dfo-release-check/{dfo.__version__}"
    for token in (None, "id-token"):
        headers = request_headers(token)
        assert headers["User-Agent"] == expected
        with httpx2.Client(
            transport=httpx2.MockTransport(answer), headers=headers
        ) as http:
            http.get("https://api.example/v2")
    assert seen == [expected, expected]


def frame(totals: dict[str, dict[str, float]]) -> pa.Table:
    """Unranked rows with the 2023 value each donor gave each recipient."""
    rows = [
        (recipient, donor, value)
        for recipient, donors in totals.items()
        for donor, value in donors.items()
    ]
    return pa.table(
        {
            RECIPIENT: [row[0] for row in rows],
            DONOR: [row[1] for row in rows],
            "time_period": ["2023"] * len(rows),
            "value": [row[2] for row in rows],
        }
    )


class Result:
    """A dataset of `table`, named by an exact version as a fetched one is."""

    ref = DatasetRef((VersionRefMember("spec_" + "a" * 32, "cv_" + "1" * 32),))

    def __init__(self, table: pa.Table) -> None:
        self.table = table

    def __len__(self) -> int:
        return self.table.num_rows

    def to_arrow(self) -> pa.Table:
        return self.table


def ranking(data: pa.Table, *, partitioned: pa.Table) -> SimpleNamespace:
    """A client whose control rank returns two rows and whose partitioned rank
    returns `partitioned`."""

    def fetch(recipe: Recipe) -> Result:
        *_, rank = recipe.derive()["steps"]
        assert (rank["op"], rank["period"], rank["limit"]) == ("rank", 2023, 2)
        return Result(partitioned if "partition_by" in rank else data.slice(0, 2))

    answer = SimpleNamespace(fetch=lambda **_options: Result(data))
    return SimpleNamespace(search=lambda _question: answer, fetch=fetch)


THREE_BY_THREE = {
    "KEN": {"DEU": 30.0, "FRA": 20.0, "GBR": 10.0},
    "GHA": {"DEU": 10.0, "FRA": 30.0, "GBR": 20.0},
    "NGA": {"DEU": 20.0, "FRA": 10.0, "GBR": 30.0},
}
TOP_TWO = {
    "KEN": {"DEU": 30.0, "FRA": 20.0},
    "GHA": {"FRA": 30.0, "GBR": 20.0},
    "NGA": {"GBR": 30.0, "DEU": 20.0},
}


def run(data: dict[str, dict[str, float]], kept: dict[str, dict[str, float]]) -> None:
    client = ranking(frame(data), partitioned=frame(kept))
    check_partitioned_rank(client)  # type: ignore[arg-type]


def test_a_server_that_ignores_the_limit_fails_the_partitioned_rank_check() -> None:
    with pytest.raises(PreflightError, match="does not rank per partition"):
        run(THREE_BY_THREE, THREE_BY_THREE)


def test_a_server_that_keeps_each_recipients_top_two_passes() -> None:
    run(THREE_BY_THREE, TOP_TWO)


def test_a_tie_for_second_place_keeps_every_tied_donor() -> None:
    tied = {**THREE_BY_THREE, "KEN": {"DEU": 30.0, "FRA": 20.0, "GBR": 20.0}}
    run(tied, {**TOP_TWO, "KEN": tied["KEN"]})
    with pytest.raises(PreflightError, match="does not rank per partition"):
        run(tied, TOP_TWO)


@pytest.mark.parametrize("revision", ["", "unknown", "main", "1234", "g" * 40])
def test_release_requires_a_deployed_commit(tmp_path, revision):
    with pytest.raises(PreflightError, match="deployed API commit"):
        check_deployment(
            tmp_path, httpx2.Response(200, headers={"x-dfo-commit": revision})
        )


def test_release_uses_the_deployed_commit_instead_of_the_branch_tip(
    tmp_path, monkeypatch
):
    def reject(checkout, target):
        assert checkout == tmp_path
        assert target == "deadbeef"
        raise FetchError("older build")

    monkeypatch.setattr("release_preflight.check_pin", reject)
    with pytest.raises(PreflightError, match="older build"):
        check_deployment(
            tmp_path, httpx2.Response(200, headers={"x-dfo-commit": "deadbeef"})
        )


def _row(key: str, *, current: bool) -> PartSource:
    return PartSource(
        key=key,
        label=key,
        kind="equivalent",
        status="offered",
        current=current,
    )


def _answer(trace: str, parts: tuple[Part, ...]) -> SimpleNamespace:
    return SimpleNamespace(trace_id=trace, parts=parts)


def _following(parts: str) -> SimpleNamespace:
    """A client whose search offers source `b` on part 0. `parts` names what
    following `b` answers: `definite`, `no_data` or `none`."""
    definite = DefinitePart(status="definite", spec=Spec("spec_" + "a" * 32, {}))
    was_a = (_row("a", current=True), _row("b", current=False))
    now_b = (_row("a", current=False), _row("b", current=True))
    followed: tuple[Part, ...] = {
        "definite": (dataclasses.replace(definite, sources=now_b),),
        "no_data": (NoDataPart(status="no_data", reason="no_data", sources=now_b),),
        "none": (),
    }[parts]
    first = _answer("t1", (dataclasses.replace(definite, sources=was_a),))
    first.follow = lambda key, part: _answer("t2", followed)
    return SimpleNamespace(search=lambda _question: first)


def test_a_followed_definite_part_reading_the_source_passes() -> None:
    check_follow(_following("definite"))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("parts", "says"), [("no_data", "no_data part"), ("none", "gave 0 parts")]
)
def test_a_followed_answer_without_a_reading_fails(parts: str, says: str) -> None:
    with pytest.raises(PreflightError, match=says):
        check_follow(_following(parts))  # type: ignore[arg-type]


def _totalled(kinds: dict[str, str], *, left_out: set[str]) -> SimpleNamespace:
    """A client that serves `kinds`, a kind per donor, and the donors but `left_out`
    under `party_totals=False`."""

    def fetch(*, party_totals: bool) -> Result:
        donors = [d for d in kinds if party_totals or d not in left_out]
        return Result(
            pa.table(
                {
                    DONOR_KIND: [kinds[donor] for donor in donors],
                    DONOR: donors,
                    "stat_var": ["oda"] * len(donors),
                    "time_period": ["2022"] * len(donors),
                }
            )
        )

    answer = SimpleNamespace(fetch=fetch)
    return SimpleNamespace(search=lambda _question: answer)


DONORS = {"DEU": "party", "Unallocated": "residual", "DAC": "total", "G7": "total"}


def test_totals_left_out_beside_every_single_donor_pass() -> None:
    check_party_totals(_totalled(DONORS, left_out={"DAC", "G7"}))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "left_out",
    [set(), {"DAC", "DEU"}],
    ids=["no-total-leaves", "a-donor-leaves"],
)
def test_totals_left_out_wrongly_fail(left_out: set[str]) -> None:
    with pytest.raises(PreflightError, match="party totals"):
        check_party_totals(_totalled(DONORS, left_out=left_out))  # type: ignore[arg-type]


@pytest.mark.parametrize("germany", ["country/DEU", "country/DDR"])
def test_a_name_found_as_another_node_fails(germany: str) -> None:
    def node(id_: str) -> Node:
        return Node(id=id_, kind="place", label=id_, origin="base")

    matches = [
        Match(name="Kenya", status="found", node=node("country/KEN")),
        Match(name="Germany", status="found", node=node(germany)),
        Match(name="Xyzzyland", status="not_held"),
    ]
    client = SimpleNamespace(lookup=SimpleNamespace(resolve=lambda *_names: matches))
    if germany == "country/DEU":
        check_names(client)  # type: ignore[arg-type]
        return
    with pytest.raises(PreflightError, match="country/DDR"):
        check_names(client)  # type: ignore[arg-type]


def test_the_share_is_withdrawn_when_its_read_fails() -> None:
    calls: list[str] = []

    def unread(*_arguments: object, **_options: object) -> None:
        raise NotFoundError("no such page", code="not_found")

    owner = SimpleNamespace(
        cards=SimpleNamespace(table=lambda _data: "card"),
        share=lambda _card, latest: "share",
        unshare=calls.append,
    )
    with pytest.raises(PreflightError, match="does not serve a share"):
        check_share(SimpleNamespace(fetch=unread), owner, Result(frame({})))  # type: ignore[arg-type]
    assert calls == ["share"]


@pytest.mark.parametrize("key", [None, "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"])
def test_a_run_makes_every_check_on_v2_and_shares_only_with_a_key(
    monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    ran: list[str] = []

    def record(name: str, result: object) -> object:
        def check(client: dfo.Client, *_arguments: object) -> object:
            assert client.base_url == "https://api.example/v2"
            ran.append(name)
            return result

        return check

    checks = [name for name in vars(release_preflight) if name.startswith("check_")]
    for name in checks:
        result = (Result(frame({})), None) if name == "check_default_fetch" else None
        monkeypatch.setattr(release_preflight, name, record(name, result))
    if key is None:
        monkeypatch.delenv(release_preflight.SHARE_KEY, raising=False)
    else:
        monkeypatch.setenv(release_preflight.SHARE_KEY, key)
    monkeypatch.setattr(
        sys, "argv", ["release_preflight.py", "--base-url", "https://api.example/v2"]
    )
    assert release_preflight.main() == 0
    # The deployment's checks need an API checkout.
    skipped = {"check_deployment", "check_pin"} | (
        {"check_share"} if not key else set()
    )
    assert sorted(ran) == sorted(set(checks) - skipped)
