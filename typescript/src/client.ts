/** The client: one connection to the DFO API, with its key, and every call made through it. */

import type { ShownFrame } from "./datasets/publication.ts";
import type { ComponentCitation } from "./datasets/components.ts";
import { registerClient } from "./search/answer.ts";
import type { Answer, AnswerContext, SearchOptions } from "./search/answer.ts";
import type { Dataset, DerivedMember, Member } from "./datasets/dataset.ts";
import { clientError, DfoError, InvalidRequestError, messageOf, optionsOf } from "./core/errors.ts";
import { present } from "./core/json.ts";
import { trimTrailingSlashes } from "./core/text.ts";
import { checkOptions, declareOptions } from "./core/options.ts";
import { Analysis } from "./datasets/analysis.ts";
import { Cards } from "./datasets/cards.ts";
import type { Card, Served, Share, ShareUrl } from "./datasets/publication.ts";
import { history, share, SHOWN_FRAME, shownFrame, snapshot, unshare } from "./datasets/shares.ts";
import type { ShareOptions, ShownFrameOptions, WriteTokenOptions } from "./datasets/shares.ts";
import { fileUrl, pin } from "./datasets/pin.ts";
import type { Recipe } from "./datasets/recipe.ts";
import { fetchDataset } from "./datasets/resolve.ts";
import { checkedSpec } from "./datasets/fetch.ts";
import { changeOf, EDIT_OPTIONS, editedDatasets } from "./datasets/edits.ts";
import type { EditOptions } from "./datasets/edits.ts";
import { waitFor } from "./datasets/operation.ts";
import { storedVersions } from "./datasets/stored-versions.ts";
import type {
  StoredTarget,
  StoredVersions,
  StoredVersionsOptions,
} from "./datasets/stored-versions.ts";
import type {
  CallOptions,
  DatasetIdFetchOptions,
  FetchOptions,
  RecipeFetchOptions,
  RefFetchOptions,
  ShareFetchOptions,
  SpecFetchOptions,
} from "./datasets/fetch.ts";
import type { ApiKeyOption } from "./config/keys.ts";
import { Lookup } from "./search/lookups.ts";
import { withEntityDcids } from "./search/lookup-results.ts";
import type { LookupOptions } from "./search/lookups.ts";
import type { DatasetRef, DerivedRefMember, RefMember, Spec } from "./core/ref.ts";
import { search } from "./search/search.ts";
import type { CodeSearchOptions } from "./search/structured.ts";
import { Transport } from "./http/transport.ts";
import type { HeaderProvider, RawResponse } from "./http/transport.ts";
import type { WarningHandler } from "./core/warnings.ts";

export type ClientOptions = {
  /** The API's base URL; a relative one, such as `/v2`, resolves against the page. Without
   *  one the client reads `DFO_BASE_URL` where the platform has a process environment, then uses
   *  the public API, `https://developmentfinance.org/v2`. `String(client)` shows a base URL
   *  other than the public API's, and names `DFO_BASE_URL` when it came from there. */
  baseUrl?: string;
  /** The key: a string, an `ApiKey`, or a function returning one; `false` for anonymous use.
   *  Without one the client reads `DFO_API_KEY`, then the credentials file. */
  apiKey?: ApiKeyOption;
  /** The platform's `fetch`, or one that stands in for it. */
  fetch?: typeof globalThis.fetch;
  /** The longest a whole call takes, in milliseconds, with retries, waits for a build and
   *  downloads counted. A number above 0, or `Infinity` for no bound. A call's own `timeout`
   *  replaces it. Unset, the client reads `DFO_TIMEOUT`, in seconds, where the platform has a
   *  process environment. `null`, or unset with `DFO_TIMEOUT` unset, leaves each call its own
   *  default: `fetch` waits as long as its build takes, `search` and `answer.choose` stop after
   *  60 s, and every other call has no bound beyond its attempts. Past it the call raises
   *  `DfoTimeoutError` (`deadline_exceeded`). */
  timeout?: number | null;
  /** The longest one request attempt waits, in milliseconds, as a finite number above 0. The
   *  default is 30 seconds. A failed attempt is retried as `maxRetries` allows. A build's POST
   *  reads for up to 150 s whatever this says, a Search request reads until the call's
   *  `timeout`, and a download fails after 30 s with no byte. */
  attemptTimeout?: number;
  /** Further attempts after a failure the server says can clear, an integer from 0 to 10. Unset,
   *  the client reads `DFO_MAX_RETRIES` where the platform has a process environment, else 2. */
  maxRetries?: number;
  /** Headers sent with every request to the API, never to a signed storage URL. A `User-Agent` here
   *  replaces the client's own. While the client has a key, `Authorization` carries it and
   *  replaces one from here or from `headerProvider`. With `apiKey: false` the `Authorization`
   *  given here is sent. `X-DFO-Client`, which the client sets to name itself and its runtime,
   *  raises `InvalidRequestError` (`header_invalid`) here or from `headerProvider`. */
  headers?: Record<string, string>;
  /** Called before every request to the API for more headers, such as an identity token. Its
   *  headers replace those of `headers`, and the key's `Authorization` replaces any it returns. An
   *  error it raises reaches the caller as `InvalidRequestError` (`header_invalid`), with that
   *  error as the `cause`. */
  headerProvider?: HeaderProvider;
  /** Receives each warning; `process.emitWarning`, else `console.warn`, by default. */
  onWarning?: WarningHandler;
  /** Sends a secret key from a browser page or worker, where every visitor can read it. */
  dangerouslyAllowBrowser?: boolean;
  /** The dataset API. Unset, reads `DFO_DATA_API`, then uses v2 unless a legacy base path is configured. */
  dataApi?: "v1" | "v2";
  /** The v2 root, on the same origin as `baseUrl`. Unset, reads `DFO_V2_BASE_URL`,
   *  then uses the base URL's origin followed by `/v2`. */
  v2BaseUrl?: string;
  /** `"v2"` sends Search requests to `/v2/search/resolve` and requires `dataApi: "v2"`.
   *  Unset, reads `DFO_SEARCH_API`, then follows the client's API version. */
  searchApi?: "v1" | "v2";
  /** Selects the component API. Unset, reads `DFO_COMPONENT_API`, then follows the client's API version. */
  componentApi?: "v1" | "v2";
  /** Selects the graph API. Unset, reads `DFO_GRAPH_API`, then follows the client's API version. */
  graphApi?: "v1" | "v2";
};

export type RawRequestOptions = LookupOptions & {
  /** Query parameters; an undefined value is left out. */
  readonly params?: Readonly<Record<string, string | number | boolean | undefined>>;
  /** The JSON body. */
  readonly json?: unknown;
};

const CLIENT_OPTIONS = declareOptions<ClientOptions>("new Client", {
  baseUrl: true,
  apiKey: true,
  fetch: true,
  timeout: true,
  attemptTimeout: true,
  maxRetries: true,
  headers: true,
  headerProvider: true,
  onWarning: true,
  dangerouslyAllowBrowser: true,
  dataApi: true,
  v2BaseUrl: true,
  searchApi: true,
  componentApi: true,
  graphApi: true,
});

const LIMITS = declareOptions<Parameters<Client["withOptions"]>[0]>("client.withOptions", {
  timeout: true,
  attemptTimeout: true,
  maxRetries: true,
});

const STORED_VERSIONS_OPTIONS = declareOptions<StoredVersionsOptions>("client.storedVersions", {
  signal: true,
  timeout: true,
});

const REQUEST_OPTIONS = declareOptions<RawRequestOptions>("client.request", {
  signal: true,
  timeout: true,
  params: true,
  json: true,
});

/** The transport `clientOver` hands the next constructor call. */
let adopting: Transport | undefined;

/**
 * A connection to the DFO API with its key. Every call goes through one transport, which
 * `withOptions` copies share.
 */
export class Client {
  /** Names to graph nodes, a node by its dcid, a code's registry entry, and what Search holds
   *  data on. */
  readonly lookup: Lookup;
  /** DFO's operations, each run at once on DFO: `filter`, `aggregate`, `growth`, `rank`,
   *  `quotientOf`, `shareOf`, `join`, `sumOf` and `compare`. */
  readonly analysis: Analysis;
  /** Charts, tables, headline numbers and source notes DFO stores and draws: `line`, `bar`,
   *  `table`, `stat` and `source`, each from one Dataset or ref. */
  readonly cards: Cards;
  readonly #transport: Transport;
  readonly #answers: AnswerContext;

  /**
   * Builds the client and resolves its key, which it resolves again after a 401.
   *
   * @throws {AuthenticationError} The key is empty or holds a character outside visible ASCII
   *   (`key_empty`, `key_invalid`), or the credentials file cannot be read, is invalid, or lacks
   *   the profile or the key the lookup chose.
   * @throws {InvalidRequestError} The base URL, from `baseUrl` or else `DFO_BASE_URL`, is empty,
   *   not an absolute http or https URL, or carries userinfo, a query or a fragment
   *   (`base_url_invalid`); a key would go over plain
   *   http to a host that is not loopback (`insecure_transport`); a header value holds a control
   *   character, or a header is named `X-DFO-Client` (`header_invalid`); `timeout` is not null
   *   or a number above 0, `attemptTimeout` not a finite number above 0, `maxRetries` not an
   *   integer from 0 to 10, `DFO_TIMEOUT` or `DFO_MAX_RETRIES`, read for an option left out, not
   *   seconds above 0 such as `300` or `2.5` or a count from 0 to 10 in digits, `searchApi`, or
   *   `DFO_SEARCH_API` read in its place, is not `"v1"` or `"v2"`, or is `"v2"` without
   *   `dataApi` `"v2"`, or `options` holds a key outside `ClientOptions` (`invalid_argument`).
   * @throws {InvalidRequestError} A secret key is given in a browser page or worker without
   *   `dangerouslyAllowBrowser` (`invalid_argument`).
   */
  constructor(options: ClientOptions = {}) {
    const { headers, ...rest } = checkOptions(CLIENT_OPTIONS, options);
    this.#transport =
      adopting ??
      new Transport({ ...rest, ...(headers === undefined ? {} : { defaultHeaders: headers }) });
    this.#answers = {
      transport: this.#transport,
      onWarning: (warning) => {
        this.#transport.warn(warning);
      },
    };
    registerClient(this, this.#answers);
    this.lookup = new Lookup(this.#transport);
    this.analysis = new Analysis(this.#transport);
    this.cards = new Cards(this.#transport);
  }

  /** The API's base URL, less any trailing slashes. */
  get baseUrl(): string {
    return trimTrailingSlashes((this.#transport.v2BaseUrl ?? this.#transport.baseUrl).href);
  }

  /** The client as `<Client https://…>`, naming its base URL, with `(from DFO_BASE_URL)` when
   *  that variable set it. */
  toString(): string {
    const from = this.#transport.baseUrlSource === "DFO_BASE_URL" ? " (from DFO_BASE_URL)" : "";
    return `<Client ${this.baseUrl}${from}>`;
  }

  /** Node's `console.log` and `util.inspect` show the client as `String(client)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  /** A copy with other limits that shares this client's transport: its fetch, headers, warning
   *  handler and key. A limit left out keeps this client's, and the copy reads no environment
   *  variable. `timeout: null` clears this client's `timeout`, so each call of the copy keeps its
   *  own default. */
  withOptions(options: Pick<ClientOptions, "attemptTimeout" | "maxRetries" | "timeout">): Client {
    return clientOver(this.#transport.withOptions(checkOptions(LIMITS, options)));
  }

  /**
   * Asks Search what a question means, part by part.
   *
   * @throws {InvalidRequestError} The question is empty or only whitespace, or holds a lone
   *   surrogate, or `options` holds a key outside `SearchOptions` (`invalid_argument`).
   * @throws {ContractError} The answer lacks a member the client acts on.
   */
  search(question: string, options?: SearchOptions): Promise<Answer>;
  /**
   * Asks Search for publisher series codes, one part per code. Each code answers on its own from
   * the code's series, and the other keys apply to every code. A code DFO does not hold, and a
   * reading that is not the code's series alone, are gaps of the answer, so `answer.fetch()`
   * refuses until `{ partial: true }` builds the codes that read.
   *
   * ```ts
   * const answer = await client.search({ codes: ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"],
   *   entities: { destination: ["country/KEN"] }, window: [2015, 2023] });
   * ```
   *
   * @throws {InvalidRequestError} `codes` is missing, a string, empty, or names a code twice; a
   *   key breaks the rule `client.fetch` reads it by; a role key is not one `entities` or
   *   `openRoles` takes; or the object holds a key outside `CodeSearchOptions`
   *   (`invalid_argument`), before any request.
   * @throws {ContractError} The answer lacks a member the client acts on.
   * @throws {DfoError} The server refused the request, such as more codes than it takes in one
   *   search (`request_invalid`).
   */
  search(codes: CodeSearchOptions): Promise<Answer>;
  search(question: string | CodeSearchOptions, options?: SearchOptions): Promise<Answer> {
    return search(this.#answers, question, options);
  }

  /**
   * Fetches a spec's latest version, narrowed by `window`, `entities` and `facets`, or the exact
   * versions a ref names, or with `latest: true` the newest versions of a ref's specs in the
   * ref's rendering; runs a recipe from `recipe(start)` on DFO in one request; or fetches the
   * exact version a share's slot shows. It waits as long as a build takes, reporting a long
   * build's progress to `onProgress`, unless the call's `timeout`, or else the client's, bounds
   * it. A passed timeout or an aborted `signal` stops the wait and leaves the build running on
   * the server, and the same fetch joins it.
   *
   * `latest: "stored"` reads, for each member of a ref, the version DFO stores as the newest of
   * the member's spec, in the member's rendering. It sends two GETs per member, for the spec's
   * manifest and the file, and makes no Search call. DFO answers from its stored version and
   * checks for newer data after it answers, so the fetch waits on a build only when DFO stores
   * no version it can serve. `dataset.freshness` says how new the versions are, as `current`,
   * `pending` or `stale`, the worst of the members', or null when the server does not say. A
   * page reads its committed ref this way to show the newest data on each view. On a recipe,
   * `latest: "stored"` posts the recipe once, and DFO runs it on the version its stored head
   * names for each dataset the recipe reads, those behind a frame DFO computed included, and
   * answers with the computed frame's manifest; the fetch then downloads the frame's file. The
   * recipe costs those two requests, and `dataset.freshness` is the worst DFO states for those
   * datasets. A ref of a frame DFO computed reads so too, as a recipe of no step.
   *
   * `currency`, with `priceBasis` and `baseYear`, fetches a spec in another unit:
   * `client.fetch(spec, { currency: "EUR", priceBasis: "constant", baseYear: 2022 })`. Search
   * gives the converted reading its own spec and sentence, which the dataset holds, and the rows'
   * `currency`, `price_basis` and `base_year` columns state the unit. The conversion runs on the
   * spec as `window`, `entities` and `facets` narrow it, so Search judges the years and places
   * the build reads. `unitConversion(spec)` lists what a spec converts to.
   *
   * A ref of a frame DFO computed reads that frame, with `latest: true` DFO computes its
   * recipe again on the newest versions of its datasets, and with `latest: "stored"` on their
   * stored versions. A recipe or a computed frame takes
   * `latest`, `strict`, `timeout` and `signal`, and refuses `onProgress`, which DFO does not
   * report while it computes, and the options that narrow or render a spec. A fetch that left
   * series out for missing data issues one `SeriesLeftOutWarning`, which
   * `strict: true` raises.
   *
   * A client built with `dataApi: "v2"` fetches a dataset id, a `spec_` id of either identity
   * version or an `ops_` id, through the `/v2` data path: the version request with
   * `Prefer: wait`, the job it hands back when the build outlasts the wait, and the version's
   * Parquet file, whose `_label` columns name the codes. It returns a Dataset of one member in
   * the frame layout, made from the version's facts and the Parquet. A narrowing, a conversion or
   * `partyTotals` first stores an edit of the dataset, as `client.edit` does, and the member is
   * the edited dataset. The fetch refuses `layout: "long"`, `latest` and `onProgress`. A `/api/v1`
   * client refuses a dataset id.
   *
   * A share, or the URL of its page or embed such as `https://developmentfinance.org/s/k3Qx8vTa`,
   * reads the frame its slot shows now, or with `asOf` the one it showed then, in the frame
   * layout, and the dataset's text form names the share, slot, card title and day. It takes
   * `asOf`, `slot`, `strict`, `timeout`, `signal` and `onProgress`, and refuses the options that
   * narrow or render a spec and `latest: true`; `client.history(share)` lists what each slot
   * showed.
   *
   * Each target has its own options type, so a type checker refuses an option the target does
   * not take: `SpecFetchOptions`, `RefFetchOptions`, `RecipeFetchOptions` and
   * `ShareFetchOptions`. A target whose kind is known only at run time takes the options every
   * target shares: `signal`, `timeout` and `strict`.
   *
   * @throws {InvalidRequestError} `options` holds a key outside `FetchOptions`, a window year
   *   falls outside 1000 to 2200, `entities` names a role outside `specRoles(spec)` or holds a
   *   `Match` that did not resolve, the target is neither a ref nor a spec with its `spec_id`
   *   and `definition`, a ref is narrowed or given another layout or `partyTotals`, or
   *   `latest` is given a spec, `latest: true` a ref whose members differ in rendering, or
   *   `latest: "stored"` a share; a conversion option
   *   breaks its rule, or is given a ref, recipe or share; a share is given a
   *   narrowing, `partyTotals`, `latest` or a layout other than `frame`, `slot` is not a
   *   number from 1, or `asOf` is malformed, all before any request; a share of several slots
   *   is given no `slot`, or one past its last; or `asOf` is before the slot first served data.
   * @throws {NotFoundError} A share is unknown, its slot is empty, or with `asOf` the slot showed no
   *   card then (`not_found`).
   * @throws {VersionUnavailableError} A ref's version can no longer be fetched.
   * @throws {InvalidRequestError} The spec does not convert to the unit asked for, with the code
   *   Search or the server gives, such as `rate_coverage_gap` when the tables lack a rate or
   *   `recipe_not_declared` for a series no recipe converts.
   * @throws {DataWarning} `strict` is true and a manifest carries a warning above `info`.
   * @throws {SearchWarning} `strict` is true and Search warned about the converted reading,
   *   such as `deflator_missing_omitted`.
   * @throws {SeriesLeftOutWarning} `strict` is true and a recipe left series out.
   * @throws {DfoTimeoutError} The call's `timeout`, or else the client's, passed
   *   (`deadline_exceeded`). The build carries on.
   * @throws {DfoError} The server refused a request.
   */
  fetch(target: Spec, options?: SpecFetchOptions): Promise<Dataset>;
  fetch(target: DatasetRef, options?: RefFetchOptions): Promise<Dataset>;
  fetch(target: Recipe, options?: RecipeFetchOptions): Promise<Dataset>;
  fetch(target: Share | ShareUrl, options?: ShareFetchOptions): Promise<Dataset>;
  fetch(
    target: `spec_${string}` | `ops_${string}`,
    options?: DatasetIdFetchOptions,
  ): Promise<Dataset>;
  fetch(
    target: Spec | DatasetRef | Recipe | Share | ShareUrl | `spec_${string}` | `ops_${string}`,
    options?: Pick<CallOptions, "signal" | "timeout" | "strict">,
  ): Promise<Dataset>;
  async fetch(
    target: Spec | DatasetRef | Recipe | Share | ShareUrl | `spec_${string}` | `ops_${string}`,
    options: FetchOptions = {},
  ): Promise<Dataset> {
    return fetchDataset(this.#transport, target, options, withEntityDcids);
  }

  /**
   * Stores an edit of a `/v2` dataset and returns the edited dataset's id, which `client.fetch`
   * takes. Nothing is built:
   * `await client.edit(dataset, { window: [2015, 2020], currency: "EUR" })`.
   *
   * The edit replaces what the call names and keeps the rest of the dataset's definition, and one
   * that changes nothing returns the id of the dataset itself. The roles of `entities` are
   * `provider`, `recipient` and `place`; `origin` and `destination` name the first two as well.
   * null drops a role, and the edited dataset holds a row for each provider or recipient, without
   * group totals unless `partyTotals` or the dataset keeps them. A dataset of one variable holds
   * the totals.
   *
   * @param dataset - A dataset id, such as one of `answer.datasets`, or a spec that holds one.
   * @throws {InvalidRequestError} The call names no change, an option is malformed, `dataset` is
   *   not a dataset id, or the client reads `/api/v1` (`invalid_argument`); no request is sent.
   *   The server refused the edit, such as a dcid no node has, or a conversion it has no rates
   *   for (`rate_coverage_gap`); the error's `alternatives` hold the edits that serve.
   * @throws {NotFoundError} DFO does not know the dataset.
   * @throws {DfoError} The server refused a request.
   */
  async edit(
    dataset: Spec | `spec_${string}` | `ops_${string}`,
    options: EditOptions,
  ): Promise<`spec_${string}`> {
    const { timeout, signal, ...given } = checkOptions(EDIT_OPTIONS, options);
    const change = changeOf(withEntityDcids(given));
    if (change === null) {
      throw clientError("invalid_argument", {
        detail:
          "An edit names a change: window, entities, facets, currency with priceBasis and " +
          "baseYear, or partyTotals.",
      });
    }
    const id = typeof dataset === "string" ? dataset : checkedSpec(dataset).spec_id;
    const [edited] = await editedDatasets(this.#transport, [id], change, {
      deadline: this.#transport.callDeadline(timeout),
      signal,
    });
    return edited!;
  }

  /**
   * Keeps one exact version with an unpublished source.
   *
   * @throws {InvalidRequestError} The client has no `componentApi: "v2"`, or `data` is data DFO
   *   computed (`invalid_argument`), and no request is sent.
   */
  keep(data: Dataset | DatasetRef): Promise<Card> {
    return this.cards.keep(data);
  }

  /**
   * Cites one exact version permanently and returns its citation and URL.
   *
   * @throws {InvalidRequestError} The client has no `componentApi: "v2"`, or `data` is data DFO
   *   computed (`invalid_argument`), and no request is sent.
   */
  cite(data: Dataset | DatasetRef): Promise<ComponentCitation> {
    return this.cards.cite(data);
  }

  /**
   * Keeps `data`'s exact versions fetchable by its ref with no time limit, and returns the same
   * dataset, now pinned. Pinning cannot be undone, and each new pin counts against a daily
   * allowance. `data.save(path)` or `data.toBytes()` keeps the rows in a file of your own instead.
   *
   * @throws {InvalidRequestError} `data` is not a Dataset, or holds a frame DFO computed, which
   *   the pin route does not take (`invalid_argument`); no request is sent.
   * @throws {QuotaExceededError} The daily pin allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  pin(data: Dataset): Promise<Dataset> {
    return pin(this.#transport, data);
  }

  /**
   * The URL of a pinned member's file: a link a pipeline can commit and read with any HTTP client,
   * with no key. `member` is one of `data.members` or `data.ref.members`. The URL names the file
   * selector for the member's exact version under the client's base URL, with the query of the
   * rendering the member was built in, so it serves the same table. The call reads the version's
   * manifest once to check the version is pinned.
   *
   * With `componentApi: "v2"` the URL is the version's file under `/v2`, in the member's format. A
   * Parquet member in the frame layout links the Parquet file a fetch reads. The call reads
   * the version once and keeps nothing. The link works for as long as DFO holds the version, and
   * answers 410 once the version expires. `client.pin(data)` or `client.cite(data)`
   * makes the version permanent, and the link with it.
   *
   * @throws {VersionNotPinnedError} The version is not pinned (`version_not_pinned`), and
   *   `heldUntil` says when DFO stops guaranteeing it. Run `client.pin(data)` first. Not thrown
   *   with `componentApi: "v2"`.
   * @throws {VersionUnavailableError} With `componentApi: "v2"`, the version expired or was
   *   withdrawn.
   * @throws {InvalidRequestError} `member` is not a member of a dataset or its ref, or names a
   *   frame DFO computed (`invalid_argument`), and no request is sent.
   * @throws {NotFoundError} DFO never stored the version, or, with `componentApi: "v2"`, the version
   *   has no file in the member's format.
   */
  fileUrl(member: Member | RefMember | DerivedMember | DerivedRefMember): Promise<string> {
    return fileUrl(this.#transport, member);
  }

  /**
   * Publishes cards from `client.cards` under one link, one card per numbered slot, as
   * `client.share(card, { latest: true })`: a live share (`latest: true`) follows new data, and a
   * snapshot (`latest: false`) keeps the versions its cards draw now. The `Share` carries the
   * page, embed and data URLs and the `shw_` write token that changes it. DFO returns the token
   * only here and the client saves it nowhere else, so keep `share.writeToken` on your server
   * beside `share.url`, and pass both to `unshare` or `snapshot` later. With `replace`, the live share it names shows these cards under its URLs instead.
   * Each new share counts against a daily allowance. The client's own retries of a lost reply leave
   * one page, and each call without `replace` makes a new page, whether or not its cards were
   * shared before.
   *
   * @throws {InvalidRequestError} `cards` is not a Card or a non-empty list of them, `latest`
   *   is not a boolean, `replace` goes with `latest: false`, `writeToken` goes without
   *   `replace`, or `replace` is neither a Share nor a share's URL (`invalid_argument`), and no
   *   request is sent; or the change carried no token (`write_token_required`) or `replace`
   *   names a snapshot (`share_not_replaceable`). With `componentApi: "v2"`, a `writeToken` is
   *   given or a card is unpublished (`invalid_argument`).
   * @throws {PermissionDeniedError} The token is not the share's (`write_token_invalid`).
   * @throws {QuotaExceededError} The daily share allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  share(cards: Card | readonly Card[], options: ShareOptions): Promise<Share> {
    return share(this.#transport, cards, options);
  }

  /**
   * Fixes a live share as a snapshot under the same URLs, each slot keeping the frame it serves
   * now. It sends the `writeToken` given, else the `Share`'s own.
   *
   * @throws {InvalidRequestError} `target` is neither a Share nor a share's URL
   *   (`invalid_argument`), and no request is sent; or no token was sent
   *   (`write_token_required`).
   * @throws {PermissionDeniedError} The token is not the share's (`write_token_invalid`).
   */
  snapshot(target: Share | ShareUrl, options: WriteTokenOptions = {}): Promise<Share> {
    return snapshot(this.#transport, target, options);
  }

  /**
   * Takes a share down. It sends the `writeToken` given, else the `Share`'s own. Taking it down
   * again with its token succeeds, so a retry after a lost reply is safe.
   *
   * With `componentApi: "v2"`, a live page shows published copies of its cards, and a snapshot
   * holds a copy of each card you do not own. A `Share` that `share` or `snapshot` returned names them, and they are withdrawn with the page. A copy you
   * placed on another page is withdrawn there too, and a withdrawal is permanent. A URL names the
   * page alone, so its copies stay published.
   *
   * @throws {InvalidRequestError} `target` is neither a Share nor a share's URL
   *   (`invalid_argument`), and no request is sent; or no token was sent
   *   (`write_token_required`), and the message says to pass `writeToken`.
   * @throws {PermissionDeniedError} The token is not the share's (`write_token_invalid`).
   * @throws {NotFoundError} No share has that id (`not_found`).
   */
  unshare(target: Share | ShareUrl, options: WriteTokenOptions = {}): Promise<void> {
    return unshare(this.#transport, target, options);
  }

  /**
   * Every frame a share's slots served, newest first, each saying whether it can still be
   * fetched. It needs no token. `client.fetch(share, { slot, asOf })` reads one. An entry whose
   * `cardId` is null marks a replace that left the slot without a card.
   *
   * @throws {InvalidRequestError} `target` is neither a Share nor a share's URL
   *   (`invalid_argument`), and no request is sent.
   * @throws {NotFoundError} No share has that id, or it was taken down (`not_found`).
   */
  history(target: Share | ShareUrl): Promise<readonly Served[]> {
    return history(this.#transport, target, { deadline: this.#transport.callDeadline() });
  }

  /**
   * Asks DFO which version of each dataset it holds now, to learn whether it holds newer data than
   * a build recorded. A spec names its own id; a ref, or a Dataset by its ref, each member's; a
   * recipe each root's. With `dataApi: "v1"`, a derived member names its roots. Each id is asked
   * once, at most 64.
   *
   * Save `JSON.stringify(check)` with what you built. Later, check the same targets again and
   * read again only the specs `check.changedSince(StoredVersions.fromJSON(saved))` names. The
   * check is read-only: it builds nothing, and DFO does not look for newer source data because of
   * it.
   *
   * The check reads the API that `dataApi` selects. With `v2` it reads the latest version of each
   * dataset (`GET /v2/datasets/{id}`), one request a dataset and at most 8 at once, and follows an
   * old id to its `/v2` dataset. With `v1` one request (`GET /datasets/heads`) answers which
   * version a `latest: "stored"` read of each spec would serve. Edge caches may answer a repeated
   * check for up to one minute on `v2` and five on `v1`. A check of one API does not compare with
   * a check of the other, and `changedSince` refuses it.
   *
   * @throws {InvalidRequestError} `targets` is not an array of specs, DatasetRefs, Datasets and
   *   Recipes, names no spec or more than 64, or a recipe root reads, with `v1`, a frame DFO
   *   computed, which holds no stored head there, or `options` holds a key outside `StoredVersionsOptions`
   *   (`invalid_argument`); a Dataset names no version, as a website bundle opened from a
   *   folder does not (`ref_unavailable`). No request is sent.
   * @throws {NotFoundError} With `v2`, DFO does not know a dataset. The message names it. With
   *   `v1` such a spec's version is null.
   * @throws {DfoError} A dataset could not be read. One failure fails the check.
   * @throws {ContractError} An answer leaves out a spec, names one the request did not, or
   *   holds a version this client cannot read (`contract_violation`).
   */
  storedVersions(
    targets: readonly StoredTarget[],
    options: StoredVersionsOptions = {},
  ): Promise<StoredVersions> {
    const call = checkOptions(STORED_VERSIONS_OPTIONS, options);
    return storedVersions(this.#transport, targets, waitFor(this.#transport, call));
  }

  /** The exact version a page slot draws now or drew at the given date. */
  async shownFrame(target: Share | ShareUrl, options: ShownFrameOptions = {}): Promise<ShownFrame> {
    return shownFrame(this.#transport, target, checkOptions(SHOWN_FRAME, options), {
      deadline: this.#transport.callDeadline(),
    });
  }

  /**
   * Sends a request to a route the client does not wrap, such as `/datasets/capabilities`. It
   * carries the client's key and headers and retries as every call does. A redirect comes back
   * as the response.
   *
   * @throws {InvalidRequestError} `path` does not start with one `/`, holds a control
   *   character, or leaves the base URL's path once dot segments resolve; `method` is not one the
   *   API serves; `json` is not JSON or goes with a GET or HEAD; `options` holds a key outside
   *   `RawRequestOptions` (`invalid_argument`); or the
   *   server refused the method (`method_not_allowed`), which on a route the client wraps is a
   *   `ContractError`.
   * @throws {ServerError} The decoded body passed `JSON_BODY_MAX_BYTES` (`response_too_large`).
   * @throws {DfoError} The class the refusal maps to.
   */
  async request(
    method: string,
    path: string,
    options: RawRequestOptions = {},
  ): Promise<RawResponse> {
    const transport = this.#transport;
    const { params, json, signal, timeout } = checkOptions(REQUEST_OPTIONS, options);
    if (!path.startsWith("/") || path.startsWith("//")) {
      throw clientError("invalid_argument", {
        detail: `${JSON.stringify(path)} is not a path on the API at ${this.baseUrl}.`,
      });
    }
    const url = transport.rawUrl(path);
    try {
      return await transport.requestRaw({
        method: method.toUpperCase(),
        url: url.href,
        deadline: transport.callDeadline(timeout),
        ...present({ query: params, json, signal }),
      });
    } catch (error) {
      throw callerRefusal(error);
    }
  }
}

/** The code of a refusal of the request's method. The contract maps it to `upgrade`, which
 *  holds for a route the client wraps; on a raw request the caller chose the method. */
const METHOD_NOT_ALLOWED = "method_not_allowed";

/** The error a raw request raises for `error`: a refused method is the caller's to fix, an
 *  `InvalidRequestError` keeping the refusal's code and members, and any other error stays as
 *  it is. */
function callerRefusal(error: unknown): unknown {
  if (
    !(error instanceof DfoError) ||
    error.code !== METHOD_NOT_ALLOWED ||
    error instanceof InvalidRequestError
  ) {
    return error;
  }
  return new InvalidRequestError({ ...optionsOf(error), message: messageOf(error) });
}

/** A client over an existing transport, for tests and replays. */
export function clientOver(transport: Transport): Client {
  adopting = transport;
  try {
    return new Client();
  } finally {
    adopting = undefined;
  }
}
