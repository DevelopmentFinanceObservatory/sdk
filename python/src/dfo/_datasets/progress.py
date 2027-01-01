"""How far a build has got, and what a fetch calls with it."""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BuildProgress:
    """How far a build has got, as a fetch passes it to `on_progress`.

    Attributes:
        dataset: The id of the dataset DFO is building.
        rows_written: The rows written so far.
        rows_estimated: The rows DFO expects, which the build can pass, or None
            when it cannot tell.
    """

    dataset: str
    rows_written: int
    rows_estimated: int | None


type ProgressHandler = Callable[[BuildProgress], object]
"""What a fetch calls with a build's progress while it waits. `AsyncClient` awaits an
awaitable result."""
