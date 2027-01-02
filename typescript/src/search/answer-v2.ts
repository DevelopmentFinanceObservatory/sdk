/**
 * Search at `POST /v2/search/resolve`, as the Python client's `dfo._search.answer_v2` reads it.
 *
 * `answerFromV2Body` reads each part into the form `core/parts.ts` types, which a saved file's gaps
 * use too. A part asked by a series code is a gap of kind `no_data` unless its names of kind `code`
 * name that code alone, each with `exact` true. A code name whose `exact` is false or missing
 * leaves the gap, so `fetch` asks the reader to confirm the series.
 *
 * The answer's actions:
 *
 * - a chosen candidate, or a followed alternative that names a dataset and carries no edit, posts
 *   `{"base": <dataset id>}`, which describes that dataset as a one-part answer with no model call;
 * - a followed alternative that carries an `edit` posts the edit to `POST /v2/datasets`, then the
 *   stored dataset's id as a `base`;
 * - a chosen option, or a followed alternative that carries only an `ask`, posts the ask;
 * - each reply of one part replaces the chosen part alone (`replacePart`). An ask answered with
 *   another number of parts, or declined, and an alternative of a declined answer's refusal, are a
 *   new question, and the new answer is Search's answer to it whole. An ask with a coded part reads
 *   one part per part it asks, so a reply with another number of parts is a `contract_violation`;
 * - each reply is checked against the series codes of the request posted (`requestCodes`),
 *   whatever the answer it came from carried, and a described dataset's part against none.
 */
import { Answer } from "./answer.ts";
import type { AnswerContext, Candidate, Gap, Option, SearchOptions } from "./answer.ts";
import { followable, otherSources, partIndex, sourceRows } from "./choices.ts";
import type { ChoiceKey, SourceKey } from "./choices.ts";
import { checkReply } from "./structured.ts";
import type { CodePart } from "./structured.ts";
import { clientError } from "../core/errors.ts";
import type { InvalidRequestError } from "../core/errors.ts";
import { canonicalJson, frozenJson, isRecord, list, objects, text } from "../core/json.ts";
import { alternativesOf, refusalOf, warningsOf } from "../core/parse.ts";
import type { Alternative } from "../core/parse.ts";
import type { Part } from "../core/parts.ts";
import { describing, traceIdOf } from "../core/trace.ts";
import { storedEdit, v2Role } from "../datasets/edits.ts";
import { objectOf, send, unexpected } from "../datasets/v2.ts";
import { SEARCH_TIMEOUT_MS } from "../http/transport.ts";
import type { Transport } from "../http/transport.ts";

const RESOLVE_PATH = "/search/resolve";
/** Another string reads as `mixed`. */
const STATUSES: ReadonlySet<string> = new Set([
  "definite",
  "candidates",
  "no_data",
  "unsupported",
  "mixed",
  "declined",
]);
export type V2SearchBody = { readonly question: string } | { readonly parts: readonly object[] };

export const partsBody = (parts: readonly CodePart[]): { parts: Record<string, unknown>[] } => ({
  parts: parts.map(({ text, code, entities = [], time, openRoles = [], source }) => ({
    text,
    separate: true,
    ...(openRoles.length > 0 ? { open_roles: openRoles.map(v2Role) } : {}),
    ...(entities.length > 0
      ? {
          entities: entities.map(({ role, dcid }) => ({
            text: dcid,
            node: dcid,
            role: v2Role(role),
          })),
        }
      : {}),
    ...(time === undefined ? {} : { time }),
    ...(source === undefined ? {} : { sources: [{ text: source }] }),
    code,
  })),
});

export async function resolveV2Answer(
  context: AnswerContext,
  body: V2SearchBody | Readonly<Record<string, unknown>>,
  options: SearchOptions & {
    question: string | null;
    codes?: readonly (string | null)[];
  },
): Promise<Answer> {
  const { answer, traceId } = await postAnswer(context.transport, body, options);
  return describing(traceId, () =>
    answerFromV2Body(answer, context, options.question, traceId, options.codes),
  );
}

async function postAnswer(
  transport: Transport,
  body: unknown,
  options: SearchOptions,
): Promise<{ answer: Record<string, unknown>; traceId: string | null }> {
  const sent = await send(
    transport,
    "POST",
    new URL(`${transport.baseUrl.href}${RESOLVE_PATH}`),
    {
      deadline: transport.callDeadline(options.timeout, SEARCH_TIMEOUT_MS),
      signal: options.signal,
    },
    { json: body, attemptTimeout: Infinity },
  );
  if (sent.response.status !== 200) throw unexpected(sent, "POST");
  const answer = objectOf(sent);
  return { answer, traceId: traceIdOf(sent.response.headers) ?? text(answer["trace_id"]) };
}

async function described(
  transport: Transport,
  datasetId: string,
  options: SearchOptions,
): Promise<{
  answer: Record<string, unknown>;
  part: Record<string, unknown>;
  traceId: string | null;
}> {
  const { answer, traceId } = await postAnswer(transport, { base: datasetId }, options);
  const parts = answer["parts"];
  if (!Array.isArray(parts) || parts.length !== 1 || !isRecord(parts[0])) {
    throw clientError("contract_violation", {
      detail: `Search described ${datasetId} with no answer of one part.`,
      pointer: "/parts",
      traceId,
    });
  }
  return { answer, part: parts[0], traceId };
}

export type V2Carried = {
  readonly context: AnswerContext;
  readonly codes: readonly (string | null)[] | null;
};

export async function chooseV2(
  answer: Answer,
  carried: V2Carried,
  gap: Gap,
  chosen: Candidate | Option,
  options: SearchOptions,
): Promise<Answer> {
  if (chosen.kind === "candidate") {
    const codes = cleared(carried.codes, gap.partIndex);
    return inPlace(answer, carried, gap.partIndex, chosen.spec.spec_id, codes, options);
  }
  const query = chosen.dataQuery;
  if (query === null) {
    throw clientError("contract_violation", {
      detail: `The option ${JSON.stringify(chosen.label)} carries no ask to post.`,
      traceId: answer.traceId,
    });
  }
  return asked(answer, carried, gap.partIndex, query, options);
}

export async function followV2(
  answer: Answer,
  carried: V2Carried,
  source: SourceKey | Alternative,
  part: ChoiceKey | undefined,
  options: SearchOptions,
): Promise<Answer> {
  const { index, alternative } = describing(answer.traceId, () => followed(answer, source, part));
  const codes = cleared(carried.codes, index);
  const edit = alternative.raw["edit"];
  let dataset: string;
  if (isRecord(edit)) {
    const { transport } = carried.context;
    dataset = await storedEdit(transport, edit, {
      deadline: transport.callDeadline(options.timeout),
      signal: options.signal,
    });
  } else if (alternative.dataset !== null) {
    dataset = alternative.dataset;
  } else {
    return asked(
      answer,
      carried,
      index,
      alternative.raw["ask"] as Readonly<Record<string, unknown>>,
      options,
    );
  }
  return inPlace(answer, carried, index, dataset, codes, options);
}

/** A described dataset's part is the reader's choice, checked against no code. */
function cleared(
  codes: readonly (string | null)[] | null,
  index: number | null,
): (string | null)[] | null {
  if (codes === null) return null;
  const copy = [...codes];
  if (index !== null) copy[index] = null;
  return copy;
}

function joined(first: unknown, second: unknown): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = [];
  const seen = new Set<string>();
  for (const item of [...objects(first), ...objects(second)]) {
    const key = JSON.stringify(item);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}

/** Search's answer to an alternative's or option's ask, in place of part `index` when it answers
 *  with one part to an ask of at most one coded part, else whole, as a new question. */
async function asked(
  answer: Answer,
  carried: V2Carried,
  index: number | null,
  ask: Readonly<Record<string, unknown>>,
  options: SearchOptions,
): Promise<Answer> {
  const { context } = carried;
  const question = text(ask["question"]);
  const reply = await postAnswer(context.transport, ask, options);
  const { traceId } = reply;
  const parts = reply.answer["parts"];
  const asks = requestCodes(ask);
  if (
    index === null ||
    reply.answer["status"] === "declined" ||
    !Array.isArray(parts) ||
    parts.length !== 1 ||
    !isRecord(parts[0]) ||
    (asks !== null && asks.length !== 1)
  ) {
    return describing(traceId, () =>
      answerFromV2Body(reply.answer, context, question, traceId, asks ?? undefined),
    );
  }
  const codes = carried.codes === null ? answer.parts.map(() => null) : [...carried.codes];
  codes[index] = asks === null ? null : asks[0]!;
  return describing(traceId, () =>
    answerFromV2Body(
      replacePart(answer.raw, index, reply.answer),
      context,
      answer.question,
      traceId,
      carried.codes === null && codes.every((code) => code === null) ? undefined : codes,
    ),
  );
}

/** The series code each part of a submitted `/v2` request asks by, in part order, null for a
 *  part that names none; null for a request with no part that names a code, such as a question
 *  in words or a `base`. */
export function requestCodes(request: Readonly<Record<string, unknown>>): (string | null)[] | null {
  const codes = list(request["parts"]).map((part) => {
    const code = isRecord(part) ? text(part["code"]) : null;
    return code === "" ? null : code;
  });
  return codes.some((code) => code !== null) ? codes : null;
}

async function inPlace(
  answer: Answer,
  carried: V2Carried,
  index: number | null,
  dataset: string,
  codes: readonly (string | null)[] | null,
  options: SearchOptions,
): Promise<Answer> {
  const { context } = carried;
  const fresh = await described(context.transport, dataset, options);
  const { traceId } = fresh;
  const held = index === null ? null : list(answer.raw["parts"])[index];
  const reply = worded(fresh, isRecord(held) ? text(held["question"]) : null);
  if (index === null) {
    return describing(traceId, () => answerFromV2Body(reply, context, null, traceId));
  }
  return describing(traceId, () =>
    answerFromV2Body(
      replacePart(answer.raw, index, reply),
      context,
      answer.question,
      traceId,
      codes ?? undefined,
    ),
  );
}

/** The description of a dataset with its part's `question` set to `words`, those the reader
 *  asked by, or left out for null. Search gives the dataset's id there. */
function worded(
  { answer, part }: Pick<Awaited<ReturnType<typeof described>>, "answer" | "part">,
  words: string | null,
): Record<string, unknown> {
  const named: Record<string, unknown> = { ...part, question: words };
  if (words === null) delete named["question"];
  return { ...answer, parts: [named] };
}

/**
 * The `/v2` answer body `answer` with part `index` replaced by the one part of `reply`, and every
 * other part kept as it is.
 *
 * The new body has no `sentence`, so the reader joins the parts' sentences. Its `next` loses the
 * derive request when no part still has steps and a dataset, the condition under which Search adds
 * it.
 *
 * `release` names the release every part was read against. When the kept parts were read against
 * another release than the reply, the body would belong to none, so the call throws
 * `choice_invalid` and the caller asks the question again. `as_of` follows `release`, and is
 * dropped when the days differ.
 */
export function replacePart(
  answer: Readonly<Record<string, unknown>>,
  index: number,
  reply: Readonly<Record<string, unknown>>,
): Record<string, unknown> {
  const part = list(reply["parts"])[0] as Readonly<Record<string, unknown>>;
  const parts = [...list(answer["parts"])];
  if (parts.length > 1 && JSON.stringify(answer["release"]) !== JSON.stringify(reply["release"])) {
    throw refuse(
      "Search read the new part against another release than the other parts, so one answer cannot hold them; ask the question again.",
    );
  }
  parts[index] = Object.hasOwn(part, "index") ? { ...part, index } : part;
  const statuses = new Set(parts.map((each) => (isRecord(each) ? each["status"] : undefined)));
  const body: Record<string, unknown> = Object.fromEntries(
    Object.entries(answer).filter(
      ([member]) =>
        member !== "sentence" &&
        member !== "warnings" &&
        member !== "next" &&
        !READ_AGAINST.includes(member),
    ),
  );
  body["status"] = statuses.size === 1 ? [...statuses][0] : "mixed";
  body["parts"] = parts;
  for (const member of READ_AGAINST) {
    if (
      Object.hasOwn(reply, member) &&
      (parts.length === 1 || JSON.stringify(answer[member]) === JSON.stringify(reply[member]))
    ) {
      body[member] = reply[member];
    }
  }
  const warnings = joined(answer["warnings"], reply["warnings"]);
  if (warnings.length > 0) body["warnings"] = warnings;
  const stepped = parts.some(
    (each) => isRecord(each) && list(each["steps"]).length > 0 && isRecord(each["dataset"]),
  );
  const requests = joined(answer["next"], reply["next"]).filter(
    (each) => stepped || !derives(each),
  );
  if (requests.length > 0) body["next"] = requests;
  return body;
}

const derives = (request: Readonly<Record<string, unknown>>): boolean =>
  request["method"] === "POST" &&
  request["href"] === "/v2/datasets" &&
  request["body_schema"] === "DatasetCreateRequest";

const READ_AGAINST: readonly string[] = ["release", "as_of"];

const refuse = (detail: string): InvalidRequestError => clientError("choice_invalid", { detail });

const isKey = (key: unknown): key is number | string =>
  typeof key === "string" || (typeof key === "number" && Number.isInteger(key));

function followed(
  answer: Answer,
  source: SourceKey | Alternative,
  part: ChoiceKey | undefined,
): { index: number | null; alternative: Alternative } {
  if (part !== undefined && !isKey(part)) {
    throw refuse(`${String(part)} is not an index or a key.`);
  }
  let index: number | null;
  let alternative: Alternative;
  if (isRecord(source)) {
    ({ index, alternative } = held(answer, source, part));
  } else if (!isKey(source)) {
    throw refuse(`${String(source)} is not an index, a key or an Alternative.`);
  } else {
    index = part === undefined ? sourcedPart(answer) : partIndex(answer.parts, [], part);
    alternative = sourceAlternative(answer, index, source);
  }
  const named = JSON.stringify(alternative.label);
  const at = index === null ? "this answer" : `part ${index}`;
  if (alternative.active === true) throw refuse(`${named} is what ${at} reads already.`);
  if (alternative.available === false) {
    throw refuse(`${named} cannot answer ${at} (${alternative.reason ?? "not available"}).`);
  }
  if (!followable(alternative)) {
    throw refuse(`${named} carries no dataset, edit or ask to follow.`);
  }
  return { index, alternative };
}

/** Compared as canonical JSON, `raw` included, so the order of an object's members does not
 *  count, as in the Python client. */
const equal = (a: Alternative, b: Alternative): boolean => canonicalJson(a) === canonicalJson(b);

function offered(answer: Answer, index: number): readonly Alternative[] {
  const facts = answer.facts[index]!;
  return [...facts.alternatives, ...(facts.refusal?.alternatives ?? [])];
}

/**
 * The part that offers `alternative`, null for the refusal of a declined answer, and the
 * alternative as this answer has it, whose server object `follow` posts. Without `part`, the
 * object's place in this answer names the part, else the one alternative read from an equal server
 * object does. A copy equal to alternatives of several places is refused, since each would replace
 * another part.
 */
function held(
  answer: Answer,
  alternative: Alternative,
  part: ChoiceKey | undefined,
): { index: number | null; alternative: Alternative } {
  const indices: (number | null)[] =
    part === undefined ? answer.parts.map((_, at) => at) : [partIndex(answer.parts, [], part)];
  if (part === undefined && answer.refusal !== null) indices.push(null);
  const places = indices.flatMap((index) =>
    (index === null ? answer.refusal!.alternatives : offered(answer, index)).map((each) => ({
      index,
      alternative: each,
    })),
  );
  const own = places.find((place) => place.alternative === alternative);
  if (own !== undefined) return own;
  const found = places.filter((place) => equal(place.alternative, alternative));
  const named = JSON.stringify(alternative.label);
  const at = new Set(found.map((place) => place.index));
  if (at.size === 1) return found[0]!;
  if (at.size > 1) {
    const listed = [...at].map((index) => (index === null ? "the refusal" : `part ${index}`));
    throw refuse(
      `${named} is an alternative of ${listed.join(" and ")}; name the part: ` +
        "answer.follow(alternative, { part }).",
    );
  }
  const where = part === undefined ? "this answer" : `part ${String(indices[0])}`;
  throw refuse(`${named} is not an alternative of ${where}.`);
}

function sourcedPart(answer: Answer): number {
  const listed = answer.parts.flatMap((_, index) =>
    otherSources(answer, index).length > 0 ? [index] : [],
  );
  if (listed.length === 1) return listed[0]!;
  if (listed.length === 0) throw refuse("No part of this answer has another source to follow.");
  throw refuse(
    `${listed.length} parts of this answer have another source to follow; name the part: ` +
      "answer.follow(source, { part }).",
  );
}

function sourceAlternative(answer: Answer, index: number, key: SourceKey): Alternative {
  const rows = sourceRows(answer, index);
  if (rows.length === 0) throw refuse(`Part ${index} lists no sources.`);
  if (typeof key === "number") {
    const row = rows[key];
    if (row !== undefined) return row;
    throw refuse(`Source ${key} is out of range; part ${index} lists ${rows.length}.`);
  }
  for (const found of [
    rows.filter((row) => (row.node ?? row.label) === key),
    rows.filter((row) => row.label === key),
  ]) {
    if (found.length === 1) return found[0]!;
    if (found.length > 1) {
      throw refuse(
        `${found.length} sources of part ${index} are named ${JSON.stringify(key)}; name one ` +
          "by its index.",
      );
    }
  }
  const listed = rows.map((row, at) => `${at} = ${row.node ?? row.label}`).join(", ");
  throw refuse(`Part ${index} lists no source ${JSON.stringify(key)}: ${listed}.`);
}

/**
 * Reads a decoded `/v2` answer into an `Answer` that has a frozen copy of it as `raw`. `codes` are
 * the series codes each part is checked against, one per part in order and null for a part checked
 * against none; a question in words has none.
 *
 * @throws {ContractError} The body lacks a member the client acts on, or, for a search by codes,
 *   the parts do not match the codes one to one (`contract_violation`).
 */
export function answerFromV2Body(
  value: unknown,
  context: AnswerContext,
  question: string | null,
  traceId: string | null = null,
  codes?: readonly (string | null)[],
): Answer {
  if (!isRecord(value)) {
    throw clientError("contract_violation", { detail: "The Search answer is not an object." });
  }
  const body = frozenJson(value);
  const stated = body["status"];
  if (typeof stated !== "string") {
    throw violation("The Search answer names no status", "/status");
  }
  // The contract reads a status it does not list as mixed.
  const status = STATUSES.has(stated) ? stated : "mixed";
  const warnings = warningsOf(objects(body["warnings"]).map(warningOf));
  if (status === "declined") {
    const refusal = refusalOf(body["refusal"]);
    if (refusal === null)
      throw violation("The declined Search answer names no refusal", "/refusal");
    return new Answer({
      kind: "declined",
      status: "declined",
      sentence: null,
      question,
      reason: refusal.code,
      refusal,
      warnings,
      traceId,
      raw: body,
      context,
    });
  }
  const parts = list(body["parts"]).map((part, index) => partOf(part, `/parts/${index}`));
  if (parts.length === 0) {
    throw violation("The Search answer has no parts, which this client acts on", "/parts");
  }
  if (codes !== undefined) checkReply(parts, warnings, codes, question === null);
  const sentence = text(body["sentence"]);
  return new Answer({
    kind: "resolution",
    status,
    sentence:
      sentence ||
      parts
        .map((part) => text(part["rendered_sentence"]))
        .filter(Boolean)
        .join(" "),
    parts,
    question,
    warnings,
    timedOut: list(body["parts"]).some(
      (part, index) =>
        (isRecord(part) && part["partial"] === true) ||
        (parts[index]!.status === "no_data" &&
          isRecord(parts[index]!["no_data"]) &&
          parts[index]!["no_data"]["reason"] === "timed_out"),
    ),
    traceId,
    raw: body,
    context,
    codes,
  });
}

/** `isKnownPart` decides whether the part narrows on `status`. */
const asPart = (fields: Record<string, unknown>): Part => frozenJson(fields) as unknown as Part;

function violation(detail: string, pointer: string): Error {
  return clientError("contract_violation", { detail: `${detail}.`, pointer });
}

function partOf(value: unknown, pointer: string): Part {
  if (!isRecord(value)) {
    throw violation(`The Search answer's part at ${pointer} is not an object`, pointer);
  }
  const status = value["status"];
  if (typeof status !== "string") {
    throw violation(`The Search answer's part at ${pointer} names no status`, `${pointer}/status`);
  }
  const alternatives = alternativesOf(value["alternatives"]);
  const sentence = text(value["sentence"]);
  const common: Record<string, unknown> = {
    status,
    variable_text: text(value["question"]),
    rendered_sentence: sentence,
    warnings: objects(value["warnings"]).map(warningOf),
    assumptions: objects(value["assumptions"]).flatMap(assumptionOf),
    departures: objects(value["departures"]).flatMap(departureOf),
    operations: objects(value["steps"]).flatMap(operationOf),
    sources: alternatives
      .filter((each) => each.relation === "scope" && each.axis === "source")
      .map(sourceOf),
    alternatives: value["alternatives"],
    alternatives_truncated: value["alternatives_truncated"],
    refusal: value["refusal"],
  };
  switch (status) {
    case "definite":
      return asPart({
        ...common,
        spec: specOf(datasetId(value["dataset"], `${pointer}/dataset`), sentence, value["names"]),
      });
    case "candidates": {
      const candidates = objects(value["candidates"]);
      const ids = candidates.map((item, index) =>
        datasetId(item["dataset"], `${pointer}/candidates/${index}/dataset`),
      );
      return asPart({
        ...common,
        candidates: {
          specs: candidates.map((item, index) => specOf(ids[index]!, text(item["sentence"]), [])),
          reasons: Object.fromEntries(
            candidates.map((item, index) => [ids[index]!, item["reason"]]),
          ),
          // One list per spec, in the order of `specs`, so two of one dataset keep separate lists.
          warnings: candidates.map((item) => objects(item["warnings"]).map(warningOf)),
        },
        reading_assumptions: Object.fromEntries(
          candidates.map((item, index) => [
            ids[index]!,
            objects(item["assumptions"]).flatMap(assumptionOf),
          ]),
        ),
      });
    }
    case "no_data":
    case "unsupported": {
      const refusal = refusalOf(value["refusal"]);
      if (refusal === null) {
        throw violation(
          `The Search answer's ${status} part at ${pointer} names no refusal`,
          `${pointer}/refusal`,
        );
      }
      if (status === "unsupported") {
        return asPart({
          ...common,
          unsupported: { code: refusal.code, detail: refusal.detail },
        });
      }
      return asPart({
        ...common,
        no_data: {
          reason: refusal.code,
          message: refusal.detail,
          options: optionsOf([...alternatives, ...refusal.alternatives]),
        },
      });
    }
  }
  return asPart(common);
}

/** A spec with the dataset id, no definition, the part's sentence, and the series codes its
 *  `names` of kind `code` name, each exact only where the name says `exact: true`. */
function specOf(id: string, sentence: string | null, names: unknown): Record<string, unknown> {
  const codes = objects(names).flatMap((name) =>
    name["kind"] === "code" ? [{ code: name["text"], exact: name["exact"] === true }] : [],
  );
  return {
    spec_id: id,
    definition: { spec_id: id, identity: {} },
    resolved: { rendered_sentence: sentence, stat_vars: { source_codes: codes } },
  };
}

function datasetId(value: unknown, pointer: string): string {
  const id = isRecord(value) ? value["id"] : undefined;
  if (typeof id !== "string" || id === "") {
    throw violation(`The Search answer names no dataset id at ${pointer}/id`, `${pointer}/id`);
  }
  return id;
}

function warningOf(item: Record<string, unknown>): Record<string, unknown> {
  const about = isRecord(item["dataset"]) ? text(item["dataset"]["id"]) : null;
  return {
    code: text(item["code"]) ?? "",
    severity: text(item["severity"]) ?? "",
    message: text(item["detail"]) ?? "",
    ...(about === null ? {} : { spec_id: about }),
    ...(isRecord(item["params"]) ? { params: item["params"] } : {}),
  };
}

function assumptionOf(item: Record<string, unknown>): Record<string, unknown>[] {
  const code = item["code"];
  if (typeof code !== "string") return [];
  const nodes = objects(item["value"]).flatMap((node) =>
    typeof node["id"] === "string" ? [node["id"]] : [],
  );
  return [
    {
      kind: code,
      binding_ref: text(item["about"]) ?? "",
      text: text(item["detail"]) || text(item["value"]) || "",
      ...(nodes.length > 0 ? { refs: nodes } : {}),
    },
  ];
}

function departureOf(item: Record<string, unknown>): Record<string, unknown>[] {
  const code = item["code"];
  if (typeof code !== "string") return [];
  return [
    {
      code,
      binding_ref: text(item["about"]),
      asked: text(item["asked"]),
      shown: text(item["served"]),
      text: text(item["detail"]) ?? "",
    },
  ];
}

function operationOf(item: Record<string, unknown>): Record<string, unknown>[] {
  const { verb, phrase, over, period } = item;
  if (typeof verb !== "string" || typeof phrase !== "string") return [];
  return [
    {
      verb,
      phrase,
      ...(typeof over === "string" ? { over } : {}),
      ...(typeof period === "number" && Number.isInteger(period) ? { target_year: period } : {}),
    },
  ];
}

function sourceOf(each: Alternative): Record<string, unknown> {
  return {
    key: each.node ?? each.label,
    label: each.label,
    kind: "equivalent",
    status: each.available === false ? "greyed" : "offered",
    current: each.active === true,
    reason: each.available === false ? each.reason : null,
    measure_label: text(each.raw["about"]),
    measure_differs: text(each.raw["about"]) !== null,
    caveats: [...each.caveats],
    request: null,
  };
}

function optionsOf(alternatives: readonly Alternative[]): Record<string, unknown>[] {
  return alternatives.flatMap((each) => {
    const ask = each.raw["ask"];
    return each.relation === "edit" && isRecord(ask)
      ? [{ label: each.label, mentions: [], data_query: ask }]
      : [];
  });
}
