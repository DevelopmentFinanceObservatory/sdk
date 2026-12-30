"""Refuse a release that production would break on a common call.

This script runs the Python client against the default base URL, which is production's
`/v2` through the public website, with no key:

1. A default fetch of a searched reading returns rows. A failure means production could
   not be reached or did not answer the control question, and the release stops.
2. The version's file, at the link `file_url` gives, read with a plain HTTP client, with
   no key, following redirects: a Parquet file with the member's row count.
3. Party totals. Aid to Ethiopia from each donor, fetched with `party_totals=True`, holds
   group totals beside single donors. With `party_totals=False` it holds fewer of those
   rows, and every row that is no total.
4. A structured search by two series codes, for one destination, over 2015 to 2023,
   answers both parts definitely with no gap, and its fetch returns rows.
5. A ranking of three donors' aid to three recipients in 2023, by
   `dfo.fetch(dfo.analysis...)`. A control rank of the top two pairs runs first, then
   the top two donors per recipient with `partition_by="recipient"`. The partitioned
   rank must keep, for each recipient, the donors an independent rank of the rows of the
   same version keeps: the two donors with the largest total in 2023, and every donor
   tied with the second.
6. The StatVar list. `lookup.stat_vars()` returns a complete list with rows, and a filter
   on a source its first row names returns rows.
7. Name lookup. `lookup.resolve` finds two countries by name, and names one it does
   not hold.
8. Following a source. A search for German ODA to Kenya answers with a part that offers
   another source row, and `answer.follow` with that row's key returns a new answer
   whose part reads from the followed source.
9. A share. A card of the control's data is published on a live page, which a client with
   no key reads back at the control's version. The page is then withdrawn. DFO gives a
   page an owner who can withdraw it only when a key makes it, so this check needs a key
   in `DFO_PREFLIGHT_API_KEY`, and without one the script prints that it did not run.

    cd python && uv run python ../scripts/release_preflight.py [--base-url URL] [--apis PATH]

Release CI passes --apis with full history to verify the deployed revision, which the
`x-dfo-commit` header of the service document, `GET /v2`, names.

`--base-url` runs the checks against another deployment, such as the dev website's `/v2`,
in place of production. A non-empty `DFO_E2E_ID_TOKEN`, a Google ID token, goes out as
`X-Serverless-Authorization`, as the e2e journeys send it to a private Cloud Run URL, on
the client's requests and on the file read while it stays on the API's origin. A redirect
to another origin, such as a signed storage URL, goes without it.

It exits 0 when every check that ran passes, and 1 otherwise, with the reason and the
class of any error the client raised.
"""

import argparse
import math
import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

import httpx2
import pyarrow as pa
import pyarrow.parquet as pq
from check_contract_pin import check_pin
from dfo import Client, Dataset, __version__, analysis
from dfo.errors import DfoError
from dfo.types import DefinitePart, Member
from sync_contract import FetchError

QUESTION = "Kenya population, 2015 to 2024"
CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"]
RANKED = (
    "ODA from Germany, France and the United Kingdom to Kenya, Ghana and Nigeria, "
    "2018 to 2023"
)
RANKED_YEAR = 2023
TOTALLED = "ODA to Ethiopia from each donor, 2015 to 2022"
FOLLOWED = "ODA from Germany to Kenya, 2015 to 2023"
NAMES = {"Kenya": "country/KEN", "Germany": "country/DEU"}
NOT_A_NAME = "Xyzzyland"
RECIPIENT = "financingRecipient"
DONOR = "financingProvider"
# What a row's provider is: `party`, `total` or `residual`.
DONOR_KIND = "financingProvider_party_kind"
SHARE_KEY = "DFO_PREFLIGHT_API_KEY"
CONTROL_FAILED = (
    "preflight stopped: production could not be reached or the control question"
    " did not answer definitely"
)
TOTALS_REFUSED = "production does not keep party totals in and out as asked"
SEARCH_REFUSED = "production does not accept structured search"
FILE_REFUSED = "production does not serve the file route anonymously"
RANK_FAILED = (
    "preflight stopped: the control rank failed, so the partitioned rank has no verdict"
)
PARTITION_REFUSED = "production does not rank per partition"
STAT_VARS_REFUSED = "production does not serve the StatVar table"
NAMES_REFUSED = "production does not look names up"
FOLLOW_REFUSED = "production does not follow a part's source"
SHARE_REFUSED = "production does not serve a share"


class PreflightError(Exception):
    """A check failed. The message says what production does not do."""


def check_default_fetch(client: Client) -> tuple[Dataset, Member]:
    """The control question's dataset and its one member, once a default fetch returns
    rows."""
    try:
        data = client.search(QUESTION).fetch()
    except DfoError as error:
        raise PreflightError(
            f"{CONTROL_FAILED}: {type(error).__name__}: {error}"
        ) from error
    if len(data) == 0:
        raise PreflightError(f"{CONTROL_FAILED}: the default fetch returned no rows")
    member = data.members[0] if len(data.members) == 1 else None
    if not isinstance(member, Member):
        raise PreflightError(
            f"preflight stopped: the control holds {len(data.members)} members,"
            " not one stored member"
        )
    print(f"production answers a default fetch: {len(data)} rows")
    return data, member


def check_party_totals(client: Client) -> None:
    """Fetch one flow with its group totals kept and left out, and compare the rows."""
    try:
        answer = client.search(TOTALLED)
        kept = donor_rows(answer.fetch(party_totals=True).to_arrow())
        left_out = donor_rows(answer.fetch(party_totals=False).to_arrow())
    except DfoError as error:
        raise PreflightError(
            f"{TOTALS_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    except KeyError as error:
        raise PreflightError(
            f"{TOTALS_REFUSED}: the rows have no {error.args[0]} column"
        ) from error
    # A total that covers none of the parties beside it stays, so only the others leave.
    single = {row for row in kept if row[0] != "total"}
    if not single or not single <= left_out < kept:
        raise PreflightError(
            f"{TOTALS_REFUSED}: {len(kept)} rows with them, {len(single)} of those no"
            f" totals, and {len(left_out)} rows without"
        )
    print(
        f"production keeps party totals in and out: {len(kept)} rows with them,"
        f" {len(left_out)} without"
    )


def donor_rows(table: pa.Table) -> set[tuple[str, str, str, str]]:
    """Each row's donor kind, donor, series and period.

    Raises:
        KeyError: `table` lacks one of the columns, named in the error.
    """
    columns = [DONOR_KIND, DONOR, "stat_var", "time_period"]
    return {tuple(row.values()) for row in table.select(columns).to_pylist()}


def check_structured_search(client: Client) -> None:
    """Search two series codes for one destination and fetch the rows."""
    try:
        answer = client.search(
            codes=CODES,
            entities={"destination": ["country/KEN"]},
            window=(2015, 2023),
        )
        definite = [part for part in answer.parts if part.status == "definite"]
        if len(definite) != len(CODES) or answer.gaps:
            raise PreflightError(
                f"{SEARCH_REFUSED}: {len(definite)} of {len(CODES)} parts definite,"
                f" {len(answer.gaps)} gaps"
            )
        rows = answer.fetch().to_arrow().num_rows
    except DfoError as error:
        raise PreflightError(
            f"{SEARCH_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    if rows == 0:
        raise PreflightError(f"{SEARCH_REFUSED}: the fetch returned no rows")
    print(f"production accepts structured search: {rows} rows")


def check_file_route(
    client: Client, member: Member, rows: int, headers: dict[str, str]
) -> None:
    """Read the member's file with no key and compare its row count. `headers`
    carries the ID token a private Cloud Run URL needs, and is empty otherwise."""
    try:
        url = httpx2.URL(client.file_url(member))
    except DfoError as error:
        raise PreflightError(
            f"{FILE_REFUSED}: file_url raised {type(error).__name__}"
            f" {error.code}: {error}"
        ) from error
    with httpx2.Client(
        headers=headers,
        follow_redirects=True,
        timeout=60,
        event_hooks={"request": [on_origin(httpx2.URL(client.base_url), headers)]},
    ) as http:
        try:
            response = http.get(url)
            response.raise_for_status()
            served = pq.read_table(pa.BufferReader(response.content)).num_rows
        except (httpx2.HTTPError, OSError, ValueError) as error:
            raise PreflightError(
                f"{FILE_REFUSED}: {type(error).__name__}: {error}"
            ) from error
    if served != rows:
        raise PreflightError(
            f"{FILE_REFUSED}: the file holds {served} rows, not {rows}"
        )
    print(f"production serves the file route anonymously: GET {url} gave {served} rows")


def on_origin(
    origin: httpx2.URL, headers: Mapping[str, str]
) -> Callable[[httpx2.Request], None]:
    """A request hook that drops `headers` from any request off `origin`'s
    scheme, host and port, so a redirect carries no ID token to storage."""

    def drop_off_origin(request: httpx2.Request) -> None:
        url = request.url
        if (url.scheme, url.host, url.port) != (
            origin.scheme,
            origin.host,
            origin.port,
        ):
            for name in headers:
                request.headers.pop(name, None)

    return drop_off_origin


def check_partitioned_rank(client: Client) -> None:
    """Rank donor and recipient pairs overall, then donors per recipient, and compare
    the second with a rank of the same version's rows made here."""
    try:
        data = client.search(RANKED).fetch(party_totals=False)
        # The ref names the version, so DFO ranks the rows this script holds.
        totals = analysis.aggregate(data.ref, by=["provider", "recipient"])
        control = client.fetch(totals.rank(period=RANKED_YEAR, limit=2))
    except DfoError as error:
        raise PreflightError(
            f"{RANK_FAILED}: {type(error).__name__}: {error}"
        ) from error
    if len(control) == 0:
        raise PreflightError(f"{RANK_FAILED}: the control rank returned no rows")
    try:
        partitioned = client.fetch(
            totals.rank(period=RANKED_YEAR, limit=2, partition_by="recipient")
        )
    except DfoError as error:
        raise PreflightError(
            f"{PARTITION_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    try:
        expected = expected_donors(data.to_arrow(), year=RANKED_YEAR, limit=2)
    except KeyError as error:
        raise PreflightError(
            f"{RANK_FAILED}: the ranked data has no {error.args[0]} column"
        ) from error
    if len(expected) < 2:
        raise PreflightError(
            f"{RANK_FAILED}: the ranked data holds {len(expected)} recipients"
        )
    kept = kept_donors(partitioned.to_arrow())
    if kept != expected:
        raise PreflightError(
            f"{PARTITION_REFUSED}: the partitioned rank kept {describe(kept)}, where"
            f" the top two donors of each recipient are {describe(expected)}"
        )
    print(
        f"production ranks per partition: control {len(control)} rows,"
        f" per recipient {len(partitioned)} rows for {len(kept)} recipients"
    )


def check_stat_vars(client: Client) -> None:
    """List every StatVar, then the StatVars of one source the list names."""
    try:
        listed = client.lookup.stat_vars()
        table = listed.to_arrow()
        if not listed.complete or table.num_rows == 0:
            raise PreflightError(
                f"{STAT_VARS_REFUSED}: {table.num_rows} rows,"
                f" complete {listed.complete}"
            )
        source = table.column("sources")[0].as_py()[0]
        rows = client.lookup.stat_vars(source=source).to_arrow().num_rows
    except DfoError as error:
        raise PreflightError(
            f"{STAT_VARS_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    if rows == 0:
        raise PreflightError(f"{STAT_VARS_REFUSED}: {source} lists no StatVars")
    print(
        f"production serves the StatVar table: {table.num_rows} StatVars,"
        f" {rows} under {source}"
    )


def check_names(client: Client) -> None:
    """Look up two countries and a name no source holds."""
    try:
        matches = client.lookup.resolve(*NAMES, NOT_A_NAME)
    except DfoError as error:
        raise PreflightError(
            f"{NAMES_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    found = {
        match.name: match.node.id
        for match in matches
        if match.status == "found" and match.node is not None
    }
    if found != NAMES or matches[-1].status != "not_held":
        raise PreflightError(
            f"{NAMES_REFUSED}: found {found}, and {NOT_A_NAME} is"
            f" {matches[-1].status if matches else 'missing'}"
        )
    print(f"production looks names up: {', '.join(found.values())}")


def check_follow(client: Client) -> None:
    """Follow the first source row a part offers and require an answer whose
    part at the same index has a definite reading from that source."""
    try:
        answer = client.search(FOLLOWED)
        offered = [
            (index, row.key)
            for index, part in enumerate(answer.parts)
            for row in part.sources
            if row.status == "offered" and not row.current
        ]
        if not offered:
            raise PreflightError(
                f"{FOLLOW_REFUSED}: {len(answer.parts)} parts offer no source to"
                f" follow, trace {answer.trace_id}"
            )
        index, key = offered[0]
        followed = answer.follow(key, part=index)
    except DfoError as error:
        raise PreflightError(
            f"{FOLLOW_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    if len(followed.parts) <= index:
        raise PreflightError(
            f"{FOLLOW_REFUSED}: following {key} gave {len(followed.parts)} parts,"
            f" none at index {index}, trace {followed.trace_id}"
        )
    part = followed.parts[index]
    if not isinstance(part, DefinitePart):
        raise PreflightError(
            f"{FOLLOW_REFUSED}: following {key} gave a {part.status} part with no"
            f" reading, trace {followed.trace_id}"
        )
    current = [row.key for row in part.sources if row.current]
    if followed.trace_id == answer.trace_id or current != [key]:
        raise PreflightError(
            f"{FOLLOW_REFUSED}: following {key} gave the current sources {current},"
            f" trace {followed.trace_id}"
        )
    print(
        f"production follows a part's source: part {index} reads {key},"
        f" trace {followed.trace_id}"
    )


def check_share(client: Client, owner: Client, data: Dataset) -> None:
    """Publish a card of `data` as `owner`, read it back as `client`, and withdraw it."""
    try:
        share = owner.share(owner.cards.table(data), latest=True)
        try:
            shown = client.fetch(share, slot=1)
        finally:
            owner.unshare(share)
    except DfoError as error:
        raise PreflightError(
            f"{SHARE_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    if not shown.ref.same_data(data.ref):
        raise PreflightError(
            f"{SHARE_REFUSED}: slot 1 reads {shown.ref}, where the card draws {data.ref}"
        )
    print(f"production serves a share: {share.url} read back {len(shown)} rows")


def expected_donors(table: pa.Table, *, year: int, limit: int) -> dict[str, set[str]]:
    """The donors each recipient's top `limit` holds, from the unranked rows
    `table`: each donor's total in `year`, largest first, with every donor tied
    with the last place kept, as the engine keeps them.

    Raises:
        KeyError: `table` lacks a column the rank reads, named in the error.
    """
    totals: dict[str, dict[str, float]] = {}
    for row in table.select([RECIPIENT, DONOR, "time_period", "value"]).to_pylist():
        if row["value"] is None or row["time_period"] != str(year):
            continue
        donors = totals.setdefault(row[RECIPIENT], {})
        donors[row[DONOR]] = donors.get(row[DONOR], 0.0) + row["value"]
    kept: dict[str, set[str]] = {}
    for recipient, donors in totals.items():
        cutoff = sorted(donors.values(), reverse=True)[:limit][-1]
        kept[recipient] = {
            donor
            for donor, total in donors.items()
            if total > cutoff or math.isclose(total, cutoff)
        }
    return kept


def kept_donors(table: pa.Table) -> dict[str, set[str]]:
    """The donors a server's partitioned rank returned for each recipient."""
    if RECIPIENT not in table.column_names or DONOR not in table.column_names:
        return {}
    kept: dict[str, set[str]] = {}
    for row in table.select([RECIPIENT, DONOR]).to_pylist():
        kept.setdefault(row[RECIPIENT], set()).add(row[DONOR])
    return kept


def describe(kept: Mapping[str, set[str]]) -> str:
    return "; ".join(
        f"{recipient}: {sorted(kept[recipient])}" for recipient in sorted(kept)
    )


def request_headers(token: str | None) -> dict[str, str]:
    """The headers on every request to production. The User-Agent names this
    job and the SDK version being released, so the API's logs can tell the
    release check from outside users."""
    headers = {"User-Agent": f"dfo-release-check/{__version__}"}
    if token:
        headers["X-Serverless-Authorization"] = f"Bearer {token}"
    return headers


def check_deployment(apis: Path, response: httpx2.Response) -> None:
    """Require the actual deployed build to include the SDK contract."""
    revision = response.headers.get("x-dfo-commit", "")
    if response.status_code != 200 or not re.fullmatch(r"[a-f0-9]{7,40}", revision):
        raise PreflightError("Cannot establish the deployed API commit")
    try:
        check_pin(apis, revision)
    except FetchError as error:
        raise PreflightError(f"Deployed API commit {revision}: {error}") from error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--base-url",
        help="the API to check, such as a dev URL; the client's default otherwise",
    )
    parser.add_argument(
        "--apis", type=Path, help="check the deployed commit against this API checkout"
    )
    arguments = parser.parse_args()
    token = os.environ.get("DFO_E2E_ID_TOKEN")
    headers = request_headers(token)
    # api_key=False skips DFO_API_KEY and the credentials file, so the run is
    # anonymous on every machine.
    with Client(api_key=False, base_url=arguments.base_url, headers=headers) as client:
        try:
            if arguments.apis:
                check_deployment(
                    arguments.apis, httpx2.get(client.base_url, headers=headers)
                )
            data, member = check_default_fetch(client)
            check_file_route(client, member, len(data), headers)
            check_party_totals(client)
            check_structured_search(client)
            check_partitioned_rank(client)
            check_stat_vars(client)
            check_names(client)
            check_follow(client)
            if key := os.environ.get(SHARE_KEY):
                with Client(
                    api_key=key, base_url=arguments.base_url, headers=headers
                ) as owner:
                    check_share(client, owner, data)
            else:
                print(f"the share check did not run: {SHARE_KEY} is unset")
        except PreflightError as error:
            print(error, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
