/**
 * Stored versions: the version DFO holds of each dataset now.
 *
 * `specIds` gives the ids a check names, each once, sorted by code point: a spec's own; for a ref,
 * or a Dataset by its ref, each member's; for a recipe, each root's. `/api/v1` holds no head for a
 * frame DFO computed, so there a derived member names its roots' ids. On `/v2` a computed frame is
 * a dataset with versions of its own, and its id is asked about directly.
 *
 * On `/api/v1` one `GET /datasets/heads` answers for every spec, and `readHeads` reads it. On
 * `/v2`, `latestVersions` reads each dataset at `GET /v2/datasets/{id}`. Both make a
 * `StoredVersions`, whose `toJSON()` writes the saved form and `StoredVersions.fromJSON` reads it
 * back. Format 1 holds a check of `/api/v1`, and format 2 a check of `/v2`.
 */
import { clientError } from "../core/errors.ts";
import type { DfoError, InvalidRequestError } from "../core/errors.ts";
import { compareCodePoints, isRecord, parseJson } from "../core/json.ts";
import {
  CONTENT_VERSION,
  DatasetRef,
  invalid,
  isDerived,
  loadRef,
  memberVersion,
  objectAt,
  OPS_ID,
  SPEC_ID,
} from "../core/ref.ts";
import type { Spec } from "../core/ref.ts";
import { checkStrict } from "../core/strict.ts";
import { describing } from "../core/trace.ts";
import type { DatasetHeads } from "../wire.ts";
import type { Transport } from "../http/transport.ts";
import { Dataset } from "./dataset.ts";
import type { Wait } from "./operation.ts";
import { Recipe, recipeRoots } from "./recipe.ts";
import { latestVersions } from "./v2.ts";

/** The route that answers each spec's stored head. */
export const HEADS_PATH = "/datasets/heads";

/** The most specs one check names, as `GET /datasets/heads` takes them. */
export const MAX_SPECS = 64;

/** The API a check read. */
type DataApi = "v1" | "v2";

/** The format of the record `StoredVersions.toJSON()` returns for a check of each API. A `/v2`
 *  check's ids can be `ops_` ids too. */
const FORMATS = { v1: 1, v2: 2 } as const;

const ROUTE = `GET ${HEADS_PATH}`;

/** What a stored-versions check reads spec ids from. */
export type StoredTarget = Spec | DatasetRef | Dataset | Recipe;

/** The record `StoredVersions.toJSON()` returns, which Python's `StoredVersions.to_json` writes
 *  too. */
export type StoredVersionsJson = {
  /** 1 for a check of `/api/v1`, 2 for a check of `/v2`. */
  format_version: 1 | 2;
  /** One head per spec, sorted by `spec_id`. */
  heads: { spec_id: string; content_version: string | null }[];
};

/** The options of `client.storedVersions`. */
export type StoredVersionsOptions = {
  readonly signal?: AbortSignal;
  /** The longest the whole call takes, retries included, in milliseconds; `Infinity` for no
   *  bound. The client's `timeout` by default, else none; each attempt also stops at the
   *  client's `attemptTimeout`. */
  readonly timeout?: number;
};

let storedVersionsOf: (heads: Record<string, string | null>, dataApi: DataApi) => StoredVersions;

/**
 * The version DFO held of each dataset when the check ran.
 *
 * In a check of `/v2` it is the dataset's latest version, or null when the dataset has no version
 * yet. In a check of `/api/v1` it is the version a `latest: "stored"` read of the spec would serve
 * from its stored head, or null when that read would not serve from the head: no head, a head
 * whose import was replaced, a head too old to serve, a revoked version, or a spec DFO has not
 * registered.
 *
 * `client.storedVersions(targets)` returns one. Save `JSON.stringify(check)` beside what you
 * built from the data, check again later, and read again the specs `changedSince` names.
 */
export class StoredVersions {
  /** Each id the check named, sorted, with its version (`cv_…`) or null. An old id that DFO moved
   *  to its `/v2` dataset keeps the id the check named. */
  readonly heads: Readonly<Record<string, string | null>>;
  /** The API the check read. The two hold separate versions, so `changedSince` compares checks of
   *  one API. */
  readonly dataApi: "v1" | "v2";

  static {
    storedVersionsOf = (heads, dataApi) => new StoredVersions(heads, dataApi);
  }

  private constructor(heads: Record<string, string | null>, dataApi: DataApi) {
    const sorted = Object.keys(heads).sort(compareCodePoints);
    this.heads = Object.freeze(Object.fromEntries(sorted.map((id) => [id, heads[id] ?? null])));
    this.dataApi = dataApi;
    Object.freeze(this);
  }

  /**
   * The spec ids, sorted, whose stored version differs from the one `built` records: another
   * version, a version where `built` holds null or the reverse, or a spec `built` does not list.
   * A spec null in both has not changed.
   *
   * @throws {InvalidRequestError} `built` is not a `StoredVersions`, or one of the two checks read
   *   `/api/v1` and the other `/v2`, whose versions do not compare (`invalid_argument`).
   */
  changedSince(built: StoredVersions): string[] {
    if (!(built instanceof StoredVersions)) {
      const saved = typeof built === "string" || isRecord(built);
      throw clientError("invalid_argument", {
        detail:
          "changedSince takes a StoredVersions" +
          (saved ? "; read saved JSON with StoredVersions.fromJSON first." : "."),
      });
    }
    if (built.dataApi !== this.dataApi) {
      throw refusal(
        `This check read the ${this.dataApi} API and the earlier one the ${built.dataApi} API, ` +
          "whose versions do not compare; read the data again and save a new check with it.",
      );
    }
    const before = built.heads;
    return Object.entries(this.heads)
      .filter(([specId, version]) => !Object.hasOwn(before, specId) || before[specId] !== version)
      .map(([specId]) => specId);
  }

  /** The check as JSON values, which `JSON.stringify(check)` writes and
   *  `StoredVersions.fromJSON` reads back in any DFO client. */
  toJSON(): StoredVersionsJson {
    return {
      format_version: FORMATS[this.dataApi],
      heads: Object.entries(this.heads).map(([spec_id, content_version]) => ({
        spec_id,
        content_version,
      })),
    };
  }

  /** Whether `other` is a `StoredVersions` of the same API holding the same heads, as
   *  Python's `==` compares two. */
  equals(other: unknown): boolean {
    return (
      other instanceof StoredVersions &&
      JSON.stringify(this.toJSON()) === JSON.stringify(other.toJSON())
    );
  }

  /**
   * Loads a check any DFO client saved, from its JSON text or the value `JSON.parse` gives for
   * it. Python's `StoredVersions.from_json` takes the text, as str or bytes, or the parsed
   * object.
   *
   * @throws {FormatError} The value is neither JSON text nor a JSON object, comes from a later
   *   format version, holds a key the format does not name, lists no head or more than 64, names
   *   a spec twice, or holds a version that is not `cv_…` or an id that is not `spec_…`, or
   *   `ops_…` in format 2 (`format_invalid`), with the pointer of the fault.
   */
  static fromJSON(value: unknown): StoredVersions {
    let parsed: unknown = value;
    if (typeof value === "string") {
      try {
        parsed = parseJson(value);
      } catch (error) {
        throw Object.assign(invalid("", "not JSON"), { cause: error });
      }
    }
    const record = objectAt(parsed, "");
    closedKeys(record, "", ["format_version", "heads"]);
    const format = record["format_version"];
    if (format !== FORMATS.v1 && format !== FORMATS.v2) {
      throw invalid(
        "/format_version",
        `not ${FORMATS.v1} or ${FORMATS.v2}; a later client reads it`,
      );
    }
    const dataApi = format === FORMATS.v2 ? "v2" : "v1";
    const entries = record["heads"];
    if (!Array.isArray(entries) || entries.length < 1 || entries.length > MAX_SPECS) {
      throw invalid("/heads", `not a list of 1 to ${MAX_SPECS} heads`);
    }
    const heads: Record<string, string | null> = {};
    for (const [index, entry] of (entries as unknown[]).entries()) {
      const pointer = `/heads/${index}`;
      const head = objectAt(entry, pointer);
      closedKeys(head, pointer, ["spec_id", "content_version"]);
      const specId = head["spec_id"];
      const version = head["content_version"];
      if (!isDatasetId(specId, dataApi)) {
        throw invalid(`${pointer}/spec_id`, "not a spec id");
      }
      if (Object.hasOwn(heads, specId)) {
        throw invalid(`${pointer}/spec_id`, `${specId} is listed twice`);
      }
      if (version !== null && (typeof version !== "string" || !CONTENT_VERSION.test(version))) {
        throw invalid(`${pointer}/content_version`, "neither a dataset version nor null");
      }
      heads[specId] = version;
    }
    return storedVersionsOf(heads, dataApi);
  }

  /** The number of specs and of those with a stored version, as
   *  `StoredVersions(3 specs, 2 with a stored version)`. */
  toString(): string {
    const versions = Object.values(this.heads);
    const stored = versions.filter((version) => version !== null).length;
    const noun = versions.length === 1 ? "spec" : "specs";
    return `StoredVersions(${versions.length} ${noun}, ${stored} with a stored version)`;
  }

  /** Node's `console.log` and `util.inspect` show the check as `String(check)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }
}

/** Refuses an object without each key of `keys`, or with any other key. */
function closedKeys(value: Record<string, unknown>, pointer: string, keys: readonly string[]) {
  for (const key of keys) {
    if (!Object.hasOwn(value, key)) throw invalid(`${pointer}/${key}`, "missing");
  }
  for (const key of Object.keys(value)) {
    if (!keys.includes(key)) throw invalid(`${pointer}/${key}`, "not a member of the format");
  }
}

/** Whether a check of `dataApi` can name `value`: a spec id, or on `/v2` a computed frame's id
 *  too. */
const isDatasetId = (value: unknown, dataApi: DataApi): value is string =>
  typeof value === "string" && (SPEC_ID.test(value) || (dataApi === "v2" && OPS_ID.test(value)));

/**
 * Asks DFO which version it holds now of each dataset `targets` names: the latest version on a
 * `/v2` client, one request a dataset, and on a `/api/v1` client, in one request, the version a
 * `latest: "stored"` read of each spec would serve.
 *
 * @throws {InvalidRequestError} As `specIds` throws; no request is sent.
 * @throws {DfoError} As `latestVersions` throws.
 * @throws {ContractError} As `readHeads` throws.
 */
export async function storedVersions(
  transport: Transport,
  targets: unknown,
  { deadline, signal }: Wait,
): Promise<StoredVersions> {
  const base = transport.v2BaseUrl;
  if (base !== null) {
    const latest = await latestVersions(transport, base, specIds(targets, "v2"), {
      deadline,
      signal,
    });
    return storedVersionsOf(latest, "v2");
  }
  const asked = specIds(targets);
  const query = new URLSearchParams(asked.map((specId) => ["spec_id", specId]));
  const { body, traceId } = await transport.request({
    path: `${HEADS_PATH}?${query}`,
    deadline,
    signal,
  });
  return readHeads(body, asked, traceId);
}

/**
 * The ids a check of `targets` on `dataApi` names, each once, sorted by code point.
 *
 * @throws {InvalidRequestError} `targets` is not an array of specs, DatasetRefs, Datasets and
 *   Recipes, names no spec or more than `MAX_SPECS`, or a recipe root reads, on `/api/v1`, a frame
 *   DFO computed, which holds no stored head there (`invalid_argument`); a Dataset names no
 *   version, as a website bundle opened from a folder does not (`ref_unavailable`).
 */
export function specIds(targets: unknown, dataApi: DataApi = "v1"): string[] {
  if (!Array.isArray(targets)) {
    throw refusal(
      targets instanceof DatasetRef ||
        targets instanceof Dataset ||
        targets instanceof Recipe ||
        isSpec(targets)
        ? "storedVersions takes an array of targets, as [target]."
        : "storedVersions takes an array of specs, DatasetRefs, Datasets and Recipes, not " +
            `${shown(targets)}.`,
    );
  }
  const found = new Set<string>();
  for (const target of targets as unknown[]) {
    for (const specId of idsOf(target, dataApi)) found.add(specId);
  }
  if (found.size === 0) {
    throw refusal("storedVersions names no spec; pass the specs, refs or recipes to check.");
  }
  if (found.size > MAX_SPECS) {
    throw refusal(
      `storedVersions names ${found.size} specs, past the ${MAX_SPECS} one check takes; split ` +
        "the targets over several checks.",
    );
  }
  return [...found].sort(compareCodePoints);
}

/** Whether `value` stands for a spec: a plain object with a `spec_id`, which `storedId`
 *  checks. */
const isSpec = (value: unknown): value is Spec =>
  isRecord(value) && !(value instanceof Recipe) && Object.hasOwn(value, "spec_id");

const shown = (value: unknown): string =>
  value === null ? "null" : typeof value === "object" ? value.constructor.name : typeof value;

/** The ids one target reads on `dataApi`. */
function idsOf(target: unknown, dataApi: DataApi): string[] {
  if (target instanceof DatasetRef) return refIds(target, dataApi);
  if (target instanceof Dataset) return refIds(target.ref, dataApi);
  if (target instanceof Recipe) {
    return recipeRoots(target).flatMap((node) =>
      Object.hasOwn(node, "ref")
        ? refIds(loadRef(node["ref"], "/ref"), dataApi)
        : [storedId(node["spec_id"], `The recipe ${String(target)}`, dataApi)],
    );
  }
  if (isSpec(target)) return [storedId(target.spec_id, "A spec", dataApi)];
  throw refusal(
    `storedVersions takes specs, DatasetRefs, Datasets and Recipes, not ${shown(target)}.`,
  );
}

/**
 * `specId` when a check of `dataApi` can name it.
 *
 * @throws {InvalidRequestError} `specId` names, on `/api/v1`, a frame DFO computed, or is not a
 *   spec id (`invalid_argument`).
 */
function storedId(specId: unknown, reader: string, dataApi: DataApi): string {
  if (isDatasetId(specId, dataApi)) return specId;
  if (typeof specId === "string" && OPS_ID.test(specId)) {
    throw refusal(
      `${reader} reads ${specId}, a frame DFO computed, which holds no stored head; check the ` +
        "DatasetRef it came from, whose derived member names the datasets it read.",
    );
  }
  const shownId = specId === undefined ? "no spec id" : JSON.stringify(specId);
  throw refusal(`${reader} reads ${shownId}, which is not a spec id (spec_…).`);
}

function refIds(ref: DatasetRef, dataApi: DataApi): string[] {
  return ref.members.flatMap((member) =>
    isDerived(member) && dataApi === "v1"
      ? member.roots.map((root) => root.specId)
      : [memberVersion(member)[0]],
  );
}

const refusal = (detail: string): InvalidRequestError =>
  clientError("invalid_argument", { detail });

/**
 * The check `GET /datasets/heads` answered for the specs `asked`, each entry read by its
 * `spec_id` whatever the order.
 *
 * @throws {ContractError} The body is not an object with a `heads` list, an entry is not an
 *   object with a `spec_id` string, names a spec the request did not or names one twice, an
 *   asked spec has no entry, or an entry lacks `content_version` or holds one that is neither
 *   null nor a `cv_` version (`contract_violation`).
 */
export function readHeads(
  body: unknown,
  asked: readonly string[],
  traceId: string | null,
): StoredVersions {
  return describing(traceId, () => {
    checkStrict("DatasetHeads", body);
    // checkStrict has proved `heads` is a list of objects, each with a `spec_id` string.
    const entries = (body as DatasetHeads).heads;
    const wanted = new Set(asked);
    const heads: Record<string, string | null> = {};
    for (const [index, head] of entries.entries()) {
      const specId = head.spec_id;
      if (!wanted.has(specId)) {
        throw violation(`/heads/${index}/spec_id`, "names no spec the request named");
      }
      if (Object.hasOwn(heads, specId)) {
        throw violation(`/heads/${index}/spec_id`, "repeats a spec");
      }
      const version: unknown = head.content_version;
      if (
        !Object.hasOwn(head, "content_version") ||
        (version !== null && (typeof version !== "string" || !CONTENT_VERSION.test(version)))
      ) {
        throw violation(`/heads/${index}/content_version`, "is neither null nor a dataset version");
      }
      heads[specId] = version;
    }
    const missing = asked.filter((specId) => !Object.hasOwn(heads, specId));
    if (missing.length > 0) throw violation("/heads", `leaves out ${missing.join(", ")}`);
    return storedVersionsOf(heads, "v1");
  });
}

function violation(pointer: string, fault: string): DfoError {
  return clientError("contract_violation", {
    detail: `${ROUTE} answered heads whose ${pointer} ${fault}.`,
    pointer,
  });
}
