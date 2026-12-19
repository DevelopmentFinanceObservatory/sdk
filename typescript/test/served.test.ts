/**
 * The reply check (served.ts) and the sweep that keeps every fetch double on it.
 *
 * The sweep reads each test file's syntax tree. A function is a fetch double when it is the value
 * of a `fetch` property or variable, is declared or cast as `typeof fetch` or
 * `typeof globalThis.fetch`, is assigned to `globalThis.fetch`, or is a function declaration named
 * `fetch`. Every fetch double must be the direct argument of `served(...)`, so each reply it gives
 * is checked. served.ts is not swept, and `ELSEWHERE` lists the directories whose replies come
 * from a running service rather than a double.
 */
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import ts from "typescript";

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

const TESTS = fileURLToPath(new URL(".", import.meta.url));
const SEAM = "served.ts";
const ELSEWHERE: Record<string, string> = {
  e2e: "the fetch functions there wrap the real fetch to a running service",
};
const FETCH_TYPE = /typeof (globalThis\.)?fetch\b/;

const isFunction = (node: ts.Node): node is ts.ArrowFunction | ts.FunctionExpression =>
  ts.isArrowFunction(node) || ts.isFunctionExpression(node);

const isWrapper = (node: ts.Node): boolean =>
  ts.isParenthesizedExpression(node) ||
  ts.isAsExpression(node) ||
  ts.isSatisfiesExpression(node) ||
  ts.isTypeAssertionExpression(node);

/** Why the function `node` reads as a fetch double, or undefined when it does not. */
function fetchShaped(node: ts.ArrowFunction | ts.FunctionExpression, source: ts.SourceFile) {
  let outer: ts.Node = node;
  let cast = false;
  while (isWrapper(outer.parent)) {
    outer = outer.parent;
    if (
      (ts.isAsExpression(outer) || ts.isTypeAssertionExpression(outer)) &&
      FETCH_TYPE.test(outer.type.getText(source))
    ) {
      cast = true;
    }
  }
  const parent = outer.parent;
  if (
    ts.isCallExpression(parent) &&
    ts.isIdentifier(parent.expression) &&
    parent.expression.text === "served"
  ) {
    return undefined;
  }
  if (cast) return "cast as fetch";
  if (ts.isPropertyAssignment(parent) && parent.name.getText(source) === "fetch")
    return "fetch property";
  if (ts.isVariableDeclaration(parent)) {
    if (parent.name.getText(source) === "fetch") return "fetch variable";
    if (parent.type !== undefined && FETCH_TYPE.test(parent.type.getText(source)))
      return "typed as fetch";
  }
  if (
    ts.isBinaryExpression(parent) &&
    parent.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
    parent.left.getText(source) === "globalThis.fetch"
  ) {
    return "assigned to globalThis.fetch";
  }
  return undefined;
}

/** Each fetch double in `text` that does not go through `served`, as `line: why`. */
function offSeam(name: string, text: string): string[] {
  const source = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  const found: string[] = [];
  const visit = (node: ts.Node): void => {
    let why: string | undefined;
    if (isFunction(node)) why = fetchShaped(node, source);
    else if (ts.isFunctionDeclaration(node) && node.name?.text === "fetch") why = "function fetch";
    if (why !== undefined) {
      const { line } = source.getLineAndCharacterOfPosition(node.getStart(source));
      found.push(`${String(line + 1)}: ${why}`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

function sweep(root: string): Record<string, string[]> {
  const found: Record<string, string[]> = {};
  const walk = (dir: string): void => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      const name = relative(root, path).split("\\").join("/");
      if (entry.isDirectory()) {
        if (!(name in ELSEWHERE) && entry.name !== "data") walk(path);
      } else if (name.endsWith(".ts") && name !== SEAM) {
        const problems = offSeam(name, readFileSync(path, "utf8"));
        if (problems.length > 0) found[name] = problems;
      }
    }
  };
  walk(root);
  return found;
}

describe("the sweep", () => {
  test("finds no fetch double outside the seam", () => {
    assert.deepEqual(sweep(TESTS), {});
  });

  const cases: [string, string, boolean][] = [
    ["served", "const fetch = served(async () => new Response());", false],
    ["served-cast", "const fetch = served((() => 1) as unknown as typeof fetch);", false],
    ["property", "new Client({ fetch: async () => new Response() });", true],
    ["variable", "const fetch = async () => new Response();", true],
    ["typed", "const reply: typeof globalThis.fetch = async () => new Response();", true],
    ["cast", "const reply = (() => 1) as unknown as typeof globalThis.fetch;", true],
    ["global", "globalThis.fetch = async () => new Response();", true],
    ["declaration", "async function fetch() { return new Response(); }", true],
    ["handler", "mockFetch(() => new Response());", false],
    ["other-property", "new Client({ sleep: async () => undefined });", false],
  ];
  for (const [name, text, flagged] of cases) {
    test(`flags a fetch double outside served (${name})`, () => {
      assert.equal(offSeam(`${name}.ts`, text).length > 0, flagged);
    });
  }

  test("names the file and skips a running service", () => {
    const root = mkdtempSync(join(tmpdir(), "sweep-"));
    mkdirSync(join(root, "e2e"));
    const double = "const fetch = async () => new Response();\n";
    writeFileSync(join(root, "e2e", "live.ts"), double);
    writeFileSync(join(root, "double.test.ts"), double);
    assert.deepEqual(Object.keys(sweep(root)), ["double.test.ts"]);
  });
});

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

  test("defaults to enforce and refuses an unknown mode", () => {
    assert.equal(replyCheckMode({}), "enforce");
    assert.equal(replyCheckMode({ DFO_REPLY_CHECK: "report" }), "report");
    assert.throws(() => replyCheckMode({ DFO_REPLY_CHECK: "warn" }), /DFO_REPLY_CHECK/);
  });
});
