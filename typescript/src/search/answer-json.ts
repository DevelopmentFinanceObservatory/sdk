/**
 * The answer format: an answer as JSON, which `answer.toJSON()` writes and `Answer.fromJSON`
 * reads, the same in every DFO client.
 *
 * The format is `{"format_version": 4, "question": …, "answer": …}`. `question` is the question
 * asked, or null. `answer` is Search's response whole, with the answer's trace id as its
 * `trace_id` when it has one, which the reader takes off again. An answer that carries codes
 * holds `"codes": […]` beside the same members: the series code each part's reading is checked
 * against, one per part in part order, each trimmed, or null for a part checked against none.
 *
 * Formats 1 to 3 hold answers from `/api/v1`. They name no `/v2` dataset, so the reader refuses
 * them and asks for the question again.
 */
import { FormatError } from "../core/ref.ts";
import { isRecord, parseJson } from "../core/json.ts";
import { traceIdFrom } from "../core/trace.ts";
import { shown } from "./structured.ts";

const FORMAT_VERSION = 4;
/** The formats of an answer from `/api/v1`. */
const V1_FORMATS: readonly unknown[] = [1, 2, 3];

/** An answer as JSON, in the answer format: Search's response whole, with the series code each
 *  part is checked against when the answer carries codes. */
export type AnswerJson = {
  format_version: 4;
  question: string | null;
  answer: Readonly<Record<string, unknown>>;
  codes?: (string | null)[];
};

/** An answer in the answer format: its body whole, as a copy, its trace id as `trace_id` when it
 *  has one, and its codes when it carries them. */
export function answerJson(
  question: string | null,
  body: Readonly<Record<string, unknown>>,
  traceId: string | null,
  codes: readonly (string | null)[] | null,
): AnswerJson {
  const answer = structuredClone(body) as Record<string, unknown>;
  if (traceId !== null) answer["trace_id"] = traceId;
  const written: AnswerJson = { format_version: FORMAT_VERSION, question, answer };
  if (codes !== null) written.codes = [...codes];
  return written;
}

const invalid = (pointer: string, detail: string): FormatError =>
  new FormatError("format_invalid", pointer, detail);

const CODES = "codes";

/**
 * The question, the body without its trace id, the trace id and the codes its parts were asked
 * by, from JSON in the answer format, its text or the parsed value. The codes are null when the
 * JSON holds none. The caller checks the body as it checks a Search response.
 *
 * @throws {FormatError} The value is not JSON, not an object, has a member the format does not
 *   name or lacks one, its `format_version` is not 4, its `question` is not a string or null, its
 *   `answer` is not an object, or its `codes` do not hold one non-blank string or null per part of
 *   the answer (`format_invalid`).
 */
export function readAnswerJson(value: unknown): {
  question: string | null;
  body: Record<string, unknown>;
  traceId: string | null;
  codes: readonly (string | null)[] | null;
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
  const version = parsed["format_version"];
  if (V1_FORMATS.includes(version)) {
    throw invalid(
      "/format_version",
      `${String(version)}, an answer from DFO's /api/v1, which DFO does not serve; ask the ` +
        "question again with client.search",
    );
  }
  const members = ["format_version", "question", "answer"];
  for (const member of members) {
    if (!Object.hasOwn(parsed, member)) throw invalid(`/${member}`, "missing");
  }
  for (const member of Object.keys(parsed)) {
    if (!members.includes(member) && member !== CODES) {
      throw invalid(`/${member}`, "not a member of the format");
    }
  }
  if (version !== FORMAT_VERSION) {
    throw invalid("/format_version", `not ${FORMAT_VERSION}; a later client reads it`);
  }
  const { question, answer } = parsed;
  if (typeof question !== "string" && question !== null) {
    throw invalid("/question", "not a string or null");
  }
  if (!isRecord(answer)) throw invalid("/answer", "not an object");
  const { trace_id: traceId, ...body } = answer;
  return {
    question,
    body,
    traceId: traceIdFrom(traceId),
    codes: Object.hasOwn(parsed, CODES) ? readPartCodes(parsed[CODES], body) : null,
  };
}

/** The `codes` member, one per part of `body`: each code trimmed as `client.search({ codes })`
 *  trims it, or null. */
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
  const parts = body["parts"];
  const count = Array.isArray(parts) ? parts.length : 0;
  if (count !== codes.length) {
    throw invalid(pointer, `holds ${codes.length} codes for ${count} parts; it holds one per part`);
  }
  return codes;
}
