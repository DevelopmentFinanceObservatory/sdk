/**
 * The StatVars DFO Search serves, read from the server's StatVar table.
 *
 * `GET /graph/variables/table` answers a Parquet file with one row per StatVar: `stat_var`,
 * `name`, `origins`, `datasets` and `sources`. Its key-value metadata holds `built_from`, `gaps`,
 * `origins_served`, `complete`, `sources_held` and `datasets_held`. The weak `ETag`
 * `W/"<digest>"` names the lower-case sha256 hex of the file's bytes before any content
 * encoding, and a request whose `If-None-Match` names the current digest answers 304 with no
 * body. The client keeps the newest table it decoded, keyed by digest, so a call the server
 * answers with that digest decodes nothing, and concurrent calls share one request. The
 * `origin`, `source` and `dataset` filters run on the held table, so a filtered list never
 * disagrees with the whole one.
 */

import { parquetRead } from "hyparquet";

import { inBrowser } from "../config/keys.ts";
import { capped, clientError, DfoError, NotFoundError, serverCode } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { nearest } from "../core/nearest.ts";
import { inline } from "../core/text.ts";
import { DIGEST_MISMATCH, DOWNLOAD_STALL_MS } from "../datasets/fetch.ts";
import type { Wait } from "../datasets/operation.ts";
import { PARQUET_COMPRESSORS, readParquet } from "../datasets/parquet.ts";
import type { ColumnType, ParquetFile } from "../datasets/parquet.ts";
import { passedDeadline } from "../http/transport.ts";
import type { Transport } from "../http/transport.ts";
import type { StatVarsOptions } from "./lookups.ts";

/** The origin groups a StatVar is served under. */
export type StatVarOrigin = "dfo" | "data_commons" | "un";

const ORIGINS: ReadonlySet<string> = new Set<StatVarOrigin>(["dfo", "data_commons", "un"]);

/** The filters `client.lookup.statVars` applies to the table. */
export type StatVarFilters = {
  readonly [K in "origin" | "source" | "dataset"]?: StatVarsOptions[K] | undefined;
};

const TABLE_PATH = "/graph/variables/table";
/** The most decoded bytes the table's body may hold. The list of 207,678 StatVars is 5.1 MB. */
const TABLE_MAX_BYTES = 256 * 2 ** 20;

const ORIGIN_NOT_SERVED = "origin_not_served";

const INSPECT = Symbol.for("nodejs.util.inspect.custom");
const LINE_MAX = 180;

/** One StatVar DFO Search serves. */
export class StatVar {
  /** The StatVar's id, such as `Amount_Debt_Service_Nominal`. */
  readonly dcid: string;
  /** Its label, or null where the server holds none. */
  readonly name: string | null;
  /** The origin groups serving it: `dfo`, `data_commons` or `un`. */
  readonly origins: readonly string[];
  /** The Datasets holding it, each a ref the `dataset` filter accepts. Empty for a StatVar no
   *  Dataset holds, such as a conversion recipe's. */
  readonly datasets: readonly string[];
  /** The sources those Datasets come from, each a dcid the `source` filter accepts. */
  readonly sources: readonly string[];

  /** @internal StatVars come from `client.lookup.statVars`. The lists must be frozen. */
  constructor(
    dcid: string,
    name: string | null,
    origins: readonly string[],
    datasets: readonly string[],
    sources: readonly string[],
  ) {
    this.dcid = dcid;
    this.name = name;
    this.origins = origins;
    this.datasets = datasets;
    this.sources = sources;
    Object.freeze(this);
  }

  /** `Debt service  Amount_Debt_Service  (dfo, data_commons)`, the name left out when there is
   *  none. */
  toString(): string {
    const named = this.name ? `${this.name}  ${this.dcid}` : this.dcid;
    return clippedLine(`${named}  (${this.origins.join(", ")})`);
  }

  /** Node's `console.log` and `util.inspect` show the StatVar as `String(statVar)` does. */
  [INSPECT](): string {
    return this.toString();
  }
}

/** The StatVars a `client.lookup.statVars` call lists, with how far the list is whole. */
export class StatVars {
  /** One per StatVar, in dcid order. */
  readonly items: readonly StatVar[];
  /** True when `items` holds every StatVar the filters keep. False when the server marks the
   *  table incomplete, and with an origin the deployment does not serve, which gives no items
   *  and the gap `origin_not_served`. */
  readonly complete: boolean;
  /** The code of each way the list or its names fall short: the table's gaps, such as
   *  `labels_not_held` when some StatVar has no name because no table the server reads holds
   *  one, on every list, filtered or not, and `origin_not_served` as above. */
  readonly gaps: readonly string[];
  /** The count of StatVars the filters keep, or null when the list is not complete. */
  readonly total: number | null;
  /** The build of each table the list was read from, such as `origin_catalogue`. */
  readonly builtFrom: Readonly<Record<string, string>>;
  /** The origin groups the deployment serves, in the order `dfo`, `data_commons`, `un`. */
  readonly originsServed: readonly string[];

  /** @internal Lists come from `client.lookup.statVars`. Every value must be frozen. */
  constructor(fields: {
    items: readonly StatVar[];
    complete: boolean;
    gaps: readonly string[];
    builtFrom: Readonly<Record<string, string>>;
    originsServed: readonly string[];
  }) {
    this.items = fields.items;
    this.complete = fields.complete;
    this.gaps = fields.gaps;
    this.total = fields.complete ? fields.items.length : null;
    this.builtFrom = fields.builtFrom;
    this.originsServed = fields.originsServed;
    Object.freeze(this);
  }

  /** `207,678 StatVars, complete`, then `; gaps: ` and the gap codes when there are some. */
  toString(): string {
    const count = this.items.length;
    const counted = `${count.toLocaleString("en-US")} StatVar${count === 1 ? "" : "s"}`;
    const gaps = this.gaps.length > 0 ? `; gaps: ${this.gaps.join(", ")}` : "";
    return clippedLine(`${counted}, ${this.complete ? "complete" : "incomplete"}${gaps}`);
  }

  /** Node's `console.log` and `util.inspect` show the list as `String(statVars)` does. */
  [INSPECT](): string {
    return this.toString();
  }
}

/** `text` on one line of at most `LINE_MAX` characters, counted as code points. */
function clippedLine(text: string): string {
  const characters = Array.from(inline(text));
  if (characters.length <= LINE_MAX) return characters.join("");
  return `${characters
    .slice(0, LINE_MAX - 1)
    .join("")
    .trimEnd()}…`;
}

/** A decoded StatVar table: every StatVar it holds and what its metadata says. */
export type StatVarTable = {
  readonly digest: string;
  readonly items: readonly StatVar[];
  readonly complete: boolean;
  readonly gaps: readonly string[];
  readonly builtFrom: Readonly<Record<string, string>>;
  readonly originsServed: readonly string[];
  /** Every source and Dataset the `source` and `dataset` filters accept, or null for a table
   *  that does not list them. */
  readonly sourcesHeld: ReadonlySet<string> | null;
  readonly datasetsHeld: ReadonlySet<string> | null;
};

/**
 * The filters of a `statVars` call, checked before any request.
 *
 * @throws {InvalidRequestError} `origin` is not `dfo`, `data_commons` or `un`, or `source` or
 *   `dataset` is not a non-empty string (`invalid_argument`).
 */
export function checkStatVarFilters({
  origin,
  source,
  dataset,
}: { readonly [K in keyof StatVarFilters]?: unknown }): StatVarFilters {
  if (origin !== undefined && !(typeof origin === "string" && ORIGINS.has(origin))) {
    throw clientError("invalid_argument", {
      detail: `origin is ${shown(origin)}; pass one of ${[...ORIGINS].join(", ")}.`,
    });
  }
  if (source !== undefined && !isRef(source)) {
    throw clientError("invalid_argument", {
      detail: `source is ${shown(source)}; pass a source dcid such as source/OECD.`,
    });
  }
  if (dataset !== undefined && !isRef(dataset)) {
    throw clientError("invalid_argument", {
      detail: `dataset is ${shown(dataset)}. Pass a Dataset ref that GET /api/graph/sources lists.`,
    });
  }
  return { origin: origin as StatVarOrigin | undefined, source, dataset };
}

const isRef = (value: unknown): value is string => typeof value === "string" && value !== "";

const shown = (value: unknown): string =>
  capped(typeof value === "string" ? JSON.stringify(value) : String(value));

/**
 * The StatVars of `table` that `filters` keep.
 *
 * @throws {NotFoundError} The table holds no such source or dataset (`node_not_held`).
 * @throws {ContractError} The table does not list the sources or Datasets it holds, so a filter
 *   on one cannot tell a ref it does not know from one with no StatVars (`contract_violation`).
 */
export function selectStatVars(table: StatVarTable, filters: StatVarFilters): StatVars {
  const { origin, source, dataset } = filters;
  const { builtFrom, originsServed } = table;
  if (source !== undefined) checkHeld("source", source, table.sourcesHeld);
  if (dataset !== undefined) checkHeld("dataset", dataset, table.datasetsHeld);
  if (origin !== undefined && !originsServed.includes(origin)) {
    return new StatVars({
      items: Object.freeze([]),
      complete: false,
      gaps: Object.freeze([
        ...table.gaps.filter((gap) => gap !== ORIGIN_NOT_SERVED),
        ORIGIN_NOT_SERVED,
      ]),
      builtFrom,
      originsServed,
    });
  }
  if (origin === undefined && source === undefined && dataset === undefined) {
    const { items, complete, gaps } = table;
    return new StatVars({ items, complete, gaps, builtFrom, originsServed });
  }
  const items = Object.freeze(
    table.items.filter(
      (item) =>
        (origin === undefined || item.origins.includes(origin)) &&
        (source === undefined || item.sources.includes(source)) &&
        (dataset === undefined || item.datasets.includes(dataset)),
    ),
  );
  // The table's gaps describe the deployment, so a filtered list carries them as served.
  return new StatVars({
    items,
    complete: table.complete,
    gaps: table.gaps,
    builtFrom,
    originsServed,
  });
}

/** @throws {NotFoundError} `held` lacks `ref` (`node_not_held`), naming the nearest held. */
function checkHeld(
  filter: "source" | "dataset",
  ref: string,
  held: ReadonlySet<string> | null,
): void {
  if (held === null) {
    throw clientError("contract_violation", {
      detail:
        `The StatVar table lists no ${filter}s_held, so a ${filter} it holds no StatVars for ` +
        "cannot be told from one DFO does not hold. Filter the list's items yourself.",
    });
  }
  if (held.has(ref)) return;
  const near = nearest(ref, held);
  const hint =
    near === undefined
      ? "GET /api/graph/sources lists the sources and Datasets DFO holds"
      : `did you mean ${JSON.stringify(near)}?`;
  throw new NotFoundError({
    code: serverCode("node_not_held"),
    detail: `DFO holds no ${filter} ${capped(JSON.stringify(ref))}; ${hint}`,
  });
}

/** A weak or strong entity tag naming a sha256 hex digest. */
const DIGEST_TAG = /^(?:W\/)?"([0-9a-f]{64})"$/;

/**
 * Reads the newest StatVar table and holds it, one per client. Calls share one load. A call
 * that finds a load in flight waits for it, and one that finds none starts one. The shared load
 * runs under the client's own `timeout` and `attemptTimeout` and under no caller's `signal` or
 * `timeout`. Each caller, the first included, races its own `signal` and deadline against the
 * load and rejects alone when they end the wait. When every caller has left, the load runs on
 * and holds its table, so the next call finds it. A load starts only once the one before it has
 * settled, so the table it holds is never older than the held one.
 */
export class StatVarTableReader {
  #held: StatVarTable | undefined;
  #loading: Promise<StatVarTable> | undefined;

  /**
   * The newest StatVar table. It is the held one when the server says it is current, and
   * otherwise the table the server sent, decoded.
   *
   * @throws {ContractError} The route answered other than a 200 or a 304, a 200 with no `ETag`
   *   naming a sha256 hex digest, or a 304 to a request that named no table (`unexpected_response`).
   * @throws {ContractError} The bytes are not a Parquet table of the contract's columns and
   *   metadata (`contract_violation`).
   * @throws {DfoTimeoutError} The caller's own timeout passed while it waited on the table
   *   (`deadline_exceeded`). An aborted `signal` rejects with its reason.
   * @throws {DfoTimeoutError} The load ran past the client's own timeout, so it holds no table
   *   (`deadline_exceeded`).
   * @throws {ServerError} The bytes did not hash to their `ETag`'s digest on two downloads
   *   (`digest_mismatch`).
   */
  read(transport: Transport, wait: Wait): Promise<StatVarTable> {
    // A call that is already out of time starts and joins no load.
    wait.signal?.throwIfAborted();
    if (wait.deadline <= transport.now()) return Promise.reject(timedOut());
    let loading = this.#loading;
    if (loading === undefined) {
      const started = this.#load(transport, { deadline: transport.callDeadline() })
        .then((table) => {
          this.#held = table;
          return table;
        })
        .finally(() => {
          this.#loading = undefined;
        });
      this.#loading = loading = started;
    }
    return raced(transport, loading, wait);
  }

  /**
   * The table one load reads, in one request unless the server's answer sends it back. In Node
   * the request names the held table's digest in `If-None-Match`, so a 304 returns the held
   * table. A browser revalidates through its own HTTP cache, and a header set by hand would
   * skip that cache, so a browser request names none. In either runtime, every 200's bytes are
   * hashed, and a 200 whose bytes hash to the held table's digest returns it undecoded. A 304
   * that names a table the client no longer holds sends the request once more. Bytes that miss
   * their digest send it once more past the browser's HTTP cache, which may hold them stale.
   */
  async #load(transport: Transport, wait: Wait): Promise<StatVarTable> {
    const graph = transport.graphBaseUrl;
    if (graph !== null) {
      const data = await indicatorBytes(transport, graph, wait);
      const digest = await sha256Hex(data);
      return this.#held?.digest === digest ? this.#held : decodeStatVarTable(data, digest);
    }
    const held = this.#held;
    let ask = held !== undefined && !inBrowser() ? held.digest : undefined;
    let mismatched = 0;
    for (;;) {
      const response = await transport.requestRaw({
        path: TABLE_PATH,
        ...wait,
        maxBytes: TABLE_MAX_BYTES,
        bodyStall: DOWNLOAD_STALL_MS,
        notModified: true,
        ...(ask === undefined ? {} : { headers: { "if-none-match": `W/"${ask}"` } }),
        ...(mismatched === 0 || !inBrowser() ? {} : { cache: "reload" as const }),
      });
      const { status, headers } = response;
      const tagged = DIGEST_TAG.exec(headers.get("etag") ?? "")?.[1];
      if (status === 304) {
        if (held !== undefined && ask !== undefined && tagged === held.digest) return held;
        if (ask === undefined) {
          throw clientError("unexpected_response", {
            status,
            detail: `${TABLE_PATH} answered 304 to a request that names no table the client holds.`,
          });
        }
        // The server matched a table the client no longer holds, so it asks for the bytes.
        ask = undefined;
        continue;
      }
      if (status !== 200 || tagged === undefined) {
        throw clientError("unexpected_response", {
          status,
          detail:
            status === 200
              ? `${TABLE_PATH} answered with no ETag naming the table's sha256 digest.`
              : `${TABLE_PATH} answered HTTP ${status}, not a 200 or a 304.`,
        });
      }
      const found = await sha256Hex(response.body);
      // A timer fires only between tasks, so a load past its deadline holds nothing.
      checkStatVarDeadline(transport, wait.deadline);
      if (found === tagged) {
        if (held?.digest === found) return held;
        const decoded = await decodeStatVarTable(response.body, found);
        checkStatVarDeadline(transport, wait.deadline);
        return decoded;
      }
      mismatched += 1;
      if (mismatched > 1) {
        throw clientError(DIGEST_MISMATCH, {
          detail: `The StatVar table hashes to ${found}, not the ${tagged} its ETag names.`,
        });
      }
    }
  }
}

/** The indicator table's bytes. A download that fails retryably asks the route for a fresh signed
 *  URL, once, within the wait's deadline. */
async function indicatorBytes(
  transport: Transport,
  graph: URL,
  wait: Wait,
): Promise<Uint8Array<ArrayBuffer>> {
  const url = `${graph.href.replace(/\/$/, "")}/graph/node?kind=indicator&format=parquet`;
  let failure: DfoError | undefined;
  for (let round = 0; round < 2; round += 1) {
    const file = await transport.locate({ url, ...wait, maxBytes: TABLE_MAX_BYTES });
    if (file.data !== undefined)
      throw clientError("unexpected_response", {
        detail: "The indicator table did not return a signed download.",
      });
    try {
      return await transport.fetchSigned(file.signed, {
        ...wait,
        attemptTimeout: wait.attemptTimeout ?? Infinity,
        stall: DOWNLOAD_STALL_MS,
        follow: file.follow,
        maxBytes: TABLE_MAX_BYTES,
      });
    } catch (error) {
      if (!(error instanceof DfoError) || !error.retryable || passedDeadline(error)) throw error;
      failure = error;
    }
  }
  throw failure!;
}

/**
 * Waits for `loading` or for the caller's own end of the wait. The caller's `signal` aborting
 * rejects with the signal's reason, and its deadline passing rejects with `deadline_exceeded`.
 * Either leaves `loading` running for the calls that share it.
 */
async function raced<T>(transport: Transport, loading: Promise<T>, wait: Wait): Promise<T> {
  const { signal, deadline } = wait;
  signal?.throwIfAborted();
  if (signal === undefined && deadline === Infinity) return loading;
  let stop: (error: unknown) => void = () => undefined;
  const stopped = new Promise<never>((_resolve, reject) => {
    stop = reject;
  });
  const onAbort = (): void => {
    stop(signal?.reason);
  };
  let timer: ReturnType<typeof setTimeout> | undefined;
  const arm = (): void => {
    const remaining = deadline - transport.now();
    if (remaining <= 0) {
      stop(timedOut());
      return;
    }
    // A timer holds at most 2^31 - 1 ms, so a longer wait arms another when it fires.
    timer = setTimeout(arm, Math.min(Math.ceil(remaining), MAX_TIMER_MS));
  };
  signal?.addEventListener("abort", onAbort, { once: true });
  if (deadline !== Infinity) arm();
  try {
    const value = await Promise.race([loading, stopped]);
    // A timer fires only between tasks, so hashing and decoding the table can run past it.
    checkStatVarDeadline(transport, deadline);
    return value;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

/**
 * Rejects a call whose deadline has passed. The table is hashed, decoded and filtered on the
 * main thread, where no timer interrupts the work, so a call checks its deadline once that work
 * is done. Bounding the call's wall-clock time would need the work moved off the main thread.
 *
 * @throws {DfoTimeoutError} The deadline has passed (`deadline_exceeded`).
 */
export function checkStatVarDeadline(transport: Transport, deadline: number): void {
  if (deadline <= transport.now()) throw timedOut();
}

const timedOut = () =>
  clientError("deadline_exceeded", {
    detail: `The call to ${TABLE_PATH} ran past its timeout.`,
  });

const MAX_TIMER_MS = 2 ** 31 - 1;

async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes as BufferSource));
  return Array.from(hash, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

const STRING_TYPE: ColumnType = { kind: "string" };
const LIST_TYPE: ColumnType = { kind: "list", item: STRING_TYPE };
const COLUMNS: Readonly<Record<string, ColumnType>> = {
  stat_var: STRING_TYPE,
  name: STRING_TYPE,
  origins: LIST_TYPE,
  datasets: LIST_TYPE,
  sources: LIST_TYPE,
};

/**
 * Decodes the StatVar table's bytes. The columns decode column by column, through hyparquet's
 * `onChunk`, which skips assembling rows.
 *
 * @throws {ContractError} The bytes are not a Parquet file, a column or a metadata key is
 *   missing (`sources_held` and `datasets_held` may be absent), a column or key has another type,
 *   `complete` is neither `"true"` nor `"false"`, a cell or list item is null where the table
 *   admits none, or a row names a dataset or source its `datasets_held` or `sources_held` lacks
 *   (`contract_violation`).
 */
export async function decodeStatVarTable(bytes: Uint8Array, digest: string): Promise<StatVarTable> {
  const file = readTableFile(bytes);
  for (const [name, type] of Object.entries(COLUMNS)) {
    const column = file.columns.find((held) => held.name === name);
    if (column === undefined || JSON.stringify(column.type) !== JSON.stringify(type)) {
      throw clientError("contract_violation", {
        detail:
          column === undefined
            ? `The StatVar table has no column ${name}.`
            : `The StatVar table's column ${name} is not of type ${type.kind === "list" ? "list<string>" : "string"}.`,
      });
    }
  }
  const metadata = new Map(
    (file.metadata.key_value_metadata ?? []).map(({ key, value }) => [key, value]),
  );
  const builtFrom = metadataJson(metadata, "built_from", "an object of strings", (value) =>
    isRecord(value) && Object.values(value).every((build) => typeof build === "string")
      ? Object.freeze({ ...(value as Record<string, string>) })
      : undefined,
  );
  const stringList = (key: string): readonly string[] =>
    metadataJson(metadata, key, "an array of strings", stringsOf);
  const heldSet = (key: string): ReadonlySet<string> | null =>
    metadata.has(key) ? new Set(stringList(key)) : null;
  const gaps = stringList("gaps");
  const originsServed = stringList("origins_served");
  const sourcesHeld = heldSet("sources_held");
  const datasetsHeld = heldSet("datasets_held");
  const complete = metadata.get("complete");
  if (complete !== "true" && complete !== "false") {
    throw metadataFault("complete", '"true" or "false"');
  }

  const rows = file.rows;
  const columns = Object.fromEntries(
    Object.keys(COLUMNS).map((name) => [name, new Array<unknown>(rows)]),
  );
  try {
    await parquetRead({
      compressors: PARQUET_COMPRESSORS,
      file: file.buffer,
      columns: Object.keys(COLUMNS),
      onChunk: ({ columnName, columnData, rowStart }) => {
        const target = columns[columnName];
        if (target === undefined) return;
        for (let at = 0; at < columnData.length; at += 1) target[rowStart + at] = columnData[at];
      },
    });
  } catch (error) {
    throw unreadableTable(error);
  }
  const {
    stat_var: ids,
    name: names,
    origins,
    datasets,
    sources,
  } = columns as Record<string, unknown[]>;
  const items = new Array<StatVar>(rows);
  const lists = {
    origins: new Map<string, readonly string[]>(),
    datasets: new Map<string, readonly string[]>(),
    sources: new Map<string, readonly string[]>(),
  };
  for (let at = 0; at < rows; at += 1) {
    const dcid = ids![at];
    const name = names![at];
    if (typeof dcid !== "string" || (name !== null && typeof name !== "string")) {
      throw cellFault(at, typeof dcid === "string" ? "name" : "stat_var");
    }
    items[at] = new StatVar(
      dcid,
      name,
      sharedList(origins![at], lists.origins, at, "origins"),
      sharedList(datasets![at], lists.datasets, at, "datasets", datasetsHeld),
      sharedList(sources![at], lists.sources, at, "sources", sourcesHeld),
    );
  }
  return {
    digest,
    items: Object.freeze(items),
    complete: complete === "true",
    gaps,
    builtFrom,
    originsServed,
    sourcesHeld,
    datasetsHeld,
  };
}

/** The footer and columns of the table's Parquet bytes.
 *
 * @throws {ContractError} The bytes are no Parquet file the client can read
 *   (`contract_violation`). */
function readTableFile(bytes: Uint8Array): ParquetFile {
  try {
    return readParquet(bytes);
  } catch (error) {
    if (error instanceof DfoError && error.code === "contract_violation") throw error;
    throw unreadableTable(error);
  }
}

const unreadableTable = (error: unknown) =>
  clientError("contract_violation", {
    detail: `The StatVar table is not a Parquet file the client can read: ${error instanceof Error ? error.message : String(error)}.`,
    cause: error,
  });

/** `value` as a frozen list, the one `shared` holds for an equal list if there is one. Most
 *  StatVars share their lists, such as `["dfo"]`, so the whole table holds a few thousand
 *  lists where it would hold over 600,000, and 59 MB of heap where it would take 168 MB. */
function sharedList(
  value: unknown,
  shared: Map<string, readonly string[]>,
  row: number,
  column: string,
  held: ReadonlySet<string> | null = null,
): readonly string[] {
  if (!Array.isArray(value) || !value.every((item) => typeof item === "string")) {
    throw cellFault(row, column);
  }
  // No ref holds a NUL, so the count and the joined items tell lists apart.
  const key = `${value.length}\u0000${value.join("\u0000")}`;
  let list = shared.get(key);
  if (list === undefined) {
    // Only a list new to the table is checked, so the cost follows distinct lists, not rows.
    const stray = held === null ? undefined : value.find((ref: string) => !held.has(ref));
    if (stray !== undefined) throw strayFault(row, column, stray);
    list = Object.freeze([...value]);
    shared.set(key, list);
  }
  return list;
}

const cellFault = (row: number, column: string) =>
  clientError("contract_violation", {
    detail: `Row ${row} of the StatVar table holds no value in ${column}.`,
  });

const strayFault = (row: number, column: string, ref: string) =>
  clientError("contract_violation", {
    detail: `Row ${row} of the StatVar table names ${capped(JSON.stringify(ref))} in ${column}, which the table's ${column}_held does not list.`,
  });

const metadataFault = (key: string, what: string) =>
  clientError("contract_violation", {
    detail: `The StatVar table's metadata key ${key} is missing or not ${what}.`,
  });

const stringsOf = (value: unknown): readonly string[] | undefined =>
  Array.isArray(value) && value.every((item) => typeof item === "string")
    ? Object.freeze([...value])
    : undefined;

/** The metadata value at `key`, parsed as JSON and read by `read`, which gives undefined for a
 *  value of another shape. */
function metadataJson<T>(
  metadata: ReadonlyMap<string, string | undefined>,
  key: string,
  what: string,
  read: (value: unknown) => T | undefined,
): T {
  const text = metadata.get(key);
  let parsed: T | undefined;
  try {
    parsed = text === undefined ? undefined : read(JSON.parse(text));
  } catch {
    parsed = undefined;
  }
  if (parsed === undefined) throw metadataFault(key, `JSON ${what}`);
  return parsed;
}
