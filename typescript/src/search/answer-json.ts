/**
 * The answer format: an answer as JSON, which `answer.toJSON()` writes and `Answer.fromJSON`
 * reads, the same in every DFO client.
 *
 * The format is `{"format_version": 1, "question": …, "answer": …}`. An answer that carries codes
 * holds `"codes": […]` beside the same members: the series code each part's reading is checked
 * against, one per part in part order, each trimmed, so an answer read back checks each reading
 * against the code the caller asked for. Codes that `client.search({ codes })` takes, distinct
 * and none null, as an answer to a search by codes holds them, are format 2. Codes with a null,
 * for a part checked against none, or with one code for two parts, as a choice or follow can
 * carry them, are format 3, which a reader of formats 1 and 2 alone refuses. The writer uses the
 * lowest format that holds the answer. An answer to a question in words that carries no codes
 * holds no `codes`. `question` is the question asked, or null. `answer` is the Search response
 * body cut to the members a client reads, which `KEPT` lists, with the answer's trace id as its
 * `trace_id` when it has one. The cut drops what no rule reads, such as each spec's
 * `resolved.trace` and slots, the sentence-plan tokens' references, and the diagnostics beyond
 * `timed_out` and `warnings`. A member the cut keeps holds a copy of the value the response held,
 * malformed or not, so the body reads back exactly as the response read, and a change to the
 * written JSON leaves the answer it came from as it was.
 *
 * An answer from `/v2/search/resolve` is format 4: the same three members with the `/v2` answer
 * whole as `answer`, uncut, with the answer's trace id as its `trace_id` when it has one, which
 * a reader takes off again, and `codes` when the answer carries them, held as format 3 holds
 * them. `v1_request` is the `/api/v1` Search input a fetch that narrows, converts or stacks the
 * answer asks: an object for a search by codes, and null for an answer a choice or follow
 * settled, which no `/api/v1` search asks again. Without it, the question in words, if any, is
 * that input. A reader of formats 1 to 3 alone refuses format 4.
 */
import { InvalidRequestError } from "../core/errors.ts";
import { FormatError } from "../core/ref.ts";
import { frozenJson, isRecord, parseJson } from "../core/json.ts";
import { traceIdFrom } from "../core/trace.ts";
import { checkedCodes, shown } from "./structured.ts";

/** The members a cut keeps under one object: `true` keeps the member's value whole, and a nested
 *  table keeps only its members, of the object the member holds or of each object item of the
 *  array it holds. */
type Kept = { readonly [member: string]: true | Kept };

const SPEC: Kept = {
  spec_id: true,
  definition: true,
  resolved: {
    rendered_sentence: true,
    entity_groups: true,
    unit_conversion: true,
    stat_vars: { source_codes: true },
    sentence_plan: { segment: true, kind: true, axis: true, text: true },
    facets: { provenance: { label: true } },
  },
};

const PART: Kept = {
  status: true,
  variable_text: true,
  rendered_sentence: true,
  separate: true,
  restatement: true,
  operations: true,
  assumptions: true,
  reading_assumptions: true,
  departures: true,
  warnings: true,
  sources: true,
  entry: true,
  reading_entries: true,
  spec: SPEC,
  candidates: { specs: SPEC, ordering: true, truncated: true },
  no_data: {
    reason: true,
    message: true,
    options: { label: true, mentions: true, data_query: true },
  },
  unsupported: { code: true, detail: true },
};

/** The members of a Search response body that a client reads. */
export const KEPT: Kept = {
  kind: true,
  status: true,
  rendered_sentence: true,
  reason: true,
  parts: PART,
  diagnostics: { timed_out: true, warnings: true },
};

export const ANSWER_FORMAT_VERSION = 1;
/** The format of an answer whose codes `client.search({ codes })` takes: distinct, none null. */
export const CODES_FORMAT_VERSION = 2;
/** The format of an answer whose codes hold a null or one code for two parts. */
export const PART_CODES_FORMAT_VERSION = 3;
/** The format of an answer from `/v2/search/resolve`. */
export const V2_FORMAT_VERSION = 4;

/** An answer as JSON, in the answer format: format 1 for an answer to a question in words, and
 *  format 2 or 3, with the series code each part is checked against, for an answer that carries
 *  codes. Format 2 holds codes `client.search({ codes })` takes, and format 3 any other. Format
 *  4 holds an answer from `/v2/search/resolve` whole, with its codes when it carries them. */
export type AnswerJson =
  | {
      format_version: 1;
      question: string | null;
      answer: Readonly<Record<string, unknown>>;
    }
  | {
      format_version: 2;
      question: string | null;
      answer: Readonly<Record<string, unknown>>;
      codes: string[];
    }
  | {
      format_version: 3;
      question: string | null;
      answer: Readonly<Record<string, unknown>>;
      codes: (string | null)[];
    }
  | {
      format_version: 4;
      question: string | null;
      answer: Readonly<Record<string, unknown>>;
      codes?: (string | null)[];
      v1_request?: Readonly<Record<string, unknown>> | null;
    };

/** A copy of the value with only the members `kept` names: an object's, or each object item's of
 *  an array. Any other value is copied whole. */
function cut(value: unknown, kept: Kept): unknown {
  if (Array.isArray(value)) return value.map((item) => cut(item, kept));
  if (!isRecord(value)) return value;
  const out: Record<string, unknown> = {};
  for (const [member, child] of Object.entries(value)) {
    const rule = Object.hasOwn(kept, member) ? kept[member] : undefined;
    if (rule === undefined || child === undefined) continue;
    out[member] = rule === true ? structuredClone(child) : cut(child, rule);
  }
  return out;
}

/** A Search response body in the answer format, its trace id set to `traceId`, and `codes` the
 *  series code each part is checked against, or null for a question in words. */
export function answerJson(
  question: string | null,
  body: Readonly<Record<string, unknown>>,
  traceId: string | null,
  codes: readonly (string | null)[] | null,
): AnswerJson {
  const cutBody = cut(body, KEPT) as Record<string, unknown>;
  const answer = traceId === null ? cutBody : { ...cutBody, trace_id: traceId };
  if (codes === null) return { format_version: ANSWER_FORMAT_VERSION, question, answer };
  const searchable = searchCodes(codes);
  return searchable === null
    ? { format_version: PART_CODES_FORMAT_VERSION, question, answer, codes: [...codes] }
    : { format_version: CODES_FORMAT_VERSION, question, answer, codes: searchable };
}

/** An answer from `/v2/search/resolve` in format 4: its body whole, as a copy, its trace id as
 *  `trace_id` when it has one, its codes when it carries them, and its `/api/v1` input when the
 *  question does not stand for it. */
export function v2AnswerJson(
  question: string | null,
  body: Readonly<Record<string, unknown>>,
  traceId: string | null,
  codes: readonly (string | null)[] | null,
  v1Request: Readonly<Record<string, unknown>> | null,
): AnswerJson {
  const answer = structuredClone(body) as Record<string, unknown>;
  if (traceId !== null) answer["trace_id"] = traceId;
  const written: AnswerJson = { format_version: V2_FORMAT_VERSION, question, answer };
  if (codes !== null) written.codes = [...codes];
  if (JSON.stringify(v1Request) !== JSON.stringify(questionRequest(question))) {
    written.v1_request = v1Request === null ? null : structuredClone(v1Request);
  }
  return written;
}

/** The `/api/v1` Search input a question in words stands for; null without one. */
export function questionRequest(
  question: string | null,
): { readonly kind: "raw_text"; readonly query: string } | null {
  return question === null ? null : { kind: "raw_text", query: question };
}

/** The codes when `client.search({ codes })` takes them, as format 2 holds them, else null. */
function searchCodes(codes: readonly (string | null)[]): string[] | null {
  try {
    return checkedCodes(codes);
  } catch (error) {
    if (error instanceof InvalidRequestError) return null;
    throw error;
  }
}

const invalid = (pointer: string, detail: string): FormatError =>
  new FormatError("format_invalid", pointer, detail);

/**
 * The format version, the question, the body, its trace id, the codes its parts were asked
 * by, and the `/api/v1` input, from JSON in the answer format, its text or the parsed value. The
 * codes are null when the JSON holds none, and the input undefined when it holds no
 * `v1_request`. The body is checked by the caller, as a Search response is, and as a `/v2`
 * answer at format 4.
 *
 * @throws {FormatError} The value is not JSON, not an object, has a member the format does not
 *   name or lacks one, its `format_version` is not 1, 2, 3 or 4, it holds `codes` at format 1
 *   or lacks them at format 2 or 3, its `question` is not a string or null, its `answer` is not
 *   an object, or its `codes` do not hold one per part of the answer: at format 2 codes
 *   `client.search({ codes })` takes, distinct and none null, and at formats 3 and 4 non-blank
 *   strings or nulls, or it holds a `v1_request` outside format 4 or one that is not an object
 *   or null (`format_invalid`).
 */
export function readAnswerJson(value: unknown): {
  version: 1 | 2 | 3 | 4;
  question: string | null;
  body: Record<string, unknown>;
  traceId: string | null;
  codes: readonly (string | null)[] | null;
  v1Request: Readonly<Record<string, unknown>> | null | undefined;
} {
  let parsed: unknown = value;
  if (typeof value === "string") {
    try {
      parsed = parseJson(value);
    } catch (error) {
      throw Object.assign(invalid("", "not JSON"), { cause: error });
    }
  }
  if (!isRecord(parsed)) throw invalid("", "not an object");
  const members = ["format_version", "question", "answer"];
  for (const member of members) {
    if (!Object.hasOwn(parsed, member)) throw invalid(`/${member}`, "missing");
  }
  for (const member of Object.keys(parsed)) {
    if (!members.includes(member) && member !== CODES && member !== V1_REQUEST) {
      throw invalid(`/${member}`, "not a member of the format");
    }
  }
  const version = parsed["format_version"];
  if (
    version !== ANSWER_FORMAT_VERSION &&
    version !== CODES_FORMAT_VERSION &&
    version !== PART_CODES_FORMAT_VERSION &&
    version !== V2_FORMAT_VERSION
  ) {
    throw invalid(
      "/format_version",
      `not ${ANSWER_FORMAT_VERSION}, ${CODES_FORMAT_VERSION}, ${PART_CODES_FORMAT_VERSION} or ` +
        `${V2_FORMAT_VERSION}`,
    );
  }
  const hasCodes = Object.hasOwn(parsed, CODES);
  if ((version === CODES_FORMAT_VERSION || version === PART_CODES_FORMAT_VERSION) && !hasCodes) {
    throw invalid(`/${CODES}`, "missing");
  }
  if (version === ANSWER_FORMAT_VERSION && hasCodes) {
    throw invalid(`/${CODES}`, `not in format ${ANSWER_FORMAT_VERSION}`);
  }
  const hasRequest = Object.hasOwn(parsed, V1_REQUEST);
  if (hasRequest && version !== V2_FORMAT_VERSION) {
    throw invalid(`/${V1_REQUEST}`, `not in format ${version}`);
  }
  const given = hasRequest ? parsed[V1_REQUEST] : undefined;
  if (hasRequest && given !== null && !isRecord(given)) {
    throw invalid(`/${V1_REQUEST}`, "not an object or null");
  }
  // A copy, so a later change to the value read leaves what `fetch` posts and `toJSON` writes.
  const v1Request = isRecord(given) ? frozenJson(given) : (given as null | undefined);
  const { question, answer } = parsed;
  if (typeof question !== "string" && question !== null) {
    throw invalid("/question", "not a string or null");
  }
  if (!isRecord(answer)) throw invalid("/answer", "not an object");
  const codes = !hasCodes
    ? null
    : version === CODES_FORMAT_VERSION
      ? readSearchCodes(parsed[CODES], answer)
      : readPartCodes(parsed[CODES], answer);
  return {
    version,
    question,
    body: answer,
    traceId: traceIdFrom(answer["trace_id"]),
    codes,
    v1Request,
  };
}

const CODES = "codes";
const V1_REQUEST = "v1_request";

/** Format 2's `codes` member, read as `client.search({ codes })` reads codes, one per part of
 *  `body`. */
function readSearchCodes(value: unknown, body: Readonly<Record<string, unknown>>): string[] {
  let codes: string[];
  try {
    codes = checkedCodes(value);
  } catch (error) {
    if (!(error instanceof InvalidRequestError)) throw error;
    throw Object.assign(invalid(`/${CODES}`, error.detail), { cause: error });
  }
  return perPart(codes, body);
}

/** Format 3's and format 4's `codes` member, one per part of `body`: each code trimmed as
 *  `client.search({ codes })` trims it, or null. */
function readPartCodes(
  value: unknown,
  body: Readonly<Record<string, unknown>>,
): readonly (string | null)[] {
  const pointer = `/${CODES}`;
  if (!Array.isArray(value)) throw invalid(pointer, "not an array");
  const codes = value.map((given: unknown) => {
    if (given === null) return null;
    const code = typeof given === "string" ? given.trim() : "";
    if (code === "") {
      throw invalid(pointer, `holds ${shown(given)}; each code is a non-empty string or null`);
    }
    return code;
  });
  return perPart(codes, body);
}

/** The codes, refused unless they are one per part of `body`. */
function perPart<T extends string | null>(
  codes: T[],
  body: Readonly<Record<string, unknown>>,
): T[] {
  const parts = body["parts"];
  const count = Array.isArray(parts) ? parts.length : 0;
  if (count !== codes.length) {
    throw invalid(
      `/${CODES}`,
      `holds ${codes.length} codes for ${count} parts; it holds one per part`,
    );
  }
  return codes;
}
