/**
 * Stored versions: the version DFO holds of each dataset now.
 *
 * `specIds` gives the ids a check names, each once, sorted by code point: a spec's own, and for a
 * ref, or a Dataset by its ref, each member's. `latestVersions` reads each dataset at
 * `GET /v2/datasets/{id}` and makes a `StoredVersions`, whose `toJSON()` writes the saved form and
 * `StoredVersions.fromJSON` reads it back.
 */
import { clientError } from "../core/errors.ts";
import type { InvalidRequestError } from "../core/errors.ts";
import { compareCodePoints, isRecord, parseJson } from "../core/json.ts";
import {
  CONTENT_VERSION,
  DatasetRef,
  invalid,
  memberVersion,
  objectAt,
  OPS_ID,
  SPEC_ID,
} from "../core/ref.ts";
import type { Spec } from "../core/ref.ts";
import type { Transport } from "../http/transport.ts";
import { Dataset } from "./dataset.ts";
import { latestVersions } from "./v2.ts";
import type { V2Call } from "./v2.ts";

/** The most specs one check names. */
export const MAX_SPECS = 64;

/** The format of the record `StoredVersions.toJSON()` returns. */
const FORMAT_VERSION = 2;
/** The format of a check of `/api/v1`, whose versions no `/v2` check compares with. */
const RETIRED_FORMAT_VERSION = 1;

/** What a stored-versions check reads spec ids from. */
export type StoredTarget = Spec | DatasetRef | Dataset;

/** The record `StoredVersions.toJSON()` returns, which Python's `StoredVersions.to_json` writes
 *  too. */
export type StoredVersionsJson = {
  format_version: 2;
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

let storedVersionsOf: (heads: Record<string, string | null>) => StoredVersions;

/**
 * The version DFO held of each dataset when the check ran.
 *
 * It is the dataset's latest version, or null when the dataset has no version yet.
 *
 * `client.storedVersions(targets)` returns one. Save `JSON.stringify(check)` beside what you
 * built from the data, check again later, and read again the specs `changedSince` names.
 */
export class StoredVersions {
  /** Each id the check named, sorted, with its version (`cv_…`) or null. An old id that DFO moved
   *  to its `/v2` dataset keeps the id the check named. */
  readonly heads: Readonly<Record<string, string | null>>;

  static {
    storedVersionsOf = (heads) => new StoredVersions(heads);
  }

  private constructor(heads: Record<string, string | null>) {
    const sorted = Object.keys(heads).sort(compareCodePoints);
    this.heads = Object.freeze(Object.fromEntries(sorted.map((id) => [id, heads[id] ?? null])));
    Object.freeze(this);
  }

  /**
   * The spec ids, sorted, whose stored version differs from the one `built` records: another
   * version, a version where `built` holds null or the reverse, or a spec `built` does not list.
   * A spec null in both has not changed.
   *
   * @throws {InvalidRequestError} `built` is not a `StoredVersions` (`invalid_argument`).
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
    const before = built.heads;
    return Object.entries(this.heads)
      .filter(([specId, version]) => !Object.hasOwn(before, specId) || before[specId] !== version)
      .map(([specId]) => specId);
  }

  /** The check as JSON values, which `JSON.stringify(check)` writes and
   *  `StoredVersions.fromJSON` reads back in any DFO client. */
  toJSON(): StoredVersionsJson {
    return {
      format_version: FORMAT_VERSION,
      heads: Object.entries(this.heads).map(([spec_id, content_version]) => ({
        spec_id,
        content_version,
      })),
    };
  }

  /** Whether `other` is a `StoredVersions` holding the same heads, as Python's `==` compares
   *  two. */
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
   * @throws {FormatError} The value is neither JSON text nor a JSON object, holds a check of
   *   `/api/v1` or comes from a later format version, holds a key the format does not name, lists
   *   no head or more than 64, names a spec twice, or holds a version that is not `cv_…` or an id
   *   that is neither `spec_…` nor `ops_…` (`format_invalid`), with the pointer of the fault.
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
    if (format === RETIRED_FORMAT_VERSION) {
      throw invalid(
        "/format_version",
        "1, a check of /api/v1, an API DFO no longer serves; read the data again and save a new " +
          "check with client.storedVersions(targets)",
      );
    }
    if (format !== FORMAT_VERSION) {
      throw invalid("/format_version", `not ${FORMAT_VERSION}; a later client reads it`);
    }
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
      if (!isDatasetId(specId)) {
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
    return storedVersionsOf(heads);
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

/** Whether a check can name `value`: a spec id, or a computed frame's id. */
const isDatasetId = (value: unknown): value is string =>
  typeof value === "string" && (SPEC_ID.test(value) || OPS_ID.test(value));

/**
 * Asks DFO for the latest version of each dataset `targets` names, one request a dataset.
 *
 * @throws {InvalidRequestError} As `specIds` throws; no request is sent.
 * @throws {DfoError} As `latestVersions` throws.
 */
export async function storedVersions(
  transport: Transport,
  targets: unknown,
  call: V2Call,
): Promise<StoredVersions> {
  return storedVersionsOf(await latestVersions(transport, specIds(targets), call));
}

/**
 * The ids a check of `targets` names, each once, sorted by code point.
 *
 * @throws {InvalidRequestError} `targets` is not an array of specs, DatasetRefs and Datasets, or
 *   names no spec or more than `MAX_SPECS` (`invalid_argument`); a Dataset names no version, as a
 *   website bundle opened from a folder does not (`ref_unavailable`).
 */
export function specIds(targets: unknown): string[] {
  if (!Array.isArray(targets)) {
    throw refusal(
      targets instanceof DatasetRef || targets instanceof Dataset || isSpec(targets)
        ? "storedVersions takes an array of targets, as [target]."
        : `storedVersions takes an array of specs, DatasetRefs and Datasets, not ${shown(targets)}.`,
    );
  }
  const found = new Set<string>();
  for (const target of targets as unknown[]) {
    for (const specId of idsOf(target)) found.add(specId);
  }
  if (found.size === 0) {
    throw refusal("storedVersions names no spec; pass the specs or refs to check.");
  }
  if (found.size > MAX_SPECS) {
    throw refusal(
      `storedVersions names ${found.size} specs, past the ${MAX_SPECS} one check takes; split ` +
        "the targets over several checks.",
    );
  }
  return [...found].sort(compareCodePoints);
}

/** Whether `value` stands for a spec: an object with a `spec_id`, which `idsOf` checks. */
const isSpec = (value: unknown): value is Spec =>
  isRecord(value) && Object.hasOwn(value, "spec_id");

const shown = (value: unknown): string =>
  value === null ? "null" : typeof value === "object" ? value.constructor.name : typeof value;

/**
 * The ids one target reads.
 *
 * @throws {InvalidRequestError} The target is not a spec, a ref or a Dataset, or a spec's id is
 *   not a dataset's (`invalid_argument`).
 */
function idsOf(target: unknown): string[] {
  if (target instanceof DatasetRef) return refIds(target);
  if (target instanceof Dataset) return refIds(target.ref);
  if (!isSpec(target)) {
    throw refusal(`storedVersions takes specs, DatasetRefs and Datasets, not ${shown(target)}.`);
  }
  const specId: unknown = target.spec_id;
  if (isDatasetId(specId)) return [specId];
  const named = specId === undefined ? "no spec id" : JSON.stringify(specId);
  throw refusal(`A spec reads ${named}, which is not a spec id (spec_…).`);
}

const refIds = (ref: DatasetRef): string[] => ref.members.map((member) => memberVersion(member)[0]);

const refusal = (detail: string): InvalidRequestError =>
  clientError("invalid_argument", { detail });
