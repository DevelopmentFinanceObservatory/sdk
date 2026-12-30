/**
 * The facts an answer's part states beside its reading, and the parsed question a saved dataset's
 * gap can hold, as the client reads them. `core/parse.ts` reads them from an answer and from a
 * saved file. A field that lists named values takes any other string too, since a newer server can
 * send one.
 */

/** How much a warning matters. */
export type Severity = "info" | "warn" | "degraded";

/** What Search filled in that the question left open. */
export type AssumptionKind = "name_corrected" | "declared_default" | "open_role" | "place_scope";

/** How a reading differs from what the question asked. */
export type DepartureCode =
  | "closest_match"
  | "measure_not_applied"
  | "codes_summed"
  | "operation_not_applied"
  | "breakdown_not_applied"
  | "entity_unavailable"
  | "member_unavailable"
  | "year_unavailable"
  | "modelled_values"
  | "group_read_as_members"
  | "whole_total_read"
  | "whole_total_unpublished"
  | "official_donors_read"
  | "direction_discarded"
  | "organisation_read_as_source"
  | "direction_inferred"
  | "organisation_read_as_party"
  | "core_contribution_read"
  | "dataset_defaulted"
  | "scope_limited";

/** Why a part has no data. */
export type NoDataReason =
  | "source_not_resolved"
  | "source_ambiguous"
  | "source_code_not_held"
  | "source_code_ambiguous"
  | "source_code_shares_variable"
  | "entity_not_resolved"
  | "entity_ambiguous"
  | "entity_set_too_large"
  | "entity_role_not_admitted"
  | "variable_not_resolved"
  | "role_not_resolved"
  | "unit_not_resolved"
  | "rate_coverage_gap"
  | "no_matching_slice"
  | "binding_mismatch"
  | "denominator_not_available"
  | "no_observations"
  | "facet_not_available"
  | "role_incompatible"
  | "role_signature_incompatible"
  | "qualifier_not_bound"
  | "timed_out";

/** Why Search declined a question. */
export type DeclinedReason = "out_of_scope" | "requires_analysis";

/** One thing Search filled in that the question left open, with the words it states for it. */
export type Assumption = {
  kind: AssumptionKind | (string & {});
  /** The binding whose edit replaces the assumption, such as `how:` and a property's dcid. */
  binding_ref: string;
  /** The words the assumption reads as, such as "official development assistance". */
  text: string;
  /** The dcids of the values Search bound; empty for an open role and the place scope. */
  refs?: string[];
};

/** One way a reading differs from what the question asked. */
export type Departure = {
  code: DepartureCode | (string & {});
  /** The binding whose edit clears the departure; null or absent when no edit does. */
  binding_ref?: string | null;
  /** What the question named, in its own words. */
  asked?: string | null;
  /** What the answer shows instead. */
  shown?: string | null;
  /** The departure in one or two sentences. */
  text: string;
};

/** A computation the question asked for, which Search leaves to the caller. */
export type RequestedOperation = {
  verb:
    | ("rank" | "aggregate" | "growth" | "share_of" | "explain" | "forecast" | "report")
    | (string & {});
  /** The question's words that ask for it, such as "top 5 donors". */
  phrase: string;
  /** The axis it runs across; null or absent when the verb names none. */
  over?: ("place" | "origin" | "destination" | "category" | "year") | (string & {}) | null;
  /** The year a forecast projects to. */
  target_year?: number | null;
};

/** A warning the server attached to an answer, a part or a dataset. */
export type Notice = {
  /** Its registry code, such as `date_coverage_partial`. */
  code: string;
  severity: Severity | (string & {});
  message: string;
  /** The id of the dataset it concerns, when it concerns one. */
  spec_id?: string | null;
  /** The counts and labels the message states. */
  params?: Record<string, number | string | string[]> | null;
};

/** A notice, under the name the wire gives it. */
export type Warning = Notice;

/** A parsed question, as an option of a saved gap can hold it. */
export type ParsedInput = {
  kind: "parsed";
  parts: { variable_text: string; [member: string]: unknown }[];
  [member: string]: unknown;
};
