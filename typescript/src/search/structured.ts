/** A search by publisher series codes: the parts it asks for, one per code so that each code
 *  answers alone, and the checks on Search's answer. */
import type { Gap, SearchOptions } from "./answer.ts";
import { clientError } from "../core/errors.ts";
import { isRecord, objects, present, text } from "../core/json.ts";
import type { Notice } from "../core/facts.ts";
import { partFacts } from "../core/parse.ts";
import { isKnownPart } from "../core/parts.ts";
import type { Part } from "../core/parts.ts";
import { dcidsOf, invalid, windowScope } from "../datasets/fetch.ts";
import type { Dcid } from "../datasets/fetch.ts";
import type { Window } from "../datasets/fetch.ts";
import { FLOW_KEYS, ROLE_KEYS } from "../generated/role-keys.ts";

/** A search by publisher series codes, and the Search request's signal and timeout. Each code
 *  answers as its own part, and every other key applies to each code. */
export type CodeSearchOptions = SearchOptions & {
  /** Publisher series codes, such as `["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD"]`. */
  readonly codes: readonly string[];
  /** Words that choose among a code's variables, such as "debt service". Left out, each code's
   *  part reads the code. */
  readonly variable?: string | undefined;
  /** Role keys bound to dcids, such as `{ destination: ["country/KEN"] }`, as `client.fetch`
   *  takes them. `origin` reads as the giving
   *  side and `destination` as the receiving side; `place` names no side. */
  readonly entities?: Readonly<Record<string, readonly Dcid[]>> | undefined;
  /** `"all"`, `"latest"` or `[startYear, endYear]`, as `client.fetch` takes it. */
  readonly window?: Window | undefined;
  /** Flow role keys, `origin` or `destination`, to answer member by member, such as
   *  `["origin"]` for one row per creditor. */
  readonly openRoles?: readonly string[] | undefined;
  /** The source to read the codes from, in words, such as "IDS", for a code two sources hold. */
  readonly source?: string | undefined;
};

export const CODE_SEARCH_KEYS = [
  "codes",
  "variable",
  "entities",
  "window",
  "openRoles",
  "source",
] as const satisfies readonly (keyof CodeSearchOptions)[];

/** The warning Search gives a `time_text` it cannot read, which then reads every year. */
const TIME_TEXT_NOT_PARSED = "time_text_not_parsed";

export type CodePart = {
  readonly text: string;
  readonly code: string;
  readonly entities?: readonly { readonly role: string; readonly dcid: string }[];
  readonly time?: string;
  readonly openRoles?: readonly string[];
  readonly source?: string;
};

export function codeParts(search: CodeSearchOptions): CodePart[] {
  // Read as unknown: a JavaScript caller's arguments need not have the declared types.
  const given: { readonly [K in keyof CodeSearchOptions]?: unknown } = search;
  const codes = checkedCodes(given.codes);
  const words = textOf("variable", given.variable);
  const entities = given.entities === undefined ? undefined : entitiesOf(given.entities);
  const time = given.window === undefined ? null : timeTextOf(given.window);
  const openRoles = given.openRoles === undefined ? undefined : openRolesOf(given.openRoles);
  const source = textOf("source", given.source);
  return codes.map((code) => ({
    text: words ?? code,
    code,
    ...present({ entities, time: time ?? undefined, openRoles, source }),
  }));
}

/** The codes a search asks for, trimmed. Codes are compared upper-cased, as Search compares
 *  them, and naming one twice is refused. */
export function checkedCodes(codes: unknown): string[] {
  if (typeof codes === "string") {
    throw invalid(
      `codes is an array of series codes; for one code pass [${JSON.stringify(codes)}].`,
    );
  }
  if (!Array.isArray(codes) || codes.length === 0) {
    throw invalid(
      `codes is an array of series codes, such as ["DT.TDS.DEGG.CD"], not ${shown(codes)}.`,
    );
  }
  const seen = new Set<string>();
  return codes.map((given: unknown) => {
    const code = typeof given === "string" ? given.trim() : "";
    if (code === "") {
      throw invalid(`codes holds ${shown(given)}; each code is a non-empty string.`);
    }
    if (seen.has(code.toUpperCase())) {
      throw invalid(
        `codes names ${JSON.stringify(code)} twice; Search reads codes upper-cased, so name ` +
          "each code once.",
      );
    }
    seen.add(code.toUpperCase());
    return code;
  });
}

export function checkReply(
  parts: readonly Part[],
  warnings: readonly Notice[],
  codes: readonly (string | null)[],
  years: boolean,
): void {
  if (parts.length !== codes.length) {
    throw clientError("contract_violation", {
      detail:
        `Search answered ${codes.length} series codes with ${parts.length} parts; a search by ` +
        "codes reads one part per code.",
    });
  }
  if (!years) return;
  const notices = [...warnings, ...parts.flatMap((part) => partFacts(part).warnings)];
  if (notices.some((notice) => notice.code === TIME_TEXT_NOT_PARSED)) {
    throw clientError("contract_violation", {
      detail:
        `Search could not read the years the client sent (${TIME_TEXT_NOT_PARSED}), so its ` +
        "answer would read every year.",
    });
  }
}

/** The gap a definite part asked by `code` leaves when its reading is not that code's series
 *  alone; null when it is, or when no code was asked. Every entry of the spec's
 *  `resolved.stat_vars.source_codes` must name `code`, compared upper-cased, with `exact` true.
 *  A spec that lists no code is not known to be the code's series, so it leaves a gap. */
export function codeGap(partIndex: number, part: Part, code: string | null): Gap | null {
  if (code === null || !isKnownPart(part) || part.status !== "definite") return null;
  const statVars = part.spec.resolved["stat_vars"];
  const held = isRecord(statVars) ? objects(statVars["source_codes"]) : [];
  const asked = code.toUpperCase();
  const exact = held.every(
    (entry) => text(entry["code"])?.toUpperCase() === asked && entry["exact"] === true,
  );
  if (held.length > 0 && exact) return null;
  const quoted = JSON.stringify(code);
  const fact =
    held.length === 0
      ? `Search's reading for series code ${quoted} names no series code, so it may hold ` +
        "another series"
      : `Search's reading for series code ${quoted} holds ${held.map(heldLine).join(", ")}, ` +
        "not that series alone";
  const exits =
    `Narrow it with variable or source, as in client.search({ codes: [${quoted}], ` +
    "source: ... }), or take the reading as it is: " +
    `client.fetch((answer.parts[${partIndex}] as DefinitePart).spec)`;
  return { partIndex, part, kind: "no_data", message: `${fact}. ${exits}`, options: [] };
}

function heldLine(entry: Readonly<Record<string, unknown>>): string {
  const shown = JSON.stringify(entry["code"] ?? null);
  return entry["exact"] === true ? shown : `${shown} (not exact)`;
}

function textOf(name: string, value: unknown): string | undefined {
  if (value === undefined) return undefined;
  if (typeof value === "string" && value.trim() !== "") return value.trim();
  throw invalid(`${name} is non-empty text, not ${shown(value)}.`);
}

function roleKey(argument: string, key: unknown, keys: readonly string[]): string {
  if (typeof key === "string" && keys.includes(key)) return key;
  throw invalid(`${argument} names ${shown(key)}; its role keys are ${keys.join(", ")}.`);
}

function entitiesOf(entities: unknown): { role: string; dcid: string }[] {
  if (!isRecord(entities)) {
    throw invalid(
      `entities is an object of role keys, such as { destination: ["country/KEN"] }, not ` +
        `${shown(entities)}.`,
    );
  }
  return Object.entries(entities).flatMap(([role, given]) => {
    roleKey("entities", role, Object.keys(ROLE_KEYS));
    if (given === null) {
      throw invalid(
        `entities.${role} is null; a search binds the roles it names, so leave the role out ` +
          "to leave it open.",
      );
    }
    // The same rule `client.fetch` reads a role by, so one form of `entities` serves both.
    const dcids = dcidsOf(given, `entities.${role}`);
    if (dcids === undefined) {
      throw invalid(
        `entities.${role} is not a list of dcids; bind the role to a list such as ` +
          '["country/KEN"].',
      );
    }
    return dcids.map((dcid) => ({ role, dcid }));
  });
}

function timeTextOf(window: unknown): string | null {
  const scope = windowScope(window);
  if (scope["kind"] === "range")
    return `${String(scope["start_year"])} to ${String(scope["end_year"])}`;
  return scope["kind"] === "latest" ? "latest" : null;
}

function openRolesOf(openRoles: unknown): string[] {
  if (!Array.isArray(openRoles)) {
    throw invalid(
      `openRoles is an array of role keys, such as ["origin"], not ${shown(openRoles)}.`,
    );
  }
  return openRoles.map((key: unknown) => roleKey("openRoles", key, FLOW_KEYS));
}

export function shown(value: unknown): string {
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) return "an array";
  if (value === null || typeof value !== "object") return String(value);
  return "an object";
}
