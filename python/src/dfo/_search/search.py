"""Search by a question or by publisher series codes."""

from collections.abc import Sequence

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import client_error
from dfo._core.timeouts import CLIENT_TIMEOUT, CallTimeout
from dfo._core.types import Window
from dfo._datasets.build import Entities
from dfo._http.transport import SessionSource
from dfo._search.answer import AsyncAnswer
from dfo._search.answer_v2 import resolve_v2
from dfo._search.display import search_status
from dfo._search.structured import parts_body


async def search(
    session_source: SessionSource,
    question: str | None = None,
    /,
    *,
    codes: Sequence[str] | None = None,
    variable: str | None = None,
    entities: Entities | None = None,
    window: Window | None = None,
    open_roles: Sequence[str] | None = None,
    source: str | None = None,
    timeout: CallTimeout = CLIENT_TIMEOUT,
) -> AsyncAnswer:
    """Ask Search a question, or for publisher series codes. The options are those
    `AsyncClient.search` documents.

    Text with a lone surrogate is refused, since UTF-8 cannot encode it. A search by
    codes raises `ContractError` when it is answered with another number of parts than
    codes, or Search could not read the years sent.
    """
    structured = {
        "codes": codes,
        "variable": variable,
        "entities": entities,
        "window": window,
        "open_roles": open_roles,
        "source": source,
    }
    given = [name for name, value in structured.items() if value is not None]
    if isinstance(question, list | tuple):
        raise client_error(
            INVALID_ARGUMENT,
            "search reads a positional argument as a question in words; pass "
            "series codes by keyword: search(codes=[...])",
        )
    if question is not None and given:
        raise client_error(
            INVALID_ARGUMENT,
            f"search takes a question in words or series codes, not both; Search "
            f"does not read a question beside {_listed(given)}. Name the places "
            "and years in the keywords: search(codes=[...], entities=..., "
            "window=...)",
        )
    if given:
        if codes is None:
            verb = "qualifies" if len(given) == 1 else "qualify"
            raise client_error(
                INVALID_ARGUMENT,
                f"{_listed(given)} {verb} the series codes a search asks for; "
                "pass codes=[...], or ask a question in words",
            )
        request = parts_body(
            codes,
            variable=variable,
            entities=entities,
            window=window,
            open_roles=open_roles,
            source=source,
        )
        asked = [part["code"] for part in request["parts"]]
        with search_status(", ".join(asked)):
            return await resolve_v2(
                session_source, request, question=None, timeout=timeout, codes=asked
            )
    if question is None:
        raise client_error(
            INVALID_ARGUMENT,
            "search takes a question in words, or series codes: search(codes=[...])",
        )
    if not isinstance(question, str) or not question.strip():
        raise client_error(
            INVALID_ARGUMENT, f"question is the text to search for, not {question!r}"
        )
    try:
        question.encode()
    except UnicodeEncodeError as error:
        raise client_error(
            INVALID_ARGUMENT,
            f"question holds the lone surrogate {question[error.start]!r} at "
            f"position {error.start}, which UTF-8 cannot encode",
        ) from error
    with search_status(question):
        return await resolve_v2(
            session_source,
            {"question": question},
            question=question,
            timeout=timeout,
        )


def _listed(names: Sequence[str]) -> str:
    """Names as a sentence lists them: `a`, `a and b`, `a, b and c`."""
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"
