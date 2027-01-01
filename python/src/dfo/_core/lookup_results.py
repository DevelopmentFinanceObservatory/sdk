"""The results of the lookups: a name's match, a graph node, a node's members and a
code's registry entry.

Each class is a frozen, slotted dataclass read from a decoded response. `Match`,
`Node` and `Code` keep what they were read from untouched as `raw`, out of equality
and hashing. `str()` gives the one line a person reads, such as
`Kenya -> Kenya  country/KEN  (place)`, and `repr()` wraps that line in the class's
name. A line holds at most `LINE_MAX` characters.
"""

from dataclasses import dataclass, field
from typing import Any, override

from dfo._core.parse import require_members, violation
from dfo._core.text import single_line
from dfo._core.types import Wire, clipped, counted

# The most characters `str()` gives, which leaves room for the class name and
# its parentheses within the 200 characters of a repr line.
LINE_MAX = 180

# The most characters a match's name and a node's label take in a line, and the most
# choices a match's line names before it counts the rest.
_TEXT_MAX = 40
_LABEL_MAX = 30
_SHOWN_MAX = 3


def _line(text: str) -> str:
    return clipped(single_line(text), LINE_MAX)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True, slots=True)
class Node:
    """One node of the graph: a place, an organisation, a group, a code or another
    thing DFO's data names.

    Attributes:
        id: The node's id, the value `entities=` takes, such as `country/KEN`.
        kind: What the node is: `place`, `group`, `organisation`, `indicator`,
            `source`, `code`, `class`, `property` or `other`. A kind this client
            does not list passes through.
        label: The node's name, such as "Kenya".
        origin: Where DFO holds the node: `base`, `dfo` or `un_system`.
        description: The prose held on the node, or None when it has none.
        raw: The server's node, as decoded. From `lookup.node` it can also hold
            `documentation`, `coverage` and `neighbours`.
    """

    id: str
    kind: str
    label: str
    origin: str
    description: str | None = None
    raw: Wire = field(default_factory=dict, compare=False)

    @override
    def __str__(self) -> str:
        return _line(f"{_named(self, LINE_MAX)}  ({self.kind})")

    @override
    def __repr__(self) -> str:
        return f"Node({self})"


def _named(node: Node, width: int = _LABEL_MAX) -> str:
    """`Kenya  country/KEN`, the label cut to `width`."""
    return f"{clipped(node.label, width)}  {node.id}"


def _listed(nodes: tuple[Node, ...]) -> str:
    """The first nodes, and the count of the rest."""
    shown = [_named(node) for node in nodes[:_SHOWN_MAX]]
    if (rest := len(nodes) - _SHOWN_MAX) > 0:
        shown.append(f"+{rest} more")
    return " | ".join(shown)


@dataclass(frozen=True, slots=True)
class Match:
    """What one name resolved to.

    Attributes:
        name: The name as asked.
        status: `found`, `ambiguous` or `not_held`. A status this client does not
            list passes through.
        node: The node the name means, set for `found`. A `not_held` name can
            carry the node DFO knows and holds no data on.
        choices: The nodes an `ambiguous` name could mean, in the server's order.
        near_matches: The nodes whose name is close to a `not_held` name, nearest
            first. A fetch takes none of them by itself.
        raw: The server's result for the name, as decoded.
    """

    name: str
    status: str
    node: Node | None = None
    choices: tuple[Node, ...] = ()
    near_matches: tuple[Node, ...] = ()
    raw: Wire = field(default_factory=dict, compare=False)

    @override
    def __str__(self) -> str:
        name = clipped(self.name, _TEXT_MAX)
        if self.status == "found" and self.node is not None:
            return _line(f"{name} -> {self.node}")
        status = self.status.replace("_", " ")
        if self.node is not None:
            return _line(f"{name} -> {status}: {self.node}")
        if self.choices:
            return _line(f"{name} -> {status}: {_listed(self.choices)}")
        if self.near_matches:
            return _line(f"{name} -> {status}; nearest: {_listed(self.near_matches)}")
        return _line(f"{name} -> {status}")

    @override
    def __repr__(self) -> str:
        return f"Match({self})"


@dataclass(frozen=True, slots=True)
class NodeMember:
    """One member of a node, such as a country of a group or a code of a code list.

    Attributes:
        id: The member's id, the value `entities=` takes.
        label: The member's name.
        code: The published code, for `relation="code"`; otherwise None.
        parent: The id of the node the code sits under, for `relation="code"`, or
            None for a code at the top.
    """

    id: str
    label: str
    code: str | None = None
    parent: str | None = None

    @override
    def __str__(self) -> str:
        code = f"  code {self.code}" if self.code is not None else ""
        return _line(f"{self.label}  {self.id}{code}")

    @override
    def __repr__(self) -> str:
        return f"NodeMember({self})"


@dataclass(frozen=True, slots=True)
class Members:
    """The members of a node by one relation.

    Attributes:
        items: The members, in the server's order.
        count: How many members the server says there are, or None when it gives
            no count.
        gaps: What the listing lacks, in the server's words. An empty one means
            the listing is complete.
    """

    items: tuple[NodeMember, ...]
    count: int | None = None
    gaps: tuple[str, ...] = ()

    @override
    def __str__(self) -> str:
        held = counted(len(self.items), "member")
        if self.count is not None and self.count != len(self.items):
            held = f"{len(self.items):,} of {counted(self.count, 'member')}"
        gaps = f"; gaps: {', '.join(self.gaps)}" if self.gaps else ""
        return _line(f"{held}{gaps}")

    @override
    def __repr__(self) -> str:
        return f"Members({self})"


@dataclass(frozen=True, slots=True)
class Code:
    """A code's entry in the platform registry, which says what a refusal or
    warning with that code means.

    Attributes:
        code: The code, such as `spec_not_found`.
        definition: What the code means, when the registry defines it.
        raw: The server's entry, as decoded: its title, classification and the
            routes that send it.
    """

    code: str
    definition: str | None
    raw: Wire = field(compare=False)

    @override
    def __str__(self) -> str:
        if self.definition is None:
            return _line(self.code)
        return _line(f"{self.code}: {self.definition}")

    @override
    def __repr__(self) -> str:
        return f"Code({self})"


def read_code(body: Wire) -> Code:
    """The registry entry a code response holds."""
    return Code(body["code"], _text(body.get("definition")), body)


def _objects(value: object) -> list[tuple[int, Any]]:
    return list(enumerate(value)) if isinstance(value, list) else []


def read_node(value: object, pointer: str = "") -> Node:
    """The node an object of the response holds.

    Raises:
        ContractError: It lacks its `id`, `kind`, `label` or `origin` string
            (`contract_violation`).
    """
    node = require_members(
        value,
        "Node",
        (
            ("id", "string"),
            ("kind", "string"),
            ("label", "string"),
            ("origin", "string"),
        ),
        pointer,
    )
    return Node(
        node["id"],
        node["kind"],
        node["label"],
        node["origin"],
        _text(node.get("description")),
        node,
    )


def read_matches(body: Wire, count: int) -> list[Match]:
    """One match for each of the `count` names a lookup asked, in their order.

    Raises:
        ContractError: The response holds another number of results, a result lacks
            its `name` or `status` string, or a node lacks what `read_node` reads
            (`contract_violation`).
    """
    if len(body["items"]) != count:
        raise violation(
            f"The lookup of {counted(count, 'name')} lists "
            f"{counted(len(body['items']), 'result')}.",
            pointer="/items",
        )
    found = []
    for index, value in _objects(body["items"]):
        pointer = f"/items/{index}"
        result = require_members(
            value, "NameLookup", (("name", "string"), ("status", "string")), pointer
        )
        node = result.get("node")
        choices, near = (
            tuple(
                read_node(each, f"{pointer}/{key}/{position}")
                for position, each in _objects(result.get(key))
            )
            for key in ("choices", "near_matches")
        )
        found.append(
            Match(
                result["name"],
                result["status"],
                None if node is None else read_node(node, f"{pointer}/node"),
                choices,
                near,
                result,
            )
        )
    return found


def read_members(body: Wire) -> Members:
    """One page of members.

    Raises:
        ContractError: A member lacks its `id` or `label` string
            (`contract_violation`).
    """
    items = []
    for index, value in _objects(body["items"]):
        item = require_members(
            value,
            "MemberPage",
            (("id", "string"), ("label", "string")),
            f"/items/{index}",
        )
        items.append(
            NodeMember(
                item["id"],
                item["label"],
                _text(item.get("code")),
                _text(item.get("parent")),
            )
        )
    count = body.get("count")
    return Members(
        tuple(items),
        count if type(count) is int else None,
        tuple(gap for _, gap in _objects(body.get("gaps")) if isinstance(gap, str)),
    )
