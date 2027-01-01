"""Replay the contract's credentials-path and cache-dir vectors."""

from typing import Any

import pytest

from dfo._config.paths import cache_root, credentials_path
from tests.rule_vectors import ids, vectors


@pytest.mark.parametrize(
    "vector", vectors("credentials-path"), ids=ids("credentials-path")
)
def test_credentials_path(vector: dict[str, Any]) -> None:
    path = credentials_path(
        env=vector["env"], platform=vector["platform"], home=vector["home"]
    )
    assert path == vector["path"]


@pytest.mark.parametrize("vector", vectors("cache-dir"), ids=ids("cache-dir"))
def test_cache_root(vector: dict[str, Any]) -> None:
    if "cache_dir" in vector:
        pytest.skip("the client takes no cache_dir argument")
    root = cache_root(
        env=vector["env"], platform=vector["platform"], home=vector["home"]
    )
    assert root == vector["root"]
