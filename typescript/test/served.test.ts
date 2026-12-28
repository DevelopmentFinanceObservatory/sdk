/**
 * The reply check (served.ts) and the hook on the client's transport that applies it to every
 * reply the client receives through a `fetch` option.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { describe, test } from "node:test";

import ts from "typescript";

import { envFrom } from "../src/config/env.ts";
import { Transport } from "../src/http/transport.ts";
import {
  SDK_READ_HEADERS,
  UNREAD_HEADERS,
  checkReply,
  offContract,
  replyCheckMode,
  served,
  takeViolations,
} from "./served.ts";
import { componentBody, problemBody, versionFacts } from "./v2-bodies.ts";

const COMPONENT = `comp_${"0".repeat(25)}1`;
const DATASET = `spec_${"1".repeat(32)}`;
const VERSION = `cv_${"3".repeat(32)}`;
const JSON_TYPE = { "content-type": "application/json" };

const component = (members: Record<string, unknown> = {}) =>
  componentBody({ id: COMPONENT, kind: "line", revision: 1, ...members });

const READ = `/v2/components/${COMPONENT}`;
/** A component create the contract takes. */
const CREATE = { kind: "note", text: "Read me" };
const TAGGED = { ...JSON_TYPE, etag: `"${"a".repeat(32)}"` };
const PROBLEM_TYPE = { "content-type": "application/problem+json" };
const nodes = (members: Record<string, unknown> = {}) => ({
  mode: "batch",
  items: [{ id: "country/KEN", kind: "place", label: "Kenya", origin: "base", ...members }],
});

/** The functions that read one of these headers for their callers. */
const READERS: Readonly<Record<string, string>> = {
  locationOf: "location",
  retryAfterMs: "retry-after",
};

/** Where the client reads a header `UNREAD_HEADERS` exempts at some statuses. On a `/v2` route each
 *  reads it only at the statuses `SDK_READ_HEADERS` gives it; the operation and analysis polls read
 *  it on a 202 of `/api/v1`, which the check leaves out. A `/v2` read at an exempt status takes the
 *  header off `UNREAD_HEADERS`. */
const READS: Readonly<Record<string, readonly string[]>> = {
  location: [
    "datasets/components.ts:get",
    "datasets/v2.ts:locationOf",
    "datasets/v2.ts:send",
    "datasets/v2.ts:rows",
    "http/transport.ts:locate",
  ],
  "retry-after": [
    "datasets/analysis.ts:pendingWait",
    "datasets/operation.ts:operationReply",
    "datasets/operation.ts:buildReply",
    "http/transport.ts:retryAfterMs",
    "http/transport.ts:#refusal",
    "http/transport.ts:#refusal",
  ],
};

/** The functions of the source that hold each header name as a string, whatever its case, or call
 *  its reader. `generated` is left out, since it holds the contract's own types and codes. */
function namedInSource(names: ReadonlySet<string>): Record<string, string[]> {
  const root = new URL("../src/", import.meta.url);
  const found: Record<string, string[]> = {};
  const files = readdirSync(root, { recursive: true, encoding: "utf8" })
    .filter((file) => file.endsWith(".ts") && !file.startsWith("generated"))
    .sort();
  for (const file of files) {
    const visit = (node: ts.Node, outer: string): void => {
      let site = outer;
      if (ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node))
        site = node.name?.getText() ?? outer;
      else if (outer === "" && ts.isVariableDeclaration(node)) site = node.name.getText();
      let name: string | undefined;
      if (ts.isStringLiteralLike(node)) name = node.text.toLowerCase();
      else if (ts.isCallExpression(node)) name = READERS[node.expression.getText()];
      if (name !== undefined && names.has(name)) (found[name] ??= []).push(`${file}:${site}`);
      ts.forEachChild(node, (child) => {
        visit(child, site);
      });
    };
    const text = readFileSync(new URL(file, root), "utf8");
    visit(ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true), "");
  }
  return found;
}

const kinds = (method: string, path: string, response: Response, body?: string): string[] =>
  checkReply(method, path, response.status, response.headers, body).map((v) => v.kind);

describe("the reply check", () => {
  const cases: [string, string, string, Response, string | undefined, string[]][] = [
    [
      "on-contract",
      "GET",
      `/v2/components/${COMPONENT}`,
      new Response(null, { status: 200, headers: { ...JSON_TYPE, etag: `"${"a".repeat(32)}"` } }),
      JSON.stringify(component()),
      [],
    ],
    [
      "weak-etag",
      "GET",
      `/v2/components/${COMPONENT}`,
      new Response(null, { status: 200, headers: { ...JSON_TYPE, etag: '"rev-1"' } }),
      JSON.stringify(component()),
      ["header_value"],
    ],
    [
      "dataset-by-id",
      "POST",
      "/v2/components",
      new Response(null, { status: 201, headers: TAGGED }),
      JSON.stringify(component({ source: { dataset: DATASET } })),
      ["body_schema"],
    ],
    [
      "problem-as-json",
      "GET",
      `/v2/components/${COMPONENT}`,
      new Response(null, { status: 410, headers: JSON_TYPE }),
      JSON.stringify({ status: 410, code: "component_withdrawn" }),
      ["content_type"],
    ],
    [
      "registry-status",
      "GET",
      `/v2/components/${COMPONENT}`,
      new Response(null, { status: 404, headers: { "content-type": "application/problem+json" } }),
      JSON.stringify({
        type: "https://docs.developmentfinance.org/codes/component_withdrawn",
        status: 404,
        code: "component_withdrawn",
        action: "stop",
      }),
      ["problem_registry"],
    ],
    [
      "status",
      "PATCH",
      `/v2/components/${COMPONENT}`,
      new Response(null, { status: 201, headers: JSON_TYPE }),
      "{}",
      ["undeclared_status"],
    ],
    [
      "method",
      "PUT",
      `/v2/components/${COMPONENT}`,
      new Response(null, { status: 200 }),
      "",
      ["undeclared_method"],
    ],
    ["path", "GET", "/v2/nowhere/x", new Response(null, { status: 200 }), "", ["undeclared_path"]],
    ["unknown-path-404", "GET", "/v2/nowhere/x", new Response(null, { status: 404 }), "", []],
    [
      "prefixed-base",
      "GET",
      `/w/T01-run/v2/datasets/${DATASET}/versions/${VERSION}`,
      new Response(null, { status: 200, headers: JSON_TYPE }),
      JSON.stringify({ id: VERSION }),
      ["body_schema", "body_schema", "body_schema", "body_schema", "body_schema"],
    ],
    [
      "facts",
      "GET",
      `/v2/datasets/${DATASET}/versions/${VERSION}`,
      new Response(null, { status: 200, headers: JSON_TYPE }),
      JSON.stringify(versionFacts(DATASET, VERSION)),
      [],
    ],
    [
      "facts-unknown-member",
      "GET",
      `/v2/datasets/${DATASET}/versions/${VERSION}`,
      new Response(null, { status: 200, headers: JSON_TYPE }),
      JSON.stringify(versionFacts(DATASET, VERSION, { unknown: 1 })),
      ["body_schema"],
    ],
    [
      "stored",
      "PATCH",
      READ,
      new Response(null, { status: 200, headers: TAGGED }),
      JSON.stringify(component()),
      [],
    ],
    [
      "stored-without-etag",
      "PATCH",
      READ,
      new Response(null, { status: 200, headers: JSON_TYPE }),
      JSON.stringify(component()),
      ["missing_header"],
    ],
    ["v1", "GET", "/api/v1/datasets", new Response(null, { status: 200 }), "anything", []],
    [
      "v1-files-route",
      "GET",
      "/api/v1/datasets/s/v/files/d",
      new Response(null, { status: 200 }),
      "anything",
      [],
    ],
    [
      "removed-cite",
      "GET",
      READ,
      new Response(null, { status: 200, headers: TAGGED }),
      JSON.stringify(component({ cite: {} })),
      ["body_schema"],
    ],
    [
      "removed-chart",
      "GET",
      READ,
      new Response(null, { status: 200, headers: TAGGED }),
      JSON.stringify(component({ payload: { rows: [], chart: {} } })),
      ["body_schema"],
    ],
    [
      "node",
      "GET",
      "/v2/graph/node",
      new Response(null, { status: 200, headers: JSON_TYPE }),
      JSON.stringify(nodes()),
      [],
    ],
    [
      "removed-node-detail",
      "GET",
      "/v2/graph/node",
      new Response(null, { status: 200, headers: JSON_TYPE }),
      JSON.stringify(nodes({ detail: {} })),
      // Each `oneOf` branch the item fails, then the `oneOf` itself.
      Array<string>(5).fill("body_schema"),
    ],
    [
      "status-only-default",
      "GET",
      READ,
      new Response(null, { status: 418, headers: PROBLEM_TYPE }),
      JSON.stringify(problemBody("not_found", { status: 418 })),
      ["default_status"],
    ],
    [
      "code-not-the-operations",
      "GET",
      READ,
      new Response(null, { status: 404, headers: PROBLEM_TYPE }),
      JSON.stringify(problemBody("dataset_unknown")),
      ["problem_code"],
    ],
    [
      "body-status-not-http",
      "GET",
      READ,
      new Response(null, { status: 404, headers: PROBLEM_TYPE }),
      JSON.stringify(problemBody("not_found", { status: 500 })),
      ["problem_status", "problem_registry"],
    ],
    [
      "common-code",
      "GET",
      READ,
      new Response(null, { status: 429, headers: { ...PROBLEM_TYPE, "retry-after": "1" } }),
      JSON.stringify(problemBody("rate_limited")),
      [],
    ],
    [
      "retry-without-retry-after",
      "GET",
      READ,
      new Response(null, { status: 429, headers: PROBLEM_TYPE }),
      JSON.stringify(problemBody("rate_limited")),
      ["missing_header"],
    ],
    [
      "empty-200",
      "GET",
      READ,
      new Response(null, { status: 200, headers: { etag: TAGGED.etag } }),
      "",
      ["content_type"],
    ],
    ["empty-404", "GET", READ, new Response(null, { status: 404 }), "", ["content_type"]],
    [
      "redirect-without-location",
      "GET",
      READ,
      new Response(null, { status: 308 }),
      "",
      ["missing_header"],
    ],
    [
      "redirect",
      "GET",
      READ,
      new Response(null, { status: 308, headers: { location: READ } }),
      "",
      [],
    ],
  ];
  for (const [name, method, path, response, body, expected] of cases) {
    test(`checks a served reply against its operation (${name})`, () => {
      assert.deepEqual(kinds(method, path, response, body), expected);
    });
  }

  test("checks each reply a served fetch gives, and leaves out one marked off the contract", async () => {
    const replies = [
      Response.json(component({ source: { dataset: DATASET } }), {
        status: 201,
        headers: { etag: TAGGED.etag },
      }),
      offContract("a body the client refuses", Response.json({}, { status: 201 })),
    ];
    const fetch = served(() => Promise.resolve(replies.shift()!));
    const create = { method: "POST", headers: JSON_TYPE, body: JSON.stringify(CREATE) };
    const first = await fetch("https://dfo.test/v2/components", create);
    await fetch("https://dfo.test/v2/components", create);
    assert.deepEqual(await first.json(), component({ source: { dataset: DATASET } }));
    assert.deepEqual(
      takeViolations().map((v) => v.kind),
      ["body_schema"],
    );
  });

  test("the source reads no header a double may leave out", () => {
    assert.deepEqual(namedInSource(new Set(Object.keys(UNREAD_HEADERS))), READS);
    for (const [name, [low, high]] of Object.entries(UNREAD_HEADERS)) {
      const read = SDK_READ_HEADERS[name];
      assert.ok(read === undefined || high < read[0] || low > read[1], name);
    }
    for (const name of Object.keys(READS)) assert.ok(name in SDK_READ_HEADERS, name);
  });

  test("checks a reply the client receives through any fetch option", async () => {
    // A plain function, built with no helper, as any test may write one.
    const reply = () =>
      Promise.resolve(
        Response.json(component({ source: { dataset: DATASET } }), {
          status: 201,
          headers: { etag: TAGGED.etag },
        }),
      );
    const transport = new Transport({
      baseUrl: "https://dfo.test/api/v1",
      apiKey: "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe",
      env: envFrom({}),
      readCredentialsFile: () => null,
      fetch: reply,
    });
    takeViolations();
    await transport.request({
      url: "https://dfo.test/v2/components",
      method: "POST",
      json: CREATE,
    });
    assert.deepEqual(
      takeViolations().map((v) => v.kind),
      ["body_schema"],
    );
  });

  // Each reply makes the transport raise the code given, before it returns the reply.
  const refusedReplies: [string, () => Response, number, string, string[]][] = [
    [
      "past the size limit",
      () => Response.json(component(), { status: 202 }),
      10,
      "response_too_large",
      ["undeclared_status"],
    ],
    [
      "broken off",
      () =>
        new Response(
          new ReadableStream({
            pull(controller) {
              controller.error(new TypeError("the connection closed"));
            },
          }),
          { status: 202, headers: JSON_TYPE },
        ),
      10_000,
      "network_error",
      ["undeclared_status"],
    ],
  ];
  for (const [name, reply, maxBytes, code, expected] of refusedReplies) {
    test(`checks a reply the client refuses to read (${name})`, async () => {
      const transport = new Transport({
        baseUrl: "https://dfo.test/api/v1",
        apiKey: false,
        env: envFrom({}),
        maxRetries: 0,
        fetch: () => Promise.resolve(reply()),
      });
      takeViolations();
      const url = "https://dfo.test/v2/components";
      const request = { url, method: "POST", json: CREATE, maxBytes } as const;
      await assert.rejects(transport.request(request), { code });
      assert.deepEqual(
        takeViolations().map((v) => v.kind),
        expected,
      );
    });
  }

  test("refuses a value that is not a Response on a checked path alone", async () => {
    const fetch = served(() => Promise.resolve({ status: 200 } as Response));
    takeViolations();
    await fetch("https://dfo.test/api/v1/datasets");
    await fetch("https://dfo.test/v2/components");
    assert.deepEqual(
      takeViolations().map((v) => [v.path, v.kind]),
      [["/v2/components", "not_a_response"]],
    );
  });

  test("refuses a component write whose body is off the contract", async () => {
    const fetch = served(() => Promise.resolve(offContract("any reply", new Response())));
    takeViolations();
    for (const members of [{ require_snapshot: true }, { fix: true }, undefined]) {
      await fetch(`https://dfo.test${READ}/fix`, {
        method: "POST",
        headers: JSON_TYPE,
        ...(members && { body: JSON.stringify(members) }),
      });
    }
    assert.deepEqual(
      takeViolations().map((v) => v.kind),
      ["request_schema", "request_body_missing"],
    );
  });

  test("wraps a served fetch once", () => {
    const fetch = served(() => Promise.resolve(new Response()));
    assert.equal(served(fetch), fetch);
  });

  test("defaults to enforce and refuses an unknown mode", () => {
    assert.equal(replyCheckMode({}), "enforce");
    assert.equal(replyCheckMode({ DFO_REPLY_CHECK: "report" }), "report");
    assert.throws(() => replyCheckMode({ DFO_REPLY_CHECK: "warn" }), /DFO_REPLY_CHECK/);
  });
});
