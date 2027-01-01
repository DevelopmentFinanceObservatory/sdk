"""Calculations DFO runs on its datasets: growth, rankings, shares, ratios and sums.

Each function describes a calculation and returns a `Recipe`, which does no I/O.
`dfo.fetch(recipe)` has DFO compute it and returns a `Dataset` with an id, versions
and a citation of its own. The same functions are methods of a recipe, so
`dfo.analysis.filter(data, keep=...).growth().rank(limit=5)` chains three steps into
one calculation.

A calculation reads a dataset id, a `Spec`, a `Dataset` or another recipe at the
latest version of each dataset, and a `DatasetRef` at the exact version it names. The
columns are `provider`, `recipient`, `place`, `period`, `value` and the code columns
of the data, such as `crsPurpose`. A year may be `dfo.latest_year(offset)`, which DFO
settles each time it computes the result.
"""

from dfo._datasets.analysis import (
    aggregate,
    compare,
    filter,
    growth,
    join,
    quotient_of,
    rank,
    share_of,
    sum_of,
)

__all__ = [
    "aggregate",
    "compare",
    "filter",
    "growth",
    "join",
    "quotient_of",
    "rank",
    "share_of",
    "sum_of",
]
