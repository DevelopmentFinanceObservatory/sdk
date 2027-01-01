"""Bring `contract/` to the commit `contract/SOURCE` names before any test reads it,
keep `DFO_BASE_URL` out of every test not marked `live`, and `DFO_TIMEOUT` and
`DFO_MAX_RETRIES` out of every test.

Every reply the client receives in a test not marked `live` for a `/v2`, `/v` or
`/internal` path is checked against the strict contract (`tests/_replies.py`).
`DFO_REPLY_CHECK` selects the mode: `off`; `report`, which appends each test's
violations as JSON lines to the file `DFO_REPLY_CHECK_REPORT` names and fails
nothing; `enforce`, the default, which fails each test with violations at
teardown and also writes the report when `DFO_REPLY_CHECK_REPORT` is set.
"""

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import sync_contract

from tests import _replies

OFF_CONTRACT = "off_contract"
_REPORT = os.environ.get("DFO_REPLY_CHECK_REPORT", "")
try:
    REPLY_CHECK = _replies.mode(os.environ)
except ValueError as error:
    raise pytest.UsageError(str(error)) from None


@pytest.fixture(autouse=True)
def no_base_url_from_the_environment(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep a `DFO_BASE_URL` set for the live tests away from every other test,
    since a client built with no base URL reads it."""
    if request.node.get_closest_marker("live") is None:
        monkeypatch.delenv("DFO_BASE_URL", raising=False)


@pytest.fixture(autouse=True)
def no_limits_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a `DFO_TIMEOUT` or `DFO_MAX_RETRIES` in the shell away from the
    tests, since a client built without the argument reads it."""
    monkeypatch.delenv("DFO_TIMEOUT", raising=False)
    monkeypatch.delenv("DFO_MAX_RETRIES", raising=False)


@pytest.fixture(autouse=True)
def a_cache_of_its_own(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep each test's copies of versions out of the user's cache and the other
    tests'."""
    monkeypatch.setenv("DFO_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{OFF_CONTRACT}(reason, paths=(...)): the test serves replies off the "
        "strict contract on purpose; leave those to the requests given, shell "
        'patterns over "METHOD path", or with paths="*" every reply of the test, '
        "out of the reply check. Several markers on one test add up",
    )
    try:
        sync_contract.ensure_current()
    except sync_contract.FetchError as error:
        raise pytest.UsageError(str(error)) from error
    if REPLY_CHECK != "off":
        _replies.install()


@pytest.fixture(autouse=True)
def served_replies_follow_the_contract(
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    """Check the replies the test serves; report or fail on violations."""
    collector = _replies.COLLECTOR
    exempt: set[str] = set()
    for marker in request.node.iter_markers(OFF_CONTRACT):
        try:
            exempt |= _replies.exemptions(*marker.args, **marker.kwargs)
        except (TypeError, ValueError) as error:
            pytest.fail(f"{OFF_CONTRACT}: {error}", pytrace=False)
    collector.reset(exempt, live=request.node.get_closest_marker("live") is not None)
    yield
    found = list(collector.violations)
    counts = {"checked": collector.checked, "exempted": collector.exempted}
    collector.reset()
    if REPLY_CHECK == "off":
        return
    if _REPORT and (counts["checked"] or counts["exempted"]):
        with Path(_REPORT).open("a", encoding="utf-8") as report:
            report.write(json.dumps({"test": request.node.nodeid, **counts}) + "\n")
            for violation in found:
                line = {"test": request.node.nodeid, **violation.record()}
                report.write(json.dumps(line) + "\n")
    if REPLY_CHECK == "enforce" and found:
        lines = "\n".join(violation.line() for violation in found)
        pytest.fail(f"{len(found)} contract violations:\n{lines}", pytrace=False)
