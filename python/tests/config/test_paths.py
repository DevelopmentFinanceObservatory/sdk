"""Replay the contract's credentials-path vectors."""

from typing import Any

import pytest

import dfo
from dfo._config.paths import credentials_path
from dfo._core import errors as _errors
from dfo._core.errors import DfoWarning
from tests.rule_vectors import ids, vectors


@pytest.mark.parametrize(
    "vector", vectors("credentials-path"), ids=ids("credentials-path")
)
def test_credentials_path(vector: dict[str, Any]) -> None:
    path = credentials_path(
        env=vector["env"], platform=vector["platform"], home=vector["home"]
    )
    assert path == vector["path"]


@pytest.mark.parametrize("name", ["DFO_CACHE_DIR", "BBLOCKS_CACHE_DIR"])
def test_a_cache_directory_that_holds_nothing_is_named_once(
    name: str, monkeypatch: pytest.MonkeyPatch, recwarn: pytest.WarningsRecorder
) -> None:
    monkeypatch.setattr(_errors, "_warned", set())
    monkeypatch.setenv(name, "")
    dfo.Client(api_key=False).close()
    assert list(recwarn) == []
    monkeypatch.setenv(name, "/data/cache")
    dfo.Client(api_key=False).close()
    dfo.Client(api_key=False).close()
    (warned,) = recwarn
    assert issubclass(warned.category, DfoWarning)
    assert name in str(warned.message)
