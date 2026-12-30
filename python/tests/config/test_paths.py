"""Replay the contract's credentials-path vectors."""

from typing import Any

import pytest

from dfo._config.paths import credentials_path
from tests.rule_vectors import ids, vectors


@pytest.mark.parametrize(
    "vector", vectors("credentials-path"), ids=ids("credentials-path")
)
def test_credentials_path(vector: dict[str, Any]) -> None:
    path = credentials_path(
        env=vector["env"], platform=vector["platform"], home=vector["home"]
    )
    assert path == vector["path"]
