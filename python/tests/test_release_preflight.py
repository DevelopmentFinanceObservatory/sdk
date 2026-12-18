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
    RECIPIENT,
    PreflightError,
    check_deployment,
    check_follow,
    check_rank_per,
    on_origin,
    request_headers,
)
from sync_contract import FetchError

import dfo
from dfo._core.parse import parse_parts
from dfo.types import DefinitePart, NoDataPart, Part, PartSource
from tests._data import load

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

    hook = on_origin(httpx2.URL("https://api.example/api"), TOKEN)
    with httpx2.Client(
        transport=httpx2.MockTransport(answer),
        headers=TOKEN,
        follow_redirects=True,
        event_hooks={"request": [hook]},
    ) as http:
        http.get("https://api.example/api/datasets/spec_a/cv_a/file")
    assert seen == [
        ("https://api.example/api/datasets/spec_a/cv_a/file", "Bearer id-token"),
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
            http.get("https://api.example/api")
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
    def __init__(self, table: pa.Table) -> None:
        self.table = table

    def to_arrow(self) -> pa.Table:
        return self.table


class Client:
    """A client whose control rank returns two rows and whose partitioned rank
    returns `partitioned`."""

    def __init__(self, data: pa.Table, *, partitioned: pa.Table) -> None:
        self.data = data
        self.partitioned = partitioned
        self.analysis = self

    def search(self, _question: str) -> "Client":
        return self

    def fetch(self) -> Result:
        return Result(self.data)

    def rank(self, _data: Result, **arguments: object) -> Result:
        if "per" in arguments:
            return Result(self.partitioned)
        return Result(self.data.slice(0, 2))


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
    check_rank_per(Client(frame(data), partitioned=frame(kept)))  # type: ignore[arg-type]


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
        request=None if current else {"query": "q"},
    )


def _answer(trace: str, parts: tuple[Part, ...]) -> SimpleNamespace:
    return SimpleNamespace(trace_id=trace, parts=parts)


def _following(parts: str) -> SimpleNamespace:
    """A client whose search offers source `b` on part 0. `parts` names what
    following `b` answers: `definite`, `no_data` or `none`."""
    (definite,) = parse_parts(load("search-1.json"))
    assert isinstance(definite, DefinitePart)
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


@pytest.mark.parametrize(
    ("arguments", "routes"), [([], ["v1"]), (["--graph-v2"], ["v1", "v2"])]
)
def test_the_statvar_check_reads_v2_only_when_asked(
    monkeypatch, arguments, routes
) -> None:
    """The release check covers the routes a default client reads, whatever
    DFO_GRAPH_API says, and the v2 Graph route behind its flag."""
    read: list[str] = []

    def record(client: dfo.Client, route: str = "v1") -> None:
        v2 = client._session.transport.graph_base_url is not None
        assert v2 is (route == "v2")
        read.append(route)

    for check in ("structured_search", "file_route", "rank_per", "follow"):
        monkeypatch.setattr(release_preflight, f"check_{check}", lambda *_: None)
    monkeypatch.setattr(
        release_preflight, "check_party_totals", lambda _client: (None, None)
    )
    monkeypatch.setattr(release_preflight, "check_stat_vars", record)
    monkeypatch.setenv("DFO_GRAPH_API", "v2")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release_preflight.py",
            "--base-url",
            "https://api.example/api/v1",
            *arguments,
        ],
    )
    assert release_preflight.main() == 0
    assert read == routes
