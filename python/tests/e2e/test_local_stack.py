"""The dashboard journey against the dfo-apis local stack at `DFO_BASE_URL`.

Marked `live` and deselected by default. `scripts/local-stack-journeys.sh` in
the repository root brings the stack up, seeds it, runs this module, and brings
the stack down; `both` in place of `python` also runs the TypeScript journey
and then this module's crossing test, which reads the ref that journey wrote:

    DFO_APIS_DIR=/path/to/dfo-apis scripts/local-stack-journeys.sh python

The journey reads two settings the script makes. `DFO_E2E_SEEDED` names the file the
stack's seed writes, which lists each reading by name with its dataset id.
`DFO_E2E_OWNER_TOKEN` is an account token the stack accepts, since DFO gives a pin, a
card and a page an owner who can change them only when an account makes them.

The journey divides German ODA by Kenya's population on DFO, checks the derived
Dataset's rows, ref, file and inputs, reads it back under `latest`, saves and
loads it, draws a line and a stat card of it, and walks a live share from create
to unshare. Its first step reads the ODA reading's file through `file_url` before and
after a pin. Its last sums ODA by recipient and fixes the result in a snapshot share.

The local stack has no Search and no Graph. `Shim` records every request.

`DFO_E2E_DIR` names a directory shared with the TypeScript journey: the module
writes `derived-python.json` there and reads `derived-typescript.json` when the
TypeScript journey has written it. Without it the files go to a temporary
directory and the crossing test skips.
"""

import hashlib
import io
import json
import os
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, override

import httpx2
import pyarrow.parquet as pq
import pytest

import dfo
from dfo import Client, Dataset, DatasetRef, analysis
from dfo._sync._http.transport import Session, Transport
from dfo.errors import AuthenticationError, NotFoundError
from dfo.types import Card, Share, VersionRefMember

pytestmark = [
    pytest.mark.live,
    pytest.mark.filterwarnings("ignore::dfo.errors.DataWarning"),
]

# The names the stack's seed gives the readings the journey uses.
ODA = "oda_germany_to_kenya_ghana_nigeria"
POPULATION = "kenya_population"
GNI = "kenya_gni"
PAIRING = {"recipient": "place"}
KENYA = {"recipient": ["country/KEN"]}
COMPONENTS = "/v2/components"
ROW_COLUMNS = ("time_period", "financingRecipient", "value")


class Shim(httpx2.BaseTransport):
    """An HTTP transport that records every request and can lose the reply to the next
    page create."""

    def __init__(self) -> None:
        self.inner = httpx2.HTTPTransport()
        self.sent: list[tuple[str, str, Any, str | None]] = []
        self.lose_next_page_reply = False
        self.lost_reply: Mapping[str, Any] | None = None

    @override
    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else None
        key = request.headers.get("Idempotency-Key")
        self.sent.append((request.method, request.url.path, body, key))
        response = self.inner.handle_request(request)
        if self.lose_next_page_reply and _creates_page(
            request.method, request.url.path, body
        ):
            self.lose_next_page_reply = False
            response.read()
            self.lost_reply = response.json()
            response.close()
            raise httpx2.ReadError("the reply was lost in transit", request=request)
        return response

    @override
    def close(self) -> None:
        self.inner.close()


def _creates_page(method: str, path: str, body: Any) -> bool:
    return (method, path) == ("POST", COMPONENTS) and body.get("kind") == "page"


def _setting(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.fail(f"{name} is unset; scripts/local-stack-journeys.sh sets it")
    return value


@pytest.fixture(scope="module")
def base_url() -> str:
    return _setting("DFO_BASE_URL")


@pytest.fixture(scope="module")
def shim() -> Shim:
    return Shim()


def over(shim: Shim, base_url: str, headers: Mapping[str, str]) -> Client:
    """A client with no key that sends `headers` through `shim`."""
    transport = Transport(
        base_url=base_url, api_key=False, headers=headers, http_transport=shim
    )
    return Client._over(Session(transport))


@pytest.fixture(scope="module")
def client(base_url: str, shim: Shim) -> Iterator[Client]:
    # A direct call names its caller from the rightmost X-Forwarded-For entry,
    # which Cloud Run appends in production.
    token = _setting("DFO_E2E_OWNER_TOKEN")
    headers = {"X-Forwarded-For": "127.0.0.1", "Authorization": f"Bearer {token}"}
    with over(shim, base_url, headers) as client:
        yield client


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)
    monkeypatch.setenv("DFO_PROGRESS", "0")


@pytest.fixture(scope="module")
def e2e_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    given = os.environ.get("DFO_E2E_DIR")
    path = Path(given) if given else tmp_path_factory.mktemp("e2e")
    path.mkdir(parents=True, exist_ok=True)
    return path


def seeded(client: Client, name: str) -> Dataset:
    """The reading the stack's seed registered under `name`, built when it is new."""
    entries = json.loads(Path(_setting("DFO_E2E_SEEDED")).read_text())
    (entry,) = [entry for entry in entries if entry["name"] == name]
    data = client.fetch(entry["spec_id"])
    assert _version(data)[0] == entry["spec_id"]
    assert len(data) == entry["rows"]
    return data


@pytest.fixture(scope="module")
def oda(client: Client) -> Dataset:
    return seeded(client, ODA)


@pytest.fixture(scope="module")
def population(client: Client) -> Dataset:
    return seeded(client, POPULATION)


@pytest.fixture(scope="module")
def quotient(client: Client, oda: Dataset, population: Dataset) -> Dataset:
    return client.fetch(analysis.quotient_of(oda, population, by=PAIRING))


@pytest.fixture(scope="module")
def cards(client: Client, quotient: Dataset) -> tuple[Card, Card]:
    line = client.cards.line(quotient, title="Aid per person")
    stat = client.cards.stat(quotient, year=2023, compare_to=2018, change="percent")
    return line, stat


@pytest.fixture(scope="module")
def share(client: Client, cards: tuple[Card, Card]) -> Share:
    return client.share(list(cards), latest=True)


def _rows(data: Dataset) -> list[dict[str, Any]]:
    """The journey's columns of every row, by recipient and year."""
    rows = data.to_arrow().select(ROW_COLUMNS).to_pylist()
    return sorted(rows, key=lambda row: (row["financingRecipient"], row["time_period"]))


def _version(data: Dataset) -> tuple[str, str]:
    """The dataset and version ids the one member of `data.ref` names."""
    (member,) = data.ref.members
    assert isinstance(member, VersionRefMember)
    return member.dataset, member.version


def _facts(client: Client, data: Dataset) -> Mapping[str, Any]:
    dataset, version = _version(data)
    return client.request("GET", f"/datasets/{dataset}/versions/{version}").json()


def _without_ids(value: object) -> object:
    """A card's payload without what differs between two creates of one card."""
    if isinstance(value, Mapping):
        return {
            key: _without_ids(item)
            for key, item in value.items()
            if key not in {"id", "component_id", "created_at", "generated_at"}
        }
    if isinstance(value, list):
        return [_without_ids(item) for item in value]
    return value


def _component(client: Client, card_id: str) -> Mapping[str, Any]:
    return client.request("GET", f"/components/{card_id}").json()


def test_00_file_url_links_a_file_any_client_reads_and_a_pin_keeps(
    client: Client, oda: Dataset
) -> None:
    """`file_url` gives a link a plain GET with no key reads: it follows the redirect
    to storage and answers the member's rows as Parquet. A pin leaves the link as it
    is."""
    (member,) = oda.members
    url = client.file_url(member)
    dataset, version = _version(oda)
    link = f"{client.base_url}/datasets/{dataset}/versions/{version}/data?"
    assert url.startswith(link)
    response = httpx2.get(url, follow_redirects=True)
    response.raise_for_status()
    table = pq.read_table(io.BytesIO(response.content))
    named = sorted(map(str, _rows(oda)))
    assert sorted(map(str, table.select(ROW_COLUMNS).to_pylist())) == named
    digest = "sha256:" + hashlib.sha256(response.content).hexdigest()
    assert digest == member.digest

    pinned = client.pin(oda)
    assert pinned.pinned
    assert pinned.ref == oda.ref
    assert _facts(client, oda)["retention"] == "permanent"
    assert client.file_url(pinned.members[0]) == url


def test_01_quotient_of_answers_the_fixture_quotients(
    oda: Dataset, population: Dataset, quotient: Dataset
) -> None:
    people = {
        row["time_period"]: row["value"] for row in population.to_arrow().to_pylist()
    }
    expected = [
        {
            "time_period": row["time_period"],
            "financingRecipient": "country/KEN",
            "value": pytest.approx(row["value"] / people[row["time_period"]]),
        }
        for row in oda.to_arrow().to_pylist()
        if row["financingRecipient"] == "country/KEN" and row["time_period"] in people
    ]
    assert len(expected) == 6
    assert sorted(_rows(quotient), key=lambda row: row["time_period"]) == expected
    # Ghana and Nigeria have no population beside them.
    assert "members_left_out" in {notice.code for notice in quotient.warnings}


def test_02_derived_ref_inputs_and_file(
    client: Client, oda: Dataset, population: Dataset, quotient: Dataset
) -> None:
    ref = json.loads(quotient.ref.to_json())
    dataset, version = _version(quotient)
    assert ref == {
        "format_version": 3,
        "members": [{"dataset": dataset, "version": version}],
    }
    assert dataset.startswith("spec_")
    assert version.startswith("cv_")
    assert DatasetRef.from_json(quotient.ref.to_json()) == quotient.ref
    inputs = _facts(client, quotient)["inputs"]
    assert set(inputs.values()) == {_version(oda)[1], _version(population)[1]}

    (member,) = quotient.members
    body = httpx2.get(client.file_url(member), follow_redirects=True).content
    assert "sha256:" + hashlib.sha256(body).hexdigest() == member.digest


def test_03_a_two_step_recipe_gives_the_same_rows(
    client: Client, oda: Dataset, population: Dataset, quotient: Dataset
) -> None:
    chain = analysis.filter(oda, keep=KENYA).quotient_of(population, by=PAIRING)
    data = client.fetch(chain)
    assert _version(data) != _version(quotient)
    assert _rows(data) == _rows(quotient)


def test_04_latest_answers_the_same_frame(client: Client, quotient: Dataset) -> None:
    again = client.fetch(quotient.ref, latest=True)
    assert _version(again) == _version(quotient)
    assert _rows(again) == _rows(quotient)


def test_05_save_and_load_round_trip(quotient: Dataset, tmp_path: Path) -> None:
    path = tmp_path / "quotient.parquet"
    quotient.save(path)
    loaded = dfo.load(path)
    assert loaded.ref == quotient.ref
    assert _rows(loaded) == _rows(quotient)
    assert loaded.warnings == quotient.warnings


def test_06_cards_draw_the_derived_frame(
    client: Client, quotient: Dataset, cards: tuple[Card, Card]
) -> None:
    line, stat = cards
    assert (line.kind, line.title, line.revision) == ("line", "Aid per person", 1)
    assert stat.kind == "stat"
    assert line.ref == stat.ref == quotient.ref
    dataset, version = _version(quotient)
    for card in cards:
        body = _component(client, card.id)
        assert body["drawn_on"]["version"] == version
        assert body["source"] == {"dataset": dataset, "version": version}
        assert body["payload"]


def test_07_share_fetch_replace_snapshot_history(
    client: Client,
    shim: Shim,
    quotient: Dataset,
    cards: tuple[Card, Card],
    share: Share,
) -> None:
    site, code = share.url.split("/s/")
    assert site == client.base_url.removesuffix("/v2")
    assert share.embed_url == f"{site}/embed/{code}"
    assert share.data_urls == tuple(
        f"{share.url}/data.csv?slot={slot}" for slot in (1, 2)
    )
    assert (share.latest, share.revision) == (True, 1)

    today = datetime.now(UTC).date()
    shown = client.fetch(share, slot=1)
    assert _rows(shown) == _rows(quotient)
    assert shown.ref.same_data(quotient.ref)
    assert any(line.startswith("  Shown by: ") for line in repr(shown).splitlines())

    line, stat = cards
    replaced = client.share([stat, line], latest=True, replace=share)
    assert (replaced.id, replaced.revision, replaced.url) == (share.id, 2, share.url)
    # Anyone reads the page, and only its owner takes it down.
    stranger = over(shim, client.base_url, {"X-Forwarded-For": "127.0.0.1"})
    assert _rows(stranger.fetch(share, slot=2)) == _rows(quotient)
    with pytest.raises(AuthenticationError):
        stranger.unshare(share.url)

    fixed = client.snapshot(share)
    assert (fixed.id, fixed.latest, fixed.url) == (share.id, False, share.url)

    served = client.history(share)
    assert {entry.slot for entry in served} >= {1}
    assert all(entry.fetchable for entry in served)
    assert {(entry.spec_id, entry.content_version) for entry in served} == {
        _version(quotient)
    }
    then = client.fetch(share, slot=1, as_of=today)
    assert _rows(then) == _rows(quotient)


def test_08_a_retried_create_answers_the_first_share(
    client: Client, shim: Shim, cards: tuple[Card, Card]
) -> None:
    line, _ = cards
    before = len(shim.sent)
    shim.lose_next_page_reply = True
    share = client.share(line, latest=True)
    creates = [
        (body, key)
        for method, path, body, key in shim.sent[before:]
        if _creates_page(method, path, body)
    ]
    assert len(creates) == 2
    assert creates[0] == creates[1]
    assert creates[0][1]
    assert shim.lost_reply is not None
    assert share.id == shim.lost_reply["id"]
    client.unshare(share)


def test_09_unshare_then_fetch_is_withdrawn(client: Client, share: Share) -> None:
    client.unshare(share)
    with pytest.raises(NotFoundError) as caught:
        client.fetch(share, slot=1)
    assert caught.value.code == "component_withdrawn"


def test_10_a_derived_version_pins(client: Client, quotient: Dataset) -> None:
    pinned = client.pin(quotient)
    assert pinned.pinned
    assert pinned.ref == quotient.ref
    assert _facts(client, quotient)["retention"] == "permanent"


def test_11_card_variables_are_a_set(client: Client, population: Dataset) -> None:
    """Two table cards whose variables come in either order draw the same table. Each
    SDK lists a frame's variables in its own read order."""
    joined = client.fetch(analysis.join(population, seeded(client, GNI), by="place"))
    variables = sorted(set(joined.to_arrow().column("stat_var").to_pylist()))
    assert len(variables) == 2
    first, second = (
        _component(
            client,
            client.cards.table(joined, title="Kenya", select={"stat_var": order}).id,
        )["payload"]
        for order in (variables, variables[::-1])
    )
    assert _without_ids(first) == _without_ids(second)


def test_12_crossing_writes_the_derived_ref(
    client: Client, population: Dataset, quotient: Dataset, e2e_dir: Path
) -> None:
    """Writes the quotient's ref and rows, and a table card's payload of the
    population and GNI join, for the TypeScript journey to compare with its own."""
    joined = client.fetch(analysis.join(population, seeded(client, GNI), by="place"))
    card = client.cards.table(joined, title="Kenya")
    written = {
        "ref": json.loads(quotient.ref.to_json()),
        "rows": _rows(quotient),
        "join_ref": json.loads(joined.ref.to_json()),
        "join_card": _without_ids(_component(client, card.id)["payload"]),
    }
    (e2e_dir / "derived-python.json").write_text(json.dumps(written))


def test_13_crossing_reads_the_typescript_ref(
    client: Client, quotient: Dataset, e2e_dir: Path
) -> None:
    path = e2e_dir / "derived-typescript.json"
    if not path.exists():
        pytest.skip(f"{path} is absent; the TypeScript journey writes it")
    written = json.loads(path.read_text())
    ref = DatasetRef.from_json(json.dumps(written["ref"]))
    data = client.fetch(ref)
    assert data.ref == ref
    assert _rows(data) == _rows(quotient)
    assert [
        {column: row[column] for column in ROW_COLUMNS} for row in written["rows"]
    ] == _rows(quotient)


def test_14_a_sum_by_recipient_survives_save_card_and_snapshot(
    client: Client, oda: Dataset, tmp_path: Path
) -> None:
    data = client.fetch(analysis.aggregate(oda, by="recipient").filter(keep=KENYA))
    expected = [row for row in _rows(oda) if row["financingRecipient"] == "country/KEN"]
    assert _rows(data) == expected

    path = tmp_path / "summed.parquet"
    data.save(path)
    assert dfo.load(path).ref == data.ref

    card = client.cards.line(data, title="ODA to Kenya")
    assert card.ref == data.ref
    share = client.share(card, latest=False)
    try:
        shown = client.fetch(share, slot=1)
        assert shown.ref.same_data(data.ref)
        assert _rows(shown) == _rows(data)
    finally:
        client.unshare(share)
