"""Refuse a release that production would break on a default call.

The clients post `party_totals: false` for the party totals cut a fetch makes by
default, which a server accepts only from dfo-apis 133262c5e on. They also search
by series code and link to a pinned member's file. This script runs the Python
client against the default base URL, which is production through the public proxy,
with no key:

1. A control fetch with `party_totals=True` posts no cut key, so every server
   accepts it. A failure means production could not be reached, and the release
   stops without a verdict on the key.
2. The default fetch posts `party_totals: false`. A failure means production does
   not accept the key yet.
3. A structured search by two series codes, for one destination, over 2015 to
   2023, must answer both parts definitely with no gap, and its fetch must return
   rows. A failure means production does not accept structured search.
4. The file route a `file_url` link points at. `file_url` of the control's member
   returns a link when the version is pinned, and raises `version_not_pinned`
   while it is not, since an anonymous caller cannot pin. The script then builds
   the link from the client's own path and rendering query. Any other error from
   `file_url` fails the check. The script reads the link with a plain HTTP
   client, with no key, following redirects; the response must be a Parquet file
   with the member's row count. A failure means production does not serve the
   file route anonymously.
5. A ranking of three donors' aid to three recipients in 2023. A control rank of
   the top two donors overall runs first, then the top two donors per recipient
   with `per="destination"` and `allow_sparse_breakdowns=True`, which post
   `partition_by` and `allow_sparse_breakdowns`. The control must return rows.
   The partitioned rank must keep, for each recipient, the donors an independent
   rank of the unranked rows of the same read keeps: the two donors with the
   largest total in 2023, and every donor tied with the second. A refusal, or a
   server that ignores `partition_by` or `limit`, means production does not rank
   per partition.
6. The StatVar list. `lookup.stat_vars()` must return a complete list with rows,
   and a filter on a source its first row names must return rows. A failure
   means production does not serve `GET /graph/variables/table` anonymously. With
   `--graph-v2` the same check runs again with `graph_api="v2"`, and a failure
   means production does not serve
   `GET /v2/graph/node?kind=indicator&format=parquet` anonymously.
7. Following a source. A search for German ODA to Kenya must answer with a part
   that offers another source row, and `answer.follow` with that row's key must
   return a new answer whose part reads from the followed source. A failure means
   production does not list a part's `sources` or does not answer the request a
   row carries.

    cd python && uv run python ../scripts/release_preflight.py [--base-url URL] [--apis PATH] [--graph-v2]

Release CI passes --apis with full history to verify the deployed revision.

`--base-url` runs the checks against another deployment, such as the dev
website's `/api/v1` proxy, in place of production. A non-empty
`DFO_E2E_ID_TOKEN`, a Google ID token, goes out as `X-Serverless-Authorization`,
as the e2e journeys send it to a private Cloud Run URL, on the client's requests
and on the file read while it stays on the API's origin. A redirect to another
origin, such as a signed storage URL, goes without it.

It exits 0 when every check passes, and 1 otherwise, with the reason and the class
of any error the client raised.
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
from dfo import Client, __version__
from dfo._core.refs import Member
from dfo._datasets.build import file_params
from dfo._datasets.resolve import selector_path
from dfo.errors import DfoError
from dfo.types import DefinitePart
from sync_contract import FetchError

QUESTION = "Kenya population, 2015 to 2024"
CODES = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"]
RANKED = (
    "ODA from Germany, France and the United Kingdom to Kenya, Ghana and Nigeria, "
    "2018 to 2023"
)
FOLLOWED = "ODA from Germany to Kenya, 2015 to 2023"
# The frame column the `destination` role reads in the ranked data.
RECIPIENT = "financingRecipient"
# The frame column the `origin` role reads.
DONOR = "financingProvider"
CONTROL_FAILED = (
    "preflight stopped: production could not be reached or the control question"
    " did not answer definitely"
)
KEY_REFUSED = "production does not accept party_totals"
SEARCH_REFUSED = "production does not accept structured search"
FILE_REFUSED = "production does not serve the file route anonymously"
RANK_FAILED = (
    "preflight stopped: the control rank failed, so the partitioned rank has no verdict"
)
PER_REFUSED = "production does not rank per partition"
STAT_VARS_REFUSED = "production does not serve the StatVar table"
FOLLOW_REFUSED = "production does not follow a part's source"


class PreflightError(Exception):
    """A check failed. The message says what production does not do."""


def check_party_totals(client: Client) -> tuple[Member, int]:
    """The control's member and row count, once both fetches return rows."""
    try:
        answer = client.search(QUESTION)
        data = answer.fetch(party_totals=True)
        control = data.to_arrow().num_rows
    except DfoError as error:
        raise PreflightError(
            f"{CONTROL_FAILED}: {type(error).__name__}: {error}"
        ) from error
    if control == 0:
        raise PreflightError(f"{CONTROL_FAILED}: the control fetch returned no rows")
    member = data.members[0] if len(data.members) == 1 else None
    if not isinstance(member, Member):
        raise PreflightError(
            f"preflight stopped: the control holds {len(data.members)} members,"
            " not one stored member"
        )
    try:
        default = answer.fetch().to_arrow().num_rows
    except DfoError as error:
        raise PreflightError(
            f"{KEY_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    if default == 0:
        raise PreflightError(
            "preflight stopped: the default fetch returned no rows, the control"
            f" {control}"
        )
    print(
        f"production accepts party_totals: control {control} rows,"
        f" default {default} rows"
    )
    return member, control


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
        state = "pinned, file_url returned the link"
    except DfoError as error:
        if error.code != "version_not_pinned":
            raise PreflightError(
                f"{FILE_REFUSED}: file_url raised {type(error).__name__}"
                f" {error.code}: {error}"
            ) from error
        url = httpx2.URL(
            client.base_url + selector_path(member),
            params=file_params(member.rendering),
        )
        state = "not pinned, file_url raised version_not_pinned"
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
    print(
        f"production serves the file route anonymously: {state}; GET {url} gave"
        f" {served} rows"
    )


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


def check_rank_per(client: Client) -> None:
    """Rank donors overall, then per recipient, and compare the two."""
    window = (2023, 2023)
    try:
        data = client.search(RANKED).fetch()
        control = client.analysis.rank(
            data, by="origin", window=window, how="sum", limit=2
        )
    except DfoError as error:
        raise PreflightError(
            f"{RANK_FAILED}: {type(error).__name__}: {error}"
        ) from error
    control_rows = control.to_arrow().num_rows
    if control_rows == 0:
        raise PreflightError(f"{RANK_FAILED}: the control rank returned no rows")
    try:
        per = client.analysis.rank(
            data,
            by="origin",
            per="destination",
            window=window,
            how="sum",
            limit=2,
            allow_sparse_breakdowns=True,
        )
    except DfoError as error:
        raise PreflightError(
            f"{PER_REFUSED}: {type(error).__name__}: {error}"
        ) from error
    table = per.to_arrow()
    data_table = data.to_arrow()
    try:
        expected = expected_donors(data_table, window=window, limit=2)
    except KeyError as error:
        raise PreflightError(
            f"{RANK_FAILED}: the ranked data has no {error.args[0]} column"
        ) from error
    if len(expected) < 2:
        raise PreflightError(
            f"{RANK_FAILED}: the ranked data holds {len(expected)} recipients"
        )
    kept = kept_donors(table)
    if kept != expected:
        raise PreflightError(
            f"{PER_REFUSED}: the partitioned rank kept {describe(kept)}, where the"
            f" top two donors of each recipient are {describe(expected)}"
        )
    print(
        f"production ranks per partition: control {control_rows} rows,"
        f" per destination {table.num_rows} rows for {len(kept)} recipients"
    )


def check_stat_vars(client: Client, route: str = "v1") -> None:
    """List every StatVar, then the StatVars of one source the list names.
    `route` names the Graph route `client` reads, for the messages."""
    refused = f"{STAT_VARS_REFUSED} on its {route} route"
    try:
        listed = client.lookup.stat_vars()
        table = listed.to_arrow()
        if not listed.complete or table.num_rows == 0:
            raise PreflightError(
                f"{refused}: {table.num_rows} rows, complete {listed.complete}"
            )
        source = table.column("sources")[0].as_py()[0]
        rows = client.lookup.stat_vars(source=source).to_arrow().num_rows
    except DfoError as error:
        raise PreflightError(f"{refused}: {type(error).__name__}: {error}") from error
    if rows == 0:
        raise PreflightError(f"{refused}: {source} lists no StatVars")
    print(
        f"production serves the {route} StatVar table: {table.num_rows} StatVars,"
        f" {rows} under {source}"
    )


def check_follow(client: Client) -> None:
    """Follow the first source row a part offers and require an answer whose
    part at the same index has a definite reading from that source."""
    try:
        answer = client.search(FOLLOWED)
        offered = [
            (index, row.key)
            for index, part in enumerate(answer.parts)
            for row in part.sources
            if row.status == "offered" and not row.current and row.request is not None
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
        f"production follows a part's source: part {index} now reads {key},"
        f" trace {followed.trace_id}"
    )


def expected_donors(
    table: pa.Table, *, window: tuple[int, int], limit: int
) -> dict[str, set[str]]:
    """The donors each recipient's top `limit` holds, from the unranked rows
    `table`: each donor's total over the years in `window`, largest first, with
    every donor tied with the last place kept, as the engine keeps them.

    Raises:
        KeyError: `table` lacks a column the rank reads, named in the error.
    """
    totals: dict[str, dict[str, float]] = {}
    for row in table.select([RECIPIENT, DONOR, "time_period", "value"]).to_pylist():
        year = int(str(row["time_period"])[:4])
        if row["value"] is None or not window[0] <= year <= window[1]:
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
    parser.add_argument(
        "--graph-v2",
        action="store_true",
        help="also check the StatVar list on the v2 Graph route",
    )
    arguments = parser.parse_args()
    token = os.environ.get("DFO_E2E_ID_TOKEN")
    headers = request_headers(token)
    # api_key=False skips DFO_API_KEY and the credentials file, so the run is
    # anonymous on every machine.
    # The default routes are named, so DFO_GRAPH_API cannot move them.
    with Client(
        api_key=False,
        cache=False,
        base_url=arguments.base_url,
        headers=headers,
        graph_api="v1",
    ) as client:
        try:
            if arguments.apis:
                check_deployment(
                    arguments.apis,
                    httpx2.get(client.base_url + "/datasets/healthz", headers=headers),
                )
            member, rows = check_party_totals(client)
            check_structured_search(client)
            check_file_route(client, member, rows, headers)
            check_rank_per(client)
            check_stat_vars(client)
            if arguments.graph_v2:
                with Client(
                    api_key=False,
                    cache=False,
                    base_url=arguments.base_url,
                    headers=headers,
                    graph_api="v2",
                ) as v2_client:
                    check_stat_vars(v2_client, "v2")
            check_follow(client)
        except PreflightError as error:
            print(error, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
