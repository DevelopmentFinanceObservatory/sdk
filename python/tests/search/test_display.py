"""Tests for how an answer reads: its text, its notebook HTML and its status line."""

import json
import sys
import types
from typing import Any

import pytest

from dfo._datasets.fetch import Session
from dfo._search import display as _display
from dfo._search.answer import AsyncAnswer, answer_from_body
from tests._data import CONTRACT, load


def no_session() -> Session:
    raise AssertionError("the display sends no request")


def read(body: str | dict[str, Any]) -> AsyncAnswer:
    wire = load(body) if isinstance(body, str) else body
    return answer_from_body(wire, question="q", source=no_session)


def test_a_complete_answer_reads_as_its_sentence_and_what_search_did_not_do() -> None:
    wire = load("search-top5.json")
    assert repr(read(wire)).splitlines() == [
        wire["rendered_sentence"],
        '  Not done: rank ("top 5 donors")',
        "  Note: No aid type was named, so the answer covers official development "
        "assistance.",
        "  Note: no provider was named; the answer was resolved across every "
        "provider with data.",
        "  Fetch: answer.fetch()",
    ]


@pytest.mark.parametrize(
    ("code", "shown"),
    [("unit_conversion_applied", False), ("stated_choice_not_applied", True)],
)
def test_only_a_listed_info_warning_is_shown(code: str, shown: bool) -> None:
    wire = load("search-1.json")
    warning = wire["parts"][0]["warnings"][0]
    warning.update(severity="info", code=code)
    expected = [wire["rendered_sentence"], "  Fetch: answer.fetch()"]
    if shown:
        expected.insert(1, f"  Note: {warning['message']}")
    assert repr(read(wire)).splitlines() == expected


def test_an_incomplete_answer_reads_as_what_is_answered_and_missing() -> None:
    assert repr(read("search-4.json")).splitlines() == [
        "Answered 1 of 2 parts of your question.",
        '  answered "debt service": Kenya\'s external debt service owed to all '
        "creditors, 1970 to 2024. Current US dollars · World Bank International "
        "Debt Statistics (IDS).",
        '  missing  "price of tea": Could not match "price of tea" to a supported '
        "indicator. Try a different wording or a related indicator.",
        "  Or take the answered part: answer.fetch(partial=True)",
    ]


def test_an_incomplete_answer_shows_a_shown_warning_beside_its_reading() -> None:
    wire = load("search-4.json")
    warning = {
        "severity": "info",
        "code": "stated_choice_not_applied",
        "message": "Provider left out.",
    }
    hidden = {**warning, "code": "unit_conversion_applied", "message": "Hidden."}
    wire["parts"][0]["warnings"] = [warning, hidden]
    lines = repr(read(wire)).splitlines()
    assert lines[2] == f"    Note: {warning['message']}"
    assert not any("Hidden." in line for line in lines)
    assert lines[3].startswith('  missing  "price of tea"')


def sources_offered(index: int) -> dict[str, Any]:
    """The Search response at `index` of `search-sources-offered`."""
    record = json.loads(
        (CONTRACT / "scenarios/search-sources-offered.json").read_text()
    )
    return record["exchanges"][index]["response"]["json"]


def test_a_part_with_other_sources_names_them_and_the_call_that_follows() -> None:
    lines = repr(read(sources_offered(0))).splitlines()
    assert lines[1:] == [
        "  Other sources: OECD Creditor Reporting System (CRS), IATI · "
        'answer.follow("provenance/OECDCreditorReportingSystem")',
        "  Fetch: answer.fetch()",
    ]


def test_several_parts_with_other_sources_name_each_part() -> None:
    lines = repr(read(sources_offered(2))).splitlines()
    assert lines[-3:] == [
        '  Other sources for "gross ODA": OECD DAC2a, IATI · '
        'answer.follow("provenance/OECDDAC2A", part="gross ODA")',
        '  Other sources for "net ODA": OECD Creditor Reporting System (CRS) · '
        'answer.follow("provenance/OECDCreditorReportingSystem", part="net ODA")',
        "  Fetch: answer.fetch()",
    ]


def test_a_one_part_answer_chooses_a_candidate_by_index_alone() -> None:
    lines = repr(read("search-2.json")).splitlines()
    assert lines[0] == "Answered 0 of 1 part of your question."
    assert lines[-1] == "  Choose: answer.choose(0).fetch()"


def test_a_place_choice_names_the_word_it_settles_and_the_first_option() -> None:
    wire = load("search-3.json")
    part = wire["parts"][0]["no_data"]
    part["options"] = [
        {"mentions": ["Congo"], "label": label, "data_query": {}}
        for label in ("Congo [DRC]", "Congo [Republic]")
    ]
    assert repr(read(wire)).splitlines()[-3:] == [
        "    [0] Congo [DRC]",
        "    [1] Congo [Republic]",
        '  Choose: answer.choose("Congo [DRC]").fetch()',
    ]


def place_options(*mentions: str) -> list[dict[str, Any]]:
    return [
        {"mentions": [mention], "label": f"{mention} [{index}]", "data_query": {}}
        for mention in mentions
        for index in range(2)
    ]


@pytest.mark.parametrize(
    ("mentions", "parts"),
    [
        (("Congo", "Niger"), ('"Congo"', '"Niger"')),
        (("Congo", "Congo"), ('"GDP"', '"ODA disbursements"')),
    ],
    ids=["a-word-names-the-part", "a-shared-word-falls-back-to-the-variable"],
)
def test_several_waiting_gaps_name_the_part_by_keyword(
    mentions: tuple[str, str], parts: tuple[str, str]
) -> None:
    wire = load("search-two-places.json")
    for part, mention in zip(wire["parts"], mentions, strict=True):
        part["no_data"]["options"] = place_options(mention)
    choose = [line for line in repr(read(wire)).splitlines() if "Choose:" in line]
    assert choose == [
        f'  Choose: answer.choose("{mention} [0]", part={part}).fetch()'
        for mention, part in zip(mentions, parts, strict=True)
    ]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "search-declined.json",
            "Search declined the question: it asks for an argument and names no "
            "data to show.\n  Next: ask for a figure DFO publishes; "
            "dfo.lookup.catalogue() lists example questions.",
        ),
        (
            "search-catalogue.json",
            "Search answered with the catalogue: the question asks what DFO holds "
            "and names no indicator.\n  Next: dfo.lookup.catalogue() lists what DFO "
            "holds, with example questions.",
        ),
    ],
)
def test_a_declined_answer_reads_as_its_reason_and_next_call(
    body: str, expected: str
) -> None:
    assert repr(read(body)) == expected


def test_the_html_escapes_every_server_string() -> None:
    wire = load("search-4.json")
    wire["parts"][1]["no_data"]["message"] = "<script>alert(1)</script>"
    wire["parts"][0]["spec"]["resolved"]["rendered_sentence"] = "Debt & <b>more</b>"
    page = read(wire)._repr_html_()
    assert "<script>" not in page
    assert "<b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "Debt &amp; &lt;b&gt;more&lt;/b&gt;" in page


def test_the_status_line_shows_only_inside_a_notebook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown: list[Any] = []

    class Handle:
        def update(self, data: dict[str, str], *, raw: bool) -> None:
            shown.append(("update", data))

    def display(data: dict[str, str], *, raw: bool, display_id: bool) -> Handle:
        shown.append(("display", data))
        return Handle()

    with _display.search_status("ODA"):
        pass
    assert shown == []

    ipython = types.ModuleType("IPython")
    ipython.get_ipython = lambda: types.SimpleNamespace(kernel=object())  # ty: ignore[unresolved-attribute]
    ipython_display = types.ModuleType("IPython.display")
    ipython_display.display = display  # ty: ignore[unresolved-attribute]
    monkeypatch.setitem(sys.modules, "ipykernel", types.ModuleType("ipykernel"))
    monkeypatch.setitem(sys.modules, "IPython", ipython)
    monkeypatch.setitem(sys.modules, "IPython.display", ipython_display)
    with _display.search_status("ODA"):
        assert shown == [("display", {"text/plain": "Searching DFO: ODA"})]
    assert shown[-1] == ("update", {"text/plain": ""})

    shown.clear()
    monkeypatch.setenv("DFO_PROGRESS", "0")
    with _display.search_status("ODA"):
        pass
    assert shown == []
