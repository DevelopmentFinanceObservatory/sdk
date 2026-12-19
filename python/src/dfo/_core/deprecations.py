"""Notices at the SDK methods still issuing retired-route calls."""

from typing import Literal

from dfo._core.codes import NAME_DEPRECATED
from dfo._core.errors import client_warning, warn

# The methods whose v1 route has no v2 form: a client built with the v2 option
# refuses them, and their notice says so. `lookup.resolve` and `lookup.node` need
# typed results the v2 graph routes do not serve.
NO_V2_FORM = frozenset({"lookup.resolve", "lookup.node"})


def warn_v1(method: str, api: Literal["component", "graph"]) -> None:
    """Name the replacement option without assuming a retirement date, or say that
    the method has no v2 form."""
    advice = (
        "The SDK has no v2 form of this method yet."
        if method in NO_V2_FORM
        else f'Use {api}_api="v2" when available.'
    )
    warn(
        client_warning(
            NAME_DEPRECATED, f"{method} uses a deprecated v1 route. {advice}"
        )
    )
