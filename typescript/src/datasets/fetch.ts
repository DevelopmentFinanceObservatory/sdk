/**
 * Building datasets: a spec's latest version, and the steps a ref's lookup shares with it.
 *
 * A spec builds its latest version as bare Parquet, narrowed by `window`, `entities` and
 * `facets`. A narrowing gives the build its own `spec_id`, so the member keeps the spec, the
 * version and the definition the server answered with. The server replaces the spec's whole
 * entity binding with the posted `entities`, so the client posts the spec's own bound roles
 * with the caller's roles replaced, each caller key as its wire role, `place` as
 * `observationAbout`. A role key outside a member's `specRoles` is refused before any build, as
 * is a wire role typed in place of its caller key. An answer's fetch narrows every member the same way.
 *
 * Each member's sentence is Search's: the one the caller holds when the built `spec_id` equals
 * the posted one, else the sentence Search gives the built identity when it is resubmitted,
 * checked on `spec_id`. The resubmit carries the held spec's entity group for each role the
 * built identity binds to the same entities, so a window or facets narrowing keeps every group
 * and a role that `entities` rebound or dropped loses its group. A narrowing that holds no
 * observations builds an empty file, which Search answers with one `no_data` part, and the
 * fetch returns the empty dataset under that part's sentence, beside the manifest's warnings.
 * Every download asks a files route on the API's origin, fetches the URL it redirects to, bare
 * on the storage host and as an API request on the API's origin, and is checked against its
 * digest before the fetch returns. Members build one after another, with no deadline unless
 * the call or the client gives a `timeout`, which bounds them all: each request attempt, the
 * files route ask included, waits the client's `attemptTimeout` within it, and a download reads
 * until the deadline while bytes keep arriving.
 */

import type { Gap } from "../search/answer.ts";
import type { Conversion } from "./convert.ts";
import { Dataset } from "./dataset.ts";
import type { FetchedMember } from "./dataset.ts";
import {
  capped,
  clientError,
  DfoError,
  InvalidRequestError,
  messageOf,
  optionsOf,
} from "../core/errors.ts";
import type { ClientErrorCode, DfoErrorOptions } from "../core/errors.ts";
import { build, downloadBuilt, waitFor } from "./operation.ts";
import type { Built, Manifest, ProgressHandler, Wait } from "./operation.ts";
import {
  assumptionsReadOf,
  manifestWarningsOf,
  operationsOf,
  partFacts,
  warningsOf,
} from "../core/parse.ts";
import type { PartFacts } from "../core/parse.ts";
import { mintOptions, renderingFor, renderingMatches } from "../core/ref.ts";
import type { Layout, Rendering, Spec } from "../core/ref.ts";
import { checkStrict } from "../core/strict.ts";
import { describing } from "../core/trace.ts";
import { trimEnd, WHITESPACE } from "../core/text.ts";
import { DEFAULT_MAX_BYTES, passedDeadline } from "../http/transport.ts";
import type { Target, Transport } from "../http/transport.ts";
import type { EntityGroup, Notice } from "../wire.ts";
import type { Part } from "../core/parts.ts";
import { DataWarning, SearchWarning } from "../core/warnings.ts";
import { isRecord, list, present, text } from "../core/json.ts";
import { COLUMN_ROLE_KEYS } from "../generated/role-keys.ts";
import { nearest } from "../core/nearest.ts";
import { declareOptions } from "../core/options.ts";
import { callerKey, specRoles, wireRole } from "../core/roles.ts";
import { readParquet } from "./parquet.ts";
import type { Entity, Match } from "../search/lookup-results.ts";
import type { ColumnType, ParquetFile } from "./parquet.ts";

/** The Search endpoint, and the `schema_version` of the bodies posted to it. */
export const RESOLVE_PATH = "/search/resolve";
export const RESOLVE_SCHEMA_VERSION = 1;

/** A year range, or every year, or the latest year. */
export type Window = "all" | "latest" | readonly [startYear: number, endYear: number];

/** How a fetch narrows a spec. The server builds a narrowed spec with its own `spec_id`. */
export type Narrowing = {
  /** The years, from 1000 to 2200. Null or undefined reads as unset, which is `"all"`. */
  window?: Window | null | undefined;
  /** Roles to rebind under their `specRoles` keys, as `{ place: ["country/KEN"] }` or
   *  `{ origin: ["country/FRA"] }`, each dcid read without surrounding white space. A role also
   *  takes what `client.lookup.resolve` returns: a resolved `Match`, or an `Entity` such as one
   *  of a match's `candidates`, each read as its dcid with no request. null unbinds a role.
   *  Every role the spec binds and this leaves out keeps its dcids, so `{}` narrows nothing, as
   *  do null and undefined. */
  entities?: Readonly<Record<string, readonly EntityChoice[] | null>> | null | undefined;
  /** Facet axes (`provenance`, `measurementMethod`, `unit`) bound to a reference. null binds
   *  the facets that declare no value on the axis. `{}` narrows nothing, as do null and
   *  undefined. */
  facets?: Readonly<Record<string, string | null>> | null | undefined;
};

/** What a role in `entities` binds to: a dcid, or a node `client.lookup.resolve` found. */
export type EntityChoice = string | Entity | Match;

/** How Search resolved each role's group of places, keyed by role: a spec's
 *  `resolved.entity_groups`. */
export type EntityGroups = Readonly<Record<string, EntityGroup>>;

/** One reading to build: the answer parts it answers, its spec, and its sentence if known. */
export type MemberRequest = {
  readonly parts: readonly string[];
  readonly spec: Spec;
  readonly sentence?: string | null | undefined;
  /** The spec's entity groups, when the caller holds them. */
  readonly entityGroups?: EntityGroups | null | undefined;
  /** The answer parts the reading answers, when it comes from an answer. */
  readonly answerParts?: readonly Part[];
  /** For a reading Search converted to another unit: the label its warnings lead with, as
   *  `Converting "bilateral ODA" to EUR at constant 2022 prices`, and the converted parts'
   *  warnings, with the trace id of the reply that held them. */
  readonly converted?:
    | {
        readonly label: string;
        readonly warnings: readonly Notice[];
        readonly traceId: string | null;
      }
    | undefined;
};

/** What Search said about a reading it converted. */
type ConvertedReading = NonNullable<MemberRequest["converted"]>;

/** Search's answer for a built reading: its sentence, and the part's warnings, with the trace id
 *  of the reply that held them. */
export type BuiltReading = {
  readonly sentence: string;
  readonly warnings: readonly Notice[];
  readonly traceId: string | null;
};

/** The sentence and entity groups of a spec's `resolved`, whose members the client does not
 *  check. A sentence that is not a string reads as null, and so do groups that are not an
 *  object. The groups post back to Search as it sent them. */
export function resolvedOf(spec: Spec): {
  readonly sentence: string | null;
  readonly entityGroups: EntityGroups | null;
} {
  const groups = spec.resolved?.["entity_groups"];
  return {
    sentence: text(spec.resolved?.["rendered_sentence"]),
    entityGroups: isRecord(groups) ? (groups as EntityGroups) : null,
  };
}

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
  onProgress?: ProgressHandler;
  /** Raises the first dataset warning, a `DataWarning`, instead of passing it to the warning
   *  handler. */
  strict?: boolean;
  layout?: Layout;
  /** Keep the rows of parties the code index declares totals, such as the DAC total beside its
   *  members. False by default: on each party role a reading leaves open the build leaves them
   *  out, so a sum over the rows counts each flow once, and a role the caller binds keeps what
   *  it binds. A ref holds its own choice, and naming another raises. A `/v2` dataset keeps its
   *  own choice when this is left out, and one that names a recipient and says nothing of the
   *  provider, or the reverse, can hold the totals. false leaves them out, with a row for each
   *  party the dataset said nothing of. */
  partyTotals?: boolean;
};

/** The options a spec takes: every option but `latest`, `asOf` and `slot`. `currency`,
 *  `priceBasis` and `baseYear` fetch the reading in another unit, converted as `window`,
 *  `entities` and `facets` narrow it. */
export type SpecFetchOptions = CallOptions & Narrowing & Conversion;

/** The options a dataset id takes on a client built with `dataApi: "v2"`. A narrowing, a
 *  conversion or `partyTotals` first edits the dataset, as `client.edit` does. */
export type DatasetIdFetchOptions = Pick<
  CallOptions,
  "signal" | "timeout" | "strict" | "partyTotals"
> &
  Narrowing &
  Conversion & {
    /** A `/v2` table is in the frame layout. */
    layout?: "frame";
  };

/** The options a ref takes. Its `layout` must be the ref's own, and a ref of a frame DFO
 *  computed takes no `onProgress`. */
export type RefFetchOptions = Omit<CallOptions, "partyTotals"> & {
  /** `true` builds the newest version of each member's spec in the ref's rendering, in place of
   *  the exact versions it names. `"stored"` reads the version DFO stores as the newest of each
   *  member's spec, in the member's rendering, or for a frame DFO computed, runs its recipe on
   *  the versions DFO stores as the newest of the datasets it read. DFO checks for newer data
   *  after it answers, so the read waits on a build only when DFO stores no version it can
   *  serve. The dataset's `freshness` says how new the versions are. */
  latest?: boolean | "stored";
};

/** The options a recipe takes. */
export type RecipeFetchOptions = Pick<CallOptions, "signal" | "timeout" | "strict"> & {
  /** `true` runs the recipe on the newest versions of the datasets it starts from. `"stored"`
   *  runs it on the version DFO stores as the newest of each, which DFO resolves in the one
   *  request that runs the recipe, so it waits on a build only when DFO stores no version it can
   *  serve. The dataset's `freshness` says how new those versions are. */
  latest?: boolean | "stored";
  /** A recipe's frame is in the frame layout. */
  layout?: "frame";
};

/** The options a share, or its URL, takes. */
export type ShareFetchOptions = Omit<CallOptions, "partyTotals" | "layout"> & {
  /** A share's frame is in the frame layout. */
  layout?: "frame";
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
export type FetchOptions = SpecFetchOptions &
  Pick<RefFetchOptions, "latest"> &
  Pick<ShareFetchOptions, "asOf" | "slot">;

/** The keys `client.fetch` takes. */
export const FETCH_OPTIONS = declareOptions<FetchOptions>("client.fetch", {
  signal: true,
  timeout: true,
  onProgress: true,
  strict: true,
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

export type FetchMembersOptions = CallOptions & {
  /** The parts a partial fetch leaves out. The dataset is complete when there are none. */
  missing?: readonly Gap[];
  /** The build request's `scope`, applied to every member. */
  narrowing?: Narrowing;
  /** The question the members answer, which the dataset keeps, when an answer fetches them. */
  question?: string | null;
  /** The wait a caller already started, such as a conversion's, which the builds share. */
  wait?: Wait;
};

/** The variable text an identity resubmit sends for a spec no answer part names. Search
 *  echoes it onto the part, and it does not change the sentence. */
export const UNNAMED_PART = "dataset";

/** One `dataset_resubmit` entry: an identity, the variable text Search echoes onto its part,
 *  and the entity groups to keep, when there are any. */
export function identityEntry(
  variableText: string,
  identity: unknown,
  groups: EntityGroups | null,
): Record<string, unknown> {
  return {
    entry_kind: "identity",
    variable_text: variableText,
    identity,
    ...(groups === null || Object.keys(groups).length === 0 ? {} : { entity_groups: groups }),
  };
}

/** The members an identity entry echoes from the answer part it stands for: `separate` when
 *  true, `operations` when any item reads, and `assumptions` when the part holds a list, in the
 *  read forms a choice posts. */
export function echoedReading(part: Part): Record<string, unknown> {
  const operations = operationsOf(part.operations);
  const assumptions = assumptionsReadOf(part.assumptions);
  return {
    ...(part.separate === true ? { separate: true } : {}),
    ...(operations.length > 0 ? { operations: [...operations] } : {}),
    ...(assumptions === undefined ? {} : { assumptions: [...assumptions] }),
  };
}

/** The `/search/resolve` body that resubmits `entries`, with `responseOptions` when given. */
export function resubmitBody(
  entries: readonly Record<string, unknown>[],
  responseOptions?: Record<string, unknown>,
): Record<string, unknown> {
  return {
    schema_version: RESOLVE_SCHEMA_VERSION,
    input: { kind: "dataset_resubmit", entries },
    ...(responseOptions === undefined ? {} : { response_options: responseOptions }),
  };
}

export const DIGEST_MISMATCH = "digest_mismatch" satisfies ClientErrorCode;

/** The longest a download goes with no byte before it fails as a retryable `network_error`. */
export const DOWNLOAD_STALL_MS = 30_000;
const UNEXPECTED_RESPONSE = "unexpected_response" satisfies ClientErrorCode;

const SEARCH_AGAIN =
  "The server can no longer build this reading; search the question again for a current one.";

export const invalid = (detail: string): InvalidRequestError =>
  clientError("invalid_argument", { detail });

/** The years a window may name. The server takes any safe integer, and a year outside these
 *  builds an identity Search cannot resolve back. */
const FIRST_YEAR = 1000;
const LAST_YEAR = 2200;

/**
 * @throws {InvalidRequestError} The window is not "all", "latest" or two integers from
 *   `FIRST_YEAR` to `LAST_YEAR`, the first no later than the second (`invalid_argument`).
 */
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

/** The year a window names on its own: an integer, a string of digits, or a list of one. */
function oneYear(window: unknown): number | undefined {
  const [only] = Array.isArray(window) && window.length === 1 ? (window as unknown[]) : [window];
  if (Number.isSafeInteger(only)) return only as number;
  return typeof only === "string" && /^\d{1,4}$/.test(only) ? Number(only) : undefined;
}

/**
 * The spec a fetch builds, once it is an object with a `spec_id` and a `definition`
 * object, as an answer's specs and a ref's members hold it.
 *
 * @throws {InvalidRequestError} It is not, such as a spec id on its own (`invalid_argument`).
 */
export function checkedSpec(spec: unknown): Spec {
  if (isRecord(spec) && isText(spec["spec_id"]) && isRecord(spec["definition"])) {
    return spec as Spec;
  }
  throw invalid(
    `A fetch takes a spec, a DatasetRef, a Recipe, or a Share or its URL, not ${described(spec)}. ` +
      "Fetch an answer with " +
      "answer.fetch(), or one of its readings with client.fetch(answer.specs[0]).",
  );
}

/** What a fetch target is, for a refusal: `undefined`, a string, or an object. */
function described(value: unknown): string {
  if (value === undefined || value === null) return String(value);
  if (typeof value === "string") return `the string ${JSON.stringify(capped(value))}`;
  if (Array.isArray(value)) return "an array";
  if (typeof value === "object") return "an object with no spec_id and definition";
  return typeof value;
}

const isText = (value: unknown): value is string => typeof value === "string" && value !== "";

/** The roles a definition binds, each to its dcids. */
function boundRoles(definition: Readonly<Record<string, unknown>>): Map<string, readonly string[]> {
  const identity = definition["identity"];
  const entities = isRecord(identity) ? identity["entities"] : undefined;
  const bound = new Map<string, readonly string[]>();
  for (const [role, dcids] of Object.entries(isRecord(entities) ? entities : {})) {
    if (Array.isArray(dcids)) bound.set(role, dcids.map(String));
  }
  return bound;
}

/**
 * The spec's whole entity binding with the caller's roles replaced and its null roles dropped,
 * since the server's `scope.entities` replaces the binding outright. Each caller key posts as
 * its wire role.
 *
 * @throws {InvalidRequestError} The spec's definition holds no `identity` object, or a role is
 *   bound to neither a non-empty list of dcids nor null (`invalid_argument`).
 */
function entityScope(
  spec: Spec,
  entities: Readonly<Record<string, unknown>>,
): Record<string, readonly string[]> {
  if (!isRecord(spec.definition["identity"])) {
    throw invalid(
      `The definition of ${spec.spec_id} holds no identity to rebind; use a spec from a search.`,
    );
  }
  const bound = boundRoles(spec.definition);
  for (const [role, given] of Object.entries(entities)) {
    if (given === null) {
      bound.delete(wireRole(role));
      continue;
    }
    const dcids = dcidsOf(given);
    if (dcids === undefined) {
      throw invalid(
        `entities.${role} is not a list of dcids; bind the role to a list such as ` +
          '["country/FRA"], or to null to unbind it.',
      );
    }
    bound.set(wireRole(role), dcids);
  }
  return Object.fromEntries(bound);
}

/** A role's dcids, each without surrounding white space, which no dcid holds; undefined unless
 *  the value is a non-empty list of strings that are not empty once trimmed. */
export function dcidsOf(value: unknown): readonly string[] | undefined {
  if (!Array.isArray(value) || value.length === 0) return undefined;
  const dcids = value.map((dcid: unknown) => (typeof dcid === "string" ? dcid.trim() : ""));
  return dcids.every(isText) ? dcids : undefined;
}

/** The facets' `scope`, each axis bound to its reference.
 *
 * @throws {InvalidRequestError} An axis is bound to neither a reference nor null
 *   (`invalid_argument`).
 */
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

/**
 * A spec's build request `scope` for a narrowing, or undefined when it narrows nothing.
 *
 * @throws {InvalidRequestError} A narrowing argument breaks its rule (`invalid_argument`).
 */
function scopeOf(spec: Spec, narrowing: Narrowing): Record<string, unknown> | undefined {
  // Read as unknown: a JavaScript caller's arguments need not hold the declared types.
  const { window, entities, facets }: { readonly [K in keyof Narrowing]?: unknown } = narrowing;
  const scope: Record<string, unknown> = {};
  if (window !== undefined) scope["window"] = windowScope(window);
  if (namesAny(entities)) scope["entities"] = entityScope(spec, mapOf("entities", entities));
  if (namesAny(facets)) scope["facets"] = facetScope(mapOf("facets", facets));
  return Object.keys(scope).length === 0 ? undefined : scope;
}

/**
 * `identity` with a build `scope` from `scopeOf` applied, as the datasets mint applies it before
 * it puts the identity in canonical form. Each member the scope supplies replaces the identity's
 * own whole: `window` becomes `requested_window`, `entities` the whole binding, and `facets`
 * every facet binding, each ref as `{ state: "value", ref }`. A flow role the scope binds, under
 * its wire role or a frame role column such as `recipient`, leaves `open_roles`, which goes when
 * none stays.
 */
export function scopedIdentity(
  identity: Readonly<Record<string, unknown>>,
  scope: Readonly<Record<string, unknown>> | undefined,
): Record<string, unknown> {
  const scoped: Record<string, unknown> = { ...identity };
  if (scope === undefined) return scoped;
  const { window, entities, facets } = scope;
  if (isRecord(entities)) {
    scoped["entities"] = Object.fromEntries(
      Object.entries(entities).map(([role, dcids]) => [role, list(dcids)]),
    );
    const bound = new Set(
      Object.keys(entities).map((role) =>
        Object.hasOwn(COLUMN_ROLE_KEYS, role) ? COLUMN_ROLE_KEYS[role]! : role,
      ),
    );
    const left = list(identity["open_roles"]).filter((role) => !bound.has(String(role)));
    if (left.length > 0) scoped["open_roles"] = left;
    else delete scoped["open_roles"];
  }
  if (isRecord(window)) scoped["requested_window"] = { ...window };
  if (isRecord(facets)) {
    scoped["facets"] = Object.fromEntries(
      Object.entries(facets).map(([axis, binding]) => [
        axis,
        { state: "value", ref: isRecord(binding) ? binding["ref"] : null },
      ]),
    );
  }
  return scoped;
}

/** Whether an `entities` or `facets` argument narrows: any value but undefined and `{}`, which
 *  names no role or axis and posts nothing. */
const namesAny = (map: unknown): boolean =>
  map !== undefined && !(isRecord(map) && Object.keys(map).length === 0);

export function mapOf(name: string, map: unknown): Readonly<Record<string, unknown>> {
  if (isRecord(map) && !Object.hasOwn(map, "")) return map;
  throw invalid(`${name} is an object keyed by non-empty names, not ${JSON.stringify(map)}.`);
}

export const narrows = ({ window, entities, facets }: Narrowing): boolean =>
  window !== undefined || namesAny(entities) || namesAny(facets);

/** A call's narrowing, null read as unset, as None is in the Python client. */
export const narrowingOf = ({ window, entities, facets }: Narrowing): Narrowing =>
  present({
    window: window ?? undefined,
    entities: entities ?? undefined,
    facets: facets ?? undefined,
  });

/** A reading as a refusal names it: its parts' words, else `the spec`. */
const readingName = ({ parts }: MemberRequest): string =>
  parts.map((part) => JSON.stringify(part)).join(" / ") || "the spec";

const roleKeys = ({ spec }: MemberRequest): string =>
  Object.keys(specRoles(spec)).join(", ") || "none stated";

/**
 * Refuses an `entities` key that a reading does not declare, before any request, naming each
 * reading's role keys as `specRoles` gives them. A reading whose definition names no role is
 * left to the server, since the client cannot tell which roles it takes, except that a wire role
 * whose caller key differs, `observationAbout`, is refused on every reading, naming its caller
 * key where every refusing reading would take that key.
 *
 * @throws {InvalidRequestError} A key is not one of a reading's roles (`invalid_argument`).
 */
function checkRoles(wants: readonly MemberRequest[], entities: unknown): void {
  if (!isRecord(entities)) return;
  for (const role of Object.keys(entities)) {
    const key = callerKey(role);
    const lacking = wants.filter(({ spec }) => {
      const roles = Object.keys(specRoles(spec));
      return roles.length > 0 ? !roles.includes(role) : key !== role;
    });
    if (lacking.length === 0) continue;
    // A wire role is refused naming its caller key where every refusing reading would take it.
    const takesKey = lacking.every(({ spec }) => {
      const roles = Object.keys(specRoles(spec));
      return roles.length === 0 || roles.includes(key);
    });
    if (key !== role && takesKey) {
      throw invalid(
        `entities names ${JSON.stringify(role)}, the wire name of ${JSON.stringify(key)}; ` +
          `key it as ${JSON.stringify(key)}.`,
      );
    }
    const named = `entities names ${JSON.stringify(role)}, a role`;
    if (wants.length === 1) {
      throw invalid(
        `${named} ${readingName(lacking[0]!)} does not declare; its roles are ` +
          `${roleKeys(lacking[0]!)}.`,
      );
    }
    const listed = wants.map((want) => `${readingName(want)}: ${roleKeys(want)}`).join("\n  ");
    throw invalid(
      `${named} ${lacking.map(readingName).join(" and ")} ` +
        `${lacking.length === 1 ? "does" : "do"} not declare. Each part's roles:\n  ${listed}`,
    );
  }
}

/** The `POST /datasets` body that builds a spec's latest version. It always carries the
 *  spec's unmodified definition, so a spec the server has not registered still builds. */
export function buildBody(spec: Spec, rendering: Rendering, scope?: Record<string, unknown>) {
  return {
    schema_version: 1,
    input: {
      kind: "spec_id",
      spec_id: spec.spec_id,
      definition: spec.definition,
      ...(scope === undefined ? {} : { scope }),
    },
    options: mintOptions(rendering),
  };
}

/**
 * Whether a fetch keeps party totals: false unless the caller says true.
 *
 * @throws {InvalidRequestError} `partyTotals` is given and not a boolean (`invalid_argument`).
 */
export function checkedPartyTotals(partyTotals: unknown): boolean {
  if (partyTotals === undefined) return false;
  if (typeof partyTotals === "boolean") return partyTotals;
  throw invalid(`partyTotals is true or false, not ${JSON.stringify(partyTotals)}.`);
}

/** The SHA-256 digest of bytes, as the server names stored objects. */
export async function digestOf(data: Uint8Array<ArrayBuffer>): Promise<string> {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  return `sha256:${Array.from(hash, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
}

/** The columns every data file holds. */
const REQUIRED_COLUMNS = ["time_period", "value"] as const;

/** The column types a data file's `value` column may have. */
const VALUE_KINDS: ReadonlySet<ColumnType["kind"]> = new Set(["int", "float", "decimal", "null"]);

/** The rows a manifest's coverage counts, or 0 when it counts none or gives no count. */
function countedRows(manifest: Manifest): number {
  const coverage = manifest["coverage"];
  const rows = isRecord(coverage) ? coverage["rows"] : undefined;
  return Number.isSafeInteger(rows) && (rows as number) > 0 ? (rows as number) : 0;
}

/**
 * Checks that a member's downloaded artifact is a dataset's table: Parquet the client reads,
 * with distinct column names, `time_period` and `value` columns, rows when the manifest's
 * coverage counts some, and, when it holds rows, a numeric `value`. The server writes every
 * column of an empty file as a string, so the type of `value` is checked only in a file with
 * rows.
 *
 * @throws {ContractError} The bytes do not decode as Parquet (`unexpected_response`), or the file
 *   is not such a table or holds a column of a type the client cannot read
 *   (`contract_violation`).
 */
export function checkArtifact(data: Uint8Array, manifest: Manifest, digest: string): void {
  checkTable(
    data,
    `The artifact ${capped(digest)} of ${capped(specIdOf(manifest))}`,
    countedRows(manifest),
  );
}

/**
 * Checks that a file is a dataset's table, as `checkArtifact` does, `name` naming the file in
 * a refusal and `counted` the rows its manifest counts.
 *
 * @throws {ContractError} The bytes do not decode as Parquet (`unexpected_response`), or the
 *   file is not such a table (`contract_violation`).
 */
export function checkTable(data: Uint8Array, name: string, counted: number): void {
  let file: ParquetFile;
  try {
    file = readParquet(data);
  } catch (error) {
    if (!(error instanceof DfoError) || error.code !== UNEXPECTED_RESPONSE) throw error;
    throw clientError(UNEXPECTED_RESPONSE, { detail: `${name}: ${error.detail}`, cause: error });
  }
  const fault = artifactFault(file, counted);
  if (fault !== undefined) {
    throw clientError("contract_violation", { detail: `${name} ${fault}.` });
  }
}

function artifactFault({ columns, rows }: ParquetFile, counted: number): string | undefined {
  const missing = REQUIRED_COLUMNS.find((name) => !columns.some((column) => column.name === name));
  if (missing !== undefined) return `holds no ${missing} column`;
  if (rows === 0) {
    return counted > 0 ? `holds no rows, and its manifest counts ${counted}` : undefined;
  }
  const value = columns.find((column) => column.name === "value")!;
  if (!VALUE_KINDS.has(value.type.kind)) {
    return `holds a ${value.type.kind} value column, not numbers`;
  }
  return undefined;
}

/**
 * Downloads a file through the route that redirects to it, checked against its digest, or taken
 * as served when `digest` is undefined. The route ask is an API request, which retries as one
 * and waits the client's `attemptTimeout` per attempt for its answer. Its failure raises. A route
 * that answers the file with a 200 has its body read as the signed fetch below reads one. The URL
 * it names is fetched once, bare on the storage host and with the client's headers on the API's origin, reading
 * until the fetch's deadline, if any, while a byte arrives at least every `DOWNLOAD_STALL_MS`;
 * in a browser that hid the redirect, that one fetch asks the route again with the key alone
 * and the browser follows the redirect. A retryable failure of that fetch, or bytes that do not
 * hash to the digest, ask the route again and fetch once more, with no wait of their own, and a
 * second failure raises: `download_failed` for a refused signed URL, `digest_mismatch` for the
 * bytes. Reading stops once the decoded file passes `size`, the manifest's `bytes` for the
 * artifact, or `DEFAULT_MAX_BYTES` when that is smaller or `size` is not a byte count, and raises
 * `response_too_large`. The limit bounds the response that carries the file; a redirect or a
 * refusal is read under `JSON_BODY_MAX_BYTES`, as on any other route.
 */
export async function download(
  transport: Transport,
  target: Target,
  digest: string | undefined,
  wait: Wait,
  size?: unknown,
): Promise<Uint8Array<ArrayBuffer>> {
  const maxBytes =
    typeof size === "number" && Number.isSafeInteger(size) && size >= 0
      ? Math.min(size, DEFAULT_MAX_BYTES)
      : DEFAULT_MAX_BYTES;
  const ask = { ...wait, maxBytes };
  let failure: DfoError | undefined;
  for (let round = 0; round < 2; round += 1) {
    const located = await transport.locate({ ...target, ...ask, bodyStall: DOWNLOAD_STALL_MS });
    let data: Uint8Array<ArrayBuffer>;
    if (located.data === undefined) {
      try {
        data = await transport.fetchSigned(located.signed, {
          ...ask,
          attemptTimeout: wait.attemptTimeout ?? Infinity,
          stall: DOWNLOAD_STALL_MS,
          follow: located.follow,
        });
      } catch (error) {
        if (!(error instanceof DfoError) || !error.retryable || passedDeadline(error)) throw error;
        failure = error;
        continue;
      }
    } else {
      data = located.data;
    }
    if (digest === undefined) return data;
    const found = await digestOf(data);
    if (found === digest) return data;
    failure = clientError(DIGEST_MISMATCH, {
      detail: `The file at ${transport.url(target).pathname} hashes to ${found}, not ${digest}.`,
    });
  }
  throw failure!;
}

export function definitionOf(manifest: Manifest): Readonly<Record<string, unknown>> {
  // readManifest has checked the definition is an object with a spec_id.
  return manifest["definition"] as Record<string, unknown>;
}

export const specIdOf = (manifest: Manifest): string => String(definitionOf(manifest)["spec_id"]);
export const contentVersionOf = (manifest: Manifest): string => String(manifest["content_version"]);

/** The artifact a manifest lists for a rendering, and with a digest when given. Artifacts
 *  match on `renderingMatches`: format, bundle and frame layout, whatever party totals they
 *  leave out. */
export function pickArtifact(
  manifest: Manifest,
  rendering: Rendering,
  digest?: string,
): Record<string, unknown> | undefined {
  // readManifest has checked `artifacts` is a list.
  const artifacts = manifest["artifacts"] as unknown[];
  return artifacts
    .filter(isRecord)
    .find(
      (artifact) =>
        renderingMatches(rendering, artifact["rendering"]) &&
        (digest === undefined || artifact["artifact_digest"] === digest),
    );
}

/** Passes a manifest's warnings above `info` to the handler as `DataWarning`s, or raises the
 *  first under strict. Each carries `traceId`, the trace id of the response that carried the
 *  manifest. */
export function noteWarnings(
  transport: Transport,
  { manifest, traceId }: Built,
  strict: boolean,
): void {
  for (const { code, message, severity } of manifestWarningsOf(manifest["warnings"])) {
    if (severity === "info") continue;
    const warning = new DataWarning(code, message, severity, traceId);
    if (strict) throw warning;
    transport.warn(warning);
  }
}

const sameEntities = (a: readonly string[], b: readonly string[]): boolean => {
  const left = new Set(a);
  const right = new Set(b);
  return left.size === right.size && [...left].every((entity) => right.has(entity));
};

/** The held entity groups a built definition keeps: the group of each role the built identity
 *  binds to the same entities as the held definition. A role the build rebound or dropped loses
 *  its group, since the server drops a posted group whose members differ from the role's entities. */
export function keptEntityGroups(
  held: Held | undefined,
  built: Readonly<Record<string, unknown>>,
): Record<string, EntityGroup> {
  if (held?.entityGroups == null) return {};
  const before = boundRoles(held.spec.definition);
  const after = boundRoles(built);
  return Object.fromEntries(
    Object.entries(held.entityGroups).filter(([role]) => {
      const now = after.get(role);
      return now !== undefined && sameEntities(now, before.get(role) ?? []);
    }),
  );
}

/**
 * Search's sentence and warnings for a built identity, from resubmitting it with the held spec's
 * groups that `keptEntityGroups` keeps, which are none for a build read by its operation id.
 * Search answers one definite part of the same `spec_id`, or one `no_data` part for a build whose
 * manifest counts no rows, such as a window before the data starts; that part's sentence labels
 * the empty dataset. The warnings are the part's, whichever its status.
 *
 * @throws {ContractError} Search did not answer with one definite part of the same `spec_id`
 *   and a sentence, or, for a build that counts no rows, one `no_data` part with a sentence.
 */
export async function sentenceFor(
  transport: Transport,
  manifest: Manifest,
  parts: readonly string[],
  held: Held | undefined,
  wait: Wait,
  echoed?: Part,
): Promise<BuiltReading> {
  const definition = definitionOf(manifest);
  const specId = specIdOf(manifest);
  const groups = keptEntityGroups(held, definition);
  const entry = identityEntry(parts[0] ?? UNNAMED_PART, definition["identity"], groups);
  const response = await transport.request({
    path: RESOLVE_PATH,
    json: resubmitBody([echoed === undefined ? entry : { ...entry, ...echoedReading(echoed) }]),
    ...wait,
  });
  return describing(response.traceId, () => {
    const answer = response.body;
    let sentence: unknown;
    let warnings: readonly Notice[] = [];
    if (isRecord(answer) && answer["kind"] === "resolution") {
      checkStrict("Resolution", answer);
      // checkStrict has checked `parts` is a list and a definite part holds a spec.
      const resolved = answer["parts"] as unknown[];
      const [part] = resolved;
      if (resolved.length === 1 && isRecord(part) && part["status"] === "definite") {
        const spec = part["spec"] as Record<string, unknown>;
        const meta = spec["resolved"];
        if (spec["spec_id"] === specId && isRecord(meta)) sentence = meta["rendered_sentence"];
        warnings = warningsOf(part["warnings"]);
      } else if (
        resolved.length === 1 &&
        isRecord(part) &&
        part["status"] === "no_data" &&
        countedRows(manifest) === 0
      ) {
        // A build that holds no observations. Search names what it checked and found empty.
        sentence = part["rendered_sentence"];
        warnings = warningsOf(part["warnings"]);
      }
    }
    if (!isText(sentence)) {
      throw clientError("contract_violation", {
        detail:
          `Search did not resolve the built identity ${capped(specId)} to itself, or to one no_data ` +
          "part, with a sentence.",
      });
    }
    return { sentence, warnings, traceId: response.traceId };
  });
}

/** The spec a build posted, with the entity groups the caller holds for it. */
export type Held = {
  readonly spec: Spec;
  readonly entityGroups?: EntityGroups | null | undefined;
};

export type Finishing = {
  readonly parts: readonly string[];
  /** The spec the build posted, or undefined for a build read by its operation id. */
  readonly posted: Held | undefined;
  readonly sentence: string | null | undefined;
  readonly rendering: Rendering;
  readonly strict: boolean;
  readonly answerFacts?: readonly PartFacts[];
  /** What Search said about the reading when the fetch converted it. */
  readonly converted?: ConvertedReading | undefined;
  /** The converted answer part whose operations, assumptions and `separate` flag a resubmit for
   *  the built reading's sentence echoes, as the conversion posted them. */
  readonly echoed?: Part | undefined;
};

/**
 * Downloads a built version's artifact and gives it Search's sentence, within `downloadBuilt`'s
 * time. The manifest's warnings and its artifact's `url` are checked before any request, and a
 * converted reading's warnings are issued, or the first thrown under strict, before the download.
 *
 * @throws {SearchWarning} `strict` is true and Search warned about the converted reading.
 */
export async function finish(
  transport: Transport,
  built: Built,
  { parts, posted, sentence, rendering, strict, answerFacts, converted, echoed }: Finishing,
  wait: Wait,
): Promise<FetchedMember> {
  const { manifest } = built;
  const definition = definitionOf(manifest);
  const specId = specIdOf(manifest);
  const contentVersion = contentVersionOf(manifest);
  noteWarnings(transport, built, strict);
  const { artifact, route } = describing(built.traceId, () => {
    const found = pickArtifact(manifest, rendering);
    if (found === undefined) {
      throw clientError("contract_violation", {
        detail:
          `The manifest of ${capped(specId)} at ${contentVersion} lists no ` +
          `${JSON.stringify(mintOptions(rendering))} artifact.`,
      });
    }
    return { artifact: found, route: transport.originUrl(String(found["url"])) };
  });
  const known = posted?.spec.spec_id === specId && isText(sentence);
  const digest = String(artifact["artifact_digest"]);
  const { reading, data } = await downloadBuilt(transport, built, wait, async (within) => {
    const resubmitted = known
      ? undefined
      : await sentenceFor(transport, manifest, parts, posted, within, echoed);
    if (converted !== undefined) {
      noteConversion(transport, converted, resubmitted, manifest, strict);
    }
    return {
      reading: resubmitted,
      data: await download(transport, { url: route.href }, digest, within, artifact["bytes"]),
    };
  });
  checkArtifact(data, manifest, digest);
  return {
    parts,
    spec: { spec_id: specId, definition },
    sentence: reading?.sentence ?? (sentence as string),
    contentVersion,
    manifest,
    digest,
    rendering,
    data,
    ...(answerFacts === undefined ? {} : { answerFacts }),
  };
}

/**
 * Issues Search's warnings about a converted reading once it is built, before its download: the warnings of the
 * resubmit that gave the built reading its sentence when there was one, else the conversion's.
 * Only warnings above `info` are issued, each code once, and a code the member's
 * manifest already issued is skipped. Under strict the first raises.
 *
 * @throws {SearchWarning} `strict` is true and a warning is left to issue.
 */
function noteConversion(
  transport: Transport,
  converted: ConvertedReading,
  reading: BuiltReading | undefined,
  manifest: Manifest,
  strict: boolean,
): void {
  const { warnings, traceId } = reading ?? converted;
  const issued = new Set(
    manifestWarningsOf(manifest["warnings"])
      .filter(({ severity }) => severity !== "info")
      .map(({ code }) => code),
  );
  for (const { code, severity, message } of warnings) {
    if (severity === "info" || issued.has(code)) continue;
    issued.add(code);
    const warning = new SearchWarning(code, `${converted.label}: ${message}`, traceId);
    if (strict) throw warning;
    transport.warn(warning);
  }
}

/** The same refusal with hints, each a sentence, added to its detail and its message, which
 *  keeps the field the refusal's pointer names and the bracket with its code and trace id. */
function withHint(error: DfoError, ...hints: readonly string[]): DfoError {
  const ErrorClass = error.constructor as new (options: DfoErrorOptions) => DfoError;
  const hinted = (text: string) => `${trimEnd(text, `.${WHITESPACE}`)}. ${hints.join(" ")}`;
  return new ErrorClass({
    ...optionsOf(error),
    detail: hinted(error.detail),
    message: hinted(messageOf(error)),
  });
}

/** The code of a refusal of a role's entities the graph does not hold. */
const INVALID_ROLE_REF = "invalid_role_ref";

/**
 * A build's refusal with what helps the caller fix the narrowing: the alternatives the server
 * offers and the nearest of them to what the caller posted, and, for a role's entity the graph
 * does not hold, the lookup that turns a name into a dcid. A value with no `/` reads as a name,
 * since a place's dcid names its namespace, as `country/DEU` does. Any other error stays as it
 * is.
 */
export function narrowingRefusal(error: unknown, narrowing: Narrowing): unknown {
  if (!(error instanceof InvalidRequestError)) return error;
  const posted = Object.values(narrowing.entities ?? {}).flatMap((dcids) =>
    Array.isArray(dcids) ? dcids.filter(isText).map((dcid) => dcid.trim()) : [],
  );
  const hints: string[] = [];
  const offered = [error.alternatives, ...error.issues.map((issue) => issue.alternatives ?? [])]
    .flat()
    .filter((item) => isRecord(item) && isText(item.ref) && typeof item.label === "string");
  if (offered.length > 0) {
    const asked = [
      ...posted,
      ...Object.entries(narrowing.facets ?? {})
        .flat()
        .filter(isText),
    ];
    const refs = offered.map((item) => item.ref);
    const near = asked.map((word) => nearest(word, refs)).find((ref) => ref !== undefined);
    if (near !== undefined) hints.push(`Did you mean ${JSON.stringify(near)}?`);
    hints.push(
      `The server offers ${offered.map(({ ref, label }) => `${ref} (${label})`).join(", ")}.`,
    );
  }
  const name =
    error.code === INVALID_ROLE_REF ? posted.find((dcid) => !dcid.includes("/")) : undefined;
  if (name !== undefined) {
    hints.push(`Entities take dcids; client.lookup.resolve(${JSON.stringify(name)}) finds one.`);
  }
  return hints.length === 0 ? error : withHint(error, ...hints);
}

/** One entry per `spec_id`, in first-seen order, with the parts merged. */
function distinct(members: readonly MemberRequest[]): MemberRequest[] {
  const merged = new Map<string, MemberRequest>();
  for (const member of members) {
    const seen = merged.get(member.spec.spec_id);
    merged.set(
      member.spec.spec_id,
      seen === undefined
        ? member
        : {
            parts: [...seen.parts, ...member.parts.filter((part) => !seen.parts.includes(part))],
            spec: seen.spec,
            sentence: seen.sentence ?? member.sentence,
            entityGroups: seen.entityGroups ?? member.entityGroups,
            answerParts: [...(seen.answerParts ?? []), ...(member.answerParts ?? [])],
            converted: seen.converted ?? member.converted,
          },
    );
  }
  return [...merged.values()];
}

/** A built member that also answers `parts` and `answerFacts`, each part once, in query order. */
function joined(
  member: FetchedMember,
  parts: readonly string[],
  answerFacts: readonly PartFacts[] | undefined,
): FetchedMember {
  return {
    ...member,
    parts: [...member.parts, ...parts.filter((part) => !member.parts.includes(part))],
    answerFacts: [...(member.answerFacts ?? []), ...(answerFacts ?? [])],
  };
}

/**
 * The distinct members a fetch builds, each one's build `scope`, and the rendering, once the
 * layout, `partyTotals` and the narrowing pass their rules for every member. A converted member
 * builds with no scope.
 *
 * @throws {InvalidRequestError} No member, `layout: "frame"` with several members, or a
 *   narrowing that breaks its rule for any member or names a role a member does not take
 *   (`invalid_argument`).
 */
export function checkMembers(
  members: readonly MemberRequest[],
  options: FetchMembersOptions,
): {
  wants: MemberRequest[];
  scopes: (Record<string, unknown> | undefined)[];
  rendering: Rendering;
} {
  const layout = options.layout ?? "long";
  const rendering = renderingFor(layout, !checkedPartyTotals(options.partyTotals));
  const wants = distinct(members);
  if (wants.length === 0) throw invalid("A fetch needs at least one spec.");
  if (layout === "frame" && wants.length > 1) {
    throw invalid('layout "frame" holds one reading; fetch each spec on its own for its frame.');
  }
  const narrowing = options.narrowing ?? {};
  // Every reading's narrowing is checked before the first request. A converted reading's
  // identity holds the narrowing already, since the conversion posted it narrowed.
  const held = wants.filter(({ converted }) => converted === undefined);
  const scopes = wants.map(({ spec, converted }) =>
    converted === undefined ? scopeOf(spec, narrowing) : undefined,
  );
  checkRoles(held, narrowing.entities);
  return { wants, scopes, rendering };
}

/**
 * Builds the latest version of each spec and assembles one dataset. A spec listed twice builds
 * once, answering both parts. Two specs whose narrowed builds are one spec, which the build's
 * manifest names, make one member answering both, downloaded once.
 *
 * @throws {InvalidRequestError} `layout: "frame"` with several members, a narrowing that breaks
 *   its rule for any member or names a role a member does not take, all before any request, or
 *   a build the server refused as malformed.
 * @throws {DfoTimeoutError} The deadline passed.
 * @throws {DfoError} The server refused a request.
 */
export async function fetchMembers(
  transport: Transport,
  members: readonly MemberRequest[],
  options: FetchMembersOptions = {},
): Promise<Dataset> {
  const layout = options.layout ?? "long";
  const { wants, scopes, rendering } = checkMembers(members, options);
  const narrowing = options.narrowing ?? {};
  const wait = options.wait ?? waitFor(transport, options);
  const fetched: FetchedMember[] = [];
  /** Where each built spec sits in `fetched`. */
  const builtAt = new Map<string, number>();
  const strict = options.strict ?? false;
  for (const [at, want] of wants.entries()) {
    const { parts, spec, sentence, entityGroups, answerParts, converted } = want;
    const scope = scopes[at];
    let built: Built;
    try {
      built = await build(transport, buildBody(spec, rendering, scope), {
        ...wait,
        onProgress: options.onProgress,
      });
    } catch (error) {
      if (error instanceof DfoError && error.code === "member_not_resolvable") {
        throw withHint(error, SEARCH_AGAIN);
      }
      throw narrowingRefusal(error, narrowing);
    }
    const answerFacts = answerParts?.map(partFacts);
    const builtId = specIdOf(built.manifest);
    const seen = builtAt.get(builtId);
    if (seen !== undefined) {
      // The built spec's conversion warnings were issued when it was first built; this reading's
      // own describe the spec it held before the narrowing, not the one built.
      fetched[seen] = joined(fetched[seen]!, parts, answerFacts);
      continue;
    }
    builtAt.set(builtId, fetched.length);
    const finishing: Finishing = {
      parts,
      posted: { spec, entityGroups },
      sentence,
      rendering,
      strict,
      ...(answerFacts === undefined ? {} : { answerFacts }),
      ...(converted === undefined ? {} : { converted, echoed: answerParts?.[0] }),
    };
    try {
      fetched.push(await finish(transport, built, finishing, wait));
    } catch (error) {
      // Search refuses an entity of the built identity when it resubmits it for its sentence.
      throw narrowingRefusal(error, narrowing);
    }
  }
  return Dataset.create(fetched, {
    layout,
    ...(options.missing === undefined ? {} : { missing: options.missing }),
    question: options.question ?? null,
  });
}
