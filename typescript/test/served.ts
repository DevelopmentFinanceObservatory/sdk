/**
 * The one seam every reply a test serves passes through, and the check it applies.
 *
 * `checkEveryClientFetch`, which `test/setup.ts` calls before any test file, wraps the fetch of
 * every transport the client builds with `served`, however the test made that fetch. Each reply to
 * a path under `/v2`, `/v` or `/internal` is checked against the strict contract in
 * `contract/v2/openapi.strict.json`:
 *
 * - the operation, by method and path template (the template with the most literal segments
 *   wins);
 * - the status, among the operation's declared responses; a status of 400 or above that only
 *   `default` covers is a violation;
 * - the media type, among that status's `content`;
 * - a JSON body (`application/json` or any `+json` type) against the declared schema under JSON
 *   Schema 2020-12, formats unchecked, with the members in `INTERIM_REMOVED` refused;
 * - the declared response headers: present when marked `required` or named in
 *   `SDK_READ_HEADERS`, and matching their schema when present;
 * - a problem: its code among the operation's `x-problem-codes` and the document's
 *   `x-common-problem-codes`, its `status` equal to the HTTP status, and a code in
 *   `x-problem-registry` against that code's status and action.
 *
 * A path whose first segment is `v2`, `v` or `internal` is checked as it is, and any other path
 * from its first `v2` segment, so a client whose v2 base URL sits under a prefix (`/w/run/v2`)
 * is checked too. A reply that followed a redirect is checked at its final URL, and left out
 * when that URL is on another origin. Status, media type and headers are checked when the reply is
 * served, and the body once the client has read the whole of it.
 *
 * A reply served off the contract on purpose (a status or enum value the client must tolerate, a
 * malformed or truncated body) is wrapped in `offContract(reason, response)`, which leaves it out.
 *
 * `DFO_REPLY_CHECK` selects the mode: `off`; `report`, which appends each test's violations as JSON
 * lines to the file `DFO_REPLY_CHECK_REPORT` names and fails nothing; `enforce`, the default,
 * which fails each test with violations after it ends and also writes the report when
 * `DFO_REPLY_CHECK_REPORT` is set.
 */
import { appendFileSync, readFileSync } from "node:fs";
import { afterEach } from "node:test";

import Ajv2020 from "ajv/dist/2020.js";
import type { ErrorObject, ValidateFunction } from "ajv";

import { observeFetches } from "../src/http/transport.ts";

type Json = Record<string, unknown>;

export type Violation = {
  method: string;
  path: string;
  status: number;
  operation: string;
  kind: string;
  detail: string;
};

const STRICT_CONTRACT = new URL("../../contract/v2/openapi.strict.json", import.meta.url);
const SCOPED_ROOTS = new Set(["v2", "v", "internal"]);
const MAX_SCHEMA_ERRORS = 5;
const MODES = new Set(["off", "report", "enforce"]);

/** The declared response headers the SDK reads on a scoped route, with the statuses it reads each
 *  on, which a reply must send where its route declares them: `Location` on a redirect,
 *  `Retry-After` on an error it may retry. The SDK reads no Cache-Control, WWW-Authenticate,
 *  Accept-Post or Accept-Patch, no `Location` on a 201, and no `Retry-After` on a 202. */
export const SDK_READ_HEADERS: Readonly<Record<string, readonly [number, number]>> = {
  location: [300, 399],
  "retry-after": [400, 599],
};

/**
 * Members the API no longer sends, which the strict document at the pinned commit still lets
 * through because `Component`, `Node` and the version facts stay open for the schemas that extend
 * them. Each entry names the schema, the member paths within it, and the schemas that extend it
 * and keep the member. The version facts lost no member, so they have no entry, and an unknown
 * member there passes until the pin moves. Delete the list when the pin reaches the commit that
 * closes the three; `served.test.ts` fails once the document refuses an entry itself.
 */
export const INTERIM_REMOVED: Readonly<
  Record<string, { members: readonly (readonly string[])[]; extenders: readonly string[] }>
> = {
  Component: { members: [["cite"], ["payload", "chart"]], extenders: ["ComponentDrawing"] },
  Node: { members: [["detail"]], extenders: ["TypedNode_Item"] },
};

/** A schema that refuses each member path in `members` and allows the rest. */
function refused(members: readonly (readonly string[])[]): Json {
  const properties: Json = {};
  for (const member of members) {
    let level = properties;
    for (const part of member.slice(0, -1)) {
      const next = (level[part] ??= { properties: {} }) as { properties: Json };
      level = next.properties;
    }
    level[member.at(-1) ?? ""] = false;
  }
  return { properties };
}

/** `document` with each `INTERIM_REMOVED` member refused where a response names its schema, and
 *  the schemas that extend it left as they are. */
export function withInterimRemovals(document: Json): Json {
  const copied = structuredClone(document);
  const schemas = (copied["components"] as { schemas: Json }).schemas;
  for (const [name, { members, extenders }] of Object.entries(INTERIM_REMOVED)) {
    const open = `${name}_Interim_Open`;
    schemas[open] = schemas[name];
    schemas[name] = { allOf: [{ $ref: `#/components/schemas/${open}` }, refused(members)] };
    for (const extender of extenders) {
      schemas[extender] = JSON.parse(
        JSON.stringify(schemas[extender]).replaceAll(
          `"#/components/schemas/${name}"`,
          `"#/components/schemas/${open}"`,
        ),
      ) as unknown;
    }
  }
  return copied;
}

/** The check's mode, `DFO_REPLY_CHECK` in `environ`: `enforce` when it is unset. */
export function replyCheckMode(environ: Record<string, string | undefined>): string {
  const value = environ["DFO_REPLY_CHECK"] ?? "enforce";
  if (!MODES.has(value)) {
    throw new Error(`DFO_REPLY_CHECK must be off, report or enforce, not ${JSON.stringify(value)}`);
  }
  return value;
}

const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** One contract document's path templates and cached validators. */
export class Contract {
  readonly document: Json;
  readonly #templates: { template: string; pattern: RegExp; item: Json }[];
  readonly #validators = new Map<Json, ValidateFunction>();
  readonly #ajv = new Ajv2020.default({ strict: false, validateFormats: false, allErrors: true });

  constructor(document: Json) {
    this.document = document;
    const paths = isObject(document["paths"]) ? document["paths"] : {};
    this.#templates = Object.entries(paths)
      .filter((entry): entry is [string, Json] => isObject(entry[1]))
      .map(([template, item]) => {
        const segments = template === "/" ? [] : template.replace(/^\/|\/$/g, "").split("/");
        const literal = segments.filter((segment) => !segment.startsWith("{")).length;
        const escaped = template.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const pattern = new RegExp(`^${escaped.replace(/\\\{[^/]+?\\\}/g, "[^/]+")}$`);
        return { template, pattern, item, literal, length: segments.length };
      })
      .sort(
        (a, b) =>
          b.literal - a.literal ||
          b.length - a.length ||
          (a.template < b.template ? -1 : a.template > b.template ? 1 : 0),
      );
  }

  match(path: string): { template: string; item: Json } | undefined {
    return this.#templates.find(({ pattern }) => pattern.test(path));
  }

  resolve(node: Json): Json {
    let current = node;
    for (let ref = current["$ref"]; typeof ref === "string" && ref.startsWith("#/");) {
      let target: unknown = this.document;
      for (const part of ref.slice(2).split("/")) {
        target = isObject(target) ? target[part.replaceAll("~1", "/").replaceAll("~0", "~")] : {};
      }
      current = isObject(target) ? target : {};
      ref = current["$ref"];
    }
    return current;
  }

  validator(schema: Json): ValidateFunction {
    let found = this.#validators.get(schema);
    if (found === undefined) {
      found = this.#ajv.compile({ ...schema, components: this.document["components"] });
      this.#validators.set(schema, found);
    }
    return found;
  }
}

let strict: Contract | undefined;

/** The strict document the copy in `contract/` holds, as it is. */
export function strictDocument(): Json {
  return JSON.parse(readFileSync(STRICT_CONTRACT, "utf8")) as Json;
}

/** The strict contract the copy in `contract/` holds, with `INTERIM_REMOVED`. */
export function strictContract(): Contract {
  strict ??= new Contract(withInterimRemovals(strictDocument()));
  return strict;
}

/** The contract path of `path`: itself when its first segment is `v2`, `v` or `internal`, else
 *  the part from its first `v2` segment, which a prefixed v2 base URL puts there. Undefined for
 *  any other path, which leaves its reply unchecked. */
export function contractPath(path: string): string | undefined {
  const segments = path.split("/");
  if (SCOPED_ROOTS.has(segments[1] ?? "")) return path;
  const index = segments.indexOf("v2");
  return index < 0 ? undefined : `/${segments.slice(index).join("/")}`;
}

const mediaType = (headers: Headers): string | undefined =>
  headers.get("content-type")?.split(";", 1)[0]?.trim().toLowerCase() || undefined;

const isJsonMedia = (media: string): boolean =>
  media === "application/json" || media.endsWith("+json");

const explain = (error: ErrorObject): string =>
  `${error.instancePath || "$"}: ${error.keyword} ${error.message ?? ""}`.trim();

/**
 * Every way a reply to `method path` breaks `contract`, by default the strict one. `path` is the
 * request path; `body` is undefined when it was not read. A path with no scoped segment gives no
 * violations.
 */
export function checkReply(
  method: string,
  path: string,
  status: number,
  headers: Headers,
  body: string | undefined,
  contract: Contract = strictContract(),
): Violation[] {
  const scoped = contractPath(path);
  if (scoped === undefined) return [];
  const verb = method.toLowerCase();
  const violation = (operation: string, kind: string, detail: string): Violation => ({
    method: method.toUpperCase(),
    path,
    status,
    operation,
    kind,
    detail,
  });

  const matched = contract.match(scoped);
  if (matched === undefined) {
    if (status === 404 || status === 405) return [];
    return [violation("", "undeclared_path", `no template matches ${scoped}`)];
  }
  const { template, item } = matched;
  let operation = item[verb];
  if (operation === undefined && verb === "head") operation = item["get"];
  if (!isObject(operation)) {
    if (status === 405 || verb === "options") return [];
    return [violation(`${method.toUpperCase()} ${template}`, "undeclared_method", "")];
  }
  const operationId =
    typeof operation["operationId"] === "string"
      ? operation["operationId"]
      : `${method.toUpperCase()} ${template}`;

  const declared = isObject(operation["responses"]) ? operation["responses"] : {};
  const entry = declared[String(status)] ?? declared[`${String(Math.floor(status / 100))}XX`];
  if (!isObject(entry)) {
    const kind = status >= 400 && "default" in declared ? "default_status" : "undeclared_status";
    return [violation(operationId, kind, `declared: ${Object.keys(declared).join(", ")}`)];
  }
  const resolved = contract.resolve(entry);
  const found = [
    ...headerViolations(contract, resolved, headers, status),
    ...contentViolations(contract, resolved, headers, body, verb === "head"),
  ];
  if (mediaType(headers) === "application/problem+json" && body) {
    found.push(...problemViolations(contract, operation, status, body));
  }
  return found.map(([kind, detail]) => violation(operationId, kind, detail));
}

function headerViolations(
  contract: Contract,
  entry: Json,
  headers: Headers,
  status: number,
): [string, string][] {
  const found: [string, string][] = [];
  const declared = isObject(entry["headers"]) ? entry["headers"] : {};
  for (const [name, raw] of Object.entries(declared)) {
    if (!isObject(raw)) continue;
    const spec = contract.resolve(raw);
    const value = headers.get(name);
    if (value === null) {
      const [low, high] = SDK_READ_HEADERS[name.toLowerCase()] ?? [1, 0];
      if (spec["required"] === true || (status >= low && status <= high)) {
        found.push(["missing_header", name]);
      }
      continue;
    }
    const schema = spec["schema"];
    if (!isObject(schema)) continue;
    let instance: unknown = value;
    if (contract.resolve(schema)["type"] === "integer") {
      if (!/^-?\d+$/.test(value.trim())) {
        found.push(["header_value", `${name}: ${JSON.stringify(value)} is not an integer`]);
        continue;
      }
      instance = Number(value);
    }
    const validate = contract.validator(schema);
    if (!validate(instance)) {
      const first = validate.errors?.[0];
      const why = first === undefined ? "" : explain(first);
      found.push(["header_value", `${name}: ${JSON.stringify(value)} fails ${why}`]);
    }
  }
  return found;
}

function declaredMedia(content: Json, media: string): unknown {
  if (media in content) return content[media];
  const kind = media.split("/", 1)[0] ?? "";
  return content[`${kind}/*`] ?? content["*/*"];
}

function contentViolations(
  contract: Contract,
  entry: Json,
  headers: Headers,
  body: string | undefined,
  head: boolean,
): [string, string][] {
  const content = isObject(entry["content"]) ? entry["content"] : {};
  const media = mediaType(headers);
  if (Object.keys(content).length === 0) {
    if (body) {
      return [
        ["undeclared_content", `${media ?? "no content type"}, ${String(body.length)} chars`],
      ];
    }
    return [];
  }
  if (media === undefined) {
    if (head) return [];
    return [["content_type", `none sent; declared: ${Object.keys(content).join(", ")}`]];
  }
  const declared = declaredMedia(content, media);
  if (!isObject(declared)) {
    return [["content_type", `${media}; declared: ${Object.keys(content).join(", ")}`]];
  }
  const schema = declared["schema"];
  if (head || body === undefined || !isJsonMedia(media) || !isObject(schema)) return [];
  let instance: unknown;
  try {
    instance = JSON.parse(body);
  } catch (error) {
    return [["body_not_json", String(error)]];
  }
  const validate = contract.validator(schema);
  return validate(instance)
    ? []
    : (validate.errors ?? [])
        .slice(0, MAX_SCHEMA_ERRORS)
        .map((error): [string, string] => ["body_schema", explain(error)]);
}

/** How a problem body departs from its operation's codes, its HTTP status and its code's row in
 *  `x-problem-registry`. */
function problemViolations(
  contract: Contract,
  operation: Json,
  status: number,
  body: string,
): [string, string][] {
  let instance: unknown;
  try {
    instance = JSON.parse(body);
  } catch {
    return [];
  }
  if (!isObject(instance) || typeof instance["code"] !== "string") return [];
  const code = instance["code"];
  const found: [string, string][] = [];
  const common = contract.document["x-common-problem-codes"];
  const list = (value: unknown): unknown[] => (Array.isArray(value) ? (value as unknown[]) : []);
  const codes = [
    ...list(operation["x-problem-codes"]),
    ...list(isObject(common) ? common["codes"] : undefined),
  ];
  if (!codes.includes(code)) {
    found.push(["problem_code", `${code} is not among the operation's codes`]);
  }
  if (instance["status"] !== status) {
    found.push([
      "problem_status",
      `body ${JSON.stringify(instance["status"])}, HTTP ${String(status)}`,
    ]);
  }
  const registry = contract.document["x-problem-registry"];
  const row = isObject(registry) ? registry[code] : undefined;
  if (isObject(row)) {
    for (const key of ["status", "action"]) {
      if (key in row && instance[key] !== row[key]) {
        found.push([
          "problem_registry",
          `${code}: ${key} ${JSON.stringify(instance[key])}, registry ${JSON.stringify(row[key])}`,
        ]);
      }
    }
  }
  return found;
}

const MODE = replyCheckMode(process.env);
const REPORT = process.env["DFO_REPLY_CHECK_REPORT"] ?? "";
const exempt = new WeakMap<Response, string>();
const collected = { violations: [] as Violation[], checked: 0, exempted: 0 };

/** `response`, left out of the reply check for `reason`, which says why the test serves it off
 *  the contract. */
export function offContract(reason: string, response: Response): Response {
  if (reason.trim() === "") throw new Error("offContract needs a reason");
  exempt.set(response, reason);
  return response;
}

const urlOf = (input: Parameters<typeof globalThis.fetch>[0]): string =>
  input instanceof URL ? input.href : input instanceof Request ? input.url : input;

/**
 * `response` to `method url`, with its status, media type and headers checked now and its body
 * once the client has read the whole of it. A reply whose body the client leaves unread or that
 * breaks off has no body check.
 */
function checked(method: string, url: string, response: Response): Response {
  // A fetch that followed a redirect answers at its final URL, which on another origin is not
  // the API's.
  const asked = new URL(url);
  const final = response.url === "" ? asked : new URL(response.url);
  const path = final.pathname;
  if (MODE === "off" || final.origin !== asked.origin || contractPath(path) === undefined) {
    return response;
  }
  // A browser's opaque redirect hides the server's reply, which the browser then follows.
  if (response.type === "opaqueredirect") return response;
  if (exempt.has(response)) {
    collected.exempted += 1;
    return response;
  }
  collected.checked += 1;
  const { status, headers } = response;
  if (response.body === null) {
    collected.violations.push(...checkReply(method, path, status, headers, ""));
    return response;
  }
  const early = checkReply(method, path, status, headers, undefined);
  collected.violations.push(...early);
  const known = new Set(early.map((violation) => `${violation.kind} ${violation.detail}`));
  const chunks: Uint8Array[] = [];
  const body = response.body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        chunks.push(chunk);
        controller.enqueue(chunk);
      },
      flush() {
        const text = Buffer.concat(chunks).toString("utf8");
        const late = checkReply(method, path, status, headers, text).filter(
          (violation) => !known.has(`${violation.kind} ${violation.detail}`),
        );
        collected.violations.push(...late);
      },
    }),
  );
  const tapped = new Response(body, { status, statusText: response.statusText, headers });
  for (const key of ["url", "redirected", "type"] as const) {
    if (tapped[key] !== response[key]) {
      Object.defineProperty(tapped, key, { value: response[key] });
    }
  }
  return tapped;
}

/**
 * `fetch` with every reply it gives put through the reply check. A value that is not a `Response`
 * cannot be read here, so on a checked path it is a violation.
 */
export function served(fetch: typeof globalThis.fetch): typeof globalThis.fetch {
  if (servedFetches.has(fetch)) return fetch;
  const checking: typeof globalThis.fetch = async (input, init) => {
    const reply: unknown = await fetch(input, init);
    const method = init?.method ?? (input instanceof Request ? input.method : "GET");
    if (!(reply instanceof Response)) {
      const path = new URL(urlOf(input)).pathname;
      if (MODE !== "off" && contractPath(path) !== undefined) {
        collected.violations.push({
          method,
          path,
          status: 0,
          operation: "",
          kind: "not_a_response",
          detail: "the double answered a value that is not a Response",
        });
      }
      return reply as Response;
    }
    return checked(method, urlOf(input), reply);
  };
  servedFetches.add(checking);
  return checking;
}

const servedFetches = new WeakSet<typeof globalThis.fetch>();

/** Checks every reply each transport built afterwards receives. The test runner imports
 *  `test/setup.ts`, which calls it, before any test file. */
export function checkEveryClientFetch(): void {
  observeFetches(served);
}

/** The violations recorded since the last call, which clears them. Fails nothing. */
export function takeViolations(): Violation[] {
  const found = collected.violations;
  collected.violations = [];
  collected.checked = collected.exempted = 0;
  return found;
}

afterEach((context) => {
  if (MODE === "off") return;
  const { checked, exempted } = collected;
  const found = takeViolations();
  if (REPORT !== "" && (checked > 0 || exempted > 0)) {
    const name = "fullName" in context ? context.fullName : context.name;
    const test = `${context.filePath ?? ""}::${name}`;
    const lines = [
      JSON.stringify({ test, checked, exempted }),
      ...found.map((violation) => JSON.stringify({ test, ...violation })),
    ];
    appendFileSync(REPORT, `${lines.join("\n")}\n`);
  }
  if (MODE === "enforce" && found.length > 0) {
    const lines = found.map(
      (v) => `${v.method} ${v.path} -> ${String(v.status)} [${v.operation}] ${v.kind}: ${v.detail}`,
    );
    throw new Error(`${String(found.length)} contract violations:\n${lines.join("\n")}`);
  }
});
