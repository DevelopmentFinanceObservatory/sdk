/**
 * Answers from `POST /v2/search/resolve`, read into the same `Answer` a `/api/v1` search
 * returns, as the Python client's `dfo._search.answer_v2` reads them.
 *
 * A client built with `searchApi: "v2"` posts a question as `{"question": ...}` and a search by
 * series codes as a `parts` body, one part per code (`partsBody`), buffered, under the client's
 * `v2BaseUrl`. A problem maps as every `/v2` problem does (`v2Error`).
 *
 * `answerFromV2Body` reads the answer. Each part becomes the part a `/api/v1` answer gives for
 * the same fact, so `answer.parts`, `answer.facts`, the gaps and `String(answer)` read it as
 * they read a `/api/v1` part:
 *
 * - a definite part's `dataset` is its `spec`, which holds the dataset id as `spec_id`, an
 *   empty `identity`, and the part's sentence as `resolved.rendered_sentence`; `answer.datasets`
 *   lists the ids, and `answer.specs` is empty, since no spec holds a definition to build from;
 * - a part's `tokens` are its sentence and are not read for references; its `names` of kind
 *   `code` are its spec's `resolved.stat_vars.source_codes`, each with its `exact` flag, so a part
 *   asked by a series code is a gap of kind `no_data` unless its code names name that code alone,
 *   each with `exact` true; a code name whose `exact` is false or missing leaves the gap, so
 *   `fetch` asks the reader to confirm the series;
 * - a candidate's `dataset` is its spec, its `sentence` the spec's sentence, and its `reason`
 *   the candidate's `reason`;
 * - a part's `question` is its `variable_text`, `sentence` its `rendered_sentence`, `steps` its
 *   `operations`, an assumption's `code` its `kind`, `about` its `binding_ref` and `detail`, or
 *   else a string `value`, its `text`; a departure's `about` is its `binding_ref`, `served` its
 *   `shown` and `detail` its `text`; a warning's `detail` is its `message`, the id of its
 *   `dataset` its `spec_id`, and its `params`
 *   are kept;
 * - a no-data or unsupported part's refusal code is its `reason` or `code`, its `detail` the
 *   message, and an `edit` alternative carrying an `ask` an `Option` whose `data_query` is
 *   that body;
 * - `scope` alternatives on axis `source` are the part's `sources`, none of which carries a
 *   request;
 * - every alternative is on `answer.facts[i].alternatives`, a part's refusal on
 *   `answer.facts[i].refusal`;
 * - a declined answer's refusal code is its `reason`, and its refusal, with the `next`
 *   requests, is `answer.refusal`.
 *
 * The actions on a `/v2` answer post to `/v2` alone, under the client's `v2BaseUrl`:
 *
 * - a chosen candidate, or a followed alternative that names a dataset and carries no edit,
 *   posts `{"base": <dataset id>}` to `/v2/search/resolve`, which describes that dataset as a
 *   one-part answer with no model call; a base body carries nothing else;
 * - a followed alternative that carries an `edit` posts the edit to `POST /v2/datasets`, then
 *   the stored dataset's id as a `base`, as above;
 * - a chosen option, or a followed alternative that carries only an `ask`, posts the ask;
 * - each reply of one part replaces the chosen part alone (`replacePart`): the new answer keeps
 *   every other part as it was, its status the parts' shared status and its sentence the parts'
 *   sentences. An ask answered with another number of parts, or declined, and an alternative of
 *   a declined answer's refusal, are a new question, and the new answer is Search's answer to it
 *   whole. An ask with a coded part reads one part per part it asks, so a reply with another
 *   number of parts is a contract violation (`contract_violation`);
 * - each reply is checked against the series codes of the request posted (`requestCodes`): a
 *   part an ask asks by a code is a gap unless its code names name that code alone, each with
 *   `exact` true, whatever the answer it came from carried, and a described dataset's part is
 *   checked against none;
 * - an `Alternative` binds to its own place in the answer, and `follow` posts the server object
 *   the answer holds;
 * - `fetch` fetches the latest version of the answer's one dataset whole, as `client.fetch`
 *   fetches a dataset id, and refuses an answer of several datasets, or a narrowing or
 *   conversion, before any request;
 * - `toJSON` writes format 4, the answer whole.
 */
import { Answer } from "./answer.ts";
import type { AnswerContext, Candidate, Gap, Option, SearchOptions } from "./answer.ts";
import { partIndex } from "./choices.ts";
import type { ChoiceKey } from "./choices.ts";
import type { SourceKey } from "./sources.ts";
import { checkReply } from "./structured.ts";
import { clientError } from "../core/errors.ts";
import type { InvalidRequestError } from "../core/errors.ts";
import { canonicalJson, frozenJson, isRecord, list, objects, text } from "../core/json.ts";
import { alternativesOf, refusalOf, warningsOf } from "../core/parse.ts";
import type { Alternative } from "../core/parse.ts";
import type { Part } from "../core/parts.ts";
import { SPEC_ID } from "../core/ref.ts";
import { describing, traceIdOf } from "../core/trace.ts";
import { objectOf, send, unexpected } from "../datasets/v2.ts";
import { SEARCH_TIMEOUT_MS } from "../http/transport.ts";
import type { Transport } from "../http/transport.ts";
import type { ParsedInput, ParsedPart } from "../wire.ts";

/** The path under the client's `v2BaseUrl` a search posts to. */
export const RESOLVE_V2_PATH = "/search/resolve";
/** The path under the client's `v2BaseUrl` an edit posts to: route 5, which stores it. */
export const DATASETS_V2_PATH = "/datasets";
/** The statuses `Answer.status` takes in the `/v2` contract. Another string reads as `mixed`. */
const STATUSES: ReadonlySet<string> = new Set([
  "definite",
  "candidates",
  "no_data",
  "unsupported",
  "mixed",
  "declined",
]);
/** The v2 role each `role_text` a parsed entity posts reads as. */
const ROLES: Readonly<Record<string, string>> = { from: "provider", to: "recipient" };

/** The v2 role each v1 flow role key in `open_roles` reads as. */
const OPEN_ROLES: Readonly<Record<string, string>> = {
  origin: "provider",
  destination: "recipient",
};

/** The body `/v2/search/resolve` takes. */
export type V2SearchBody = { readonly question: string } | { readonly parts: readonly object[] };

/**
 * The `/v2` parts body that asks what a parsed input from `parsedInput` asks, member for
 * member: `variable_text` is `text`, `source_code` `code`, `time_text` `time`, each entity a row
 * naming its `node` and its role (`from` as `provider`, `to` as `recipient`, none as `place`),
 * each source mention a `sources` row, `open_roles` map `origin` to `provider` and
 * `destination` to `recipient`, and `separate` is carried word for word.
 */
export function partsBody(parsed: ParsedInput & { parts: readonly ParsedPart[] }): {
  parts: Record<string, unknown>[];
} {
  return { parts: parsed.parts.map(partRequest) };
}

function partRequest(part: ParsedPart): Record<string, unknown> {
  const body: Record<string, unknown> = { text: part.variable_text };
  if (part.separate === true) body["separate"] = true;
  if (part.open_roles && part.open_roles.length > 0)
    body["open_roles"] = part.open_roles.map((role) => OPEN_ROLES[role] ?? role);
  if (part.entities && part.entities.length > 0) {
    body["entities"] = part.entities.map((entity) => ({
      text: entity.text,
      ...(entity.dcid ? { node: entity.dcid } : {}),
      role: ROLES[entity.role_text ?? ""] ?? "place",
    }));
  }
  if (typeof part.time_text === "string") body["time"] = part.time_text;
  if (part.sources && part.sources.length > 0) {
    body["sources"] = part.sources.map((source) => ({ text: source.text }));
  }
  if (typeof part.source_code === "string") body["code"] = part.source_code;
  return body;
}

/**
 * Posts one body to `/v2/search/resolve` and reads the answer.
 *
 * @throws {InvalidRequestError} The client has no `/v2` base URL (`invalid_argument`).
 * @throws {DfoError} The server answered a problem, mapped by its `action`.
 * @throws {ContractError} The body is not a JSON object, the server answered a status the
 *   contract does not give (`unexpected_response`), or the answer is not one the client can
 *   read (`contract_violation`).
 */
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

/** The client's `/v2` base URL, refused when it has none. */
function v2Base(transport: Transport): URL {
  const base = transport.v2BaseUrl;
  if (base === null) {
    throw clientError("invalid_argument", {
      detail: 'A /v2 answer\'s requests need a client built with dataApi: "v2".',
    });
  }
  return base;
}

/** Posts one body to `/v2/search/resolve`: the decoded answer and its trace id. */
async function postAnswer(
  transport: Transport,
  body: unknown,
  options: SearchOptions,
): Promise<{ answer: Record<string, unknown>; traceId: string | null }> {
  const sent = await send(
    transport,
    "POST",
    new URL(`${v2Base(transport).href}${RESOLVE_V2_PATH}`),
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

/**
 * The one-part answer `/v2/search/resolve` gives for `{"base": datasetId}`, and its trace id.
 *
 * @throws {ContractError} The answer does not hold one part that is an object
 *   (`contract_violation`).
 */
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

/**
 * Posts an edit to `POST /v2/datasets` and returns the stored dataset's id.
 *
 * @throws {DfoError} The server answered a problem, mapped by its `action`.
 * @throws {ContractError} The answer is not a dataset with a `spec_` id (`contract_violation`),
 *   or has a status the contract does not give (`unexpected_response`).
 */
async function storedEdit(
  transport: Transport,
  edit: Readonly<Record<string, unknown>>,
  options: SearchOptions,
): Promise<string> {
  const sent = await send(
    transport,
    "POST",
    new URL(`${v2Base(transport).href}${DATASETS_V2_PATH}`),
    { deadline: transport.callDeadline(options.timeout), signal: options.signal },
    { json: edit },
  );
  if (sent.response.status !== 200 && sent.response.status !== 201) {
    throw unexpected(sent, "POST");
  }
  const id = objectOf(sent)["id"];
  if (typeof id !== "string" || !SPEC_ID.test(id)) {
    throw clientError("contract_violation", {
      detail: `POST ${sent.url.pathname} answered no spec_ id at /id.`,
      pointer: "/id",
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return id;
}

/** What a `/v2` answer's actions read beside the answer: the context its requests go through,
 *  and the codes it carries. */
export type V2Carried = {
  readonly context: AnswerContext;
  readonly codes: readonly (string | null)[] | null;
};

/** The answer `answer.choose` returns for a `/v2` answer: a chosen candidate described in place
 *  of its part, or a chosen option's ask answered in place of it. */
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
  // A `/v2` option's ask is the `data_query` of the refusal option it was read from.
  const at = gap.options.indexOf(chosen);
  const noData = answer.parts[gap.partIndex]!["no_data"];
  const ask = isRecord(noData) ? list(noData["options"])[at] : undefined;
  const query = isRecord(ask) ? ask["data_query"] : undefined;
  if (!isRecord(query)) {
    throw clientError("contract_violation", {
      detail: `The option ${JSON.stringify(chosen.label)} carries no ask to post.`,
      traceId: answer.traceId,
    });
  }
  return asked(answer, carried, gap.partIndex, query, options);
}

/** The answer `answer.follow` returns for a `/v2` answer. */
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
    dataset = await storedEdit(carried.context.transport, edit, options);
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

/** `codes` with part `index`'s code cleared: a described dataset's part is the reader's choice,
 *  checked against no code. */
function cleared(
  codes: readonly (string | null)[] | null,
  index: number | null,
): (string | null)[] | null {
  if (codes === null) return null;
  const copy = [...codes];
  if (index !== null) copy[index] = null;
  return copy;
}

/** The objects of two lists, each once, in order. */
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
 *  with one part to an ask of at most one coded part, else whole, as a new question. Either way
 *  the answer holds no `/api/v1` search. */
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

/**
 * The series code each part of a submitted `/v2` request asks by, in part order, null for a
 * part that names none; null for a request with no part that names a code, such as a question
 * in words or a `base`. The answer to the request is checked against these codes whatever the
 * answer it came from carried.
 */
export function requestCodes(request: Readonly<Record<string, unknown>>): (string | null)[] | null {
  const codes = list(request["parts"]).map((part) => {
    const code = isRecord(part) ? text(part["code"]) : null;
    return code === "" ? null : code;
  });
  return codes.some((code) => code !== null) ? codes : null;
}

/** `answer` with part `index` replaced by Search's description of `dataset`, or that
 *  description whole when `index` is null. */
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
  if (index === null) {
    return describing(traceId, () => answerFromV2Body(fresh.answer, context, null, traceId));
  }
  return describing(traceId, () =>
    answerFromV2Body(
      replacePart(answer.raw, index, fresh.answer),
      context,
      answer.question,
      traceId,
      codes ?? undefined,
    ),
  );
}

/**
 * The `/v2` answer body `answer` with part `index` replaced by the one part of `reply`, and every
 * other part kept as it is.
 *
 * The new body's status is the parts' shared status, else `mixed`, and it has no `sentence`, so
 * the reader joins the parts' sentences. Its warnings are `answer`'s with `reply`'s added, each
 * once, and its `next` requests `answer`'s and `reply`'s, less the derive request when no
 * part still has steps and a dataset, the condition under which Search adds it.
 *
 * `release` names the release every part was read against and is required. The new body takes
 * `reply`'s when the replaced part is the only one, and keeps the shared value when both answers
 * name the same. When the kept parts were read against another release, the body would belong to
 * none, so the call throws `choice_invalid` and the caller asks the question again. `as_of`
 * follows `release`, and is dropped when the days differ.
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

/** Whether a `next` request of an answer is a derive, whose body the caller writes to the
 *  `DatasetCreateRequest` schema: a POST to the datasets route. */
const derives = (request: Readonly<Record<string, unknown>>): boolean =>
  request["method"] === "POST" &&
  request["href"] === "/v2/datasets" &&
  request["body_schema"] === "DatasetCreateRequest";

/** The top-level members of a `/v2` answer that name what all its parts were read against. */
const READ_AGAINST: readonly string[] = ["release", "as_of"];

const refuse = (detail: string): InvalidRequestError => clientError("choice_invalid", { detail });

const isKey = (key: unknown): key is number | string =>
  typeof key === "string" || (typeof key === "number" && Number.isInteger(key));

/** The part `follow` reads again, null for an alternative of a declined answer's refusal, and
 *  the alternative it follows. */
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

/** Whether two alternatives are equal: every member, `raw` included, as canonical JSON, so the
 *  order of an object's members does not count, as the Python client compares them. */
const equal = (a: Alternative, b: Alternative): boolean => canonicalJson(a) === canonicalJson(b);

/** The alternatives a part offers: its own and its refusal's. */
function offered(answer: Answer, index: number): readonly Alternative[] {
  const facts = answer.facts[index]!;
  return [...facts.alternatives, ...(facts.refusal?.alternatives ?? [])];
}

/**
 * The part that offers `alternative`, null for the refusal of a declined answer, and the
 * alternative as this answer holds it, whose server object `follow` posts. `part` names the
 * part, else the alternative's own place in this answer binds it: the object itself, else the
 * one alternative read from an equal server object. A copy equal to alternatives of several
 * places is refused, since each would replace another part.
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

/** Whether an alternative names a dataset, carries an edit, or carries an ask to follow. */
const followable = (alternative: Alternative): boolean =>
  isRecord(alternative.raw["edit"]) ||
  alternative.dataset !== null ||
  isRecord(alternative.raw["ask"]);

/** A part's source rows: its `scope` alternatives on axis `source`, in the order `sources`
 *  lists them. */
const sourceRows = (answer: Answer, index: number): readonly Alternative[] =>
  answer.facts[index]!.alternatives.filter(
    (each) => each.relation === "scope" && each.axis === "source",
  );

/** The index of the only part with a source row to follow. */
function sourcedPart(answer: Answer): number {
  const listed = answer.parts.flatMap((_, index) =>
    sourceRows(answer, index).some(
      (row) => row.available !== false && row.active !== true && followable(row),
    )
      ? [index]
      : [],
  );
  if (listed.length === 1) return listed[0]!;
  if (listed.length === 0) throw refuse("No part of this answer has another source to follow.");
  throw refuse(
    `${listed.length} parts of this answer have another source to follow; name the part: ` +
      "answer.follow(source, { part }).",
  );
}

/** The source row a key names among a part's rows: by index, else by its key (the node it
 *  binds, else its label), else by its exact label. */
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
 * Reads a decoded `/v2` answer into an `Answer` that holds a frozen copy of it as `raw`.
 * `codes` are as `answerFromBody` takes them; a question in words is checked against none.
 *
 * @throws {ContractError} The body is not an object, names no status or one the contract does not
 *   give, a declined answer names no refusal, any other answer has no parts, a part is not an object or names no status, a definite part or a candidate names
 *   no dataset id, a no-data or unsupported part names no refusal, or, for a search by codes,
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
      v2: true,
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
    v2: true,
  });
}

/** A part built in the `/api/v1` form, frozen. The strict check `isKnownPart` makes still
 *  decides whether it narrows on `status`. */
const asPart = (fields: Record<string, unknown>): Part => frozenJson(fields) as unknown as Part;

function violation(detail: string, pointer: string): Error {
  return clientError("contract_violation", { detail: `${detail}.`, pointer });
}

/** A `/v2` part in the form a `/api/v1` part gives the same facts. */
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
          warnings: Object.fromEntries(
            candidates.map((item, index) => [
              ids[index]!,
              objects(item["warnings"]).map(warningOf),
            ]),
          ),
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

/** A spec holding the dataset id, no definition, the part's sentence, and the series codes its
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
    typeof node["node"] === "string" ? [node["node"]] : [],
  );
  return [
    {
      kind: code,
      binding_ref: text(item["about"]) ?? "",
      text: text(item["detail"]) ?? text(item["value"]) ?? "",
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

/** A `scope` alternative on axis `source` as a source row, which carries no request. */
function sourceOf(each: Alternative): Record<string, unknown> {
  return {
    key: each.node ?? each.label,
    label: each.label,
    kind: "equivalent",
    status: each.available === false ? "greyed" : "offered",
    current: each.active === true,
    reason: each.available === false ? each.reason : null,
    caveats: [...each.caveats],
    request: null,
  };
}

/** The `edit` alternatives that carry an `ask`, as a refusal's options. */
function optionsOf(alternatives: readonly Alternative[]): Record<string, unknown>[] {
  return alternatives.flatMap((each) => {
    const ask = each.raw["ask"];
    return each.relation === "edit" && isRecord(ask)
      ? [{ label: each.label, mentions: [], data_query: ask }]
      : [];
  });
}
