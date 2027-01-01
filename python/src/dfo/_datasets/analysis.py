"""The nine calculations DFO stores as datasets, and the `Recipe` that holds a chain
of them.

A recipe is a value: it does no I/O, and `dfo.fetch(recipe)` posts what
`recipe.derive()` returns to `POST /v2/datasets` and fetches the dataset that comes
back. Each function of this module is the method of the same name on its first
argument, so `rank(growth(data))` and `growth(data).rank()` are one recipe.

`derive()` names inputs `in0`, `in1`, … and steps `step0`, `step1`, … in the order
the calculation reads them. The names are part of what DFO stores, so one calculation
has one dataset id in every client. `tests/rules/derive.json` holds the bodies both
clients must give.

The client checks what it must to write the request. The server checks the rest, such
as whether the data has a column, and its refusal points at the step.
"""

import copy
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, NoReturn, override

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import DfoError, client_error, with_hint
from dfo._core.json_text import jcs_text
from dfo._core.periods import LatestYear
from dfo._core.refs import (
    OPS_ID,
    AnyRefMember,
    DatasetRef,
    VersionRefMember,
    member_version,
)
from dfo._core.text import capped, single_line
from dfo._core.types import SPEC_ID, Spec, clipped
from dfo._datasets.build import V2_ROLES, dcid_of, dcids_of
from dfo._datasets.dataset import DATA_METHODS, Dataset

type Input = str | Spec | Dataset | DatasetRef | Recipe
"""What a calculation reads: a dataset id or a `Spec`, read at its latest version; a
`Dataset` or a `DatasetRef`, read at the exact version it holds; or a `Recipe`."""

type Bound = int | LatestYear
"""A year a period starts or ends at: a number, or one `dfo.latest_year` counts back."""

type Columns = str | Sequence[str]
"""One column or several, such as `"provider"` or `["provider", "period"]`."""

type Pairing = str | Sequence[str] | Mapping[str, str]
"""The columns that match the rows of two datasets: one, several, or a map from a
column of the first to the column of the second that holds the same members, such as
`{"recipient": "place"}`."""

type Comparison = tuple[
    str, Literal[">", ">=", "<", "<=", "=", "!="], int | float | str | LatestYear
]
"""A column, a comparison and a value, such as `("period", ">=", 2015)`."""

type Operation = Literal["sum", "mean", "max", "min"]
"""How several values become one."""

type _Read = Recipe | str | AnyRefMember

# The most characters a recipe's repr holds.
_REPR_MAX = 1000

# What a problem about a derive points at: a step by its position, or an input.
_POINTER = re.compile(r"/derive/(?:steps/([0-9]+)|inputs/(in[0-9]+))(?:/.*)?")


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Recipe:
    """A calculation, as the functions of `dfo.analysis` and its own methods describe
    it.

    `dfo.fetch(recipe)` has DFO compute it and returns the result. A recipe does no
    I/O. Its methods are the functions of `dfo.analysis` without their first
    argument, and each returns a recipe one step longer. Two recipes that send the
    same request are equal and hash alike, and the repr prints the calls.

    Attributes:
        op: The step's `op` on the wire, such as `share`.
        members: The step's other members, without `as`, `input` and `of`.
        data: What the step reads: another recipe, a dataset id read at its latest
            version, or an exact version.
        other: The second thing a step of two sides reads, else None.
        call: The last call as the repr prints it, without what it reads, such as
            `rank(limit=5)`.
        own_total: Whether `other` is the `data` of a `share_of` given no total.
    """

    op: str
    members: Mapping[str, Any]
    data: _Read
    other: _Read | None = None
    call: str = ""
    own_total: bool = False

    def filter(
        self,
        *,
        keep: Mapping[str, object] | None = None,
        where: Comparison | Sequence[Comparison] | None = None,
        level: Mapping[str, str] | None = None,
    ) -> "Recipe":
        """Keep the rows that meet every condition, as `dfo.analysis.filter` does."""
        chain = self
        for column, bound in _mapping("keep", keep).items():
            ids = _kept(column, bound)
            chain = chain._where(
                {"column": _word(column), "in": ids}, keep={column: ids}
            )
        for column, comparison, value in _comparisons(where):
            condition = {
                "column": _word(column),
                "comparison": comparison,
                "value": _compared(value),
            }
            chain = chain._where(condition, where=(column, comparison, value))
        for column, place_level in _mapping("level", level).items():
            condition = {"column": _word(column), "place_level": place_level}
            chain = chain._where(condition, level={column: place_level})
        if chain is self:
            raise _refusal(
                "filter names what to keep: keep={'recipient': ['country/KEN']}, "
                "where=('period', '>=', 2015) or level={'place': 'Country'}"
            )
        return chain

    def aggregate(
        self,
        *,
        by: Columns | Mapping[str, object] | Sequence[object],
        operation: Operation = "sum",
        period: Literal["all"] | None = None,
        allow_sparse: bool = False,
    ) -> "Recipe":
        """One value for each group, as `dfo.analysis.aggregate` gives it."""
        members: dict[str, Any] = {"by": _groups(by), "operation": operation}
        if period is not None:
            members["period"] = period
        if allow_sparse is not False:
            members["allow_sparse"] = allow_sparse
        given = {"by": by, **_stated(operation=(operation, "sum"))}
        given |= _stated(period=(period, None), allow_sparse=(allow_sparse, False))
        return self._step("aggregate", members, "aggregate", given)

    def growth(
        self,
        *,
        period: tuple[Bound | None, Bound | None] | None = None,
        operation: Literal["relative", "difference"] = "relative",
    ) -> "Recipe":
        """The change of each line between two years, as `dfo.analysis.growth`
        gives it."""
        members: dict[str, Any] = {"operation": operation}
        if period is not None:
            members["period"] = {
                name: _bound(bound)
                for name, bound in zip(("from", "to"), _pair(period), strict=True)
                if bound is not None
            }
        given = _stated(period=(period, None), operation=(operation, "relative"))
        return self._step("growth", members, "growth", given)

    def rank(
        self,
        *,
        period: Bound | tuple[Bound, Bound] | Literal["all"] | None = None,
        operation: Operation | None = None,
        limit: int | Literal["all"] = 10,
        order: Literal["desc", "asc"] = "desc",
        partition_by: Columns | None = None,
    ) -> "Recipe":
        """The largest or smallest lines, as `dfo.analysis.rank` gives them."""
        members: dict[str, Any] = {"by": "value", "order": order, "limit": limit}
        if period is not None:
            members["period"] = _rank_period(period)
        if operation is not None:
            members["operation"] = operation
        if partition_by is not None:
            members["partition_by"] = _columns("partition_by", partition_by)
        given = _stated(
            period=(period, None),
            operation=(operation, None),
            limit=(limit, 10),
            order=(order, "desc"),
            partition_by=(partition_by, None),
        )
        return self._step("rank", members, "rank", given)

    def quotient_of(self, other: Input, /, *, by: Pairing | None = None) -> "Recipe":
        """Divide by `other`, as `dfo.analysis.quotient_of` does."""
        return self._paired("share", "quotient", "quotient_of", other, by)

    def share_of(
        self,
        total: Input | None = None,
        /,
        *,
        by: Pairing | None = None,
        match: Literal["keyed", "pooled"] | None = None,
    ) -> "Recipe":
        """Each value as a percentage of its total, as `dfo.analysis.share_of`
        gives it."""
        if total is not None:
            return self._paired("share", "share", "share_of", total, by, match=match)
        if by is None:
            raise _refusal(
                "share_of names a total, or in by the members to add up for one, such "
                "as share_of(data, by='provider')"
            )
        if match not in (None, "pooled"):
            raise _refusal(
                "share_of with no total divides by the sum over by, which is "
                f"match='pooled', not {match!r}. Pass the total to match it by key"
            )
        shares = self._paired("share", "share", "share_of", self, by, match="pooled")
        call = _call("share_of", _stated(by=(by, None), match=(match, None)))
        return replace(shares, call=call, own_total=True)

    def sum_of(self, other: Input, /, *, by: Pairing | None = None) -> "Recipe":
        """Add `other`, as `dfo.analysis.sum_of` does."""
        return self._paired("compare", "sum", "sum_of", other, by)

    def compare(self, other: Input, /, *, by: Pairing | None = None) -> "Recipe":
        """Take `other` away, as `dfo.analysis.compare` does."""
        return self._paired("compare", "difference", "compare", other, by)

    def join(self, other: Input, /, *, by: Pairing) -> "Recipe":
        """Put the rows of `other` beside these, as `dfo.analysis.join` does."""
        return self._paired("join", None, "join", other, by)

    def derive(self) -> dict[str, Any]:
        """The calculation as `POST /v2/datasets` takes it under `derive`: its
        `inputs` by name and its `steps` in order."""
        inputs, steps = self._walk()
        return {"inputs": inputs, "steps": [step for step, _ in steps]}

    def _walk(self) -> tuple[dict[str, Any], list[tuple[dict[str, Any], "Recipe"]]]:
        """The inputs by name, and each step as sent with the recipe it ends, in the
        order read: `data`, then `other`, then the step. An input or a step met again
        keeps its first name."""
        inputs: dict[str, Any] = {}
        steps: list[tuple[dict[str, Any], Recipe]] = []
        names: dict[str, str] = {}
        seen: dict[int, str] = {}

        def visit(read: _Read) -> str:
            if not isinstance(read, Recipe):
                sent = (
                    read
                    if isinstance(read, str)
                    else dict(
                        zip(("dataset", "version"), member_version(read), strict=True)
                    )
                )
                name = names.setdefault(jcs_text(sent), f"in{len(inputs)}")
                inputs.setdefault(name, sent)
                return name
            if id(read) not in seen:
                step = {"input": visit(read.data), "op": read.op}
                if read.other is not None:
                    step["of"] = visit(read.other)
                step |= copy.deepcopy(dict(read.members))
                key = jcs_text(step)
                if key not in names:
                    names[key] = f"step{len(steps)}"
                    steps.append(({"as": names[key], **step}, read))
                seen[id(read)] = names[key]
            return seen[id(read)]

        visit(self)
        return inputs, steps

    def saved_reads(self) -> list[AnyRefMember]:
        """The versions the recipe reads that a file or ref of an earlier client
        names, each once."""
        reads: dict[tuple[str, str], AnyRefMember] = {}
        for step in self._steps():
            for read in (step.data, step.other):
                if not isinstance(read, Recipe | str | VersionRefMember | None):
                    reads.setdefault(member_version(read), read)
        return list(reads.values())

    def with_kept(
        self, kept: Mapping[tuple[str, str], VersionRefMember], /
    ) -> "Recipe":
        """The recipe with each version `kept` names read at the one it maps to."""
        swapped: dict[int, Recipe] = {}

        def swap[T: (_Read, _Read | None)](read: T) -> T:
            if isinstance(read, Recipe):
                return swapped[id(read)]
            if read is None or isinstance(read, str):
                return read
            return kept.get(member_version(read), read)

        for step in self._steps():
            swapped[id(step)] = replace(
                step, data=swap(step.data), other=swap(step.other)
            )
        return swapped[id(self)]

    def _steps(self) -> "list[Recipe]":
        """The recipe's steps, each once and after those it reads."""
        ordered: dict[int, Recipe] = {}

        def visit(step: Recipe) -> None:
            if id(step) in ordered:
                return
            for read in (step.data, step.other):
                if isinstance(read, Recipe):
                    visit(read)
            ordered[id(step)] = step

        visit(self)
        return list(ordered.values())

    def _paired(
        self,
        op: str,
        operation: str | None,
        call: str,
        other: Input,
        by: Pairing | None,
        *,
        match: str | None = None,
    ) -> "Recipe":
        """This recipe with a step that reads `other` as well."""
        members: dict[str, Any] = {}
        if operation is not None:
            members["operation"] = operation
        if by is not None:
            members["by"] = _pairing(by)
        if match is not None:
            members["match"] = match
        given = _stated(by=(by, None), match=(match, None))
        return self._step(op, members, call, given, other=started(other))

    def _where(self, condition: Mapping[str, Any], **given: object) -> "Recipe":
        return self._step("filter", {"where": condition}, "filter", given)

    def _step(
        self,
        op: str,
        members: Mapping[str, Any],
        call: str,
        given: Mapping[str, object],
        *,
        other: "Recipe | None" = None,
    ) -> "Recipe":
        """This recipe with one more step.

        Raises:
            InvalidRequestError: An argument has no JSON form (`invalid_argument`).
        """
        try:
            jcs_text(members)
        except ValueError as error:
            raise _refusal(f"{call} takes arguments JSON can hold: {error}") from error
        return Recipe(
            op,
            copy.deepcopy(dict(members)),
            _source(self),
            None if other is None else _source(other),
            _call(call, given),
        )

    def __getattr__(self, name: str) -> NoReturn:
        if name in DATA_METHODS:
            raise AttributeError(
                "a Recipe describes a calculation and holds no data; call "
                "dfo.fetch(recipe)",
                name=name,
            )
        raise AttributeError(
            f"{type(self).__name__!r} object has no attribute {name!r}", name=name
        )

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Recipe):
            return NotImplemented
        return jcs_text(self.derive()) == jcs_text(other.derive())

    @override
    def __hash__(self) -> int:
        return hash(jcs_text(self.derive()))

    @override
    def __repr__(self) -> str:
        texts: dict[int, str] = {}

        def text(read: _Read) -> str:
            if not isinstance(read, Recipe):
                return _read_text(read)
            if id(read) not in texts:
                name, _, arguments = read.call.partition("(")
                shown = read.other is not None and not read.own_total
                sides = [text(read.other)] if shown else []
                before = f"{text(read.data)}."
                if not isinstance(read.data, Recipe):
                    before, sides = "", [before[:-1], *sides]
                stated = [arguments[:-1]] if arguments != ")" else []
                inside = ", ".join([*sides, *stated])
                texts[id(read)] = clipped(f"{before}{name}({inside})", _REPR_MAX)
            return texts[id(read)]

        return single_line(text(self))


def filter(
    data: Input,
    /,
    *,
    keep: Mapping[str, object] | None = None,
    where: Comparison | Sequence[Comparison] | None = None,
    level: Mapping[str, str] | None = None,
) -> Recipe:
    """The rows of `data` that meet every condition, one step for each.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        keep: Columns bound to the ids to keep, such as
            `{"recipient": ["country/KEN"]}`. A value can be an id, a node, member or
            found match of `dfo.lookup`, or a list of them.
        where: A comparison such as `("period", ">=", 2015)`, or a list of them. A
            `period` compares with a year or `dfo.latest_year(offset)`.
        level: Columns bound to a level of place, such as `{"place": "Country"}`.

    Raises:
        InvalidRequestError: No condition is given; `keep` holds a match that was not
            found; or an argument is malformed (`invalid_argument`).
    """
    return started(data).filter(keep=keep, where=where, level=level)


def aggregate(
    data: Input,
    /,
    *,
    by: Columns | Mapping[str, object] | Sequence[object],
    operation: Operation = "sum",
    period: Literal["all"] | None = None,
    allow_sparse: bool = False,
) -> Recipe:
    """One value a year for each combination of the `by` columns, in the unit of
    `data`.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        by: The columns that name a group, such as `"provider"`. A mapping such as
            `{"role": "crsPurpose", "level": 0}` groups a code list by one of its
            levels.
        operation: `"sum"`, `"mean"`, `"max"` or `"min"`.
        period: `"all"` gives one value over all years, for which `by` can be `[]`.
        allow_sparse: Count a group as present in a year when any part of it has a
            value.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).aggregate(
        by=by, operation=operation, period=period, allow_sparse=allow_sparse
    )


def growth(
    data: Input,
    /,
    *,
    period: tuple[Bound | None, Bound | None] | None = None,
    operation: Literal["relative", "difference"] = "relative",
) -> Recipe:
    """The change of each line of `data` between two years.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        period: The first year and the last, each a number, `dfo.latest_year(offset)`
            or None. None for the first is the oldest year at least half the lines
            have, and for the last the newest.
        operation: `"relative"` gives a fraction, 0.25 for a 25% rise, and
            `"difference"` the last value less the first, in the unit of `data`.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).growth(period=period, operation=operation)


def rank(
    data: Input,
    /,
    *,
    period: Bound | tuple[Bound, Bound] | Literal["all"] | None = None,
    operation: Operation | None = None,
    limit: int | Literal["all"] = 10,
    order: Literal["desc", "asc"] = "desc",
    partition_by: Columns | None = None,
) -> Recipe:
    """The largest or smallest lines of `data`. A tie at the last place keeps every
    line that shares it.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        period: The year to rank, a number or `dfo.latest_year(offset)`; a span
            `(first, last)`; or `"all"`. None ranks the newest year.
        operation: How the years of a span become one value: `"sum"`, the server's
            default, `"mean"`, `"max"` or `"min"`.
        limit: How many lines to keep, 1 to 1000, or `"all"`.
        order: `"desc"` puts the largest first, `"asc"` the smallest.
        partition_by: Columns whose every combination is ranked on its own, each
            with its own `limit`.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).rank(
        period=period,
        operation=operation,
        limit=limit,
        order=order,
        partition_by=partition_by,
    )


def quotient_of(data: Input, other: Input, /, *, by: Pairing | None = None) -> Recipe:
    """`data` divided by `other`, a plain ratio, such as aid per person.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        other: What to divide by, given as `data` is.
        by: The columns that match the rows of both: a column, a list, or a map such
            as `{"recipient": "place"}`. None divides the total of one by the total
            of the other, one line a year.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).quotient_of(other, by=by)


def share_of(
    data: Input,
    total: Input | None = None,
    /,
    *,
    by: Pairing | None = None,
    match: Literal["keyed", "pooled"] | None = None,
) -> Recipe:
    """Each value of `data` as a percentage of its total, 0 to 100.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        total: What to divide by, given as `data` is. None divides by the sum of
            `data` itself over the members of `by`, year by year.
        by: The columns the shares are for. None, with a `total`, divides the total
            of one by the total of the other, one line a year.
        match: How `by` finds the total. `"keyed"` divides each row by the row of
            `total` with the same members, and `"pooled"` divides every row of a year
            by the year's sum. None lets DFO choose where one reading fits.

    Raises:
        InvalidRequestError: Neither `total` nor `by` is given, `match` is `"keyed"`
            with no `total`, or an argument is malformed (`invalid_argument`).
    """
    recipe = started(data)
    return recipe.share_of(total, by=by, match=match)


def sum_of(data: Input, other: Input, /, *, by: Pairing | None = None) -> Recipe:
    """`data` plus `other`, over the years both have.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        other: What to add, given as `data` is.
        by: The columns that match the rows of both. None matches the columns both
            name alike.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).sum_of(other, by=by)


def compare(data: Input, other: Input, /, *, by: Pairing | None = None) -> Recipe:
    """`data` minus `other`, over the years both have.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        other: What to take away, given as `data` is.
        by: The columns that match the rows of both. None matches the columns both
            name alike.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).compare(other, by=by)


def join(data: Input, other: Input, /, *, by: Pairing) -> Recipe:
    """The rows of both datasets in one table, told apart by `stat_var`.

    Args:
        data: A dataset id, a `Spec`, a `Dataset`, a `DatasetRef` or a `Recipe`.
        other: The other dataset, given as `data` is.
        by: The columns that match the rows of both.

    Raises:
        InvalidRequestError: An argument is malformed (`invalid_argument`).
    """
    return started(data).join(other, by=by)


def started(data: object) -> Recipe:
    """`data` as the recipe a step is added to. A dataset gives a recipe with no
    step, which the first step replaces.

    Raises:
        InvalidRequestError: `data` is not a dataset id, a `Spec`, a `Dataset` or
            `DatasetRef` of one version, or a `Recipe` (`invalid_argument`).
    """
    return data if isinstance(data, Recipe) else Recipe("", {}, _dataset_read(data))


def _source(recipe: Recipe) -> _Read:
    """What a step added to `recipe` reads."""
    return recipe if recipe.op else recipe.data


def _dataset_read(data: object) -> str | AnyRefMember:
    """A dataset as a step reads it: an id for its latest version, or for a Dataset or
    a ref the exact version it holds."""
    if isinstance(data, Spec):
        data = data.spec_id
    if isinstance(data, str) and (SPEC_ID.fullmatch(data) or OPS_ID.fullmatch(data)):
        return data
    if not isinstance(data, Dataset | DatasetRef):
        raise _refusal(
            "A calculation reads a dataset id or a Spec of one, such as "
            "answer.datasets[0], a Dataset, a DatasetRef or a Recipe, not "
            f"{capped(repr(data)) if isinstance(data, str) else type(data).__name__}"
        )
    members = (data.ref if isinstance(data, Dataset) else data).members
    if len(members) != 1:
        raise _refusal(
            f"A calculation reads one dataset, and this {type(data).__name__} holds "
            f"{len(members)}. Pass the id of one of them, such as answer.datasets[0]"
        )
    return members[0]


def step_hint(recipe: Recipe, error: DfoError) -> DfoError:
    """`error` with the call that added the step its problem points at, or the
    dataset of the input, named in its message. Any other error as it is."""
    pointer = error.problem.get("pointer") if error.problem else None
    found = _POINTER.fullmatch(pointer) if isinstance(pointer, str) else None
    if found is None:
        return error
    inputs, steps = recipe._walk()
    position, name = found.groups()
    if position is None:
        if name not in inputs:
            return error
        read = inputs[name]
        named = (
            read if isinstance(read, str) else f"{read['dataset']} at {read['version']}"
        )
        return with_hint(error, f"{name} is {named}.")
    if int(position) >= len(steps):
        return error
    step, added = steps[int(position)]
    return with_hint(error, f"{step['as']} is {added.call}.")


def _refusal(message: str) -> DfoError:
    return client_error(INVALID_ARGUMENT, message)


def _read_text(read: str | AnyRefMember) -> str:
    return read if isinstance(read, str) else "{} at {}".format(*member_version(read))


def _call(name: str, given: Mapping[str, object]) -> str:
    """A call as the repr prints it, without what it reads."""
    return f"{name}({', '.join(f'{key}={value!r}' for key, value in given.items())})"


def _stated(**given: tuple[object, object]) -> dict[str, object]:
    """The arguments whose value is not their default, from `(value, default)`."""
    return {name: value for name, (value, default) in given.items() if value != default}


def _word(column: object) -> str:
    """A column as the wire names it: `origin` is `provider` and `destination` is
    `recipient`."""
    if not isinstance(column, str) or not column:
        raise _refusal(
            "A column is a name such as 'provider', 'recipient', 'place' or 'period', "
            f"not {capped(repr(column))}"
        )
    return V2_ROLES.get(column, column)


def _mapping(argument: str, value: object) -> Mapping[Any, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _refusal(
            f"{argument} is a map from a column, such as {{'recipient': ...}}, not "
            f"{capped(repr(value))}"
        )
    return value


def _listed(argument: str, value: object) -> Sequence[Any]:
    """A list or tuple argument, whose order is what the caller wrote."""
    if not isinstance(value, list | tuple):
        raise _refusal(
            f"{argument} is a column or a list of columns, not {capped(repr(value))}"
        )
    return value


def _columns(argument: str, value: object) -> list[str]:
    columns = [value] if isinstance(value, str) else _listed(argument, value)
    return [_word(column) for column in columns]


def _groups(by: object) -> list[Any]:
    """The `by` of an aggregate, whose `{"role", "level"}` entries go as given."""
    entries = [by] if isinstance(by, str | Mapping) else _listed("by", by)
    return [
        dict(entry) if isinstance(entry, Mapping) else _word(entry) for entry in entries
    ]


def _pairing(by: object) -> str | list[str] | dict[str, str]:
    if isinstance(by, str):
        return _word(by)
    if not isinstance(by, Mapping):
        return _columns("by", by)
    pairs = {_word(left): _word(right) for left, right in by.items()}
    if len(pairs) < len(by):
        raise _refusal(
            "by names one column twice: origin is provider, and destination is recipient"
        )
    return pairs


def _kept(column: object, bound: object) -> list[str]:
    where = f"keep[{column!r}]"
    listed = bound if isinstance(bound, list | tuple) else [bound]
    ids = dcids_of([dcid_of(each, where) for each in listed])
    if ids is None:
        raise _refusal(
            f"{where} is an id such as 'country/KEN' or a list of them, not "
            f"{capped(repr(bound))}"
        )
    return ids


def _comparisons(where: object) -> Sequence[tuple[Any, Any, Any]]:
    """`where` as a list of comparisons. One comparison starts with its column."""
    if where is None:
        return ()
    listed: Any = where
    if isinstance(where, tuple | list) and where and isinstance(where[0], str):
        listed = [where]
    if not isinstance(listed, list | tuple) or not all(
        isinstance(each, list | tuple) and len(each) == 3 for each in listed
    ):
        raise _refusal(
            "where is a column, a comparison and a value, such as "
            f"('period', '>=', 2015), or a list of them, not {capped(repr(where))}"
        )
    return [tuple(each) for each in listed]


def _compared(value: object) -> object:
    if isinstance(value, LatestYear):
        return {"latest": value.offset}
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise _refusal(
            "where compares with a number, text or latest_year(-4), not "
            f"{capped(repr(value))}"
        )
    return value


def _bound(year: object) -> int | dict[str, int]:
    if isinstance(year, LatestYear):
        return {"latest": year.offset}
    if isinstance(year, int) and not isinstance(year, bool) and 1000 <= year <= 9999:
        return year
    raise _refusal(
        f"period holds years such as 2020 or latest_year(-4), not {capped(repr(year))}"
    )


def _pair(period: object) -> tuple[object, object]:
    if isinstance(period, tuple | list) and len(period) == 2:
        first, last = period
        return first, last
    raise _refusal(
        "period is a first and a last year, such as (2018, 2023) or "
        f"(latest_year(-5), latest_year()), not {capped(repr(period))}"
    )


def _rank_period(period: object) -> object:
    if period == "all":
        return period
    if isinstance(period, tuple | list):
        first, last = _pair(period)
        return {"from": _bound(first), "to": _bound(last)}
    return _bound(period)
