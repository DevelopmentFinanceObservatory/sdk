"""`scripts/gen_wire.py` renders the contract's enums and rules, and refuses one that
breaks its format."""

from typing import Any

import gen_wire
import pytest

SCHEMAS: dict[str, Any] = {
    "Op": {
        "properties": {
            "note": {"type": "string"},
            "status": {"type": "string", "enum": ["pending", "done"]},
        },
    },
    "Level": {"properties": {"rank": {"enum": [1, 2]}}},
}


def test_each_named_enum_is_a_literal_alias_of_its_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gen_wire,
        "NAMED_ENUMS",
        {"OpStatus": (("Op", "properties", "status"), "Where an op stands.")},
    )
    source = gen_wire.render_wire(SCHEMAS)
    assert '\ntype OpStatus = Literal["pending", "done"]\n' in source


@pytest.mark.parametrize(
    "path",
    [
        ("Op", "properties", "note"),
        ("Level", "properties", "rank"),
        ("Op", "properties", "missing"),
    ],
    ids=["no-enum", "not-a-string", "unknown-member"],
)
def test_a_named_enum_without_a_string_enum_is_refused(
    monkeypatch: pytest.MonkeyPatch, path: tuple[str, ...]
) -> None:
    monkeypatch.setattr(gen_wire, "NAMED_ENUMS", {"OpStatus": (path, "Doc.")})
    with pytest.raises(SystemExit):
        gen_wire.render_wire(SCHEMAS)


def _column_rule(slots: object) -> dict[str, Any]:
    return {"format_version": 1, "rule": "reading-order", "reading_columns": slots}


def test_the_reading_columns_render_as_a_tuple_of_slots() -> None:
    source = gen_wire.render_reading_order(_column_rule([["a"], ["b_label", "b"]]))
    assert "    ('a',),\n    ('b_label', 'b'),\n" in source


@pytest.mark.parametrize(
    "rule",
    [
        {**_column_rule([["a"]]), "format_version": 2},
        {**_column_rule([["a"]]), "rule": "key-format"},
        _column_rule([]),
        _column_rule([[]]),
        _column_rule([["a", 1]]),
        _column_rule([["a"], ["b", "a"]]),
        _column_rule([["a", "a"]]),
        _column_rule([["a"], ["stat_var"]]),
        _column_rule([["a"], ["part_label", "part"]]),
    ],
    ids=[
        "format",
        "rule",
        "no-slot",
        "empty-slot",
        "not-a-name",
        "repeated",
        "repeated-in-slot",
        "stat-var",
        "part",
    ],
)
def test_a_reading_order_rule_that_breaks_the_format_is_refused(
    rule: dict[str, Any],
) -> None:
    with pytest.raises(SystemExit):
        gen_wire.render_reading_order(rule)


def _role_rule(
    keys: object,
    flow_keys: object = ("origin",),
    columns: object = None,
) -> dict[str, Any]:
    return {
        "format_version": 1,
        "rule": "role-keys",
        "keys": keys,
        "flow_keys": list(flow_keys) if isinstance(flow_keys, tuple) else flow_keys,
        "columns": {"provider": "origin"} if columns is None else columns,
    }


def test_the_role_keys_render_as_maps_and_the_flow_keys() -> None:
    source = gen_wire.render_role_keys(
        _role_rule(
            {"place": "observationAbout", "origin": "origin"},
            columns={"provider": "origin", "creditor": "origin"},
        )
    )
    assert "    'place': 'observationAbout',\n    'origin': 'origin',\n" in source
    assert "FLOW_KEYS: Final[tuple[str, ...]] = ('origin',)" in source
    assert (
        "COLUMN_ROLE_KEYS: Final[Mapping[str, str]] = {\n"
        "    'provider': 'origin',\n    'creditor': 'origin',\n}"
    ) in source


@pytest.mark.parametrize(
    "rule",
    [
        {**_role_rule({"origin": "origin"}), "format_version": 2},
        {**_role_rule({"origin": "origin"}), "rule": "reading-order"},
        _role_rule({}),
        _role_rule(["origin"]),
        _role_rule({"origin": "origin", "place": ""}),
        _role_rule({"origin": "origin", "place": 1}),
        _role_rule({"origin": "origin", "place": "origin"}),
        _role_rule(
            {"origin": "origin", "observationAbout": "x", "place": "observationAbout"}
        ),
        _role_rule({"origin": "origin"}, ()),
        _role_rule({"origin": "origin"}, "origin"),
        _role_rule({"origin": "origin"}, ("origin", "origin")),
        _role_rule({"origin": "origin"}, ("destination",)),
        _role_rule({"origin": "origin", "place": "observationAbout"}, ("place",)),
        {k: v for k, v in _role_rule({"origin": "origin"}).items() if k != "columns"},
        _role_rule({"origin": "origin"}, columns={}),
        _role_rule({"origin": "origin"}, columns=["provider"]),
        _role_rule({"origin": "origin"}, columns={"": "origin"}),
        _role_rule({"origin": "origin"}, columns={"provider": "observationAbout"}),
    ],
    ids=[
        "format",
        "rule",
        "no-key",
        "not-a-map",
        "empty-wire-role",
        "not-a-name",
        "two-keys-one-role",
        "wire-role-is-a-key",
        "no-flow-key",
        "flow-keys-not-a-list",
        "flow-key-repeated",
        "flow-key-unmapped",
        "flow-key-renamed",
        "no-columns",
        "empty-columns",
        "columns-not-a-map",
        "column-not-a-name",
        "column-not-a-caller-key",
    ],
)
def test_a_role_keys_rule_that_breaks_the_format_is_refused(
    rule: dict[str, Any],
) -> None:
    with pytest.raises(SystemExit):
        gen_wire.render_role_keys(rule)
