/**
 * The facts an answer's part states beside its reading, and the parsed question a saved dataset's
 * gap can hold, as the client reads them. `core/parse.ts` reads them from an answer and from a
 * saved file. A field that lists named values takes any other string too, since a newer server can
 * send one.
 */

/** How much a warning matters. */
export type Severity = "info" | "warn" | "degraded";

/** One thing Search filled in that the question left open, with the words it states for it. */
export type Assumption = {
  /** Its code, such as `name_corrected`. */
  kind: string;
  /** The binding whose edit replaces the assumption, such as `how:` and a property's dcid. */
  binding_ref: string;
  /** The words the assumption reads as, such as "official development assistance". */
  text: string;
  /** The dcids of the values Search bound; empty for an open role and the place scope. */
  refs?: string[];
};

/** One way a reading differs from what the question asked. */
export type Departure = {
  /** Its code, such as `closest_match`. */
  code: string;
  /** The binding whose edit clears the departure; null or absent when no edit does. */
  binding_ref?: string | null;
  /** What the question named, in its own words. */
  asked?: string | null;
  /** What the answer shows instead. */
  shown?: string | null;
  /** The departure in one or two sentences, empty when the server gives none. */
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
