"""The client: one connection to the DFO API and its key.

A client asks Search what a question means (`search`), fetches datasets (`fetch`),
edits a dataset's definition (`edit`), makes versions permanent (`pin`) and links
to their files (`file_url`), stores cards DFO draws (`cards`), publishes them as
links (`share`, `snapshot`, `unshare`, `history`), checks which versions DFO holds
now (`stored_versions`), and looks up names, StatVars and codes (`lookup`).
`request` reaches any route the client does not wrap. The client owns its
connection pool: `with_options` returns a copy that shares the pool, and only the
client that built the pool closes it.
"""

from collections.abc import Mapping, Sequence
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
    VersionRefMember,
)
from dfo._core.refusals import caller_refusal
from dfo._core.timeouts import (
    CLIENT_TIMEOUT,
    FROM_ENVIRONMENT,
    CallTimeout,
    ClientTimeoutArgument,
    MaxRetriesArgument,
)
from dfo._core.types import PriceBasis, Spec, Window
from dfo._datasets.analysis import Recipe
from dfo._datasets.build import Entities
from dfo._datasets.cards import AsyncCards
from dfo._datasets.components import (
    history_v2,
    share_v2,
    shown_frame_v2,
    snapshot_v2,
    withdraw_v2,
)
from dfo._datasets.dataset import Dataset
from dfo._datasets.edits import change_of, edited_datasets
from dfo._datasets.pin import file_url as pinned_file_url
from dfo._datasets.pin import pin as pin_versions
from dfo._datasets.progress import ProgressHandler
from dfo._datasets.publication import (
    Card,
    ComponentCitation,
    Moment,
    Served,
    Share,
    ShareTarget,
    ShownFrame,
)
from dfo._datasets.resolve import fetch
from dfo._datasets.stored_versions import StoredTarget, StoredVersions, spec_ids
from dfo._datasets.v2 import latest_versions
from dfo._http.hooks import AsyncHeaderProvider
from dfo._http.transport import AsyncTransport, Session
from dfo._search.answer import AsyncAnswer
from dfo._search.lookups import AsyncLookup
from dfo._search.search import search


class AsyncClient:
    """A connection to the DFO API, with its key, used as a context manager.

    Attributes:
        lookup: Names to ids, a graph node and its members, a code's registry
            entry, and the StatVars Search serves.
        cards: Cards DFO stores and draws from a Dataset: line, bar, table,
            stat and source.
    """

    lookup: AsyncLookup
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
        headers: Mapping[str, str] | None = None,
        header_provider: AsyncHeaderProvider | None = None,
        cache: bool = True,
    ) -> None:
        """Build the client and resolve its key.

        Args:
            api_key: The key: a string, an `ApiKey`, or a callable returning one;
                False for anonymous use; None to look one up in `DFO_API_KEY`,
                the credentials file, then a Colab secret.
            base_url: The URL `/v2` paths resolve under, such as
                `https://developmentfinance.org/v2`. A URL with no path gets
                `/v2`. None reads `DFO_BASE_URL`, and with that unset or empty
                takes the public API. The repr names `DFO_BASE_URL` when the URL
                came from it.
            timeout: The longest each call takes, in seconds, retries, waits
                and downloads included, unless the call passes its own
                `timeout`. Left out, a non-empty `DFO_TIMEOUT` sets it. None,
                or the argument left out with `DFO_TIMEOUT` unset, leaves each
                call its own: `search` waits 60 seconds, and `fetch` as long
                as the server takes. In the synchronous
                client, platform name resolution can run past this bound; the
                asynchronous client can cancel it.
            attempt_timeout: The longest one request attempt waits, in
                seconds. A search attempt and a download read until their
                call's timeout instead, and a request that waits on a build
                for up to 60 seconds more.
            max_retries: Further attempts after a failure that can clear.
                Left out, a non-empty `DFO_MAX_RETRIES` sets it, else 2.
            headers: Headers sent with every API request.
            header_provider: Called before every API request for more headers,
                such as an identity token.
            cache: Keep a copy on disk of each version fetched, so a fetch of its
                ref downloads nothing and works offline. `DFO_CACHE_DIR` names the
                directory, else the platform's cache directory. False reads and
                writes none.

        Raises:
            InvalidRequestError: The base URL, passed or read from
                `DFO_BASE_URL`, is invalid (`base_url_invalid`), a
                header's name is not an HTTP token or names `X-DFO-Client`, or
                its value not a string of visible ASCII, spaces and tabs
                (`header_invalid`), the key would travel over plain http to a
                host that is not loopback (`insecure_transport`), `timeout` is
                not None or a finite number above 0, `attempt_timeout` not a
                finite number above 0, the retry count not an integer from 0 to
                10, `cache` not a bool, or `DFO_TIMEOUT` or `DFO_MAX_RETRIES`, read for an argument
                left out, not seconds above 0 such as `300` or `2.5` or a count
                from 0 to 10 in digits (`invalid_argument`).
            AuthenticationError: The key lookup failed.
        """
        transport = AsyncTransport(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            attempt_timeout=attempt_timeout,
            max_retries=max_retries,
            headers=headers,
            header_provider=header_provider,
            caller=self._caller,
            cache=cache,
        )
        self._attach(Session(transport))

    @classmethod
    def _over(cls, session: Session, /) -> Self:
        """A client over an existing transport, for tests."""
        client = cls.__new__(cls)
        client._attach(session)
        return client

    def _attach(self, session: Session) -> None:
        self._session = session
        self.lookup = AsyncLookup(session.transport)
        self.cards = AsyncCards(session.transport)

    def _current(self) -> Session:
        return self._session

    @property
    def base_url(self) -> str:
        """The URL `/v2` paths resolve under, without a trailing slash."""
        return self._session.transport.base_url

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
        """A copy with other limits, sharing this client's connections.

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
        return type(self)._over(Session(transport))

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
                `{"destination": ["country/KEN"]}`. `origin` reads as the giving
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
        layout: Literal["frame"] | None = None,
        party_totals: bool | None = None,
        latest: Literal[False, "stored"] = False,
        strict: bool = False,
        on_progress: ProgressHandler | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset: ...

    @overload
    async def fetch(
        self,
        target: DatasetRef,
        /,
        *,
        latest: bool | Literal["stored"] = False,
        strict: bool = False,
        on_progress: ProgressHandler | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset: ...

    @overload
    async def fetch(
        self,
        target: Recipe,
        /,
        *,
        latest: Literal[False, "stored"] = False,
        strict: bool = False,
        on_progress: ProgressHandler | None = None,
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
        on_progress: ProgressHandler | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset: ...

    # A dataset id.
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
        latest: Literal[False, "stored"] = False,
        strict: bool = False,
        on_progress: ProgressHandler | None = None,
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
        on_progress: ProgressHandler | None = None,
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
        layout: Literal["frame"] | None = None,
        party_totals: bool | None = None,
        latest: bool | Literal["stored"] = False,
        strict: bool = False,
        on_progress: ProgressHandler | None = None,
        timeout: CallTimeout = CLIENT_TIMEOUT,
    ) -> Dataset:
        """Fetch a dataset's latest version, the exact versions a ref names, or with
        `latest=True` the latest versions of a ref's datasets, the result of a
        `dfo.analysis` recipe, or the exact version a share's slot shows. The
        Dataset is in the frame layout, whose `_label` columns name the codes.

        A fetch asks for the version, waits for the job DFO hands back when the
        build outlasts the request, and reads the version's Parquet file. A fetch
        that narrows or converts a dataset, or states `party_totals`, first edits
        it as `edit` does, and fetches the dataset the edit stored.

        A recipe is stored as a dataset, whose latest version the fetch reads. It
        takes `latest="stored"`, `strict`, `on_progress` and `timeout`. The result has
        an id and versions as any dataset has, so `fetch(result.ref)` reads the same
        rows again and `fetch(result.ref, latest=True)` the result on newer data.

        A share reads the version its slot shows now, or with `as_of` the one it
        showed then, and the Dataset's repr names the share, slot, card title and
        day. It takes `as_of`, `slot`, `strict`, `on_progress` and `timeout`, and
        refuses the options that narrow a dataset and `latest`; `history(share)`
        lists what each slot showed.

        A cancelled or interrupted fetch leaves its build running on the server,
        and the same fetch joins it.

        Args:
            target: A dataset id, a `spec_` id of either identity version or an
                `ops_` id; a `Spec` that holds one; a `DatasetRef` to read back;
                a `Recipe`, as the functions of `dfo.analysis` return;
                or a `Share` or the URL of its page or embed, such as
                `https://developmentfinance.org/s/k3Qx8vTa`.
            as_of: For a share, a date, a datetime with its time zone, a date
                such as `"2026-10-28"` or an RFC 3339 date-time such as
                `"2026-10-28T10:00:00Z"`: the newest version the slot first
                served on or before it. A date reads as the end of that day in
                UTC. None reads what the slot shows now.
            slot: For a share, the slot to read, numbered from 1 as the share's
                data URLs are. None reads a share of one slot, and a share of
                several refuses it.
            window: Narrow a dataset to `"all"`, `"latest"` or
                `(start_year, end_year)`.
            entities: Rebind the named roles of a dataset to dcids, such as
                `{"recipient": ["country/NGA"]}`. None drops a role. The
                dataset's other roles keep their binding, and an empty map
                narrows nothing.
            facets: Bind a dataset's provenance, measurement method or unit. An
                empty map narrows nothing.
            currency: Convert amounts to this ISO 4217 currency, such as
                `"EUR"`.
            price_basis: `"current"` (the default with `currency`) converts
                each year at its own rate, and `"constant"` converts at the
                prices of `base_year`.
            base_year: The year of constant prices, which `"constant"` needs
                and `"current"` refuses.
            layout: `"frame"`, the one layout a fetch returns.
            party_totals: Whether to keep the rows of parties the code index
                declares totals, such as the DAC total beside its members, on
                each party role the dataset leaves open. None, the default,
                keeps the dataset's own choice; a dataset that names a recipient
                and says nothing of the provider, or the reverse, can hold the
                totals. False leaves them out, with a row for each party the
                dataset said nothing of, so a sum over the table counts each
                party once.
            latest: True reads the latest version of each of a ref's datasets
                in place of the exact versions it names. A dataset id always
                reads its latest version and refuses it. `"stored"` reads the
                version DFO stores as the latest of a dataset id, a ref's datasets
                or a recipe, without waiting for newer data, and `data.stale` says
                whether a check for some is due. It builds only where DFO stores
                no version.
            strict: Raise the first dataset warning instead of issuing it.
            on_progress: Called with a `BuildProgress` every few seconds while DFO
                builds the version.
            timeout: The longest the fetch takes, in seconds, downloads
                included. None waits as long as the build takes, which the
                server always ends. Left out, the client's `timeout` applies,
                else None. In the synchronous client, platform name
                resolution can run past this bound; the asynchronous client
                can cancel it.

        Raises:
            InvalidRequestError: The target is none of the above; an option is given
                that the target does not take; `window`, `entities` or `facets`
                is malformed; `currency` is not three capital letters,
                `price_basis` or `base_year` comes without it, `"constant"` lacks
                a `base_year` or `"current"` has one, or `facets` binds the unit
                beside it; a share is given `slot` 0 or a malformed `as_of`; or
                `timeout` is not None or a finite number above 0
                (`invalid_argument`). No request is sent. Also, a share of several
                slots is given no `slot`, or one past its last, or `as_of` is
                before the slot first served data (`invalid_argument`); or DFO
                refused the edit, such as a conversion it has no rates for
                (`rate_coverage_gap`), or a step of the recipe
                (`derive_step_invalid`), and the error's `problem` holds the
                refusal's `cause`.
            NotFoundError: DFO does not know the dataset or the share.
            VersionUnavailableError: A ref's version can no longer be fetched.
            ContractError: A file is not Parquet (`unexpected_response`), or
                lacks a `time_period` or numeric `value` column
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
            on_progress=on_progress,
            timeout=timeout,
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
        """Store an edit of a dataset and return the edited dataset's id,
        which `fetch` takes. Nothing is built.

        The edit replaces what the call names and keeps the rest of the
        dataset's definition. An edit that changes nothing returns the id of the
        dataset itself.

        Args:
            dataset: A dataset id, such as one of `answer.datasets`, or a
                `Spec` that holds one.
            window: `"all"`, `"latest"` or `(start_year, end_year)`.
            entities: Roles bound to dcids, such as
                `{"recipient": ["country/NGA"]}`. The roles are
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
                malformed, or `dataset` is not a dataset id
                (`invalid_argument`); no request is sent. The server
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
            InvalidRequestError: `data` is data an earlier release computed
                (`invalid_argument`), and no request is sent.
        """
        return await self.cards.keep(data)

    async def cite(self, data: Dataset | DatasetRef, /) -> ComponentCitation:
        """Cite the exact version and return its permanent link and citation.

        Raises:
            InvalidRequestError: `data` is data an earlier release computed
                (`invalid_argument`), and no request is sent.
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
                holds a frame an earlier release computed
                (`invalid_argument`); no request is sent.
            QuotaExceededError: The daily pin allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        return await pin_versions(self._session.transport, data)

    async def file_url(
        self,
        member: Member
        | VersionRefMember
        | RefMember
        | DerivedMember
        | DerivedRefMember,
        /,
    ) -> str:
        """The URL of a member's file, a link a pipeline can commit and read with
        any HTTP client, with no key.

        The URL is the version's file under the client's base URL, in the member's
        format. A Parquet member in the frame layout links the Parquet file a
        fetch reads. The call reads the version once and keeps nothing.
        The link works for as long as DFO holds the version, and answers 410
        once the version expires. `client.pin(data)` or `client.cite(data)`
        makes the version permanent, and the link with it.

        Args:
            member: One of `data.members` or `data.ref.members`.

        Raises:
            VersionUnavailableError: The version expired or was withdrawn.
            InvalidRequestError: `member` is not a member of a Dataset or a ref,
                or names a frame an earlier release computed
                (`invalid_argument`), and no request is sent.
            NotFoundError: DFO never stored the version, or the version has no
                file in the member's format.
        """
        return await pinned_file_url(self._session.transport, member)

    async def share(
        self,
        cards: Card | Sequence[Card],
        /,
        *,
        latest: bool,
        replace: ShareTarget | None = None,
    ) -> Share:
        """Publish cards as a link, or give a live share new cards under the
        same URLs.

        Each card sits in a numbered slot. A live page shows published copies of
        its cards, and the `Share` names them, so keep it to withdraw them with
        `unshare`. The client's account key authorises a later change, and the
        client's own retries of a lost reply leave one page. Each call without
        `replace` makes a new page, whether or not its cards were shared before.

        Args:
            cards: A card from `cards`, or a list of 1 to 24 in slot order.
            latest: True for a live share, which follows new data and takes new
                cards; False for a snapshot, which keeps today's versions for
                good. It has no default, since the two answer different
                questions under a public URL.
            replace: A live share, or its URL, to give these cards. Every slot
                keeps its embed and data URLs.

        Raises:
            InvalidRequestError: `cards` is not a Card or a list of 1 to 24 of
                them, `latest` is not a bool, `replace` is given with
                `latest=False`, `replace` is not a Share or a share URL, or a
                card is unpublished or has a newer revision
                (`invalid_argument`); or `replace` names a snapshot
                (`share_not_replaceable`).
            PermissionDeniedError: The key does not own the share.
            QuotaExceededError: The daily allowance is spent
                (`allowance_exhausted`); `retry_after` says when it resets.
        """
        transport = self._session.transport
        return await share_v2(
            transport,
            cards,
            latest=latest,
            replace=replace,
            deadline=transport.deadline(transport.timeout),
        )

    async def snapshot(self, share: ShareTarget, /) -> Share:
        """Fix a live share as a snapshot under the same URLs, each slot keeping
        the version it shows now. A snapshot stays fixed for good.

        Args:
            share: The share, or its URL.

        Raises:
            InvalidRequestError: `share` is not a Share or a share URL
                (`invalid_argument`), and no request is sent.
            PermissionDeniedError: The key does not own the share.
        """
        transport = self._session.transport
        return await snapshot_v2(
            transport, share, deadline=transport.deadline(transport.timeout)
        )

    async def unshare(
        self, share: ShareTarget, /, *, write_token: str | None = None
    ) -> None:
        """Take a share's link down. Taking it down again succeeds, so a retry
        after a lost reply is safe.

        A live page shows published copies of its cards, and a snapshot holds a
        copy of each card you do not own. A `Share` that `share` or `snapshot`
        returned names them, and they are withdrawn with the page. A copy you placed on
        another page is withdrawn there too, and a withdrawal is permanent. A URL names
        the page alone, so its copies stay published.

        Args:
            share: The share, or its URL.
            write_token: The `shw_` token that release 0.11 or earlier returned
                for the share. It stands in for the key, and takes down a share
                that no account owns.

        Raises:
            InvalidRequestError: `share` is not a Share or a share URL
                (`invalid_argument`), and no request is sent.
            PermissionDeniedError: The key does not own the share, or the token
                is not the share's.
            NotFoundError: No share has that id (`not_found`).
        """
        transport = self._session.transport
        await withdraw_v2(
            transport,
            share,
            write_token=write_token,
            deadline=transport.deadline(transport.timeout),
        )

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
        return await history_v2(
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
        return await shown_frame_v2(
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

        The check reads the latest version of each dataset
        (`GET /v2/datasets/{id}`), one request a dataset, and follows an old id to
        the dataset it moved to. `AsyncClient` sends at most 8 at once, and
        `Client` one after another. Edge caches may answer a repeated check for
        up to one minute.

        Args:
            targets: The Specs, DatasetRefs and Datasets to check. A Spec names
                its own id; a ref, or a Dataset by its ref, each member's. Each
                id is asked once, at most 64.
            timeout: The longest the whole call takes, every request and retry
                included, in seconds.
                None waits without a bound. Left out, the client's `timeout`
                applies, else each attempt's alone.

        Raises:
            InvalidRequestError: `targets` is not a list of Specs, DatasetRefs
                and Datasets, or names no spec or more than 64
                (`invalid_argument`); a Dataset names no version, as a website
                bundle opened from a folder does not (`ref_unavailable`). No
                request is sent.
            NotFoundError: DFO does not know a dataset. The message names it.
            DfoError: A dataset could not be read. One failure fails the check.
            ContractError: An answer holds a version this client cannot read
                (`contract_violation`).
        """
        transport = self._session.transport
        asked = spec_ids(targets)
        deadline = transport.deadline(transport.call_timeout(timeout))
        return StoredVersions(
            await latest_versions(transport, asked, deadline=deadline)
        )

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
            path: A path under the base URL, such as `/graph/node`.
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
                f"'/graph/node', not {path!r}",
            )
        transport = self._session.transport
        try:
            response = await transport.request(method, path, params=params, json=json)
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
