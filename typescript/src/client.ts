/** The client: one connection to the DFO API, with its key, and every call made through it. */

import type { ShownFrame } from "./datasets/publication.ts";
import { historyV2, shownFrameV2, snapshotV2, withdrawV2 } from "./datasets/components.ts";
import type { ComponentCitation, UnshareOptions } from "./datasets/components.ts";
import { registerClient } from "./search/answer.ts";
import type { Answer, AnswerContext, SearchOptions } from "./search/answer.ts";
import type { Dataset, DerivedMember, Member } from "./datasets/dataset.ts";
import { clientError, DfoError, InvalidRequestError, messageOf, optionsOf } from "./core/errors.ts";
import { present } from "./core/json.ts";
import { checkOptions, declareOptions } from "./core/options.ts";
import { Cards } from "./datasets/cards.ts";
import type { Card, Served, Share, ShareUrl } from "./datasets/publication.ts";
import { share, SHOWN_FRAME } from "./datasets/shares.ts";
import type { ShareOptions, ShownFrameOptions } from "./datasets/shares.ts";
import { fileUrl, pin } from "./datasets/pin.ts";
import { fetchDataset } from "./datasets/resolve.ts";
import { checkedSpec } from "./datasets/fetch.ts";
import { changeOf, EDIT_OPTIONS, editedDatasets } from "./datasets/edits.ts";
import type { EditOptions } from "./datasets/edits.ts";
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
import type { LookupOptions } from "./search/lookups.ts";
import type { Recipe } from "./datasets/recipe.ts";
import type {
  DatasetRef,
  DerivedRefMember,
  RefMember,
  Spec,
  VersionRefMember,
} from "./core/ref.ts";
import { search } from "./search/search.ts";
import type { CodeSearchOptions } from "./search/structured.ts";
import { Transport } from "./http/transport.ts";
import type { HeaderProvider, RawResponse } from "./http/transport.ts";
import type { WarningHandler } from "./core/warnings.ts";

export type ClientOptions = {
  /** The URL `/v2` paths resolve under, such as `https://developmentfinance.org/v2`. A URL with
   *  no path gets `/v2`, and a relative one, such as `/v2`, resolves against the page. Without one
   *  the client reads `DFO_BASE_URL` where the platform has a process environment, then uses the
   *  public API, `https://developmentfinance.org/v2`. `String(client)` shows a base URL other than
   *  the public API's, and names `DFO_BASE_URL` when it came from there. */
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
   *  default is 30 seconds. A failed attempt is retried as `maxRetries` allows. A request that
   *  waits on a build waits up to 60 s more, a Search request reads until the call's `timeout`,
   *  and a download fails after 30 s with no byte. */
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
  /** Names to graph nodes, a node by its id, a node's members, a code's registry entry, and the
   *  StatVars Search serves. */
  readonly lookup: Lookup;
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
   *   not an absolute http or https URL, carries userinfo, a query or a fragment, or ends in
   *   `/api` or `/api/v1`, an API DFO does not serve (`base_url_invalid`); a key would go over
   *   plain http to a host that is not loopback (`insecure_transport`); a header value holds a
   *   control character, or a header is named `X-DFO-Client` (`header_invalid`); `timeout` is not
   *   null or a number above 0, `attemptTimeout` not a finite number above 0, `maxRetries` not an
   *   integer from 0 to 10, `DFO_TIMEOUT` or `DFO_MAX_RETRIES`, read for an option left out, not
   *   seconds above 0 such as `300` or `2.5` or a count from 0 to 10 in digits, or `options` holds
   *   a key outside `ClientOptions` (`invalid_argument`).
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
    this.cards = new Cards(this.#transport);
  }

  /** The URL `/v2` paths resolve under, without a trailing slash. */
  get baseUrl(): string {
    return this.#transport.baseUrl.href;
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
   * Fetches a dataset's latest version, the exact versions a ref names, or with `latest: true`
   * the latest versions of a ref's datasets, or the exact version a share's slot shows. The
   * dataset is in the frame layout, whose `_label` columns name the codes. It waits as long as a
   * build takes, unless the call's `timeout`, or else the client's, bounds it. A passed timeout
   * or an aborted `signal` stops the wait and leaves the build running on the server, and the
   * same fetch joins it.
   *
   * A dataset is its id, such as one of `answer.datasets`, a `spec_` id of either identity
   * version or an `ops_` id, or a spec, whose `spec_id` names it. `window`, `entities`, `facets`, a
   * conversion or `partyTotals` first stores an edit of the dataset, as `client.edit` does, and the
   * member is the edited dataset.
   *
   * `currency`, with `priceBasis` and `baseYear`, fetches a dataset in another unit:
   * `client.fetch(spec, { currency: "EUR", priceBasis: "constant", baseYear: 2022 })`. The rows'
   * `unit_label` column states the unit, and a part's alternatives on the axis `unit` name the
   * units Search offers.
   *
   * A share, or the URL of its page or embed such as `https://developmentfinance.org/s/k3Qx8vTa`,
   * reads the version its slot shows now, or with `asOf` the one it showed then, and the
   * dataset's text form names the share, slot, card title and day. It takes `asOf`, `slot`,
   * `strict`, `onProgress`, `timeout` and `signal`, and refuses the options that narrow a dataset
   * and `latest`; `client.history(share)` lists what each slot showed.
   *
   * A `Recipe`, which the functions of `analysis` make, is stored as a dataset of its own and
   * fetched: `client.fetch(analysis.rank(id, { limit: 5 }))`. Fetching it again reads the newest
   * data of its inputs, and fetching the result's `ref` the same version. It takes
   * `latest: "stored"`, `strict`, `onProgress`, `timeout` and `signal`.
   *
   * `latest: "stored"` reads the version DFO stores as the latest of a dataset, a ref's datasets or
   * a recipe, without waiting for newer data, and `data.stale` says whether a check for some is due.
   * It builds only where DFO stores no version.
   *
   * Each target has its own options type, so a type checker refuses an option the target does
   * not take: `SpecFetchOptions`, `DatasetIdFetchOptions`, `RefFetchOptions`,
   * `RecipeFetchOptions` and `ShareFetchOptions`. A target whose kind is known only at run time takes the options every
   * target shares: `signal`, `timeout`, `strict` and `onProgress`.
   *
   * @throws {InvalidRequestError} `options` holds a key outside `FetchOptions` or one its target
   *   does not take; the target is none of these; a window year falls outside 1000 to 2200; a
   *   conversion option breaks its rule; or `slot` is not a number from 1, or `asOf` is malformed
   *   (`invalid_argument`), all before any request; a share of several slots is given no `slot`, or one past its last; or `asOf`
   *   is before the slot first served data.
   * @throws {NotFoundError} DFO does not know the dataset or the share.
   * @throws {VersionUnavailableError} A version can no longer be fetched.
   * @throws {InvalidRequestError} The server refused the edit, such as a role the dataset does
   *   not take, or a conversion it has no rates for (`rate_coverage_gap`); or a step of a recipe
   *   (`derive_step_invalid`), whose reason is `error.problem.cause`.
   * @throws {DataWarning} `strict` is true and a version carries a warning above `info`.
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
    options?: Pick<CallOptions, "signal" | "timeout" | "strict" | "onProgress">,
  ): Promise<Dataset>;
  async fetch(
    target: Spec | DatasetRef | Recipe | Share | ShareUrl | `spec_${string}` | `ops_${string}`,
    options: FetchOptions = {},
  ): Promise<Dataset> {
    return fetchDataset(this.#transport, target, options);
  }

  /**
   * Stores an edit of a dataset and returns the edited dataset's id, which `client.fetch`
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
   * @throws {InvalidRequestError} The call names no change, an option is malformed, or
   *   `dataset` is not a dataset id (`invalid_argument`); no request is sent.
   *   The server refused the edit, such as a dcid no node has, or a conversion it has no rates
   *   for (`rate_coverage_gap`); `error.problem.alternatives` holds the edits that serve.
   * @throws {NotFoundError} DFO does not know the dataset.
   * @throws {DfoError} The server refused a request.
   */
  async edit(
    dataset: Spec | `spec_${string}` | `ops_${string}`,
    options: EditOptions,
  ): Promise<`spec_${string}`> {
    const { timeout, signal, ...given } = checkOptions(EDIT_OPTIONS, options);
    const change = changeOf(given);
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
   * @throws {InvalidRequestError} `data` is data DFO computed for an analysis
   *   (`invalid_argument`), and no request is sent.
   */
  keep(data: Dataset | DatasetRef): Promise<Card> {
    return this.cards.keep(data);
  }

  /**
   * Cites one exact version permanently and returns its citation and URL.
   *
   * @throws {InvalidRequestError} `data` is data DFO computed for an analysis
   *   (`invalid_argument`), and no request is sent.
   */
  cite(data: Dataset | DatasetRef): Promise<ComponentCitation> {
    return this.cards.cite(data);
  }

  /**
   * Keeps `data`'s exact versions fetchable by its ref with no time limit, and returns the same
   * dataset, now pinned. Pinning cannot be undone, and each new pin counts against a daily
   * allowance. `data.save(path)` or `data.toBytes()` keeps the rows in a file of your own instead.
   *
   * @throws {InvalidRequestError} `data` is not a Dataset, or holds a frame DFO computed for
   *   an analysis (`invalid_argument`); no request is sent.
   * @throws {QuotaExceededError} The daily pin allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  pin(data: Dataset): Promise<Dataset> {
    return pin(this.#transport, data);
  }

  /**
   * The URL of a member's file, in the member's format: a link a pipeline can commit and read with
   * any HTTP client, with no key. `member` is one of `data.members` or `data.ref.members`. A
   * Parquet member in the frame layout links the Parquet file a fetch reads. The call reads the
   * version once and keeps nothing. The link works for as long as DFO holds the version, and
   * answers 410 once the version expires. `client.pin(data)` or `client.cite(data)` makes the
   * version permanent, and the link with it.
   *
   * @throws {VersionUnavailableError} The version expired or was withdrawn.
   * @throws {InvalidRequestError} `member` is not a member of a dataset or its ref, or names a
   *   frame DFO computed (`invalid_argument`), and no request is sent.
   * @throws {NotFoundError} DFO never stored the version, or it has no file in the member's
   *   format.
   */
  fileUrl(
    member: Member | VersionRefMember | RefMember | DerivedMember | DerivedRefMember,
  ): Promise<string> {
    return fileUrl(this.#transport, member);
  }

  /**
   * Publishes cards from `client.cards` under one link, one card per numbered slot, as
   * `client.share(card, { latest: true })`: a live share (`latest: true`) follows new data, and a
   * snapshot (`latest: false`) keeps the versions its cards draw now. With `replace`, the live
   * share it names shows these cards under its URLs instead. Each new share counts against a daily
   * allowance. The client's own retries of a lost reply leave one page, and each call without
   * `replace` makes a new page, whether or not its cards were shared before.
   *
   * @throws {InvalidRequestError} `cards` is not a Card or a list of 1 to 24 of them, `latest`
   *   is not a boolean, `replace` goes with `latest: false`, `replace` is neither a Share nor a
   *   share's URL, or a card is unpublished (`invalid_argument`); or `replace` names a snapshot
   *   (`share_not_replaceable`).
   * @throws {PermissionDeniedError} The key does not own the share.
   * @throws {QuotaExceededError} The daily share allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  share(cards: Card | readonly Card[], options: ShareOptions): Promise<Share> {
    return share(this.#transport, cards, options);
  }

  /**
   * Fixes a live share as a snapshot under the same URLs, each slot keeping the frame it serves
   * now. The key that made the share authorises the change.
   *
   * @throws {InvalidRequestError} `target` is neither a Share nor a share's URL
   *   (`invalid_argument`), and no request is sent.
   * @throws {PermissionDeniedError} The key does not own the share.
   */
  snapshot(target: Share | ShareUrl): Promise<Share> {
    return snapshotV2(this.#transport, target, this.#transport.callDeadline());
  }

  /**
   * Takes a share down. The key that made it authorises the change. Taking it down again
   * succeeds, so a retry after a lost reply is safe.
   *
   * A live page shows published copies of its cards, and a snapshot holds a copy of each card you
   * do not own. A `Share` that `share` or `snapshot` returned names them, and they are withdrawn
   * with the page. A copy you placed on another page is withdrawn there too, and a withdrawal is
   * permanent. A URL names the page alone, so its copies stay published.
   *
   * @throws {InvalidRequestError} `target` is neither a Share nor a share's URL
   *   (`invalid_argument`), and no request is sent.
   * @throws {PermissionDeniedError} The key does not own the share, or the `writeToken` is not the
   *   share's.
   * @throws {NotFoundError} No share has that id (`not_found`).
   */
  unshare(target: Share | ShareUrl, options?: UnshareOptions): Promise<void> {
    return withdrawV2(this.#transport, target, this.#transport.callDeadline(), options);
  }

  /**
   * Every frame a share's slots served, newest first, each saying whether it can still be
   * fetched. `client.fetch(share, { slot, asOf })` reads one. An entry whose
   * `cardId` is null marks a replace that left the slot without a card.
   *
   * @throws {InvalidRequestError} `target` is neither a Share nor a share's URL
   *   (`invalid_argument`), and no request is sent.
   * @throws {NotFoundError} No share has that id, or it was taken down (`not_found`).
   */
  history(target: Share | ShareUrl): Promise<readonly Served[]> {
    return historyV2(this.#transport, target, this.#transport.callDeadline());
  }

  /**
   * Asks DFO which version of each dataset it holds now, to learn whether it holds newer data than
   * a build recorded. A spec names its own id; a ref, or a Dataset by its ref, each member's. Each
   * id is asked once, at most 64.
   *
   * Save `JSON.stringify(check)` with what you built. Later, check the same targets again and
   * read again only the specs `check.changedSince(StoredVersions.fromJSON(saved))` names. The
   * check is read-only: it builds nothing, and DFO does not look for newer source data because of
   * it.
   *
   * The check reads the latest version of each dataset (`GET /v2/datasets/{id}`), one request a
   * dataset and at most 8 at once, and follows an old id to its dataset. Edge caches may answer a
   * repeated check for up to one minute.
   *
   * @throws {InvalidRequestError} `targets` is not an array of specs, DatasetRefs and Datasets,
   *   names no spec or more than 64, or `options` holds a key outside `StoredVersionsOptions`
   *   (`invalid_argument`); a Dataset names no version, as a website bundle opened from a
   *   folder does not (`ref_unavailable`). No request is sent.
   * @throws {NotFoundError} DFO does not know a dataset. The message names it.
   * @throws {DfoError} A dataset could not be read. One failure fails the check.
   * @throws {ContractError} An answer names another dataset than the one asked, or holds a
   *   version this client cannot read (`contract_violation`).
   */
  storedVersions(
    targets: readonly StoredTarget[],
    options: StoredVersionsOptions = {},
  ): Promise<StoredVersions> {
    const { timeout, signal } = checkOptions(STORED_VERSIONS_OPTIONS, options);
    const deadline = this.#transport.callDeadline(timeout);
    return storedVersions(this.#transport, targets, { deadline, signal });
  }

  /** The exact version a page slot draws now or drew at the given date. */
  async shownFrame(target: Share | ShareUrl, options: ShownFrameOptions = {}): Promise<ShownFrame> {
    const { slot, asOf } = checkOptions(SHOWN_FRAME, options);
    return shownFrameV2(this.#transport, target, slot, asOf, {
      deadline: this.#transport.callDeadline(),
    });
  }

  /**
   * Sends a request to a route the client does not wrap, such as `/graph/node`. It carries the
   * client's key and headers and retries as every call does. A redirect comes back as the response.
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
    try {
      return await transport.requestRaw({
        method: method.toUpperCase(),
        path,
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

/** A client over an existing transport, for tests. */
export function clientOver(transport: Transport): Client {
  adopting = transport;
  try {
    return new Client();
  } finally {
    adopting = undefined;
  }
}
