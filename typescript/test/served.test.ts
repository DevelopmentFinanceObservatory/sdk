/**
 * The reply check (served.ts) and the hook on the client's transport that applies it to every
 * reply the client receives through a `fetch` option.
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { envFrom } from "../src/config/env.ts";
import { Transport } from "../src/http/transport.ts";
import {
  INTERIM_REMOVED,
  checkReply,
  offContract,
  replyCheckMode,
  served,
  strictDocument,
  takeViolations,
  withInterimRemovals,
} from "./served.ts";
import { problemBody } from "./v2-bodies.ts";

const COMPONENT = `comp_${"0".repeat(25)}1`;
const DATASET = `spec_${"1".repeat(32)}`;
const VERSION = `cv_${"3".repeat(32)}`;
const JSON_TYPE = { "content-type": "application/json" };

const component = (members: Record<string, unknown> = {}) => ({
  id: COMPONENT,
  kind: "line",
  revision: 1,
  ...members,
});

const READ = `/v2/components/${COMPONENT}`;
const TAGGED = { ...JSON_TYPE, etag: `"${"a".repeat(32)}"` };
const PROBLEM_TYPE = { "content-type": "application/problem+json" };
const nodes = (members: Record<string, unknown> = {}) => ({
  mode: "batch",
  items: [{ id: "country/KEN", kind: "place", label: "Kenya", origin: "base", ...members }],
});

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
      new Response(null, { status: 201, headers: JSON_TYPE }),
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
      Response.json(component({ source: { dataset: DATASET } }), { status: 201 }),
      offContract("a body the client refuses", Response.json({}, { status: 201 })),
    ];
    const fetch = served(() => Promise.resolve(replies.shift()!));
    const first = await fetch("https://dfo.test/v2/components", { method: "POST" });
    await fetch("https://dfo.test/v2/components", { method: "POST" });
    assert.deepEqual(await first.json(), component({ source: { dataset: DATASET } }));
    assert.deepEqual(
      takeViolations().map((v) => v.kind),
      ["body_schema"],
    );
  });

  const document = strictDocument();
  const schemas = (document["components"] as { schemas: Record<string, Record<string, unknown>> })
    .schemas;
  for (const [name, { members }] of Object.entries(INTERIM_REMOVED)) {
    for (const member of members) {
      test(`the interim list holds ${name} ${member.join(".")} only while the document lets it through`, () => {
        let level = schemas[name]!;
        for (const part of member.slice(0, -1)) {
          level = (level["properties"] as Record<string, Record<string, unknown>>)[part]!;
        }
        // Once the pinned document refuses the member itself, delete its entry.
        assert.ok(!(member.at(-1)! in ((level["properties"] as object | undefined) ?? {})));
        assert.notEqual(level["additionalProperties"], false);
        assert.notEqual(level["unevaluatedProperties"], false);
      });
    }
  }

  test("the interim list leaves the extending schemas open", () => {
    const closed = (
      withInterimRemovals(document)["components"] as { schemas: Record<string, unknown> }
    ).schemas;
    for (const [name, { extenders }] of Object.entries(INTERIM_REMOVED)) {
      for (const extender of extenders) {
        const text = JSON.stringify(closed[extender]);
        assert.ok(!text.includes(`"#/components/schemas/${name}"`));
        assert.ok(text.includes(`"#/components/schemas/${name}_Interim_Open"`));
      }
    }
  });

  test("checks a reply the client receives through any fetch option", async () => {
    // A plain function, built with no helper, as any test may write one.
    const reply = () =>
      Promise.resolve(Response.json(component({ source: { dataset: DATASET } }), { status: 201 }));
    const transport = new Transport({
      baseUrl: "https://dfo.test/api/v1",
      apiKey: "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe",
      env: envFrom({}),
      readCredentialsFile: () => null,
      fetch: reply,
    });
    takeViolations();
    await transport.request({ url: "https://dfo.test/v2/components", method: "POST" });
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
      await assert.rejects(transport.request({ url, method: "POST", maxBytes }), { code });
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
