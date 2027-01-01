"""Fetching a recipe: the calculation it stores, the dataset it reads, and what a
refusal names. `scripts/gen_sync.py` derives the sync twin of this file."""

import json
import warnings
from collections.abc import Mapping
from typing import Any

import httpx2
import pytest

from dfo import analysis
from dfo._client.client import AsyncClient
from dfo._core.errors import DataWarning, DfoError, InvalidRequestError
from dfo._core.refs import member_version
from dfo._http.transport import AsyncTransport, Session
from tests._datasets import v1_ref
from tests._fetch_support import BASE, json_response
from tests._v2_bodies import problem
from tests._versions import DATASET, VERSION, VersionServer

pytestmark = pytest.mark.anyio

RESULT = "spec_" + "d" * 32
OTHER = "spec_" + "b" * 32
STEP = {"step": "step0", "input": "in0", "count": 1}
LEFT_OUT = {
    "code": "members_left_out",
    "severity": "warn",
    "detail": "Left out Ghana, which has no population figure.",
    "params": {
        **STEP,
        "kind": "unmatched",
        "members": [{"id": "country/GHA", "label": "Ghana"}],
    },
}
SUMMED = {
    "code": "stat_vars_summed",
    "severity": "info",
    "detail": "Each value is the sum of 1,598 variables.",
}


class DeriveServer(VersionServer):
    """A `VersionServer` that stores every calculation as `RESULT`, and states
    `stated` as the warnings of its versions."""

    def __init__(
        self,
        *stated: dict[str, Any],
        status: int = 201,
        moved: Mapping[tuple[str, str], tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(moved=moved)
        self.stated = list(stated)
        self.status = status
        self.derives: list[Any] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v2/datasets":
            self.requests.append(request)
            self.derives.append(json.loads(request.content))
            body = {
                "id": RESULT,
                "kind": "derived",
                "latest_version": None,
                "links": {"versions": f"/v2/datasets/{RESULT}/versions"},
            }
            located = {"Location": f"/v2/datasets/{RESULT}"}
            return json_response(
                self.status, body, located if self.status == 201 else None
            )
        reply = super().__call__(request)
        stated = request.url.path.endswith(("/versions", VERSION))
        if self.stated and stated and request.url.host == "api.example.org":
            facts = json.loads(reply.content)
            return json_response(200, {**facts, "warnings": self.stated})
        return reply

    def calls(self) -> list[str]:
        return [f"{each.method} {each.url.path}" for each in self.requests]


def client(server: Any) -> AsyncClient:
    transport = AsyncTransport(
        base_url=BASE, api_key=False, http_transport=httpx2.MockTransport(server)
    )
    return AsyncClient._over(Session(transport))


@pytest.mark.parametrize("status", [200, 201])
async def test_a_recipe_is_stored_and_its_dataset_fetched(status: int) -> None:
    recipe = analysis.aggregate(DATASET, by="recipient").quotient_of(
        OTHER, by={"recipient": "place"}
    )
    server = DeriveServer(status=status)
    async with client(server) as api:
        data = await api.fetch(recipe)
        assert server.derives == [{"derive": recipe.derive()}]
        assert server.calls()[:2] == [
            "POST /v2/datasets",
            f"POST /v2/datasets/{RESULT}/versions",
        ]
        (member,) = data.members
        assert (member.spec.spec_id, member.content_version) == (RESULT, VERSION)

        server.requests.clear()
        again = await api.fetch(data.ref)
        assert server.calls()[0] == f"GET /v2/datasets/{RESULT}/versions/{VERSION}"
        assert again.ref == data.ref
        server.requests.clear()
        await api.fetch(data.ref, latest=True)
        assert server.calls()[0] == f"POST /v2/datasets/{RESULT}/versions"


async def test_a_version_an_earlier_client_saved_is_read_at_the_one_kept_for_it() -> (
    None
):
    old = v1_ref()
    kept = (OTHER, "cv_" + "7" * 32)
    server = DeriveServer(moved={member_version(old.members[0]): kept})
    recipe = analysis.rank(old).share_of(old)
    async with client(server) as api:
        await api.fetch(recipe)
    ((sent,),) = [body["derive"]["inputs"].values() for body in server.derives]
    assert sent == {"dataset": OTHER, "version": kept[1]}
    # The old version is looked up once, before the calculation is stored.
    assert server.calls()[:3] == [
        "GET /v2/datasets/{}/versions/{}".format(*member_version(old.members[0])),
        "GET /v2/datasets/{}/versions/{}".format(*kept),
        "POST /v2/datasets",
    ]


async def test_what_a_step_left_out_is_on_the_warnings() -> None:
    later = {**LEFT_OUT, "params": {**LEFT_OUT["params"], "step": "step1"}}
    server = DeriveServer(LEFT_OUT, later, SUMMED)
    async with client(server) as api:
        with warnings.catch_warnings(record=True) as issued:
            warnings.simplefilter("always")
            data = await api.fetch(analysis.quotient_of(DATASET, OTHER))
        with pytest.raises(DataWarning) as caught:
            await api.fetch(analysis.quotient_of(DATASET, OTHER), strict=True)
    # An `info` warning is quiet, and still on the Dataset.
    assert [each.category for each in issued] == [DataWarning, DataWarning]
    assert [each.code for each in data.warnings] == [
        "members_left_out",
        "members_left_out",
        "stat_vars_summed",
    ]
    assert [each.params for each in data.warnings] == [
        LEFT_OUT["params"],
        later["params"],
        {},
    ]
    assert data.warnings[2].message == SUMMED["detail"]
    assert caught.value.code == "members_left_out"


@pytest.mark.parametrize(
    ("pointer", "named"),
    [
        ("/derive/steps/1/period", "step1 is rank(period=(2023, 2018))."),
        ("/derive/steps/0", "step0 is aggregate(by='provider')."),
        ("/derive/inputs/in0/dataset", f"in0 is {DATASET}."),
        ("/derive/steps/7", None),
        ("/derive/inputs/in4", None),
        ("/derive", None),
    ],
)
@pytest.mark.parametrize("built", [False, True], ids=["stored", "built"])
async def test_a_refusal_names_the_call_it_points_at(
    pointer: str, named: str | None, built: bool
) -> None:
    refusal = problem("derive_step_invalid", pointer=pointer, cause="several_members")

    class Refusing(DeriveServer):
        def __call__(self, request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/versions") is built:
                return refusal
            return super().__call__(request)

    recipe = analysis.aggregate(DATASET, by="provider").rank(period=(2023, 2018))
    async with client(Refusing()) as api:
        with pytest.raises(InvalidRequestError) as caught:
            await api.fetch(recipe)
    error = caught.value
    assert error.code == "derive_step_invalid"
    assert error.problem is not None
    assert error.problem["cause"] == "several_members"
    assert (" is " in str(error)) is (named is not None)
    assert named is None or named in str(error)


@pytest.mark.parametrize("pointer", ["/derive", "/derive/steps/0"])
async def test_an_error_keeps_the_cause_it_was_raised_with(
    pointer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hinted copy names the refusal as its cause. Any other error is raised as it
    was, with its own cause."""
    cause = OSError("reset")
    refused = DfoError(
        "refused", code="derive_step_invalid", problem={"pointer": pointer}
    )

    async def refuse(*args: object, **kwargs: object) -> str:
        raise refused from cause

    monkeypatch.setattr("dfo._datasets.resolve.stored_edit", refuse)
    async with client(DeriveServer()) as api:
        with pytest.raises(DfoError) as caught:
            await api.fetch(analysis.rank(DATASET))
    assert refused.__cause__ is cause
    if pointer == "/derive":
        assert caught.value is refused
    else:
        assert caught.value.__cause__ is refused


@pytest.mark.parametrize(
    "options",
    [
        {"window": "latest"},
        {"entities": {"recipient": ["country/KEN"]}},
        {"facets": {"provenance": None}},
        {"currency": "EUR"},
        {"price_basis": "current"},
        {"base_year": 2022},
        {"party_totals": False},
        {"latest": True},
        {"as_of": "2026-10-28"},
        {"slot": 1},
        {"layout": "long"},
        {"strict": 1},
    ],
    ids=lambda options: next(iter(options)),
)
async def test_an_option_a_recipe_does_not_take_is_refused_unsent(
    options: dict[str, Any],
) -> None:
    server = DeriveServer()
    async with client(server) as api:
        with pytest.raises(DfoError) as caught:
            await api.fetch(analysis.rank(DATASET), **options)
    assert caught.value.code == "invalid_argument"
    assert next(iter(options)) in str(caught.value)
    assert server.requests == []
