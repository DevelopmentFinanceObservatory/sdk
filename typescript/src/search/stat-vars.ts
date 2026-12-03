/**
 * The StatVars DFO Search serves, read from the server's StatVar table.
 *
 * `GET /graph/variables/table` answers a 303 to `/api/graph/variables/table/{digest}`, an
 * immutable Parquet file whose lower-case sha256 hex is `digest`, with one row per StatVar:
 * `stat_var`, `name`, `origins`, `datasets` and `sources`. Its key-value metadata holds
 * `built_from`, `gaps`, `origins_served`, `complete`, `sources_held` and `datasets_held`. The
 * client keeps the newest table it decoded, keyed by digest, so a call whose redirect names that
 * digest sends one request and decodes nothing. The `origin`, `source` and `dataset` filters run
 * on the held table, so a filtered list never disagrees with the whole one.
 *
 * A browser hides a redirect's `Location`, so there the client follows the redirect, hashes the
 * bytes it receives and keys the table by that hash. The browser's HTTP cache, not this client,
 * then spares a warm call the download.
 */

import { parquetRead } from "hyparquet";

import { capped, clientError, NotFoundError, serverCode } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { nearest } from "../core/nearest.ts";
import { inline } from "../core/text.ts";
import { readParquet } from "../datasets/parquet.ts";
import type { ColumnType } from "../datasets/parquet.ts";
import type { CallOptions, Transport } from "../http/transport.ts";
import type { StatVarsOptions } from "./lookups.ts";

/** The origin groups a StatVar is served under. */
export type StatVarOrigin = "dfo" | "data_commons" | "un";

const ORIGINS: ReadonlySet<string> = new Set<StatVarOrigin>(["dfo", "data_commons", "un"]);

/** The filters `client.lookup.statVars` applies to the table. */
export type StatVarFilters = {
  readonly [K in "origin" | "source" | "dataset"]?: StatVarsOptions[K] | undefined;
};

const TABLE_PATH = "/graph/variables/table";
const TABLE_MEDIA_TYPE = "application/vnd.apache.parquet";
/** The most decoded bytes the table's body may hold. The list of 207,678 StatVars is 5.1 MB. */
const TABLE_MAX_BYTES = 256 * 2 ** 20;
const DIGEST = /^[0-9a-f]{64}$/;

const LABELS_NOT_HELD = "labels_not_held";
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
  /** True when `items` holds every StatVar the filters keep. With an origin the deployment
   *  does not serve, false, with no items and the gap `origin_not_served`. */
  readonly complete: boolean;
  /** The code of each way the list or its names fall short: `labels_not_held` when a StatVar
   *  has no name because no table the server reads holds one, `origin_not_served` as above. */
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
      detail: `dataset is ${shown(dataset)}; pass a Dataset ref GET /api/graph/sources lists.`,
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
      gaps: Object.freeze([ORIGIN_NOT_SERVED]),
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
  // A filtered list carries `labels_not_held` only when it holds a StatVar with no name.
  const unnamed = items.some((item) => item.name === null);
  const gaps = Object.freeze(table.gaps.filter((gap) => gap !== LABELS_NOT_HELD || unnamed));
  return new StatVars({ items, complete: table.complete, gaps, builtFrom, originsServed });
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
        "cannot be told from one DFO does not hold; filter the list's items yourself.",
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

/**
 * The newest StatVar table: `held` when the server's redirect names its digest, else the table
 * downloaded and decoded. A digest the server no longer serves sends the client back to the
 * redirect once.
 *
 * @throws {ContractError} The redirect has no `Location`, names a URL off the API's origin or
 *   no digest, the bytes do not hash to their digest, or the table lacks a column or metadata
 *   key or holds one of another type (`contract_violation`); the route answered other than a
 *   redirect, or the body is no Parquet file (`unexpected_response`).
 * @throws {NotFoundError} The digest was not found after following the redirect twice.
 */
export async function readStatVarTable(
  transport: Transport,
  call: CallOptions,
  held: StatVarTable | undefined,
): Promise<StatVarTable> {
  for (let attempt = 0; ; attempt += 1) {
    const redirect = await transport.requestRaw({ path: TABLE_PATH, ...call });
    // A browser's redirect is opaque, status 0 with no Location: it follows it instead.
    if (redirect.status === 0) {
      const bytes = await transport.fetchSigned(transport.url({ path: TABLE_PATH }), {
        ...call,
        follow: true,
        maxBytes: TABLE_MAX_BYTES,
      });
      const digest = await sha256Hex(bytes);
      return held?.digest === digest ? held : decodeStatVarTable(bytes, digest);
    }
    const located = tableLocation(transport, redirect.status, redirect.headers);
    if (held?.digest === located.digest) return held;
    let bytes: Uint8Array;
    try {
      ({ body: bytes } = await transport.requestRaw({
        url: located.url.href,
        headers: { accept: TABLE_MEDIA_TYPE },
        maxBytes: TABLE_MAX_BYTES,
        ...call,
      }));
    } catch (error) {
      // A digest a newer table replaced: the redirect names the newer one.
      if (attempt === 0 && error instanceof NotFoundError && error.code === "not_found") continue;
      throw error;
    }
    const digest = await sha256Hex(bytes);
    if (digest !== located.digest) {
      throw clientError("contract_violation", {
        detail:
          `The StatVar table at ${located.url.pathname} hashes to sha256 ${digest}, not the ` +
          "digest its URL names.",
      });
    }
    return decodeStatVarTable(bytes, digest);
  }
}

/** The digest URL a redirect from the table route names, and its digest. */
function tableLocation(
  transport: Transport,
  status: number,
  headers: Headers,
): { url: URL; digest: string } {
  if (status < 300 || status >= 400) {
    throw clientError("unexpected_response", {
      status,
      detail: `${TABLE_PATH} answered HTTP ${status}, not a redirect to the StatVar table.`,
    });
  }
  const location = headers.get("location");
  if (location === null || location === "") {
    throw clientError("contract_violation", {
      status,
      detail: `The redirect from ${TABLE_PATH} has no Location header.`,
    });
  }
  const url = transport.originUrl(location);
  const digest = url.pathname.split("/").at(-1) ?? "";
  if (!DIGEST.test(digest)) {
    throw clientError("contract_violation", {
      status,
      detail: `The redirect from ${TABLE_PATH} names ${capped(url.pathname)}, which ends in no sha256 digest.`,
    });
  }
  return { url, digest };
}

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
 * `onChunk`, which skips assembling rows: the whole list of about 208,000 StatVars decodes in
 * about 0.2 s in Node.
 *
 * @throws {ContractError} A column, or a metadata key other than `sources_held` and
 *   `datasets_held`, is missing, a column or key is of another type, or a cell is
 *   null where the table admits none (`contract_violation`); the bytes are no Parquet file
 *   (`unexpected_response`).
 */
export async function decodeStatVarTable(bytes: Uint8Array, digest: string): Promise<StatVarTable> {
  const file = readParquet(bytes);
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
      file: file.buffer,
      columns: Object.keys(COLUMNS),
      onChunk: ({ columnName, columnData, rowStart }) => {
        const target = columns[columnName];
        if (target === undefined) return;
        for (let at = 0; at < columnData.length; at += 1) target[rowStart + at] = columnData[at];
      },
    });
  } catch (error) {
    throw clientError("unexpected_response", {
      detail: `The StatVar table is not a Parquet file the client can read: ${error instanceof Error ? error.message : String(error)}.`,
      cause: error,
    });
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
      sharedList(datasets![at], lists.datasets, at, "datasets"),
      sharedList(sources![at], lists.sources, at, "sources"),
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

/** `value` as a frozen list, the one `shared` holds for an equal list if there is one. Most
 *  StatVars share their lists, such as `["dfo"]`, so the whole table holds a few thousand
 *  lists where it would hold over 600,000, and 59 MB of heap where it would take 168 MB. */
function sharedList(
  value: unknown,
  shared: Map<string, readonly string[]>,
  row: number,
  column: string,
): readonly string[] {
  if (!Array.isArray(value)) throw cellFault(row, column);
  // No ref holds a NUL, so the count and the joined items tell lists apart.
  const key = `${value.length}\u0000${value.join("\u0000")}`;
  let list = shared.get(key);
  if (list === undefined) {
    list = Object.freeze([...(value as string[])]);
    shared.set(key, list);
  }
  return list;
}

const cellFault = (row: number, column: string) =>
  clientError("contract_violation", {
    detail: `Row ${row} of the StatVar table holds no value in ${column}.`,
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
