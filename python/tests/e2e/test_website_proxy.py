"""The share journey through the website's `/v2`, on the dfo-apis local stack.

Marked `live` and deselected by default. `scripts/local-stack-journeys.sh proxy` in the
repository root brings the stack up and seeds it, starts a throwaway Postgres for the website
and the website's dev server in front of the stack, runs this module, and stops them all:

    DFO_APIS_DIR=/path/to/dfo-apis DFO_WEBSITE_DIR=/path/to/dfo-website \\
        scripts/local-stack-journeys.sh proxy

The client reads `DFO_WEBSITE_URL`, the site's `/v2`, and sends every call with
`X-Forwarded-For: 203.0.113.7`, the address the site's front end would append, and the
cookie the site gives a verified guest, signed here under `DFO_CALLER_HMAC_KEY`, the key the
website and the stack share. The website signs a guest token for a call that makes a card,
naming the guest and an `ip:` digest of the address under the same key. The journey divides
German ODA by Kenya's population, draws a line card of it, shares the card live, reads the
share back, replaces it and takes it down, then checks that dfo-apis counted the component
writes against that guest and that digest, and against no other caller.

The counts are read from the stack's Postgres container, `dfo-local-stack-postgres-1`.
"""

import base64
import hashlib
import hmac
import subprocess
import time
from collections.abc import Iterator

import pytest

from dfo import Client, Dataset, analysis
from dfo.errors import NotFoundError
from dfo.types import Card, Share
from tests.e2e.test_local_stack import (
    ODA,
    PAIRING,
    POPULATION,
    Shim,
    _rows,
    _setting,
    _version,
    over,
    seeded,
)

pytestmark = [
    pytest.mark.live,
    pytest.mark.filterwarnings("ignore::dfo.errors.DataWarning"),
]

# A documentation address (RFC 5737), so its digest can only come from this journey.
CLIENT_ADDRESS = "203.0.113.7"
GUEST = "guest_" + "a" * 26
STACK_POSTGRES = "dfo-local-stack-postgres-1"


def _guest_cookie() -> str:
    """The `dfo_guest` cookie the site gives a guest it has verified, for an hour."""
    payload = f"{GUEST}.{int(time.time()) + 3600}"
    signed = hmac.new(
        _setting("DFO_CALLER_HMAC_KEY").encode(),
        b"guest-identity\0" + payload.encode(),
        hashlib.sha256,
    ).digest()
    tag = base64.urlsafe_b64encode(signed).decode().rstrip("=")
    return f"dfo_guest={payload}.{tag}"


def _component_writes() -> dict[str, int]:
    """Today's component writes per caller key, as dfo-apis counted them."""
    query = (
        "select caller_key, count from datasets.daily_count"
        " where class = 'component' and day = (now() at time zone 'utc')::date"
    )
    out = subprocess.run(
        [
            "docker",
            "exec",
            STACK_POSTGRES,
            "psql",
            "-U",
            "dfo_local_migrator",
            "-d",
            "datasets",
            "-tAF,",
            "-c",
            query,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {
        key: int(count)
        for key, count in (line.split(",") for line in out.splitlines() if line)
    }


@pytest.fixture(scope="module")
def website_url() -> str:
    return _setting("DFO_WEBSITE_URL")


@pytest.fixture(scope="module")
def client(website_url: str) -> Iterator[Client]:
    headers = {"X-Forwarded-For": CLIENT_ADDRESS, "Cookie": _guest_cookie()}
    with over(Shim(), website_url, headers) as client:
        yield client


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)
    monkeypatch.setenv("DFO_PROGRESS", "0")


@pytest.fixture(scope="module")
def writes_before() -> dict[str, int]:
    return _component_writes()


@pytest.fixture(scope="module")
def quotient(client: Client) -> Dataset:
    return client.fetch(
        analysis.quotient_of(
            seeded(client, ODA), seeded(client, POPULATION), by=PAIRING
        )
    )


@pytest.fixture(scope="module")
def card(client: Client, quotient: Dataset, writes_before: dict[str, int]) -> Card:
    return client.cards.line(quotient, title="Aid per person")


@pytest.fixture(scope="module")
def share(client: Client, card: Card) -> Share:
    return client.share(card, latest=True)


def test_01_analysis_and_card_through_the_proxy(quotient: Dataset, card: Card) -> None:
    assert _version(quotient)[0].startswith("spec_")
    assert len(_rows(quotient)) == 6
    assert (card.kind, card.revision) == ("line", 1)
    assert card.ref == quotient.ref


def test_02_live_share_fetch_replace_unshare(
    client: Client, website_url: str, quotient: Dataset, card: Card, share: Share
) -> None:
    assert share.url.startswith(website_url.removesuffix("/v2") + "/s/")
    assert (share.latest, share.revision) == (True, 1)

    shown = client.fetch(share, slot=1)
    assert _rows(shown) == _rows(quotient)
    assert shown.ref.same_data(quotient.ref)

    replaced = client.share([card, card], latest=True, replace=share)
    assert (replaced.id, replaced.revision) == (share.id, 2)
    assert _rows(client.fetch(replaced, slot=2)) == _rows(quotient)

    client.unshare(share)
    with pytest.raises(NotFoundError) as caught:
        client.fetch(share, slot=1)
    assert caught.value.code == "component_withdrawn"


def test_03_dfo_apis_counted_the_guest_and_the_website_digest(
    share: Share, writes_before: dict[str, int]
) -> None:
    key = _setting("DFO_CALLER_HMAC_KEY")
    digest = hmac.new(key.encode(), CLIENT_ADDRESS.encode(), hashlib.sha256).hexdigest()
    caller = "ip:" + digest[:32]
    after = _component_writes()
    spent = {
        name: count - writes_before.get(name, 0)
        for name, count in after.items()
        if count != writes_before.get(name, 0)
    }
    # A guest's write counts by subject and by address.
    assert set(spent) == {GUEST, caller}
    assert spent[GUEST] == spent[caller] > 0
