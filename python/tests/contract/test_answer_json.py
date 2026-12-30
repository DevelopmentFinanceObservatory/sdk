"""The answer format: `answer.to_json()` and `Answer.from_json`, on both clients."""

import asyncio
import inspect
import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from dfo._client import default as _default
from dfo._client.client import AsyncClient
from dfo._core.errors import ContractError, IncompleteAnswerError
from dfo._core.types import FormatError
from dfo._http.transport import AsyncTransport
from dfo._http.transport import Session as AsyncSession
from dfo._search.answer import AsyncAnswer
from dfo._sync._client.client import Client
from dfo._sync._http.transport import Session, Transport
from dfo._sync._search.answer import Answer
from tests._data import DATA
from tests._fetch_support import BASE
from tests._versions import VersionServer

FLAVOURS = ["async", "sync"]
TRACE = "7f3c0a5be2d94e1c8a6f0b2d4e6a8c10"
BODY = json.loads(
    (DATA.parent / "data-v2/search-two-parts-candidates.json").read_text()
)
SAVED = json.dumps(
    {
        "format_version": 4,
        "question": "Germany's ODA and GNI from 2015 to 2022",
        "answer": {**BODY, "trace_id": TRACE},
    }
)


def client_over(
    flavour: str, handler: Callable[[httpx2.Request], httpx2.Response]
) -> AsyncClient | Client:
    options: dict[str, Any] = {
        "base_url": BASE,
        "api_key": False,
        "http_transport": httpx2.MockTransport(handler),
    }
    if flavour == "async":
        return AsyncClient._over(AsyncSession(AsyncTransport(**options)))
    return Client._over(Session(Transport(**options)))


def unexpected(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"unexpected {request.method} {request.url}")


def revive(flavour: str, text: str, client: AsyncClient | Client | None = None) -> Any:
    answer = AsyncAnswer if flavour == "async" else Answer
    client = client or client_over(flavour, unexpected)
    return answer.from_json(text, client=client)  # ty: ignore[invalid-argument-type]


def settle(value: Any) -> Any:
    """What a call returned, run to its end on the async client."""
    if not inspect.isawaitable(value):
        return value

    async def main() -> Any:
        return await value

    return asyncio.run(main())


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_saved_answer_writes_back_and_keeps_its_trace_id(flavour: str) -> None:
    answer = revive(flavour, SAVED)
    assert json.loads(answer.to_json()) == json.loads(SAVED)
    assert answer.question == json.loads(SAVED)["question"]
    assert answer.raw == BODY
    with pytest.raises(IncompleteAnswerError) as caught:
        settle(answer.fetch())
    assert caught.value.trace_id == TRACE


def test_a_sync_answer_revived_without_a_client_goes_through_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = VersionServer()
    monkeypatch.setattr(_default, "_client", client_over("sync", server))
    data = Answer.from_json(SAVED).fetch(partial=True)
    assert [member.spec.spec_id for member in data.members] == [
        BODY["parts"][0]["dataset"]["id"]
    ]


def edited(change: Callable[[dict[str, Any]], object]) -> str:
    value = json.loads(SAVED)
    replaced = change(value)
    return json.dumps(value if replaced is None else replaced)


def with_codes(codes: object) -> str:
    """The saved answer as an answer to a search by codes."""
    return edited(lambda value: value.update(codes=codes))


@pytest.mark.parametrize(
    ("codes", "read"),
    [
        (
            [" DT.TDS.MLAT.CD\ufeff", "DT.TDS.BLAT.CD"],
            ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
        ),
        ([None, "DT.TDS.BLAT.CD"], [None, "DT.TDS.BLAT.CD"]),
        (["DT.TDS.MLAT.CD", " DT.TDS.MLAT.CD"], ["DT.TDS.MLAT.CD", "DT.TDS.MLAT.CD"]),
    ],
    ids=["trimmed", "a-part-checked-against-none", "two-parts-checked-against-one"],
)
@pytest.mark.parametrize("flavour", FLAVOURS)
def test_codes_read_back_trimmed_one_per_part(
    flavour: str, codes: list[str | None], read: list[str | None]
) -> None:
    assert json.loads(revive(flavour, with_codes(codes)).to_json())["codes"] == read


@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        ("{", ""),
        (edited(lambda value: [value]), ""),
        (edited(lambda value: value.__delitem__("question")), "/question"),
        (edited(lambda value: value.update(extra=1)), "/extra"),
        (edited(lambda value: value.update(format_version=True)), "/format_version"),
        (edited(lambda value: value.update(question=5)), "/question"),
        (edited(lambda value: value.update(answer=[])), "/answer"),
        (edited(lambda value: value.update(format_version=5)), "/format_version"),
        (with_codes("DT.TDS.MLAT.CD"), "/codes"),
        (with_codes(["DT.TDS.MLAT.CD"]), "/codes"),
        (with_codes(["DT.TDS.MLAT.CD", " "]), "/codes"),
        (with_codes(["DT.TDS.MLAT.CD", "\ufeff"]), "/codes"),
        (with_codes([1, "DT.TDS.MLAT.CD"]), "/codes"),
        (with_codes(None), "/codes"),
    ],
    ids=[
        "not-json",
        "not-an-object",
        "a-missing-member",
        "a-member-the-format-does-not-name",
        "a-boolean-format-version",
        "a-question-that-is-not-a-string",
        "an-answer-that-is-not-an-object",
        "another-format-version",
        "codes-that-are-not-an-array",
        "codes-short-of-the-parts",
        "a-blank-code",
        "a-code-only-a-byte-order-mark",
        "a-code-that-is-not-a-string",
        "null-codes",
    ],
)
@pytest.mark.parametrize("flavour", FLAVOURS)
def test_text_outside_the_format_raises_format_invalid(
    flavour: str, text: str, pointer: str
) -> None:
    with pytest.raises(FormatError) as caught:
        revive(flavour, text)
    assert (caught.value.reason, caught.value.pointer) == ("format_invalid", pointer)


@pytest.mark.parametrize("version", [1, 2, 3])
@pytest.mark.parametrize("flavour", FLAVOURS)
def test_an_answer_from_api_v1_is_refused_and_says_to_ask_again(
    flavour: str, version: int
) -> None:
    text = json.dumps(
        {
            "format_version": version,
            "question": "aid to Kenya",
            "answer": {"kind": "resolution", "parts": []},
        }
    )
    with pytest.raises(FormatError) as caught:
        revive(flavour, text)
    assert (caught.value.reason, caught.value.pointer) == (
        "format_invalid",
        "/format_version",
    )
    assert "/api/v1" in str(caught.value)
    assert "ask the question again" in str(caught.value)


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_body_is_checked_as_a_fresh_search_response_with_its_trace_id(
    flavour: str,
) -> None:
    text = edited(lambda value: value["answer"]["parts"][1].__delitem__("status"))
    with pytest.raises(ContractError) as caught:
        revive(flavour, text)
    assert caught.value.code == "contract_violation"
    assert "/parts/1" in str(caught.value)
    assert caught.value.trace_id == TRACE
