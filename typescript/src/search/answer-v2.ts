/**
 * Answers from `POST /v2/search/resolve`, read into the same `Answer` a `/api/v1` search
 * returns, as the Python client's `dfo._search.answer_v2` reads them.
 *
 * A client built with `searchApi: "v2"` posts a question as `{"question": ...}` and a search by
 * series codes as a `parts` body, one part per code (`partsBody`), buffered, under the client's
 * `v2BaseUrl`. A problem maps as every `/v2` problem does (`v2Error`): by its `action`, with the
 * class its status names.
 *
 * `answerFromV2Body` reads the answer. Each part becomes the part a `/api/v1` answer gives for
 * the same fact, so `answer.parts`, `answer.facts`, the gaps and `String(answer)` read it as
 * they read a `/api/v1` part:
 *
 * - a definite part's `dataset` is its `spec`, which holds the dataset id as `spec_id`, an
 *   empty `identity`, and the part's sentence as `resolved.rendered_sentence`; `answer.datasets`
 *   lists the ids, and `answer.specs` is empty, since no spec holds a definition to build from;
 * - a part's tokens of kind `code` are its spec's `resolved.stat_vars.source_codes`, each marked
 *   exact, so a part asked by a series code is a gap of kind `no_data` unless its code tokens
 *   name that code alone;
 * - a candidate's `dataset` is its spec, its `sentence` the spec's sentence, and its `reason`
 *   the candidate's `reason`;
 * - a part's `question` is its `variable_text`, `sentence` its `rendered_sentence`, `steps` its
 *   `operations`, an assumption's `code` its `kind`, `about` its `binding_ref` and `detail`, or
 *   else a string `value`, its `text`; a departure's `about` is its `binding_ref`, `served` its
 *   `shown` and `detail` its `text`; a warning's `detail` is its `message`, and its `params`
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
 */
import { Answer } from "./answer.ts";
import type { AnswerContext, SearchOptions } from "./answer.ts";
import { checkReply } from "./structured.ts";
import { clientError } from "../core/errors.ts";
import { frozenJson, isRecord, list, objects, text } from "../core/json.ts";
import { alternativesOf, refusalOf, warningsOf } from "../core/parse.ts";
import type { Alternative } from "../core/parse.ts";
import type { Part } from "../core/parts.ts";
import { describing, traceIdOf } from "../core/trace.ts";
import { objectOf, send, unexpected } from "../datasets/v2.ts";
import { SEARCH_TIMEOUT_MS } from "../http/transport.ts";
import type { ParsedInput, ParsedPart } from "../wire.ts";

/** The path under the client's `v2BaseUrl` a search posts to. */
export const RESOLVE_V2_PATH = "/search/resolve";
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
 * @throws {DfoError} The server answered a problem, mapped by its `action`.
 * @throws {ContractError} The body is not a JSON object, the server answered a status the
 *   contract does not give (`unexpected_response`), or the answer is not one the client can
 *   read (`contract_violation`).
 */
export async function resolveV2Answer(
  context: AnswerContext,
  body: V2SearchBody,
  options: SearchOptions & { question: string | null; codes?: readonly (string | null)[] },
): Promise<Answer> {
  const { transport } = context;
  const base = transport.v2BaseUrl;
  if (base === null || !transport.searchV2) {
    throw clientError("invalid_argument", {
      detail: 'A /v2 search needs a client built with searchApi: "v2" and dataApi: "v2".',
    });
  }
  const sent = await send(
    transport,
    "POST",
    new URL(`${base.href}${RESOLVE_V2_PATH}`),
    {
      deadline: transport.callDeadline(options.timeout, SEARCH_TIMEOUT_MS),
      signal: options.signal,
    },
    { json: body, attemptTimeout: Infinity },
  );
  if (sent.response.status !== 200) throw unexpected(sent, "POST");
  const answer = objectOf(sent);
  const traceId = traceIdOf(sent.response.headers) ?? text(answer["trace_id"]);
  return describing(traceId, () =>
    answerFromV2Body(answer, context, options.question, traceId, options.codes),
  );
}

/**
 * Reads a decoded `/v2` answer into an `Answer` that holds a frozen copy of it as `raw`.
 * `codes` are as `answerFromBody` takes them; a question in words is checked against none.
 *
 * @throws {ContractError} The body is not an object, names no status, a declined answer names
 *   no refusal, a part is not an object or names no status, a definite part or a candidate names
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
  const status = body["status"];
  if (typeof status !== "string") {
    throw violation("The Search answer names no status", "/status");
  }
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
        spec: specOf(datasetId(value["dataset"], `${pointer}/dataset`), sentence, value["tokens"]),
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
 *  tokens of kind `code` name. */
function specOf(id: string, sentence: string | null, tokens: unknown): Record<string, unknown> {
  const codes = objects(tokens).flatMap((token) =>
    token["kind"] === "code" && typeof token["text"] === "string" ? [token["text"]] : [],
  );
  return {
    spec_id: id,
    definition: { spec_id: id, identity: {} },
    resolved: {
      rendered_sentence: sentence,
      stat_vars: { source_codes: codes.map((code) => ({ code, exact: true })) },
    },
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
  return {
    code: text(item["code"]) ?? "",
    severity: text(item["severity"]) ?? "",
    message: text(item["detail"]) ?? "",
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
