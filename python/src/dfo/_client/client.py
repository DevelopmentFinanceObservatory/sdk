"""The client: one connection to the DFO API, its key and its cache.

A client asks Search what a question means (`search`), builds datasets (`fetch`),
edits a dataset's definition (`edit`),
runs DFO's operations (`analysis`, and `fetch` of a recipe), pins versions
(`pin`) and links to their files (`file_url`), stores cards DFO draws (`cards`),
publishes them as links (`share`, `snapshot`, `unshare`, `history`), checks
which versions DFO holds now (`stored_versions`), and looks up
names, codes and Search's catalogue (`lookup`). `request` reaches any route the
client does not wrap. The client owns its connection pool: `with_options`
returns a copy that shares the pool and the cache, and only the client that
built the pool closes it.
"""

from collections.abc import Mapping, Sequence
from os import PathLike
from typing import Any, ClassVar, Literal, Self, overload

from dfo._config.keys import ApiKeyArgument
from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import DfoError, client_error
from dfo._core.raw_response import RawResponse
from dfo._core.refs import (
    DatasetRef,
    DerivedMember,
    DerivedRefMember,
    Member,
    RefMember,
)
from dfo._core.refusals import caller_refusal, trace_id_of
from dfo._core.timeouts import (
    CLIENT_TIMEOUT,
    FROM_ENVIRONMENT,
    CallTimeout,
    ClientTimeoutArgument,
    MaxRetriesArgument,
)
from dfo._core.types import (
    ComponentApi,
    DataApi,
    GraphApi,
    Layout,
    PriceBasis,
    SearchApi,
    Spec,
    Window,
)
from dfo._datasets.analysis import AsyncAnalysis
from dfo._datasets.build import Entities, response_json
from dfo._datasets.cache import Cache
from dfo._datasets.cards import AsyncCards
from dfo._datasets.dataset import Dataset
from dfo._datasets.edits import change_of, edited_datasets
from dfo._datasets.fetch import Session
from dfo._datasets.pin import file_url as pinned_file_url
from dfo._datasets.pin import pin as pin_versions
from dfo._datasets.publication import (
    Card,
    ComponentCitation,
    Moment,
    Served,
    Share,
    ShareTarget,
    ShownFrame,
)
from dfo._datasets.recipe import Recipe
from dfo._datasets.resolve import fetch
from dfo._datasets.shares import history as share_history
from dfo._datasets.shares import share as publish
from dfo._datasets.shares import shown_frame as read_shown_frame
from dfo._datasets.shares import snapshot as fix_share
from dfo._datasets.shares import unshare as take_down
from dfo._datasets.stored_versions import (
    HEADS_PATH,
    StoredTarget,
    StoredVersions,
    read_heads,
    spec_ids,
)
from dfo._datasets.v2 import latest_versions
from dfo._http.hooks import AsyncHeaderProvider
from dfo._http.transport import AsyncTransport
from dfo._search.answer import AsyncAnswer
from dfo._search.lookups import AsyncLookup
from dfo._search.search import search


class AsyncClient:
    """A connection to the DFO API, with its key and cache, used as a context manager.

    Attributes:
        lookup: Names to graph nodes, a node by its dcid, a code's registry
            entry, and Search's catalogue.
        analysis: DFO's operations, each run at once on DFO.
        cards: Cards DFO stores and draws from a Dataset: line, bar, table,
            stat and source.
    """

    lookup: AsyncLookup
    analysis: AsyncAnalysis
    cards: AsyncCards
    # The owner the client's hints name for a call they suggest, as in
    # `client.fetch(spec)`. The default client behind `dfo.fetch` names `dfo`.
    _caller: ClassVar[str] = "client"

    def __init__(
        self,
        *,
        api_key: ApiKeyArgument = None,
        base_url: str | None = None,
        timeout: ClientTimeoutArgument = FROM_ENVIRONMENT,
        attempt_timeout: float = 30.0,
        max_retries: MaxRetriesArgument = FROM_ENVIRONMENT,
        cache_dir: str | PathLike[str] | None = None,
        cache: bool = True,
        headers: Mapping[str, str] | None = None,
        header_provider: AsyncHeaderProvider | None = None,
        data_api: DataApi | None = None,
        v2_base_url: str | None = None,
        search_api: SearchApi | None = None,
        component_api: ComponentApi | None = None,
        graph_api: GraphApi | None = None,
    ) -> None:
        """Build the client and resolve its key.

        Args:
            api_key: The key: a string, an `ApiKey`, or a callable returning one;
                False for anonymous use; None to look one up in `DFO_API_KEY`,
                the credentials file, then a Colab secret.
            base_url: The API's base URL; None reads `DFO_BASE_URL`, and
                with that unset or empty takes the public API. The repr names
                `DFO_BASE_URL` when the URL came from it.
            timeout: The longest each call takes, in seconds, retries, waits
                and downloads included, unless the call passes its own
                `timeout`. Left out, a non-empty `DFO_TIMEOUT` sets it. None,
                or the argument left out with `DFO_TIMEOUT` unset, leaves each
                call its own: `search` waits 60 seconds, and `fetch` and the
                analysis calls as long as the server takes. In the synchronous
                client, platform name resolution can run past this bound; the
                asynchronous client can cancel it.
            attempt_timeout: The longest one request attempt waits, in
                seconds. A search attempt and a download read until their
                call's timeout instead, and a build request for up to 150
                seconds.
            max_retries: Further attempts after a failure that can clear.
                Left out, a non-empty `DFO_MAX_RETRIES` sets it, else 2.
            cache_dir: The cache's root directory; None follows `DFO_CACHE_DIR`,
                then the platform's cache directory. A relative path resolves
                against the working directory when the client is built.
            cache: False fetches without reading or writing the cache.
            headers: Headers sent with every API request.
            header_provider: Called before every API request for more headers,
                such as an identity token.
            data_api: `"v2"` fetches datasets through `/v2`, each whole and
                in the frame layout. `"v1"` uses the legacy routes. None
                reads `DFO_DATA_API`, then uses v2 unless a legacy base path
                is configured.
            v2_base_url: The URL `/v2` paths resolve under, on the base URL's
                origin. None reads `DFO_V2_BASE_URL`, then takes the base
                URL's origin followed by `/v2`.
            search_api: `"v2"` sends Search requests to `/v2/search/resolve`
                and requires `data_api="v2"`. None reads `DFO_SEARCH_API`,
                then follows the client's API version.
            component_api: `"v2"` uses the component routes for cards and
                shares. None reads `DFO_COMPONENT_API`, then follows the
                client's API version.
            graph_api: `"v2"` reads the StatVar table from the node routes.
                `lookup.resolve` and `lookup.node` require legacy Graph.
                None reads `DFO_GRAPH_API`, then follows the client's API
                version.

        Raises:
            InvalidRequestError: The base URL, passed or read from
                `DFO_BASE_URL`, is invalid (`base_url_invalid`), a
                header's name is not an HTTP token or names `X-DFO-Client`, or
                its value not a string of visible ASCII, spaces and tabs
                (`header_invalid`), the key would travel over plain http to a
                host that is not loopback (`insecure_transport`), `timeout` is
                not None or a finite number above 0, `attempt_timeout` not a
                finite number above 0, the retry count not an integer from 0 to
                10, `DFO_TIMEOUT` or `DFO_MAX_RETRIES`, read for an argument
                left out, not seconds above 0 such as `300` or `2.5` or a count
                from 0 to 10 in digits, or, with `cache` on, `cache_dir` an
                empty path, one holding a NUL character, or one starting
                `~name` for a user with no home directory, or `search_api` is
                `"v2"` without `data_api` `"v2"` (`invalid_argument`).
            AuthenticationError: The key lookup failed.
        """
        local = Cache(cache_dir, enabled=cache)
        transport = AsyncTransport(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            attempt_timeout=attempt_timeout,
            max_retries=max_retries,
            headers=headers,
            header_provider=header_provider,
            caller=self._caller,
            data_api=data_api,
            v2_base_url=v2_base_url,
            search_api=search_api,
            component_api=component_api,
            graph_api=graph_api,
        )
        self._attach(Session(transport, local))

    @classmethod
    def _over(cls, session: Session, /) -> Self:
        """A client over an existing transport and cache, for tests and replays."""
        client = cls.__new__(cls)
        client._attach(session)
        return client

    def _attach(self, session: Session) -> None:
        self._session = session
        self.lookup = AsyncLookup(session.transport, session.cache)
        self.analysis = AsyncAnalysis(session.transport, session.cache)
        self.cards = AsyncCards(session.transport)

    def _current(self) -> Session:
        return self._session

    @property
    def base_url(self) -> str:
        """The API's base URL, without a trailing slash."""
        transport = self._session.transport
        return transport.v2_base_url or transport.base_url

    def __repr__(self) -> str:
        transport = self._session.transport
        source = transport.base_url_source
        origin = " (from DFO_BASE_URL)" if source == "environment" else ""
        return f"<{type(self).__name__} {self.base_url}{origin}>"

    def with_options(
        self,
        *,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        attempt_timeout: float | None = None,
        max_retries: int | None = None,
    ) -> Self:
        """A copy with other limits, sharing this client's connections and cache.

        A limit left out keeps this client's, and `timeout=None` leaves each
        call its own default. The copy reads no environment variable. Closing
        the copy leaves the connections open. Close this client to close them.

        Raises:
            InvalidRequestError: `timeout` is not None or a finite number above
                0, `attempt_timeout` not a finite number above 0, or the retry
                count not an integer from 0 to 10 (`invalid_argument`).
        """
        transport = self._session.transport.with_options(
            timeout=timeout, attempt_timeout=attempt_timeout, max_retries=max_retries
        )
        return type(self)._over(Session(transport, self._session.cache))

    @overload
    async def search(
        self, question: str, /, *, timeout: CallTimeout = CLIENT_TIMEOUT
    ) -> AsyncAnswer: ...

    @overload
    async def search(
        self,
        /,
        *,
        codes: Sequence[str],
        variable: str | None = None,
        entities: Entities | None = None,
        window: Window | None = None,
        open_roles: Sequence[str] | None = None,
        source: str | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> AsyncAnswer: ...

    async def search(
        self,
        question: str | None = None,
        /,
        *,
        codes: Sequence[str] | None = None,
        variable: str | None = None,
        entities: Entities | None = None,
        window: Window | None = None,
        open_roles: Sequence[str] | None = None,
        source: str | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> AsyncAnswer:
        """Ask Search what a question means, part by part, or ask it for
        publisher series codes, one part per code.

        A search by codes takes no question. Each code answers on its own from
        the code's series, and the other keywords apply to every code. A code
        DFO does not hold, and a reading that is not the code's series alone,
        are gaps of the answer, so `answer.fetch()` refuses until
        `partial=True` builds the codes that read.

        Args:
            question: The question, in your words.
            codes: Publisher series codes, such as
                `["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"]`.
            variable: Words that choose among a code's variables, such as
                "debt service". Left out, each code's part reads the code.
            entities: Role keys bound to dcids, such as
                `{"destination": ["country/KEN"]}`, or to what `lookup.resolve`
                returns, as `fetch` takes them. `origin` reads as the giving
                side and `destination` as the receiving side. `place` names
                no side.
            window: `"all"`, `"latest"` or `(start_year, end_year)`, as `fetch`
                takes it.
            open_roles: Flow role keys, `origin` or `destination`, to answer
                member by member, such as `["origin"]` for one row per creditor.
            source: The source to read the codes from, in words, such as
                "IDS", for a code two sources hold.
            timeout: The longest the call waits, retries included, in seconds.
                Each attempt reads until then, and None waits as long as Search
                takes. Left out, the client's `timeout` applies, else 60
                seconds. In the synchronous client, platform name resolution
                can run past this bound; the asynchronous client can cancel it.

        Raises:
            InvalidRequestError: `question` is not text, is empty or only
                whitespace, or holds a lone surrogate; a question comes beside
                a keyword of a search by codes, or such a keyword comes without
                `codes`; a keyword breaks its rule, such as `codes` given as one
                string or naming a code twice; or `timeout` is not None or a
                finite number above 0 (`invalid_argument`). No request is sent.
            ContractError: The answer lacks a member the client acts on.
            DfoError: The server refused the request, such as more codes than
                it takes in one search (`request_invalid`).
        """
        return await search(
            self._current,
            question,
            codes=codes,
            variable=variable,
            entities=entities,
            window=window,
            open_roles=open_roles,
            source=source,
            timeout=timeout,
        )

    @overload
    async def fetch(
        self,
        target: Spec,
        /,
        *,
        window: Window | None = None,
        entities: Entities | None = None,
        facets: Mapping[str, str | None] | None = None,
        currency: str | None = None,
        price_basis: PriceBasis | None = None,
        base_year: int | None = None,
        layout: Layout | None = None,
        party_totals: bool | None = None,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        progress: bool | None = None,
    ) -> Dataset: ...

    @overload
    async def fetch(
        self,
        target: DatasetRef,
        /,
        *,
        latest: bool | Literal["stored"] = False,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        progress: bool | None = None,
    ) -> Dataset: ...

    @overload
    async def fetch(
        self,
        target: Recipe,
        /,
        *,
        latest: bool | Literal["stored"] = False,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset: ...

    @overload
    async def fetch(
        self,
        target: ShareTarget,
        /,
        *,
        as_of: Moment | None = None,
        slot: int | None = None,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        progress: bool | None = None,
    ) -> Dataset: ...

    # A dataset id, which a `/v2` client fetches.
    @overload
    async def fetch(
        self,
        target: str,
        /,
        *,
        window: Window | None = None,
        entities: Entities | None = None,
        facets: Mapping[str, str | None] | None = None,
        currency: str | None = None,
        price_basis: PriceBasis | None = None,
        base_year: int | None = None,
        layout: Literal["frame"] | None = None,
        party_totals: bool | None = None,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset: ...

    # A target typed as a union takes the options every target takes.
    @overload
    async def fetch(
        self,
        target: Spec | DatasetRef | Recipe | ShareTarget,
        /,
        *,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset: ...

    async def fetch(
        self,
        target: Spec | DatasetRef | Recipe | ShareTarget,
        /,
        *,
        as_of: Moment | None = None,
        slot: int | None = None,
        window: Window | None = None,
        entities: Entities | None = None,
        facets: Mapping[str, str | None] | None = None,
        currency: str | None = None,
        price_basis: PriceBasis | None = None,
        base_year: int | None = None,
        layout: Layout | None = None,
        party_totals: bool | None = None,
        latest: bool | Literal["stored"] = False,
        strict: bool = False,
        timeout: CallTimeout = CLIENT_TIMEOUT,
        progress: bool | None = None,
    ) -> Dataset:
        """Fetch a spec's latest version, the exact versions a ref names, or with
        `latest=True` the newest versions of a ref's specs; run a recipe on DFO
        in one request; or fetch the exact version a share's slot shows.

        `latest="stored"` reads, for each member of a ref, the version DFO
        stores as the newest of the member's spec, in the member's rendering.
        It sends two GETs per member, for the spec's manifest and the file, and
        makes no Search call. DFO answers from its stored version and checks
        for newer data after it answers, so the fetch waits on a build only
        when DFO stores no version it can serve. `dataset.freshness` says how
        new the versions are, as `current`, `pending` or `stale`, the worst of
        the members', or None when the server does not say. A recipe with
        `latest="stored"` costs two requests: the post, which DFO runs on the
        versions the stored heads of its datasets name and answers with the
        computed frame's manifest, and the file. `dataset.ref` names the frame
        computed from those versions, and `dataset.freshness` is the worst DFO
        states for those datasets.

        A ref of a frame DFO computed reads that frame. With `latest=True` DFO
        computes its recipe again on the newest versions of its datasets, and
        with `latest="stored"` on the versions their stored heads name. A
        recipe or a computed frame takes `latest`, `strict` and `timeout`, and
        refuses `progress`, which DFO does not report while it computes, and the
        options that narrow or render a spec. A fetch that left
        series out for missing data issues one `SeriesLeftOutWarning`.

        A share reads the frame its slot shows now, or with `as_of` the one it
        showed then, in the frame layout, and the Dataset's repr names the
        share, slot, card title and day. It takes `as_of`, `slot`, `strict`,
        `timeout` and `progress`, and refuses the options that narrow or render
        a spec and `latest`; `history(share)` lists what each slot showed.

        `currency` converts a spec's amounts before the build: one Search
        request reads the spec in that currency and price basis, and the Dataset
        holds the converted spec, its sentence and rows whose `currency`,
        `price_basis` and `base_year` columns hold the request. The conversion
        applies to the spec as `window`, `entities` and `facets` narrow it, so
        Search judges the years and places the build reads. `spec.unit_conversion` lists what a spec
        from a search converts to. The server decides, and a refusal raises
        with its code, such as `rate_coverage_gap`. Each warning Search gives
        the conversion, such as `deflator_missing_omitted`, arrives as a
        `SearchWarning`.

        A client built with `data_api="v2"` fetches a dataset id, a `spec_` id
        of either identity version or an `ops_` id, through the `/v2` data
        path: the version request with `Prefer: wait`, the job it hands back
        when the build outlasts the wait, and the version's Parquet file, whose
        `_label` columns name the codes.
        It returns a Dataset of one member in the frame layout, made from the
        version's facts and the Parquet. A fetch that narrows or converts the
        dataset, or states `party_totals`, first edits it as `edit` does, and
        fetches the dataset the edit stored. It refuses `layout="long"`,
        `latest` and `progress`. A `/api/v1` client refuses a dataset id.

        A cancelled or interrupted fetch leaves its build running on the server,
        and the same fetch joins it. Ctrl-C in the synchronous client adds a
        note saying so to the `KeyboardInterrupt`.

        Args:
            target: A `Spec` to build, a dataset id, which a `/v2` client
                fetches, a `DatasetRef` to read back, a `Recipe` from
                `dfo.analysis.recipe` to run, or a `Share` or the URL of its page or embed, such as
                `https://developmentfinance.org/s/k3Qx8vTa`.
            as_of: For a share, a date, a datetime with its time zone, a date
                such as `"2026-10-28"` or an RFC 3339 date-time such as
                `"2026-10-28T10:00:00Z"`: the newest version the slot first
                served on or before it, compared to the millisecond. A date
                reads as the last millisecond of that day in UTC. None reads
                what the slot shows now.
            slot: For a share, the slot to read, numbered from 1 as the share's
                data URLs are. None reads a share of one slot, and a share of
                several refuses it.
            window: Narrow a spec or dataset to `"all"`, `"latest"` or
                `(start_year, end_year)`.
            entities: Rebind the named roles of a spec to dcids, such as
                `{"destination": ["country/NGA"]}`, or to the matches and
                entities `lookup.resolve` returns, such as
                `{"destination": await client.lookup.resolve("Nigeria")}`;
                `spec.roles` lists the keys. None drops a role. The spec's
                other roles keep their binding, and an empty map narrows
                nothing.
            facets: Bind a spec's provenance, measurement method or unit. An
                empty map narrows nothing.
            currency: Convert a spec's amounts to this ISO 4217 currency, such
                as `"EUR"`.
            price_basis: `"current"` (the default with `currency`) converts
                each year at its own rate, and `"constant"` converts at the
                prices of `base_year`.
            base_year: The year of constant prices, which `"constant"` needs
                and `"current"` refuses. `spec.unit_conversion` names Search's
                default as `default_base_year`.
            layout: `long` or `frame`; None builds a spec in `long` and reads a
                ref in the layout it holds.
            party_totals: Keep the rows of parties the code index declares
                totals, such as the DAC total beside its members, on each party
                role the spec leaves open. None, the default, leaves them out of
                a spec, so a sum over the table counts each party once, and
                reads a ref as it was fetched. A role the spec binds keeps what
                it binds. A `/v2` dataset keeps its own choice under None, and
                one that names a recipient and says nothing of the provider, or
                the reverse, can hold the totals. False leaves them out, with
                a row for each party the dataset said nothing of.
            latest: True builds the newest version of each of a ref's specs,
                in the rendering the ref holds, in place of the exact versions
                it names, as `fetch(old.ref, latest=True)`. `"stored"` reads
                the version DFO stores as the newest of each member's spec, in
                the member's rendering, and runs a recipe, or the recipe behind
                a computed frame, on the stored newest versions of the datasets
                it reads. A spec always fetches its newest version and refuses
                it.
            strict: Raise the first dataset warning, or the
                `SeriesLeftOutWarning`, instead of issuing it.
            timeout: The longest the fetch takes, in seconds, downloads
                included. None waits as long as the build takes, which the
                server always ends. Left out, the client's `timeout` applies,
                else None. In the synchronous client, platform name
                resolution can run past this bound; the asynchronous client
                can cancel it.
            progress: Show long-build progress; None shows it unless
                `DFO_PROGRESS=0`.

        Raises:
            InvalidRequestError: The target is none of the above, or is a
                dataset id and the client reads `/api/v1`, and no request is
                sent; a ref is narrowed or given another layout or
                `party_totals`; `latest` is not True, False or `"stored"`, is
                given a spec, or `latest=True` a ref whose members differ in
                rendering;
                a recipe or a computed frame is given `progress`; a share is
                given a narrowing, `party_totals`, `latest` or a layout other
                than `frame`, `slot` is 0, or `as_of` is malformed, all before
                any request; a share of several slots is given no `slot`, or
                one past its last; `as_of` is before the slot first served
                data; `window`, `entities`,
                `facets` or `layout` is malformed; `currency` is not three
                capital letters, `price_basis` or `base_year` comes without
                it, `"constant"` lacks a `base_year` or `"current"` has one,
                or `facets` binds the unit beside it; a ref, share or recipe
                is given a conversion; `entities` holds a match that did not
                resolve, or names a role the spec does not declare; or
                `timeout` is not None or a finite number above 0
                (`invalid_argument`). A type checker rejects an option the
                target does not take, except on a share URL, which it reads as
                it reads a dataset id. Search refused the conversion
                (`rate_coverage_gap`, `recipe_not_declared`), and the error's
                `problem` holds the refusal's `cause`.
            NotFoundError: A share is unknown, its slot is empty, or with
                `as_of` the slot showed no card then (`not_found`).
            VersionUnavailableError: A ref's version can no longer be fetched.
            ContractError: An artifact is not Parquet (`unexpected_response`),
                or lacks a `time_period` or numeric `value` column
                (`contract_violation`); the cache drops it. A
                `latest="stored"` read answered for another spec, or a recipe's
                answer under it carries no manifest of its frame
                (`contract_violation`).
            DfoTimeoutError: `timeout` passed (`deadline_exceeded`). The build
                keeps running on the server, and the same fetch joins it.
            DfoError: The server refused a request.
        """
        return await fetch(
            self._session.transport,
            target,
            as_of=as_of,
            slot=slot,
            window=window,
            entities=entities,
            facets=facets,
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
            layout=layout,
            party_totals=party_totals,
            latest=latest,
            strict=strict,
            timeout=timeout,
            progress=progress,
            cache=self._session.cache,
        )

    async def edit(
        self,
        dataset: Spec | str,
        /,
        *,
        window: Window | None = None,
        entities: Entities | None = None,
        facets: Mapping[str, str | None] | None = None,
        currency: str | None = None,
        price_basis: PriceBasis | None = None,
        base_year: int | None = None,
        party_totals: bool | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> str:
        """Store an edit of a `/v2` dataset and return the edited dataset's id,
        which `fetch` takes. Nothing is built.

        The edit replaces what the call names and keeps the rest of the
        dataset's definition. An edit that changes nothing returns the id of the
        dataset itself.

        Args:
            dataset: A dataset id, such as one of `answer.datasets`, or a
                `Spec` that holds one.
            window: `"all"`, `"latest"` or `(start_year, end_year)`.
            entities: Roles bound to dcids, or to what `lookup.resolve` returns,
                such as `{"recipient": ["country/NGA"]}`. The roles are
                `provider`, `recipient` and `place`; `origin` and `destination`
                name the first two as well. None drops a role, and the edited
                dataset holds a row for each provider or recipient, without
                group totals unless `party_totals` or the dataset keeps them. A
                dataset of one variable holds the totals.
            facets: Facet axes (`provenance`, `measurementMethod`, `unit`) bound
                to a node, or to None for the facets that declare no value.
            currency: Convert amounts to this ISO 4217 currency, such as `"EUR"`.
            price_basis: `"current"`, the default with `currency`, or
                `"constant"`.
            base_year: The year of constant prices.
            party_totals: True keeps the rows of group totals, such as DAC
                countries, on a role the dataset leaves open. False leaves
                them out, with a row for each provider or recipient the dataset
                said nothing of. None keeps the dataset's own choice.
            timeout: The longest the call takes, in seconds.

        Raises:
            InvalidRequestError: The call names no change, an argument is
                malformed, `dataset` is not a dataset id, or the client reads
                `/api/v1` (`invalid_argument`); no request is sent. The server
                refused the edit, such as a dcid no node has, or a conversion it
                has no rates for (`rate_coverage_gap`); the error's `problem`
                holds the `cause`, and its `alternatives` the edits that serve.
            NotFoundError: DFO does not know the dataset.
            DfoError: The server refused a request.
        """
        change = change_of(
            window=window,
            entities=entities,
            facets=facets,
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
            party_totals=party_totals,
        )
        if change is None:
            raise client_error(
                INVALID_ARGUMENT,
                "An edit names what to change: window, entities, facets, currency "
                "or party_totals",
            )
        transport = self._session.transport
        (edited,) = await edited_datasets(
            transport,
            [dataset.spec_id if isinstance(dataset, Spec) else dataset],
            change,
            deadline=transport.deadline(transport.call_timeout(timeout)),
        )
        return edited

    async def keep(self, data: Dataset | DatasetRef, /) -> Card:
        """Keep the exact version in an unpublished source component.

        Raises:
            InvalidRequestError: The client has no `component_api="v2"`, or
                `data` is data DFO computed (`invalid_argument`), and no request
                is sent.
        """
        return await self.cards.keep(data)

    async def cite(self, data: Dataset | DatasetRef, /) -> ComponentCitation:
        """Cite the exact version and return its permanent link and citation.

        Raises:
            InvalidRequestError: The client has no `component_api="v2"`, or
                `data` is data DFO computed (`invalid_argument`), and no request
                is sent.
        """
        return await self.cards.cite(data)

    async def pin(self, data: Dataset, /) -> Dataset:
        """Keep `data`'s exact versions fetchable by its ref with no time limit,
        and return the same Dataset, now pinned.

        Pinning cannot be undone, and each new pin counts against a daily
        allowance per network address. `data.save(path)` keeps the rows on your
        disk instead.

        Raises:
            InvalidRequestError: `data` is not a Dataset, names no version, or
                holds a frame DFO computed, which the pin route does not take
                (`invalid_argument`); no request is sent.
            QuotaExceededError: The daily pin allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        return await pin_versions(self._session.transport, data)

    async def file_url(
        self, member: Member | RefMember | DerivedMember | DerivedRefMember, /
    ) -> str:
        """The URL of a pinned member's file, a link a pipeline can commit and
        read with any HTTP client, with no key.

        The URL names the file selector for the member's exact version under
        the client's base URL, with the query of the rendering the member was
        built in, so it serves the same table. It reads the version's manifest
        once to check the version is pinned.

        With `component_api="v2"` the URL is the version's file under `/v2`, in
        the member's format. A Parquet member in the frame layout links the
        Parquet file a fetch reads. The call reads the version once and keeps nothing.
        The link works for as long as DFO holds the version, and answers 410
        once the version expires. `client.pin(data)` or `client.cite(data)`
        makes the version permanent, and the link with it.

        Args:
            member: One of `data.members` or `data.ref.members`.

        Raises:
            VersionNotPinnedError: The version is not pinned
                (`version_not_pinned`), and `held_until` says when DFO stops
                guaranteeing it. Run `client.pin(data)` first. Not raised with
                `component_api="v2"`.
            VersionUnavailableError: With `component_api="v2"`, the version
                expired or was withdrawn.
            InvalidRequestError: `member` is not a Member or RefMember, or names
                a frame DFO computed (`invalid_argument`), and no request is
                sent.
            NotFoundError: DFO never stored the version, or, with
                `component_api="v2"`, the version has no file in the member's
                format.
        """
        return await pinned_file_url(self._session.transport, member)

    async def share(
        self,
        cards: Card | Sequence[Card],
        /,
        *,
        latest: bool,
        replace: ShareTarget | None = None,
        write_token: str | None = None,
    ) -> Share:
        """Publish cards as a link, or give a live share new cards under the
        same URLs.

        Each card sits in a numbered slot. A share pins the versions its cards
        draw, and each new share counts against a daily allowance per network
        address. The `Share` carries the write token that changes or removes it,
        and prints without it. DFO returns the token only here and the client
        saves it nowhere else, so keep `share.write_token` with the share's URL
        and pass both to `unshare` or `snapshot` later. The client mints that
        token, so a create retried after a lost reply answers the first share
        and spends no allowance. With `component_api="v2"` the account key
        authorises a change, no token is made or taken, and the client's own
        retries of a lost reply leave one page. Each call without `replace`
        makes a new page, whether or not its cards were shared before.

        Args:
            cards: A card from `cards`, or a list of them in slot order.
            latest: True for a live share, which follows new data and takes new
                cards; False for a snapshot, which keeps today's versions for
                good. It has no default, since the two answer different
                questions under a public URL.
            replace: A live share, or its URL, to give these cards. Every slot
                keeps its embed and data URLs, and slots past the last card
                stay empty.
            write_token: The share's write token, for a `replace` given as a URL;
                a `Share` carries its own.

        Raises:
            InvalidRequestError: `cards` is not a Card or a non-empty list of
                them, `latest` is not a bool, `replace` is given with
                `latest=False`, or `replace` is not a Share or a share URL
                (`invalid_argument`), and no request is sent; DFO refused a
                replace without a token (`write_token_required`) or of a
                snapshot (`share_not_replaceable`). With `component_api="v2"`,
                a `write_token` is given or a card is unpublished
                (`invalid_argument`).
            PermissionDeniedError: The token is not the share's
                (`write_token_invalid`).
            QuotaExceededError: The daily share allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        return await publish(
            self._session.transport,
            cards,
            latest=latest,
            replace=replace,
            write_token=write_token,
        )

    async def snapshot(
        self, share: ShareTarget, /, *, write_token: str | None = None
    ) -> Share:
        """Fix a live share as a snapshot under the same URLs, each slot keeping
        the version it shows now. A snapshot stays fixed for good.

        Args:
            share: The share, or its URL.
            write_token: The share's write token, for a share given as a URL.

        Raises:
            InvalidRequestError: `share` is not a Share or a share URL
                (`invalid_argument`), and no request is sent; or no token was
                given (`write_token_required`).
            PermissionDeniedError: The token is not the share's
                (`write_token_invalid`).
        """
        return await fix_share(self._session.transport, share, write_token=write_token)

    async def unshare(
        self, share: ShareTarget, /, *, write_token: str | None = None
    ) -> None:
        """Take a share's link down. Taking it down again with its token
        succeeds, so a retry after a lost reply is safe.

        With `component_api="v2"`, a live page shows published copies of its
        cards, and a snapshot holds a copy of each card you do not own. A `Share` that `share` or `snapshot` returned names them, and they
        are withdrawn with the page. A copy you placed on another page is
        withdrawn there too, and a withdrawal is permanent. A URL names the page
        alone, so its copies stay published.

        Args:
            share: The share, or its URL.
            write_token: The share's write token, `share.write_token` of the
                `Share` that `share` returned, for a share given as a URL.

        Raises:
            InvalidRequestError: `share` is not a Share or a share URL
                (`invalid_argument`), and no request is sent; or no token was
                given (`write_token_required`), and the message says to pass
                `write_token=`.
            PermissionDeniedError: The token is not the share's
                (`write_token_invalid`).
            NotFoundError: No share has that id (`not_found`).
        """
        await take_down(self._session.transport, share, write_token=write_token)

    async def history(self, share: ShareTarget, /) -> tuple[Served, ...]:
        """What each card of a share served, newest first, with whether each
        frame can still be fetched. `fetch(share, slot=n, as_of=day)` reads one.
        An entry with `card_id` None marks a replace that left the slot without
        a card.

        Args:
            share: The share, or its URL.

        Raises:
            InvalidRequestError: `share` is not a Share or a share URL
                (`invalid_argument`), and no request is sent.
            NotFoundError: No share has that id, or it was taken down
                (`not_found`).
        """
        transport = self._session.transport
        return await share_history(
            transport, share, deadline=transport.deadline(transport.timeout)
        )

    async def shown_frame(
        self,
        share: ShareTarget,
        /,
        *,
        slot: int | None = None,
        as_of: Moment | None = None,
    ) -> ShownFrame:
        """The exact version a page slot draws now or drew at the specified time."""
        transport = self._session.transport
        return await read_shown_frame(
            transport,
            share,
            slot=slot,
            as_of=as_of,
            deadline=transport.deadline(transport.timeout),
        )

    async def stored_versions(
        self,
        targets: Sequence[StoredTarget],
        /,
        *,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> StoredVersions:
        """Ask DFO which version of each dataset it holds now, to learn whether
        it holds newer data than a build recorded.

        Save the result's `to_json()` with what you built. Later, check the
        same targets again and re-read only the specs
        `check.changed_since(StoredVersions.from_json(saved))` names. The
        check is read-only: it builds nothing, and DFO does not look for newer
        source data because of it.

        The check reads the API that `data_api` selects. With `v2` it reads the
        latest version of each dataset (`GET /v2/datasets/{id}`), one request a
        dataset, and follows an old id to its `/v2` dataset. `AsyncClient` sends
        at most 8 at once, and `Client` one after another. With `v1` one request
        (`GET /datasets/heads`) answers which version a `latest="stored"` read
        of each spec would serve. Edge caches may answer a repeated check for
        up to one minute on `v2` and five on `v1`. A check of one API does not
        compare with a check of the other, and `changed_since` refuses it.

        Args:
            targets: The Specs, DatasetRefs, Datasets and Recipes to check. A
                Spec names its own id; a ref, or a Dataset by its ref, each
                member's; a recipe each root's. With `v1`, a derived member
                names its roots. Each id is asked once, at most 64.
            timeout: The longest the whole call takes, every request and retry
                included, in seconds.
                None waits without a bound. Left out, the client's `timeout`
                applies, else each attempt's alone.

        Raises:
            InvalidRequestError: `targets` is not a list of Specs, DatasetRefs,
                Datasets and Recipes, names no spec or more than 64, or a
                recipe root reads, with `v1`, a frame DFO computed, which holds
                no stored head there (`invalid_argument`); a Dataset names no
                version, as a website bundle opened from a folder does not
                (`ref_unavailable`). No request is sent.
            NotFoundError: With `v2`, DFO does not know a dataset. The message
                names it. With `v1` such a spec's version is None.
            DfoError: A dataset could not be read. One failure fails the check.
            ContractError: An answer leaves out a spec, names one the request
                did not, or holds a version this client cannot read
                (`contract_violation`).
        """
        transport = self._session.transport
        if transport.v2_base_url is not None:
            asked = spec_ids(targets, data_api="v2")
            deadline = transport.deadline(transport.call_timeout(timeout))
            latest = await latest_versions(transport, asked, deadline=deadline)
            return StoredVersions(latest, "v2")
        asked = spec_ids(targets)
        response = await transport.request(
            "GET",
            HEADS_PATH,
            params={"spec_id": asked},
            deadline=transport.deadline(transport.call_timeout(timeout)),
        )
        body = response_json(response)
        return read_heads(body, asked, trace_id_of(response, body))

    async def request(
        self,
        method: str,
        path: str,
        /,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> RawResponse:
        """Send a request to a route the client does not wrap.

        The request carries the client's key and headers and retries as every
        call does. A redirect comes back as the response.

        Args:
            method: The HTTP method.
            path: A path under the base URL, such as `/datasets/capabilities`.
            params: Query parameters.
            json: The JSON body.

        Raises:
            DfoError: The class the refusal maps to.
            InvalidRequestError: `path` does not start with `/`, starts with
                `//`, or holds a `.` or `..` segment or a control character;
                `method` is not one the API serves, or `json` is not JSON or
                goes with a GET or HEAD (`invalid_argument`); or the server
                refused the method (`method_not_allowed`), which on a route the
                client wraps is a `ContractError`.
            ServerError: The decoded body passed 16 MiB (`response_too_large`).
        """
        if not path.startswith("/") or path.startswith("//"):
            raise client_error(
                INVALID_ARGUMENT,
                f"request takes a path under the base URL, such as "
                f"'/datasets/capabilities', not {path!r}",
            )
        transport = self._session.transport
        try:
            response = await transport.request(
                method, transport.raw_url(path), params=params, json=json
            )
        except DfoError as error:
            if (refusal := caller_refusal(error)) is error:
                raise
            raise refusal from error
        return RawResponse(
            status_code=response.status_code,
            headers=dict(response.headers),
            content=response.content,
        )

    async def aclose(self) -> None:
        """Close the client's connections, when this client opened them.

        A call through a closed client, or through a copy of it, raises
        `InvalidRequestError` (`invalid_argument`).
        """
        await self._session.transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
