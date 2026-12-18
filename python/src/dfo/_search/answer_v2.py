"""Answers from `POST /v2/search/resolve`, read into the same `AsyncAnswer` a
`/api/v1` search returns.

A client built with `search_api="v2"` posts a question as `{"question": ...}`
and a search by series codes as a `parts` body, one part per code
(`parts_body`), buffered, under the client's `v2_base_url`. A problem maps as
every `/v2` problem does (`dfo._datasets.v2.v2_error`): by its `action`, with
the class its status names.

`answer_from_v2_body` reads the answer. Each member lands where the `/api/v1`
reader puts the same fact:

- a definite part's `dataset` is its `spec`, a `Spec` holding the dataset id
  and the part's sentence and no definition, as a `/v2` fetch's member spec
  is; `answer.datasets` lists the ids, and `answer.specs` is empty, since no
  spec holds a definition to build from;
- a candidate's `dataset` is its spec, its `sentence` its label's stand-in,
  and its `reason` is kept;
- a part's `question` is its `variable_text`, `steps` its `operations`, a
  refusal's code a no-data or unsupported part's `reason` and its `detail` the
  `message`, and an `edit` alternative carrying an `ask` an `Option` whose
  `data_query` is that body;
- `scope` alternatives on axis `source` are the part's `sources`, none of
  which carries a request;
- every alternative is on the part's `alternatives`, a refusal's on its
  `refusal.alternatives`;
- a warning's `detail` is its `message` and its `params`, such as
  `loose_match`'s, are kept;
- a declined answer's refusal code is its `reason`, and its `next` requests
  are on `answer.refusal`.

A part asked by a series code is checked against its tokens of kind `code`:
a definite part whose code tokens are not that code alone is a gap of kind
`no_data`, as in a `/api/v1` answer.
"""

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from dfo._core.codes import CONTRACT_VIOLATION, UNEXPECTED_RESPONSE
from dfo._core.errors import client_error
from dfo._core.refusals import describing, trace_id_of
from dfo._core.text import cited
from dfo._core.timeouts import SEARCH_TIMEOUT, CallTimeout
from dfo._core.types import (
    Alternative,
    Assumption,
    Candidate,
    CandidatesPart,
    DefinitePart,
    Departure,
    Gap,
    NextRequest,
    NoDataPart,
    Notice,
    Option,
    Part,
    PartSource,
    Refusal,
    RequestedOperation,
    Spec,
    UnknownPart,
    UnsupportedPart,
)
from dfo._datasets.build import response_json
from dfo._datasets.fetch import SessionSource
from dfo._datasets.v2 import _send
from dfo._search import display as _display
from dfo._search.answer import AsyncAnswer, _gap
from dfo._search.structured import check_reply

RESOLVE_V2_PATH = "/search/resolve"
# The format `to_json` writes a `/v2` answer in.
V2_ANSWER_FORMAT = 4
_DECLINED = "declined"
# The v2 role each `role_text` a parsed entity posts reads as.
_ROLES = {"from": "provider", "to": "recipient"}
# The v2 role each v1 flow role key in `open_roles` reads as.
_OPEN_ROLES = {"origin": "provider", "destination": "recipient"}


def parts_body(parsed: Mapping[str, Any]) -> dict[str, Any]:
    """The `/v2` parts body that asks what a parsed input from
    `dfo._search.structured.parsed_input` asks, member for member.

    `variable_text` is `text`, `source_code` `code`, `time_text` `time`, each
    entity a row naming its `node` and its role (`from` as `provider`, `to` as
    `recipient`, none as `place`), each source mention a `sources` row,
    `open_roles` map `origin` to `provider` and `destination` to `recipient`, and
    `separate` is carried word for word.
    """
    return {"parts": [_part_request(part) for part in parsed["parts"]]}


def _part_request(part: Mapping[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {"text": part["variable_text"]}
    if part.get("separate"):
        body["separate"] = True
    if open_roles := part.get("open_roles"):
        body["open_roles"] = [_OPEN_ROLES.get(role, role) for role in open_roles]
    if entities := part.get("entities"):
        body["entities"] = [
            {
                "text": entity["text"],
                "node": entity["dcid"],
                "role": _ROLES.get(entity.get("role_text", ""), "place"),
            }
            for entity in entities
        ]
    if (time := part.get("time_text")) is not None:
        body["time"] = time
    if sources := part.get("sources"):
        body["sources"] = [{"text": source["text"]} for source in sources]
    if (code := part.get("source_code")) is not None:
        body["code"] = code
    return body


async def resolve_v2(
    source: SessionSource,
    body: Mapping[str, Any],
    /,
    *,
    question: str | None,
    timeout: CallTimeout,
    codes: Sequence[str | None] | None = None,
) -> AsyncAnswer:
    """Post one body to `/v2/search/resolve` and read the answer.

    Args:
        source: Returns the session to post through; its transport has a
            `v2_base_url`.
        body: A question or parts body.
        question: The question the answer stands for, kept on it.
        timeout: As `dfo._search.answer.resolve` takes it.
        codes: The series code each part is checked against, in part order,
            for a search by codes.

    Raises:
        DfoError: The server answered a problem, mapped by its `action`.
        ContractError: The body is not JSON (`unexpected_response`), or not an
            answer the client can read (`contract_violation`).
    """
    session = source()
    transport = session.transport
    base = transport.v2_base_url
    if base is None:
        raise client_error(
            CONTRACT_VIOLATION, 'A /v2 search needs a client built with data_api="v2"'
        )
    response = await _send(
        transport,
        "POST",
        f"{base}{RESOLVE_V2_PATH}",
        json=dict(body),
        deadline=transport.deadline(
            transport.call_timeout(timeout, default=SEARCH_TIMEOUT)
        ),
        attempt_timeout=math.inf,
    )
    if response.status_code != 200:
        raise client_error(
            UNEXPECTED_RESPONSE,
            f"POST {response.request.url.path} answered HTTP "
            f"{response.status_code}, which the /v2 contract does not give it",
            status=response.status_code,
            trace_id=trace_id_of(response),
        )
    answer = response_json(response)
    trace_id = trace_id_of(response, answer)
    with describing(trace_id):
        return answer_from_v2_body(
            answer, question=question, source=source, trace_id=trace_id, codes=codes
        )


def answer_from_v2_body(
    body: object,
    /,
    *,
    question: str | None,
    source: SessionSource,
    trace_id: str | None = None,
    codes: Sequence[str | None] | None = None,
) -> AsyncAnswer:
    """Read a decoded `/v2` answer into an `AsyncAnswer`.

    `codes` are as `dfo._search.answer.answer_from_body` takes them. A question
    in words is checked against no code.

    Raises:
        ContractError: The body is not an object, its status is unknown, a
            declined answer has no refusal, a part lacks a member the client
            acts on, or, for a search by codes, the parts do not match the
            codes one to one (`contract_violation`).
    """
    if not isinstance(body, Mapping):
        raise client_error(CONTRACT_VIOLATION, "The Search answer is not an object")
    status = body.get("status")
    if not isinstance(status, str):
        raise client_error(CONTRACT_VIOLATION, "The Search answer names no status")
    warnings = _notices(body.get("warnings"))
    saved = _saved(question, body, codes)
    if status == _DECLINED:
        refusal = _refusal(body.get("refusal"), "/refusal")
        if refusal is None:
            raise client_error(
                CONTRACT_VIOLATION, "The declined Search answer names no refusal"
            )
        return AsyncAnswer(
            kind=_DECLINED,
            status=_DECLINED,
            sentence=None,
            question=question,
            reason=refusal.code,
            refusal=refusal,
            warnings=warnings,
            trace_id=trace_id,
            raw=body,
            _source=source,
            _json=saved,
        )
    parts = tuple(
        _part(part, f"/parts/{index}")
        for index, part in enumerate(_list(body, "parts"))
    )
    if codes is not None:
        check_reply(parts, warnings, codes, years=question is None)
    gaps = tuple(
        gap
        for index, part in enumerate(parts)
        if (
            gap := _gap(index, part)
            or _code_gap(index, part, codes[index] if codes is not None else None)
        )
        is not None
    )
    read = _display.answered(parts, gaps)
    sentence = body.get("sentence")
    return AsyncAnswer(
        kind="resolution",
        status=status,
        sentence=sentence
        if isinstance(sentence, str) and sentence
        else " ".join(part.sentence for part in parts if part.sentence),
        parts=parts,
        datasets=tuple(
            dict.fromkeys(
                part.spec.spec_id
                for index, part in enumerate(parts)
                if isinstance(part, DefinitePart) and index in read
            )
        ),
        complete=not gaps,
        gaps=gaps,
        question=question,
        warnings=warnings,
        timed_out=any(
            part.raw.get("partial") is True
            or (isinstance(part, NoDataPart) and part.reason == "timed_out")
            for part in parts
        ),
        trace_id=trace_id,
        raw=body,
        _source=source,
        _codes=tuple(codes) if codes is not None else None,
        _json=saved,
    )


def _saved(
    question: str | None, body: Mapping[str, Any], codes: Sequence[str | None] | None
) -> str:
    """The answer as `to_json` writes it: format 4, holding the answer whole."""
    saved: dict[str, Any] = {
        "format_version": V2_ANSWER_FORMAT,
        "question": question,
        "answer": body,
    }
    if codes is not None:
        saved["codes"] = list(codes)
    return json.dumps(saved, ensure_ascii=False)


def _part(part: object, pointer: str) -> Part:
    if not isinstance(part, Mapping):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's part at {pointer} is not an object",
        )
    status = part.get("status")
    common = _common(part, status if isinstance(status, str) else "")
    match status:
        case "definite":
            dataset = _dataset_id(part.get("dataset"), f"{pointer}/dataset")
            return DefinitePart(spec=Spec(dataset, {}, common["sentence"]), **common)
        case "candidates":
            listed = _list(part, "candidates")
            total = part.get("candidates_total")
            return CandidatesPart(
                candidates=tuple(
                    _candidate(item, f"{pointer}/candidates/{index}")
                    for index, item in enumerate(listed)
                ),
                truncated=isinstance(total, int) and total > len(listed),
                **common,
            )
        case "no_data" | "unsupported":
            refusal = _refusal(part.get("refusal"), f"{pointer}/refusal")
            if refusal is None:
                raise client_error(
                    CONTRACT_VIOLATION,
                    f"The Search answer's {status} part at {pointer} names no refusal",
                )
            if status == "unsupported":
                return UnsupportedPart(
                    reason=refusal.code,
                    message=refusal.detail,
                    refusal=refusal,
                    **common,
                )
            return NoDataPart(
                reason=refusal.code,
                message=refusal.detail,
                options=tuple(
                    Option(label=each.label, mentions=(), data_query=each.raw["ask"])
                    for each in (*common["alternatives"], *refusal.alternatives)
                    if each.relation == "edit"
                    and isinstance(each.raw.get("ask"), Mapping)
                ),
                refusal=refusal,
                **common,
            )
    return UnknownPart(**common)


def _common(part: Mapping[str, Any], status: str) -> dict[str, Any]:
    """The members every part status shares, as `Part` keyword arguments."""
    alternatives = _alternatives(part.get("alternatives"))
    return {
        "status": status,
        "variable_text": _text(part.get("question")),
        "sentence": _text(part.get("sentence")),
        "warnings": _notices(part.get("warnings")),
        "departures": tuple(
            Departure(
                code=_text(item.get("code")) or "",
                text=_text(item.get("detail")) or "",
                asked=_text(item.get("asked")),
                shown=_text(item.get("served")),
                binding_ref=_text(item.get("about")),
            )
            for item in _objects(part.get("departures"))
        ),
        "operations": tuple(
            RequestedOperation(
                verb=step["verb"],
                phrase=step["phrase"],
                over=_text(step.get("over")),
                target_year=period
                if isinstance(period := step.get("period"), int)
                and not isinstance(period, bool)
                else None,
            )
            for step in _objects(part.get("steps"))
            if isinstance(step.get("verb"), str) and isinstance(step.get("phrase"), str)
        ),
        "assumptions": _assumptions(part.get("assumptions")),
        "sources": tuple(
            PartSource(
                key=each.node or each.label,
                label=each.label,
                kind="equivalent",
                status="offered" if each.available is not False else "greyed",
                current=each.active is True,
                reason=each.reason if each.available is False else None,
                caveats=each.caveats,
                raw=each.raw,
            )
            for each in alternatives
            if each.relation == "scope" and each.axis == "source"
        ),
        "alternatives": alternatives,
        "alternatives_truncated": part.get("alternatives_truncated") is True,
        "raw": part,
    }


def _candidate(item: object, pointer: str) -> Candidate:
    if not isinstance(item, Mapping):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's candidate at {pointer} is not an object",
        )
    sentence = _text(item.get("sentence"))
    return Candidate(
        spec=Spec(_dataset_id(item.get("dataset"), f"{pointer}/dataset"), {}, sentence),
        sentence=sentence,
        label=None,
        source=None,
        unit=None,
        raw=item,
        assumptions=_assumptions(item.get("assumptions")),
        reason=_text(item.get("reason")),
    )


def _code_gap(index: int, part: Part, code: str | None) -> Gap | None:
    """The gap a definite part asked by `code` leaves when its tokens of kind
    `code` are not that code alone. None when they are, or no code was asked."""
    if code is None or not isinstance(part, DefinitePart):
        return None
    held = [
        token.get("text")
        for token in _objects(part.raw.get("tokens"))
        if token.get("kind") == "code"
    ]
    if held and all(
        isinstance(each, str) and each.upper() == code.upper() for each in held
    ):
        return None
    fact = (
        f"Search's reading for series code {cited(code)} names "
        + (", ".join(cited(each) for each in held) if held else "no series code")
        + ", so it may hold another series"
    )
    exits = (
        f"Narrow it with variable= or source=, as in dfo.search(codes=[{cited(code)}], "
        f"source=...), or take the reading as it is: "
        f"client.fetch(answer.parts[{index}].spec.spec_id)"
    )
    return Gap(index, part, "no_data", f"{fact}. {exits}")


def _refusal(value: object, pointer: str) -> Refusal | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or not isinstance(value.get("code"), str):
        raise client_error(
            CONTRACT_VIOLATION,
            f"The Search answer's refusal at {pointer} names no code",
        )
    return Refusal(
        code=value["code"],
        action=_text(value.get("action")) or "",
        detail=_text(value.get("detail")),
        next=tuple(
            NextRequest(
                method=item["method"],
                href=item["href"],
                body=body if isinstance(body := item.get("body"), Mapping) else None,
                tool=_text(item.get("tool")),
            )
            for item in _objects(value.get("next"))
            if isinstance(item.get("method"), str) and isinstance(item.get("href"), str)
        ),
        alternatives=_alternatives(value.get("alternatives")),
    )


def _alternatives(value: object) -> tuple[Alternative, ...]:
    return tuple(
        Alternative(
            relation=_text(item.get("relation")) or "",
            label=_text(item.get("label")) or "",
            dataset=_text(_mapping(item.get("dataset")).get("id")),
            axis=_text(item.get("axis")),
            about=_text(item.get("about")),
            sentence=_text(item.get("sentence")),
            reason=_text(item.get("reason")),
            node=_text(item.get("node")),
            active=_flag(item.get("active")),
            available=_flag(item.get("available")),
            caveats=tuple(
                each for each in _list(item, "caveats") if isinstance(each, str)
            ),
            rows=rows
            if isinstance(rows := item.get("rows"), int) and not isinstance(rows, bool)
            else None,
            rows_exact=_flag(item.get("rows_exact")),
            raw=item,
        )
        for item in _objects(value)
    )


def _assumptions(value: object) -> tuple[Assumption, ...]:
    return tuple(
        Assumption(
            kind=item["code"],
            binding_ref=_text(item.get("about")) or "",
            text=_text(item.get("detail")) or _text(item.get("value")) or "",
            refs=tuple(
                node["node"]
                for node in _objects(item.get("value"))
                if isinstance(node.get("node"), str)
            ),
        )
        for item in _objects(value)
        if isinstance(item.get("code"), str)
    )


def _notices(value: object) -> tuple[Notice, ...]:
    return tuple(
        Notice(
            code=_text(item.get("code")) or "",
            severity=_text(item.get("severity")) or "",
            message=_text(item.get("detail")) or "",
            params=_mapping(item.get("params")),
        )
        for item in _objects(value)
    )


def _dataset_id(value: object, pointer: str) -> str:
    dataset = _mapping(value).get("id")
    if not isinstance(dataset, str) or not dataset:
        raise client_error(
            CONTRACT_VIOLATION, f"The Search answer names no dataset id at {pointer}/id"
        )
    return dataset


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(item: Mapping[str, Any], name: str) -> list[Any]:
    value = item.get(name)
    return value if isinstance(value, list) else []


def _objects(value: object) -> list[Mapping[str, Any]]:
    listed = value if isinstance(value, list) else []
    return [item for item in listed if isinstance(item, Mapping)]
