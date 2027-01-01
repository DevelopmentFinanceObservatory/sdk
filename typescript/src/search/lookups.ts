/**
 * Lookups: the nodes of DFO's graph by name and by id, its code registry and the StatVars it
 * serves.
 *
 * `resolve`, `node`, `members` and `errorCode` return the frozen objects of
 * `core/lookup-results.ts`. A body must hold the members the client acts on, which tell it from a
 * problem document. A body that does not, and is a problem document, raises the class
 * `errorClassFor` gives its code, or `ContractError` (`contract_violation`) for a code the contract
 * does not map; any other body raises `contract_violation`. The client reads no more of it. An
 * options key a lookup does not take raises `InvalidRequestError` (`invalid_argument`) before any
 * request. `statVars` reads a Parquet table through `stat-vars.ts`.
 */

import { capped, clientError, problemAt200, REFUSAL_CODE } from "../core/errors.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { clientWarning, warnOnce } from "../core/warnings.ts";
import { isRecord, list, objects, strings, text } from "../core/json.ts";
import { Code, Match, Members, Node, NodeMember } from "../core/lookup-results.ts";
import type { CodeRegistryEntry } from "../core/lookup-results.ts";
import { controlFault, hasDotSegment, plural, quoted } from "../core/text.ts";
import { describing, traceIdOf } from "../core/trace.ts";
import { send, unexpected } from "../datasets/v2.ts";
import type { Transport } from "../http/transport.ts";
import type { NameLookup, NodeDetail } from "../wire.ts";
import {
  checkStatVarDeadline,
  checkStatVarFilters,
  selectStatVars,
  StatVarTableReader,
} from "./stat-vars.ts";
import type { StatVarOrigin, StatVars } from "./stat-vars.ts";

/** A lookup's cancellation and timeout. */
export type LookupOptions = {
  readonly signal?: AbortSignal;
  /** The longest the whole call takes, retries included, in milliseconds; `Infinity` for no
   *  bound. The client's `timeout` by default, else none; each attempt also stops at the
   *  client's `attemptTimeout`. */
  readonly timeout?: number;
};

export type StatVarsOptions = LookupOptions & {
  /** Keeps the StatVars served under this origin group. */
  readonly origin?: StatVarOrigin;
  /** Keeps the StatVars a Dataset of this source holds, a source dcid such as `source/OECD`. */
  readonly source?: string;
  /** Keeps the StatVars this Dataset holds, such as one of a StatVar's `datasets`. */
  readonly dataset?: string;
};

/** How the members of a node relate to it: the places or parties a group `includes`, the nodes
 *  one level below it (`child`), the codes of a code system (`code`), the variables of a source or
 *  dataset (`variable`), or its datasets (`dataset`). */
export type NodeRelation = "includes" | "child" | "code" | "variable" | "dataset";

export type MembersOptions = LookupOptions & {
  /** `includes` by default. */
  readonly relation?: NodeRelation;
  /** Reads the membership on this date, `YYYY-MM-DD`. It goes with `includes` alone, and a group
   *  whose authority records no membership dates refuses it. */
  readonly asOf?: string;
  /** Which of a group's members to list, such as `territories`; its countries by default. It goes
   *  with `includes` alone. */
  readonly projection?:
    "countries" | "other_states" | "territories" | "former_states" | "institutions" | (string & {});
};

const RESOLVE_OPTIONS = declareOptions<LookupOptions>("client.lookup.resolve", {
  signal: true,
  timeout: true,
});
const NODE_OPTIONS = declareOptions<LookupOptions>("client.lookup.node", {
  signal: true,
  timeout: true,
});
const MEMBERS_OPTIONS = declareOptions<MembersOptions>("client.lookup.members", {
  signal: true,
  timeout: true,
  relation: true,
  asOf: true,
  projection: true,
});
const ERROR_CODE_OPTIONS = declareOptions<LookupOptions>("client.lookup.errorCode", {
  signal: true,
  timeout: true,
});
const STAT_VARS_OPTIONS = declareOptions<StatVarsOptions>("client.lookup.statVars", {
  signal: true,
  timeout: true,
  origin: true,
  source: true,
  dataset: true,
});

const NODE_PATH = "/graph/node";
/** The most names one lookup takes, and the most characters of a name. */
const NAMES_MAX = 25;
const NAME_MAX = 200;
/** The most members the API lists on a page. */
const MEMBERS_PAGE = 500;

/** What went wrong with a body, and the pointer of the member at fault. */
type Fault = { readonly detail: string; readonly pointer: string };

/** The fault of a node at `pointer` that lacks a member the client reads, or null. */
function nodeFault(
  value: unknown,
  pointer: string,
  members: readonly string[] = ["id", "kind", "label", "origin"],
): Fault | null {
  if (!isRecord(value))
    return { detail: `The node at ${pointer || "/"} is not an object.`, pointer };
  const lacked = members.find((member) => typeof value[member] !== "string");
  return lacked === undefined
    ? null
    : {
        detail: `The node at ${pointer || "/"} holds no text at ${lacked}.`,
        pointer: `${pointer}/${lacked}`,
      };
}

/** The first fault among the nodes of an array at `pointer`, or null. */
const nodesFault = (nodes: readonly unknown[], pointer: string, members?: readonly string[]) =>
  nodes.reduce<Fault | null>(
    (found, node, index) => found ?? nodeFault(node, `${pointer}/${index}`, members),
    null,
  );

/** The fault of a name lookup's body for `count` names, or null. */
function matchesFault(body: Readonly<Record<string, unknown>>, count: number): Fault | null {
  const items = body["items"];
  if (!Array.isArray(items)) {
    return { detail: "The lookup of names lists no items.", pointer: "/items" };
  }
  if (items.length !== count) {
    return {
      detail: `The lookup of ${plural(count, "name")} lists ${plural(items.length, "result")}.`,
      pointer: "/items",
    };
  }
  for (const [index, item] of (items as unknown[]).entries()) {
    const pointer = `/items/${index}`;
    if (!isRecord(item) || typeof item["name"] !== "string" || typeof item["status"] !== "string") {
      return { detail: `The result at ${pointer} names no name and status.`, pointer };
    }
    const { node, choices, near_matches: near } = item;
    const fault =
      (node == null ? null : nodeFault(node, `${pointer}/node`)) ??
      (choices === undefined ? null : nodesFault(list(choices), `${pointer}/choices`)) ??
      (near === undefined ? null : nodesFault(list(near), `${pointer}/near_matches`));
    if (fault !== null) return fault;
  }
  return null;
}

/** The fault of a page of members, or null. A next token among those already `asked` would have
 *  the pages read without end. */
function membersFault(
  body: Readonly<Record<string, unknown>>,
  asked: ReadonlySet<string>,
): Fault | null {
  const items = body["items"];
  if (!Array.isArray(items)) {
    return { detail: "The page of members lists no items.", pointer: "/items" };
  }
  const next = text(body["next_page_token"]);
  if (next !== null && asked.has(next)) {
    return {
      detail: "The page of members names a page already read as the next.",
      pointer: "/next_page_token",
    };
  }
  return nodesFault(items, "/items", ["id", "label"]);
}

/**
 * Refuses an id that is empty, holds a control character, `?` or `#`, or has a `.` or `..`
 * segment, percent-encoded or not.
 *
 * @throws {InvalidRequestError} (`invalid_argument`).
 */
function checkNodeId(id: unknown): asserts id is string {
  if (typeof id !== "string") {
    throw clientError("invalid_argument", {
      detail: `A node's id is text such as country/NGA, not ${quoted(id)}.`,
    });
  }
  const fault = controlFault(id);
  let problem: string;
  if (id === "") problem = "is empty";
  else if (fault !== null) problem = `holds ${fault}`;
  else if (/[?#]/.test(id)) problem = "holds a ? or a #";
  else if (hasDotSegment(id)) problem = "holds a . or .. segment";
  else return;
  throw clientError("invalid_argument", {
    detail: `The node id ${problem}; pass one such as country/NGA.`,
  });
}

/**
 * The registry entry a response body holds.
 *
 * @throws {ContractError} The body is not an object with a string `code` and an array `mappings`
 *   (`contract_violation`), with the pointer of the member at fault.
 * @throws {DfoError} The body is a problem document.
 */
function codeEntryOf(body: unknown, traceId: string | null): CodeRegistryEntry {
  const fault = entryFault(body);
  // The rest of the entry is the server's, which the type describes and the client does not check.
  if (fault === null) return body as CodeRegistryEntry;
  throw problemAt200(body, traceId) ?? clientError("contract_violation", { ...fault, traceId });
}

/** The first member of a registry entry the client reads that `body` lacks, or null. */
function entryFault(body: unknown): Fault | null {
  if (!isRecord(body)) {
    return { detail: "The CodeRegistryEntry at / is not an object.", pointer: "" };
  }
  const upgrade =
    "which CodeRegistryEntry requires and this client acts on. Upgrade the client, or report the " +
    "trace id.";
  for (const [member, type, reads] of [
    ["code", "string", typeof body["code"] === "string"],
    ["mappings", "array", Array.isArray(body["mappings"])],
  ] as const) {
    const pointer = `/${member}`;
    const value = body[member];
    if (value === undefined || value === null) {
      return { detail: `The response has no ${member} at /, ${upgrade}`, pointer };
    }
    if (!reads) {
      return { detail: `The ${member} at ${pointer} is not a JSON ${type}, ${upgrade}`, pointer };
    }
  }
  return null;
}

/** A lookup's signal, and its deadline from its `timeout`, else the client's. */
const callOptions = (transport: Transport, { signal, timeout }: LookupOptions) => ({
  signal,
  deadline: transport.callDeadline(timeout),
});

/** The lookups: names to graph nodes, a node by its id, a node's members, a code's registry entry,
 *  and the StatVars DFO serves. */
export class Lookup {
  readonly #transport: Transport;
  /** The newest StatVar table read, which a call that downloads the same bytes reuses. */
  readonly #statVarTables = new StatVarTableReader();

  /** @internal Lookups come from `client.lookup`. The client calls this constructor. */
  constructor(transport: Transport) {
    this.#transport = transport;
  }

  /** The lookups' calls, as `<Lookup: resolve(names), node(id), …>`. */
  toString(): string {
    return "<Lookup: resolve(names), node(id), members(id), errorCode(code), statVars()>";
  }

  /** Node's `console.log` and `util.inspect` show the lookups as `String(client.lookup)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  /** The body of `GET path`, once `faultOf` finds no fault in it.
   *
   *  @throws {ContractError} The body is not an object, or has a fault (`contract_violation`).
   *  @throws {DfoError} The server refused the request, or the body is a problem document. */
  async #read(
    path: string,
    query: readonly (readonly [name: string, value: string | undefined])[],
    { signal, deadline }: { signal: AbortSignal | undefined; deadline: number },
    faultOf: (body: Readonly<Record<string, unknown>>) => Fault | null,
  ): Promise<Readonly<Record<string, unknown>>> {
    const url = new URL(`${this.#transport.baseUrl.href}${path}`);
    for (const [name, value] of query) {
      if (value !== undefined) url.searchParams.append(name, value);
    }
    const sent = await send(this.#transport, "GET", url, { signal, deadline });
    if (sent.response.status !== 200) throw unexpected(sent, "GET");
    let body: unknown;
    try {
      body = sent.response.json();
    } catch {
      body = undefined;
    }
    const fault = isRecord(body)
      ? faultOf(body)
      : { detail: `${url.pathname} answered a body that is not a JSON object.`, pointer: "" };
    if (fault === null) return body as Readonly<Record<string, unknown>>;
    const traceId = traceIdOf(sent.response.headers, body);
    throw problemAt200(body, traceId) ?? clientError("contract_violation", { ...fault, traceId });
  }

  /**
   * Resolves names, such as "Nigeria" or "Sahel", to nodes of the graph: places, groups,
   * organisations and publishers' codes. One to 25 names resolve in one request, with one `Match`
   * per name in their order. An ambiguous name and a name DFO does not hold raise nothing: read
   * `match.status`. `entities` takes a `Match` whose status is `found`.
   *
   * @throws {InvalidRequestError} `names` is not an array of 1 to 25 names of 1 to 200 characters
   *   each (`invalid_argument`); no request is sent.
   */
  async resolve(names: readonly string[], options: LookupOptions = {}): Promise<Match[]> {
    const call = checkOptions(RESOLVE_OPTIONS, options);
    // Read as unknown: a JavaScript caller's names need not hold the declared types.
    const given: unknown = names;
    if (!Array.isArray(given) || given.length < 1 || given.length > NAMES_MAX) {
      throw clientError("invalid_argument", {
        detail:
          `resolve takes an array of 1 to ${NAMES_MAX} names, such as ["Kenya"], not ` +
          `${Array.isArray(given) ? given.length : quoted(given)}.`,
      });
    }
    for (const name of given as unknown[]) {
      const length = typeof name === "string" ? Array.from(name).length : 0;
      if (length < 1 || length > NAME_MAX) {
        throw clientError("invalid_argument", {
          detail: `A name is text of 1 to ${NAME_MAX} characters, not ${capped(quoted(name))}.`,
        });
      }
    }
    const body = await this.#read(
      NODE_PATH,
      names.map((name) => ["name", name] as const),
      callOptions(this.#transport, call),
      (read) => matchesFault(read, names.length),
    );
    return (body["items"] as NameLookup["items"]).map((item) => new Match(item));
  }

  /**
   * One node of the graph by its id, such as `country/NGA`. `raw` also holds its
   * `documentation`, `coverage` and `neighbours`, where the graph has them.
   *
   * @throws {InvalidRequestError} The id is empty, has a `.` or `..` segment, or holds `?`, `#`
   *   or a control character (`invalid_argument`); no request is sent.
   * @throws {NotFoundError} The graph holds no node with that id (`not_found`).
   */
  async node(id: string, options: LookupOptions = {}): Promise<Node> {
    const call = checkOptions(NODE_OPTIONS, options);
    checkNodeId(id);
    const body = await this.#read(
      `${NODE_PATH}/detail`,
      [["id", id]],
      callOptions(this.#transport, call),
      (read) => nodeFault(read, ""),
    );
    // The body holds the members `nodeFault` checks; the rest is the server's, as the type says.
    return new Node(body as NodeDetail);
  }

  /**
   * The members of a node, such as the countries of a group or the codes of a code system, from
   * every page of the listing. `gaps` names what the listing lacks, and is empty when it is whole.
   *
   * @throws {InvalidRequestError} The id is empty, has a `.` or `..` segment, or holds `?`, `#`
   *   or a control character (`invalid_argument`), and no request is sent; or the node takes no
   *   such `relation`, `asOf` or `projection` (`request_invalid`).
   * @throws {NotFoundError} The graph holds no node with that id (`not_found`).
   */
  async members(id: string, options: MembersOptions = {}): Promise<Members> {
    const {
      relation = "includes",
      asOf,
      projection,
      ...call
    } = checkOptions(MEMBERS_OPTIONS, options);
    checkNodeId(id);
    const wait = callOptions(this.#transport, call);
    const items: NodeMember[] = [];
    const gaps = new Set<string>();
    let count: number | null = null;
    let token: string | undefined;
    const asked = new Set<string>();
    do {
      if (token !== undefined) asked.add(token);
      const body = await this.#read(
        `${NODE_PATH}/members`,
        [
          ["id", id],
          ["relation", relation],
          ["as_of", asOf],
          ["projection", projection],
          ["page_size", String(MEMBERS_PAGE)],
          ["page_token", token],
        ],
        wait,
        (read) => membersFault(read, asked),
      );
      for (const item of objects(body["items"])) {
        items.push(
          new NodeMember({
            id: item["id"] as string,
            label: item["label"] as string,
            code: text(item["code"]),
            parent: text(item["parent"]),
          }),
        );
      }
      for (const gap of strings(body["gaps"])) gaps.add(gap);
      if (count === null && Number.isInteger(body["count"])) count = body["count"] as number;
      token = text(body["next_page_token"]) ?? undefined;
    } while (token !== undefined);
    return new Members({ items, count, gaps: [...gaps] });
  }

  /**
   * The registry entry for one of DFO's own error or warning codes, such as `dataset_unknown`:
   * what a refusal or warning code means. The registry sits at the API host's root, the page an
   * error's `docsUrl` names. It does not look up a publisher's codes,
   * which `resolve` finds.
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
    return describing(
      response.traceId,
      () => new Code(codeEntryOf(response.body, response.traceId)),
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

  /**
   * Every StatVar DFO Search serves, about 208,000, with each one's name, origins, Datasets and
   * sources, narrowed by `origin`, `source` and `dataset`. The client downloads the whole list as
   * one Parquet file, and keeps the newest one it decoded by the sha256 of its bytes, so a
   * download of the same bytes is not decoded again. Concurrent calls share one download, which an
   * aborted or timed-out call leaves running for the others. The download is bounded by the
   * client's timeout, and a longer per-call `timeout` does not extend it. The filters run on that
   * list.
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
   * @throws {ContractError} `GET /v2/graph/node` answered no redirect to a signed download
   *   (`unexpected_response`), the bytes are not a Parquet table of the contract's shape, or a
   *   `source` or `dataset` filter meets a table that does not list the ones it holds
   *   (`contract_violation`).
   * @throws {DfoTimeoutError} The call's `timeout` passed (`deadline_exceeded`). Hashing,
   *   decoding and filtering the table run on the main thread, where no timer can stop them, so
   *   the call checks its deadline again once the table is decoded and once the filters have run.
   *   A bound on wall-clock time would need that work moved off the main thread.
   */
  async statVars(options: StatVarsOptions = {}): Promise<StatVars> {
    const call = checkOptions(STAT_VARS_OPTIONS, options);
    const filters = checkStatVarFilters(call);
    const wait = callOptions(this.#transport, call);
    const table = await this.#statVarTables.read(this.#transport, wait);
    const listed = selectStatVars(table, filters);
    checkStatVarDeadline(this.#transport, wait.deadline);
    return listed;
  }
}
