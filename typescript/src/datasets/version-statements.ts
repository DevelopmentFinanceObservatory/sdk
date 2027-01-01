/**
 * What a `/v2` version's facts state of the link it is cited by, what it was computed from and the
 * group totals it left out. A saved file keeps them under `dfo.version_facts`, one object per
 * member, in the form the facts have.
 */
import { isRecord, objects } from "../core/json.ts";
import type { Member } from "./dataset.ts";
import type { PartyTotalsLeftOut } from "./party-totals.ts";

/** The periods the relative periods of a calculation resolved to, as `/v2` states them. */
export type VersionPeriods = {
  /** The latest period the relative periods count from. */
  readonly period?: string;
  /** The rule that chose it, such as `half1`, the newest period at least half the series hold. */
  readonly rule?: string;
  /** The series with no value at the period. */
  readonly left_out?: readonly { readonly input?: string; readonly label: string }[];
  /** The later period the named places or parties in `without` have no value in. */
  readonly newer?: { readonly period: string; readonly without: readonly (readonly string[])[] };
  /** The period each growth that states no first one starts at, by step name. */
  readonly from?: Readonly<Record<string, string>>;
};

type MemberStatements = Pick<Member, "citeAs" | "inputs" | "resolvedPeriods">;

type Total = { readonly id: string; readonly label: string };

export type VersionStatements = {
  cite_as?: string;
  inputs?: Readonly<Record<string, string>>;
  resolved_periods?: VersionPeriods;
  party_totals_left_out?: readonly Total[];
};

const isIdMap = (value: unknown): value is Record<string, string> =>
  isRecord(value) && Object.values(value).every((id) => typeof id === "string");

/** What `facts`, or a saved file's record of them, state. A member of another shape is left
 *  out. */
export function versionStatements(facts: Readonly<Record<string, unknown>>): VersionStatements {
  const { cite_as: link, inputs, resolved_periods: periods } = facts;
  const totals = objects(facts["party_totals_left_out"]).flatMap(({ id, label }) =>
    typeof id === "string" && typeof label === "string" ? [{ id, label }] : [],
  );
  return {
    ...(typeof link === "string" ? { cite_as: link } : {}),
    ...(isIdMap(inputs) ? { inputs: { ...inputs } } : {}),
    ...(isRecord(periods) ? { resolved_periods: structuredClone(periods) } : {}),
    ...(totals.length > 0 ? { party_totals_left_out: totals } : {}),
  };
}

export const memberStatements = ({
  cite_as: citeAs,
  inputs,
  resolved_periods: resolvedPeriods,
}: VersionStatements): MemberStatements => ({
  ...(citeAs === undefined ? {} : { citeAs }),
  ...(inputs === undefined ? {} : { inputs: Object.freeze(inputs) }),
  ...(resolvedPeriods === undefined ? {} : { resolvedPeriods: Object.freeze(resolvedPeriods) }),
});

/** A member's statements as a saved file and a provenance record write them. */
export const statementsJson = ({
  citeAs,
  inputs,
  resolvedPeriods,
}: MemberStatements): Omit<VersionStatements, "party_totals_left_out"> => ({
  ...(citeAs === undefined ? {} : { cite_as: citeAs }),
  ...(inputs === undefined ? {} : { inputs }),
  ...(resolvedPeriods === undefined ? {} : { resolved_periods: resolvedPeriods }),
});

/** The group totals versions left out, one entry for each that left any, from its dataset id and
 *  statements. */
export const versionTotals = (
  versions: readonly (readonly [specId: string, stated: VersionStatements])[],
): PartyTotalsLeftOut[] =>
  versions.flatMap(([specId, { party_totals_left_out: totals }]) =>
    totals === undefined
      ? []
      : [
          Object.freeze({
            specId,
            role: null,
            roleKey: null,
            entities: Object.freeze(totals.map(({ id }) => id)),
            provenance: null,
            everyProvenance: true,
            keptIn: Object.freeze([]),
            labels: Object.freeze(Object.fromEntries(totals.map(({ id, label }) => [id, label]))),
          }),
        ],
  );
