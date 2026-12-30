/**
 * The parts of a Search answer as `Answer.parts` gives them. A part types the members the client
 * acts on: `status` and the member it names (`spec`, `candidates.specs`, `no_data.reason` or
 * `unsupported.code`), and within a spec its `spec_id`, `definition.spec_id`,
 * `definition.identity` and `resolved`. Every other member is `unknown`. Read assumptions,
 * departures, operations and warnings from `answer.facts`, which reads them through `partFacts`.
 * The wire schemas are in `@developmentfinance/client/wire`.
 */
import type { NoDataReason } from "./facts.ts";
import { isRecord, text } from "./json.ts";
import type { UnknownPart } from "./unknown-part.ts";

/** A part that holds a reading. */
export type DefinitePart = {
  readonly status: "definite";
  /** The reading. The client checks its `spec_id`, its `definition`'s `spec_id` and `identity`,
   *  and that `resolved` is an object. Every other member, the members of `resolved` among
   *  them, is `unknown`. `client.fetch` takes it as it is. */
  readonly spec: {
    readonly spec_id: string;
    readonly definition: {
      readonly spec_id: string;
      readonly identity: Readonly<Record<string, unknown>>;
      readonly [member: string]: unknown;
    };
    /** Search's reading of the spec. Its members are unchecked. */
    readonly resolved: Readonly<Record<string, unknown>>;
    readonly [member: string]: unknown;
  };
  /** Unchecked. Read assumptions, departures, operations and warnings from `answer.facts`. */
  readonly [member: string]: unknown;
};

/** A part with several readings, one of which a choice settles. */
export type CandidatesPart = {
  readonly status: "candidates";
  readonly candidates: {
    /** Each reading, checked as a definite part's `spec` is. */
    readonly specs: readonly DefinitePart["spec"][];
    readonly [member: string]: unknown;
  };
  /** Unchecked. Read assumptions, departures, operations and warnings from `answer.facts`. */
  readonly [member: string]: unknown;
};

/** A part Search found no data for, with the reason. */
export type NoDataPart = {
  readonly status: "no_data";
  readonly no_data: {
    readonly reason: NoDataReason | (string & {});
    readonly [member: string]: unknown;
  };
  /** Unchecked. Read assumptions, departures, operations and warnings from `answer.facts`. */
  readonly [member: string]: unknown;
};

/** A part asking for something Search does not support, with the code. */
export type UnsupportedPart = {
  readonly status: "unsupported";
  readonly unsupported: { readonly code: string; readonly [member: string]: unknown };
  /** Unchecked. Read assumptions, departures, operations and warnings from `answer.facts`. */
  readonly [member: string]: unknown;
};

/** A part whose status this release knows and that holds the members the client checks. Its
 *  `status` narrows it. */
export type KnownPart = DefinitePart | CandidatesPart | NoDataPart | UnsupportedPart;

/** One part of an answer, as `Answer.parts` holds it. */
export type Part = KnownPart | UnknownPart;

export type { UnknownPart };

/** The part statuses this release knows. */
export const PART_STATUSES: readonly KnownPart["status"][] = [
  "definite",
  "candidates",
  "no_data",
  "unsupported",
];

/** Whether a value is a reading: an object with a string `spec_id`, a `definition` with its own
 *  string `spec_id` and an `identity` object, and a `resolved` object. */
const isReading = (value: unknown): boolean =>
  isRecord(value) &&
  typeof value["spec_id"] === "string" &&
  isRecord(value["definition"]) &&
  typeof value["definition"]["spec_id"] === "string" &&
  isRecord(value["definition"]["identity"]) &&
  isRecord(value["resolved"]);

/**
 * True for a part whose status this release knows and that holds each member the client acts on
 * for that status as its JSON type, down to a spec's `spec_id`, `definition` and `resolved`. Such
 * a part then narrows on `status`. Every part of an answer from `client.search` whose status is
 * known passes.
 */
export function isKnownPart(part: Part): part is KnownPart {
  const { spec, candidates, no_data: noData, unsupported } = part as Record<string, unknown>;
  switch (part.status) {
    case "definite":
      return isReading(spec);
    case "candidates":
      return (
        isRecord(candidates) &&
        Array.isArray(candidates["specs"]) &&
        candidates["specs"].every(isReading)
      );
    case "no_data":
      return isRecord(noData) && typeof noData["reason"] === "string";
    case "unsupported":
      return isRecord(unsupported) && typeof unsupported["code"] === "string";
    default:
      return false;
  }
}

/** A part's variable text, or null when the part holds none or holds a value that is not a
 *  string. */
export const partText = (part: Part): string | null => text(part.variable_text);

/** The definite parts, in order. */
export function definiteParts(parts: readonly Part[]): DefinitePart[] {
  return parts.filter(
    (part): part is DefinitePart => isKnownPart(part) && part.status === "definite",
  );
}
