import type { Conversion } from "./convert.ts";
import { capped, clientError, InvalidRequestError } from "../core/errors.ts";
import type { ClientErrorCode } from "../core/errors.ts";
import { manifestWarningsOf } from "../core/parse.ts";
import { Match, Node, NodeMember } from "../core/lookup-results.ts";
import type { Spec } from "../core/ref.ts";
import type { Transport } from "../http/transport.ts";
import { DataWarning } from "../core/warnings.ts";
import { isRecord, present } from "../core/json.ts";
import { declareOptions } from "../core/options.ts";

/** A year range, or every year, or the latest year. */
export type Window = "all" | "latest" | readonly [startYear: number, endYear: number];

/** A place, party or code: its id, such as `country/KEN`, or what `client.lookup` returned for it,
 *  a `Node`, a `NodeMember` or a `Match` whose status is `found`. */
export type Dcid = string | Node | NodeMember | Match;

/** How a fetch narrows a dataset. The server stores a narrowed dataset under its own `spec_id`. */
export type Narrowing = {
  /** The years, from 1000 to 2200. Null or undefined reads as unset, which keeps the dataset's
   *  own. */
  window?: Window | null | undefined;
  /** Roles to rebind under their `specRoles` keys, as `{ place: ["country/KEN"] }` or
   *  `{ origin: ["country/FRA"] }`, each dcid read without surrounding white space, or as the
   *  `Node`, `NodeMember` or `found` `Match` that `client.lookup` returned. null unbinds
   *  a role. Every role the dataset binds and this leaves out keeps its dcids, so `{}` narrows
   *  nothing, as do null and undefined. */
  entities?: Readonly<Record<string, readonly Dcid[] | null>> | null | undefined;
  /** Facet axes (`provenance`, `measurementMethod`, `unit`) bound to a reference. null binds
   *  the facets that declare no value on the axis. `{}` narrows nothing, as do null and
   *  undefined. */
  facets?: Readonly<Record<string, string | null>> | null | undefined;
};

/** How far a build has got, as a fetch passes it to `onProgress`. */
export type BuildProgress = {
  /** The id of the dataset DFO is building. */
  readonly dataset: string;
  readonly rowsWritten: number;
  /** The rows DFO expects, which the build can pass, or null when it cannot tell. */
  readonly rowsEstimated: number | null;
};

export type CallOptions = {
  /** Aborts the fetch, rejecting with `signal.reason`. A build the server has started keeps
   *  running, and the same fetch joins it. */
  signal?: AbortSignal;
  /** The longest the whole fetch takes, builds, retries and downloads included, in
   *  milliseconds, or `Infinity` for no bound. The client's `timeout` by default, else none, so
   *  the fetch waits as long as the build takes, which the server bounds. Past it the fetch
   *  raises `DfoTimeoutError` (`deadline_exceeded`) and the build carries on. The same fetch
   *  joins it. */
  timeout?: number;
  /** Raises the first dataset warning, a `DataWarning`, instead of passing it to the warning
   *  handler. */
  strict?: boolean;
  /** Called with the progress of a build every few seconds while the fetch waits on it. The fetch
   *  awaits a promise it returns. */
  onProgress?: ((progress: BuildProgress) => unknown) | undefined;
  /** The frame layout, the one a fetch returns. */
  layout?: "frame";
  /** Keep the rows of parties the code index declares totals, such as the DAC total beside its
   *  members. Left out, the dataset keeps its own choice, and one that names a recipient and says
   *  nothing of the provider, or the reverse, can hold the totals. false leaves them out, with a
   *  row for each party the dataset said nothing of. */
  partyTotals?: boolean;
};

/** The options a dataset takes, given as a spec or its id. A narrowing, a conversion or
 *  `partyTotals` first edits the dataset, as `client.edit` does. */
export type SpecFetchOptions = CallOptions &
  Narrowing &
  Conversion & {
    /** Reads the version DFO stores as the latest without waiting for newer data, and `data.stale`
     *  says whether a check for some is due. It builds only where DFO stores no version. */
    latest?: "stored" | false | null;
  };

/** The options a dataset id takes, which are a spec's. */
export type DatasetIdFetchOptions = SpecFetchOptions;

/** The options a ref takes. */
export type RefFetchOptions = Omit<CallOptions, "partyTotals"> & {
  /** `true` fetches the latest version of each member's dataset, in place of the exact versions
   *  the ref names, and `"stored"` the version DFO stores as the latest, without waiting for
   *  newer data. */
  latest?: boolean | "stored" | null;
};

/** The options a recipe takes. */
export type RecipeFetchOptions = Pick<
  CallOptions,
  "signal" | "timeout" | "strict" | "onProgress"
> & {
  /** Reads the version DFO stores as the latest without waiting for newer data, and `data.stale`
   *  says whether a check for some is due. It builds only where DFO stores no version. */
  latest?: "stored" | false | null;
};

/** The options a share, or its URL, takes. */
export type ShareFetchOptions = Omit<CallOptions, "partyTotals"> & {
  /** Reads the newest version the slot first served on or before a `Date`, a date such as
   *  `"2026-10-28"`, or an RFC 3339 date-time such as `"2026-10-28T10:00:00Z"`. A date string
   *  reads as the last millisecond of that day in UTC. Unset reads what the slot shows now. */
  asOf?: Date | string | null | undefined;
  /** The slot to read, numbered from 1 as the share's data URLs are. Unset reads a share of
   *  one slot, and a share of several refuses it. */
  slot?: number | null | undefined;
};

/** Every option `client.fetch` takes for some target. Each target takes the subset its own
 *  options type names, and refuses the rest at run time. */
export type FetchOptions = Omit<SpecFetchOptions, "latest"> &
  Pick<RefFetchOptions, "latest"> &
  Pick<ShareFetchOptions, "asOf" | "slot">;

export const FETCH_OPTIONS = declareOptions<FetchOptions>("client.fetch", {
  signal: true,
  timeout: true,
  strict: true,
  onProgress: true,
  layout: true,
  partyTotals: true,
  window: true,
  entities: true,
  facets: true,
  currency: true,
  priceBasis: true,
  baseYear: true,
  latest: true,
  asOf: true,
  slot: true,
});

export const DIGEST_MISMATCH = "digest_mismatch" satisfies ClientErrorCode;

export const DOWNLOAD_STALL_MS = 30_000;

export const invalid = (detail: string): InvalidRequestError =>
  clientError("invalid_argument", { detail });

/** The server takes any safe integer, and a year outside these names an identity Search cannot
 *  resolve back. */
const FIRST_YEAR = 1000;
const LAST_YEAR = 2200;

export function windowScope(window: unknown): Record<string, unknown> {
  if (window === "all" || window === "latest") return { kind: window };
  if (Array.isArray(window) && window.length === 2) {
    const [start, end] = window as unknown[];
    if (Number.isSafeInteger(start) && Number.isSafeInteger(end)) {
      const [first, last] = [start as number, end as number];
      if (first < FIRST_YEAR || last > LAST_YEAR) {
        throw invalid(
          `window years run from ${FIRST_YEAR} to ${LAST_YEAR}, not ${JSON.stringify(window)}.`,
        );
      }
      if (first <= last) return { kind: "range", start_year: first, end_year: last };
      throw invalid(
        `window is [startYear, endYear], startYear first, not ${JSON.stringify(window)}.`,
      );
    }
  }
  const year = oneYear(window);
  throw invalid(
    `window is "all", "latest" or [startYear, endYear], not ${JSON.stringify(window)}` +
      (year === undefined ? "." : `; for one year use [${year}, ${year}].`),
  );
}

function oneYear(window: unknown): number | undefined {
  const [only] = Array.isArray(window) && window.length === 1 ? (window as unknown[]) : [window];
  if (Number.isSafeInteger(only)) return only as number;
  return typeof only === "string" && /^\d{1,4}$/.test(only) ? Number(only) : undefined;
}

export function checkedSpec(spec: unknown): Spec {
  if (isRecord(spec) && isText(spec["spec_id"]) && isRecord(spec["definition"])) {
    return spec as Spec;
  }
  throw invalid(
    "A fetch takes a dataset id or a spec, a DatasetRef, or a Share or its URL, not " +
      `${described(spec)}. Fetch an answer with answer.fetch(), or one of its readings with ` +
      "client.fetch(answer.datasets[0]).",
  );
}

function described(value: unknown): string {
  if (value === undefined || value === null) return String(value);
  if (typeof value === "string") return `the string ${JSON.stringify(capped(value))}`;
  if (Array.isArray(value)) return "an array";
  if (typeof value === "object") return "an object with no spec_id and definition";
  return typeof value;
}

const isText = (value: unknown): value is string => typeof value === "string" && value !== "";

/** A role's dcids, trimmed, since no dcid has surrounding white space; undefined unless the
 *  value is a non-empty list of non-empty strings or of what `client.lookup` returned.
 *  `argument` names the list in a refusal. */
export function dcidsOf(value: unknown, argument: string): readonly string[] | undefined {
  if (!Array.isArray(value) || value.length === 0) return undefined;
  const dcids = value.map((item: unknown) => {
    const dcid = dcidOf(item, argument);
    return typeof dcid === "string" ? dcid.trim() : "";
  });
  return dcids.every(isText) ? dcids : undefined;
}

/** The id a value from `client.lookup` names; any other value as it is, for its reader to check.
 *  A `Match` whose status is not `found` is refused. */
export function dcidOf(value: unknown, argument: string): unknown {
  if (value instanceof Node || value instanceof NodeMember) return value.id;
  if (!(value instanceof Match)) return value;
  if (value.status === "found" && value.node !== null) return value.node.id;
  const fix =
    value.choices.length > 0
      ? `pass the id you mean: ${value.choices.map((choice) => choice.id).join(", ")}`
      : "look up another name, or pass an id";
  throw invalid(
    `${argument} holds a match that names no one node: ${JSON.stringify(value.name)} is ` +
      `${value.status.replaceAll("_", " ")}; ${fix}.`,
  );
}

export function facetScope(
  facets: Readonly<Record<string, unknown>>,
): Record<string, { ref: string | null }> {
  return Object.fromEntries(
    Object.entries(facets).map(([axis, ref]) => {
      if (ref !== null && !isText(ref)) {
        throw invalid(`facets.${axis} is not a reference; bind the axis to a reference or null.`);
      }
      return [axis, { ref }];
    }),
  );
}

const namesAny = (map: unknown): boolean =>
  map !== undefined && !(isRecord(map) && Object.keys(map).length === 0);

export function mapOf(name: string, map: unknown): Readonly<Record<string, unknown>> {
  if (isRecord(map) && !Object.hasOwn(map, "")) return map;
  throw invalid(`${name} is an object keyed by non-empty names, not ${JSON.stringify(map)}.`);
}

export const narrows = ({ window, entities, facets }: Narrowing): boolean =>
  window !== undefined || namesAny(entities) || namesAny(facets);

/** Null reads as unset, as None does in the Python client. */
export const narrowingOf = ({ window, entities, facets }: Narrowing): Narrowing =>
  present({
    window: window ?? undefined,
    entities: entities ?? undefined,
    facets: facets ?? undefined,
  });

export const otherLayout = (layout: unknown): boolean => layout !== undefined && layout !== "frame";

export async function digestOf(data: Uint8Array<ArrayBuffer>): Promise<string> {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  return `sha256:${Array.from(hash, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
}

/** Passes a manifest's warnings above `info` to the handler as `DataWarning`s, or raises the
 *  first under strict. `traceId` is that of the response that carried the manifest. */
export function noteWarnings(
  transport: Transport,
  {
    manifest,
    traceId,
  }: {
    readonly manifest: Readonly<Record<string, unknown>>;
    readonly traceId: string | null;
  },
  strict: boolean,
): void {
  for (const { code, message, severity } of manifestWarningsOf(manifest["warnings"])) {
    if (severity === "info") continue;
    const warning = new DataWarning(code, message, severity, traceId);
    if (strict) throw warning;
    transport.warn(warning);
  }
}
