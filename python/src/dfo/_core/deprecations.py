"""Notices at the SDK methods still issuing retired-route calls."""

from typing import Literal

from dfo._core.codes import NAME_DEPRECATED
from dfo._core.errors import client_warning, warn


def warn_v1(method: str, api: Literal["component", "graph"]) -> None:
    """Name the replacement option without assuming a retirement date."""
    warn(
        client_warning(
            NAME_DEPRECATED,
            f'{method} uses a deprecated v1 route. Use {api}_api="v2" when available.',
        )
    )
