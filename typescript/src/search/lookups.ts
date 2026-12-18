/**
 * Lookups for names and codes: the graph's resolver and nodes, the code registry and Search's
 * catalogue.
 *
 * Each lookup returns a frozen object from `lookup-results.ts` whose `raw` holds the decoded
 * response body, typed by the served OpenAPI document's schema. The body must be an object holding the members that schema requires and that tell it from a
 * problem document. A body that does not, and is a problem document (a `code` and no `kind`),
 * raises the class `errorClassFor` gives its code, or `ContractError` (`contract_violation`) for a
 * code the contract does not map; any other body raises `contract_violation`. The client reads no
 * more of it, so an unknown member or enum value passes through untouched. An options key a
 * lookup does not take raises `InvalidRequestError` (`invalid_argument`) before any request.
 * `statVars` reads a Parquet table through `stat-vars.ts`.
 */

import { clientError, problemAt200, REFUSAL_CODE } from "../core/errors.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { clientWarning, warnOnce, warnV1 } from "../core/warnings.ts";
import { isRecord } from "../core/json.ts";
import { checkRequired } from "../core/strict.ts";
import type { JsonType } from "../core/strict.ts";
import { describing } from "../core/trace.ts";
import { controlFault, hasDotSegment } from "../core/text.ts";
import type { JsonResponse } from "../http/transport.ts";
import type { Transport } from "../http/transport.ts";
import type {
  CatalogueResponse,
  CodeRegistryEntry,
  GraphResolveRequest,
  ResolveKind,
  ResolveResponse,
} from "../wire.ts";
import { Catalogue, Code, Match, Node } from "./lookup-results.ts";
import {
  checkStatVarDeadline,
  checkStatVarFilters,
  selectStatVars,
  StatVarTableReader,
} from "./stat-vars.ts";
import type { StatVarOrigin, StatVars } from "./stat-vars.ts";
import type { GraphNode } from "./lookup-results.ts";

/** A lookup's cancellation and timeout. */
export type LookupOptions = {
  readonly signal?: AbortSignal;
  /** The longest the whole call takes, retries included, in milliseconds; `Infinity` for no
   *  bound. The client's `timeout` by default, else none; each attempt also stops at the
   *  client's `attemptTimeout`. */
  readonly timeout?: number;
};

export type ResolveOptions = LookupOptions & {
  /** The node kinds a name may resolve to. The server's default is every kind of place and
   *  group. */
  readonly kinds?: readonly ResolveKind[];
  /** Narrows `code` matches to one code system's graph id, such as `CRSPurposeCodeEnum`. Needs
   *  `code` in `kinds`. */
  readonly codeSystem?: string;
  /** Inlines each group's or region's members. */
  readonly expandMembers?: boolean;
};

export type NodeOptions = LookupOptions & {
  /** Reads the node as the graph held it on this date, `YYYY-MM-DD`. */
  readonly asOf?: string;
};

export type CatalogueOptions = LookupOptions & {
  /** A country dcid, such as `country/NGA`, to scope the counts and examples to that country. */
  readonly place?: string;
};

export type StatVarsOptions = LookupOptions & {
  /** Keeps the StatVars served under this origin group. */
  readonly origin?: StatVarOrigin;
  /** Keeps the StatVars a Dataset of this source holds, a source dcid such as `source/OECD`. */
  readonly source?: string;
  /** Keeps the StatVars this Dataset holds, a ref `GET /api/graph/sources` lists. */
  readonly dataset?: string;
};

const RESOLVE_OPTIONS = declareOptions<ResolveOptions>("client.lookup.resolve", {
  signal: true,
  timeout: true,
  kinds: true,
  codeSystem: true,
  expandMembers: true,
});
const NODE_OPTIONS = declareOptions<NodeOptions>("client.lookup.node", {
  signal: true,
  timeout: true,
  asOf: true,
});
const ERROR_CODE_OPTIONS = declareOptions<LookupOptions>("client.lookup.errorCode", {
  signal: true,
  timeout: true,
});
const CATALOGUE_OPTIONS = declareOptions<CatalogueOptions>("client.lookup.catalogue", {
  signal: true,
  timeout: true,
  place: true,
});
const STAT_VARS_OPTIONS = declareOptions<StatVarsOptions>("client.lookup.statVars", {
  signal: true,
  timeout: true,
  origin: true,
  source: true,
  dataset: true,
});

/** The body of a lookup's response, once it holds what `schema` requires and passes `nested`,
 *  which checks the members below it the result reads. A body that does not hold what `schema`
 *  requires, and is a problem document, raises the error the document stands for. */
const lookupBody = (
  response: JsonResponse,
  schema: string,
  required: Readonly<Record<string, JsonType>>,
  nested: (body: Readonly<Record<string, unknown>>) => void = () => {},
): Readonly<Record<string, unknown>> =>
  describing(response.traceId, () => {
    let body: Readonly<Record<string, unknown>>;
    try {
      body = checkRequired(schema, required, response.body);
    } catch (error) {
      throw problemAt200(response.body, response.traceId) ?? error;
    }
    nested(body);
    return body;
  });

/** Checks each item of `items` against what `schema` requires. */
function checkEach(
  schema: string,
  required: Readonly<Record<string, JsonType>>,
  items: readonly unknown[],
  pointer: string,
): void {
  for (const [index, item] of items.entries()) {
    checkRequired(schema, required, item, `${pointer}/${index}`);
  }
}

/** What a `Match` reads of a resolver result, and of each node it names: the members the wire
 *  schema requires and admits no null for. */
const RESOLVE_RESULT = { input: "string", status: "string" } as const;
const ENTITY_REF = { ref: "string", label: "string" } as const;

/** Checks each resolver result and the nodes it names; `results` is an array by then. The
 *  nullable `entity`, `candidates` and `near_matches` are checked only when held as an object or
 *  an array, and read as absent when held as another JSON type. */
function checkResults({ results }: Readonly<Record<string, unknown>>): void {
  for (const [index, item] of (results as readonly unknown[]).entries()) {
    const at = `/results/${index}`;
    const result = checkRequired("ResolveResult", RESOLVE_RESULT, item, at);
    if (isRecord(result.entity)) {
      checkRequired("EntityRef", ENTITY_REF, result.entity, `${at}/entity`);
    }
    for (const member of ["candidates", "near_matches"] as const) {
      const refs = result[member];
      if (Array.isArray(refs)) checkEach("EntityRef", ENTITY_REF, refs, `${at}/${member}`);
    }
  }
}

/** A lookup's signal, and its deadline from its `timeout`, else the client's. */
const callOptions = (transport: Transport, { signal, timeout }: LookupOptions) => ({
  signal,
  deadline: transport.callDeadline(timeout),
});

/** The lookups: names to graph nodes, a node by its dcid, a code's registry entry, what
 *  Search holds data on, and the StatVars it serves. */
export class Lookup {
  readonly #transport: Transport;
  /** The newest StatVar table read, which a call the server answers with its digest reuses. */
  readonly #statVarTables = new StatVarTableReader();

  /** @internal Lookups come from `client.lookup`. The client calls this constructor. */
  constructor(transport: Transport) {
    this.#transport = transport;
  }

  /** The lookups' calls, as `<Lookup: resolve(names), node(dcid), errorCode(code), catalogue(), statVars()>`. */
  toString(): string {
    return "<Lookup: resolve(names), node(dcid), errorCode(code), catalogue(), statVars()>";
  }

  /** Node's `console.log` and `util.inspect` show the lookups as `String(client.lookup)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  /**
   * Resolves names, such as "Nigeria" or "Sahel", to graph nodes. One to 25 names resolve as one
   * batch, with one `Match` per name in their order.
   *
   * @throws {InvalidRequestError} The server refused the names or kinds.
   */
  async resolve(
    texts: string | readonly string[],
    options: ResolveOptions = {},
  ): Promise<readonly Match[]> {
    const call = checkOptions(RESOLVE_OPTIONS, options);
    const { kinds, codeSystem, expandMembers = false } = call;
    const body: GraphResolveRequest = {
      texts: typeof texts === "string" ? [texts] : [...texts],
      ...(kinds === undefined ? {} : { kinds: [...kinds] }),
      ...(codeSystem === undefined ? {} : { code_system: codeSystem }),
      ...(expandMembers ? { expand: ["members"] } : {}),
    };
    const graph = this.#transport.graphBaseUrl;
    if (graph !== null) {
      const url = new URL(`${graph.href.replace(/\/$/, "")}/graph/node`);
      url.searchParams.set("view", "typed");
      for (const name of body.texts) url.searchParams.append("name", name);
      for (const kind of kinds ?? []) url.searchParams.append("kinds", kind);
      if (codeSystem !== undefined) url.searchParams.set("code_system", codeSystem);
      if (expandMembers) url.searchParams.set("expand_members", "true");
      const response = await this.#transport.request({
        url: url.href,
        ...callOptions(this.#transport, call),
      });
      const reply = lookupBody(response, "NameLookup", { items: "array" });
      if (!Array.isArray(reply.items) || reply.items.length !== body.texts.length)
        throw clientError("contract_violation", {
          detail: "The node lookup did not answer every name.",
        });
      const results: unknown[] = reply.items.map((row: unknown, index: number) => {
        if (!isRecord(row) || row.name !== body.texts[index])
          throw clientError("contract_violation", {
            detail: "The node lookup echoed another name.",
          });
        return row.resolution;
      });
      checkResults({ results });
      return Object.freeze(
        (results as ResolveResponse["results"]).map((result, index) => {
          const trimmed = body.texts[index]?.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, "");
          if (result.input !== trimmed)
            throw clientError("contract_violation", {
              detail: "The node lookup resolved another name.",
            });
          return new Match(result);
        }),
      );
    }
    warnV1("lookup.resolve", "graph", (warning) => {
      this.#transport.warn(warning);
    });
    const response = await this.#transport.request({
      path: "/graph/resolve",
      json: body,
      ...callOptions(this.#transport, call),
    });
    const { results } = lookupBody(
      response,
      "ResolveResponse",
      { results: "array" },
      checkResults,
    ) as ResolveResponse;
    return Object.freeze(results.map((result) => new Match(result)));
  }

  /**
   * One graph node by its dcid, such as `country/NGA`.
   *
   * @throws {InvalidRequestError} The dcid is empty, has a `.` or `..` segment, or holds `?`,
   *   `#` or a control character (`invalid_argument`); no request is sent.
   * @throws {NotFoundError} The graph holds no node with that dcid.
   */
  async node(dcid: string, options: NodeOptions = {}): Promise<Node> {
    const call = checkOptions(NODE_OPTIONS, options);
    checkDcid(dcid);
    const graph = this.#transport.graphBaseUrl;
    if (graph !== null) {
      const response = await this.#transport.request({
        url: `${graph.href.replace(/\/$/, "")}/graph/node/detail`,
        query: { id: dcid, view: "typed", as_of: call.asOf },
        ...callOptions(this.#transport, call),
      });
      const { detail } = lookupBody(response, "NodeDetail", { detail: "object" });
      if (
        !isRecord(detail) ||
        detail.ref !== dcid ||
        typeof detail.kind !== "string" ||
        !Array.isArray(detail.types)
      )
        throw clientError("contract_violation", {
          detail: "Node detail returned an invalid node.",
        });
      return new Node(detail as GraphNode);
    }
    const path = `/graph/node/${dcid.split("/").map(encodeURIComponent).join("/")}`;
    warnV1("lookup.node", "graph", (warning) => {
      this.#transport.warn(warning);
    });
    const response = await this.#transport.request({
      path,
      query: { as_of: call.asOf },
      ...callOptions(this.#transport, call),
    });
    return new Node(
      lookupBody(response, "GraphNode", {
        kind: "string",
        ref: "string",
        types: "array",
      }) as GraphNode,
    );
  }

  /**
   * The registry entry for one of DFO's own error or warning codes, such as `spec_not_found`:
   * what a refusal or warning code means. The registry sits at the API host's root, the page an
   * error's `docsUrl` names. It does not look up a publisher's codes.
   *
   * @throws {InvalidRequestError} The code is not lower-case snake case (`invalid_argument`).
   * @throws {NotFoundError} The registry holds no such code.
   */
  async errorCode(code: string, options: LookupOptions = {}): Promise<Code> {
    const call = checkOptions(ERROR_CODE_OPTIONS, options);
    if (!REFUSAL_CODE.test(code)) {
      throw clientError("invalid_argument", {
        detail: "A code is a lower-case letter followed by lower-case letters, digits or _.",
      });
    }
    const response = await this.#transport.request({
      url: `/codes/${encodeURIComponent(code)}`,
      ...callOptions(this.#transport, call),
    });
    return new Code(
      lookupBody(response, "CodeRegistryEntry", {
        code: "string",
        mappings: "array",
      }) as CodeRegistryEntry,
    );
  }

  /**
   * The old name of `errorCode`, removed in 0.4.0. It reports a `DfoDeprecationWarning`
   * (`name_deprecated`) to the client's `onWarning`, once per process.
   *
   * @deprecated Use errorCode.
   */
  code(code: string, options: LookupOptions = {}): Promise<Code> {
    warnOnce(
      "name_deprecated:lookup.code",
      clientWarning(
        "name_deprecated",
        "lookup.code is deprecated and removed in 0.4.0; use lookup.errorCode.",
      ),
      (warning) => {
        this.#transport.warn(warning);
      },
    );
    return this.errorCode(code, options);
  }

  /** What Search holds data on: counts and example questions, for one country with `place`. */
  async catalogue(options: CatalogueOptions = {}): Promise<Catalogue> {
    const call = checkOptions(CATALOGUE_OPTIONS, options);
    const response = await this.#transport.request({
      path: "/search/catalogue",
      query: { place: call.place },
      ...callOptions(this.#transport, call),
    });
    return new Catalogue(
      lookupBody(
        response,
        "CatalogueResponse",
        {
          catalogue_version: "string",
          counts: "object",
          examples: "array",
        },
        ({ examples }) => {
          checkEach(
            "CatalogueExampleSentence",
            { text: "string" },
            examples as readonly unknown[],
            "/examples",
          );
        },
      ) as CatalogueResponse,
    );
  }

  /**
   * Every StatVar DFO Search serves, about 208,000, with each one's name, origins, Datasets and
   * sources, narrowed by `origin`, `source` and `dataset`. The client reads the whole list as
   * one Parquet file in one request and keeps the newest one it read, keyed by the sha256 the
   * response's `ETag` names. In Node a later call names that digest in `If-None-Match`, and the
   * server's 304 sends no bytes until the list changes. In a browser the browser's HTTP cache
   * revalidates the file, and a response whose bytes hash to the held table's digest is not
   * decoded again.
   * Concurrent calls share one request, which an aborted or timed-out call leaves running for
   * the others. The table load is bounded by the client's timeout, and a longer per-call
   * `timeout` does not extend it. The filters run on that list.
   *
   * An `origin` the deployment does not serve gives no items, `complete` false and the gap
   * `origin_not_served`. A `source` or `dataset` DFO holds with no StatVar gives an empty,
   * complete list. `complete` is also false when the server marks the table incomplete. A
   * filtered list carries the table's gaps, such as `labels_not_held`.
   *
   * @throws {InvalidRequestError} `origin` is not `dfo`, `data_commons` or `un`, or `source` or
   *   `dataset` is not a non-empty string (`invalid_argument`); no request is sent.
   * @throws {NotFoundError} DFO holds no such source or Dataset (`node_not_held`). The message
   *   names the nearest one held.
   * @throws {ContractError} The table route answered other than a 200 or a 304, a 200 with no
   *   `ETag` naming a sha256 digest, or a 304 to a request that sent no `If-None-Match`
   *   (`unexpected_response`).
   * @throws {ContractError} The bytes are not a Parquet table of the contract's shape, or a
   *   `source` or `dataset` filter meets a table that does not list the ones it holds
   *   (`contract_violation`).
   * @throws {ServerError} The bytes did not hash to the digest their `ETag` names on two
   *   downloads (`digest_mismatch`).
   * @throws {DfoTimeoutError} The call's `timeout` passed (`deadline_exceeded`). Hashing,
   *   decoding and filtering the table run on the main thread, where no timer can stop them, so
   *   the call checks its deadline again once the table is decoded and once the filters have run.
   *   A bound on wall-clock time would need that work moved off the main thread.
   */
  async statVars(options: StatVarsOptions = {}): Promise<StatVars> {
    const call = checkOptions(STAT_VARS_OPTIONS, options);
    const filters = checkStatVarFilters(call);
    const wait = callOptions(this.#transport, call);
    if (this.#transport.graphBaseUrl === null)
      warnV1("lookup.statVars", "graph", (warning) => {
        this.#transport.warn(warning);
      });
    const table = await this.#statVarTables.read(this.#transport, wait);
    const listed = selectStatVars(table, filters);
    checkStatVarDeadline(this.#transport, wait.deadline);
    return listed;
  }
}

/**
 * Refuses a dcid that would leave the node route or carry a query: an empty one, one holding a
 * control character, `?` or `#`, or one with a `.` or `..` segment, percent-encoded or not.
 *
 * @throws {InvalidRequestError} (`invalid_argument`).
 */
function checkDcid(dcid: string): void {
  const fault = controlFault(dcid);
  let problem: string;
  if (dcid === "") problem = "is empty";
  else if (fault !== null) problem = `holds ${fault}`;
  else if (/[?#]/.test(dcid)) problem = "holds a ? or a #";
  else if (hasDotSegment(dcid)) problem = "holds a . or .. segment";
  else return;
  throw clientError("invalid_argument", {
    detail: `The dcid ${problem}; pass one such as country/NGA.`,
  });
}
