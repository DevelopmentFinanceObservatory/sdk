import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { inspect } from "node:util";

import { Client, clientOver } from "../src/client.ts";
import type { ClientOptions } from "../src/client.ts";
import { envFrom } from "../src/config/env.ts";
import { ContractError, InvalidRequestError, NotFoundError } from "../src/core/errors.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import { Transport } from "../src/http/transport.ts";
import { contractJson, json, mockFetch, problem, recordingSleep } from "./support.ts";

const BASE = "https://api.example.org/service";

/** The least of a code's entry its schema requires. */
const ENTRY = { code: "dataset_unknown", mappings: [] };

function client(fetch: typeof globalThis.fetch, options: ClientOptions = {}): Client {
  return new Client({ baseUrl: BASE, apiKey: "dfo_k_test", fetch, ...options });
}

describe("lookups", () => {
  test("lookup.errorCode reads the registry at the origin root, and raises for an unknown code", async () => {
    const entry = { ...ENTRY, definition: "No spec." };
    const { fetch, seen } = mockFetch(
      json(entry),
      problem({ code: "code_not_found", status: 404 }),
    );
    const lookup = client(fetch).lookup;
    const read = await lookup.errorCode("dataset_unknown");
    assert.deepEqual(
      [read.code, read.definition, read.raw],
      ["dataset_unknown", "No spec.", entry],
    );
    assert.equal(seen[0]!.url, "https://api.example.org/codes/dataset_unknown");
    await assert.rejects(lookup.errorCode("nothing"), NotFoundError);
  });

  test("lookup.code is the deprecated name of lookup.errorCode, and warns once per process", async () => {
    const { fetch } = mockFetch(json(ENTRY), json(ENTRY), json(ENTRY));
    const warnings: DfoWarning[] = [];
    const lookup = client(fetch, { onWarning: (warning) => warnings.push(warning) }).lookup;
    // eslint-disable-next-line @typescript-eslint/no-deprecated -- the alias is the thing under test
    const old = await lookup.code("dataset_unknown");
    // eslint-disable-next-line @typescript-eslint/no-deprecated -- the alias is the thing under test
    await lookup.code("dataset_unknown");
    assert.deepEqual(old, await lookup.errorCode("dataset_unknown"));
    // The test key also draws a `key_checksum_mismatch` warning.
    assert.deepEqual(
      warnings
        .filter((warning) => warning.name === "DfoDeprecationWarning")
        .map((warning) => warning.code),
      ["name_deprecated"],
    );
  });

  for (const code of ["..", "../datasets", "Spec_not_found", ""]) {
    test(`lookup.errorCode refuses the code ${JSON.stringify(code)} before any request`, async () => {
      const { fetch, seen } = mockFetch();
      await assert.rejects(client(fetch).lookup.errorCode(code), { code: "invalid_argument" });
      assert.equal(seen.length, 0);
    });
  }

  const problem200 = { type: "about:blank", code: "internal_error", status: 500, detail: "down" };
  for (const [code, errorName] of [
    ["internal_error", "ServerError"],
    ["request_invalid", "InvalidRequestError"],
    ["rate_limited", "RateLimitError"],
  ] as const) {
    test(`lookup.errorCode raises a 200 problem document with the code ${code} as ${errorName}`, async () => {
      const body = { ...problem200, code };
      const { fetch } = mockFetch(json(body, 200, { "x-dfo-trace-id": "trace-200" }));
      await assert.rejects(client(fetch).lookup.errorCode("dataset_unknown"), {
        name: errorName,
        code,
        status: 200,
        detail: "down",
        traceId: "trace-200",
      });
    });
  }

  for (const [body, pointer] of [
    [null, ""],
    [{ ...problem200, code: "code_from_a_newer_server" }, "/code"],
    [{ mappings: [] }, "/code"],
  ] as const) {
    test(`lookup.errorCode refuses the 200 body ${JSON.stringify(body)}`, async () => {
      const { fetch } = mockFetch(json(body, 200, { "x-dfo-trace-id": "trace-200" }));
      await assert.rejects(client(fetch).lookup.errorCode("dataset_unknown"), {
        name: "ContractError",
        code: "contract_violation",
        pointer,
        traceId: "trace-200",
      });
    });
  }
});

describe("request", () => {
  for (const [path, base] of [
    ["", "/v2"],
    ["/", "/v2"],
    ["/v2/", "/v2"],
    ["/proxy/service", "/proxy/service"],
  ] as const) {
    test(`resolves a path under the base URL ${path || "with no path"}`, async () => {
      const origin = "https://api.example.org:8443";
      const { fetch, seen } = mockFetch(
        () => new Response(null, { status: 308, headers: { location: "https://storage/x" } }),
      );
      const sdk = client(fetch, { baseUrl: origin + path, maxRetries: 0 });
      await sdk.request("GET", "/datasets/spec_1");
      assert.equal(sdk.baseUrl, origin + base);
      assert.deepEqual(
        seen.map(({ url }) => url),
        [`${origin}${base}/datasets/spec_1`],
      );
    });
  }

  test("sends the client's key and headers and returns the body", async () => {
    const { fetch, seen } = mockFetch(json({ ok: true }));
    const response = await client(fetch, { headers: { "x-team": "data" } }).request(
      "post",
      "/datasets/capabilities",
      { params: { verbose: true, skip: undefined }, json: { a: 1 } },
    );
    assert.equal(seen[0]!.method, "POST");
    assert.equal(seen[0]!.url, `${BASE}/datasets/capabilities?verbose=true`);
    assert.equal(seen[0]!.headers.get("authorization"), "Bearer dfo_k_test");
    assert.equal(seen[0]!.headers.get("x-team"), "data");
    assert.equal(seen[0]!.body, '{"a":1}');
    assert.equal(response.status, 200);
    assert.deepEqual(response.json(), { ok: true });
  });

  test("returns a redirect without following it", async () => {
    const { fetch, seen } = mockFetch(
      () => new Response(null, { status: 302, headers: { location: "https://storage/x" } }),
    );
    const response = await client(fetch).request("GET", "/datasets/spec_1/cv_1/file");
    assert.equal(response.status, 302);
    assert.equal(response.headers.get("location"), "https://storage/x");
    assert.equal(seen.length, 1);
  });

  for (const [baseUrl, path] of [
    [BASE, "datasets"],
    [BASE, "https://evil.example/x"],
    [BASE, "//evil.example/x"],
    ["https://api.example.org", "//evil.example/x"],
    ["https://api.example.org", "/\\evil.example/x"],
    ["https://api.example.org", "/\t/evil.example/x"],
    [BASE, "/../../etc/passwd"],
    [BASE, "/%2e%2e/other"],
    [BASE, "/a b\r\nX-Injected: 1"],
  ] as const) {
    test(`refuses ${JSON.stringify(path)} on ${baseUrl}, which is not a path on it`, async () => {
      const { fetch, seen } = mockFetch();
      await assert.rejects(client(fetch, { baseUrl }).request("GET", path), {
        name: "InvalidRequestError",
        code: "invalid_argument",
      });
      assert.equal(seen.length, 0);
    });
  }

  const cyclic: Record<string, unknown> = {};
  cyclic["self"] = cyclic;
  for (const [name, method, options] of [
    ["a GET with a body", "GET", { json: { a: 1 } }],
    ["a HEAD with a body", "HEAD", { json: {} }],
    ["CONNECT", "CONNECT", {}],
    ["TRACE", "TRACE", {}],
    ["an empty method", "", {}],
    ["a method with a line break", "GET /y HTTP/1.1\r\nX: 1", {}],
    ["a BigInt body", "POST", { json: { a: 1n } }],
    ["a cyclic body", "POST", { json: cyclic }],
    ["a NaN in the body", "POST", { json: { b: Number.NaN } }],
    ["an infinity in the body", "POST", { json: [Infinity] }],
    ["a NaN timeout", "GET", { timeout: Number.NaN }],
    ["a timeout of 0", "GET", { timeout: 0 }],
  ] as const) {
    test(`refuses ${name} before any request, with no retry`, async () => {
      const { fetch, seen } = mockFetch();
      await assert.rejects(client(fetch).request(method, "/x", options), {
        name: "InvalidRequestError",
        code: "invalid_argument",
        retryable: false,
      });
      assert.equal(seen.length, 0);
    });
  }

  /** Headers from another fetch implementation, such as npm undici's, which are not instances
   *  of the global Headers. */
  class ForeignHeaders {
    readonly #values = new Map([["content-type", "application/json"]]);
    get(name: string): string | null {
      return this.#values.get(name.toLowerCase()) ?? null;
    }
  }
  const body = new TextEncoder().encode('{"ok":true}');
  for (const [name, read] of [
    ["a body stream", { body: new Blob([body]).stream() }],
    ["arrayBuffer alone", { arrayBuffer: () => Promise.resolve(body.buffer) }],
  ] as const) {
    test(`reads a Response from another fetch implementation, with ${name}`, async () => {
      const fetch = (() =>
        Promise.resolve({
          status: 200,
          headers: new ForeignHeaders(),
          ...read,
        })) as unknown as typeof globalThis.fetch;
      const response = await client(fetch).request("GET", "/x");
      assert.equal(response.status, 200);
      assert.deepEqual(response.json(), { ok: true });
    });
  }

  test("refuses a fetch option's value that is not a Response, with no retry", async () => {
    let calls = 0;
    const fetch = (() => {
      calls += 1;
      return Promise.resolve({ ok: true });
    }) as unknown as typeof globalThis.fetch;
    await assert.rejects(client(fetch).request("GET", "/x"), {
      name: "InvalidRequestError",
      code: "invalid_argument",
    });
    assert.equal(calls, 1);
  });

  test("raises a refused method as the caller's InvalidRequestError, and a wrapped route's as ContractError", async () => {
    const refused = problem({ code: "method_not_allowed", status: 405, trace_id: "trace-405" });
    const { fetch } = mockFetch(refused, refused);
    const dfo = client(fetch);
    const raw = await dfo.request("DELETE", "/search/catalogue").catch((e: unknown) => e);
    assert.ok(raw instanceof InvalidRequestError);
    assert.equal(raw.code, "method_not_allowed");
    assert.equal(raw.status, 405);
    assert.equal(raw.traceId, "trace-405");
    await assert.rejects(dfo.lookup.errorCode("dataset_unknown"), {
      name: "ContractError",
      code: "method_not_allowed",
    });
  });
});

test("a retired route's refusal gives its detail and next", async () => {
  const { routes } = await contractJson<{
    routes: { path: string; detail: string; next: unknown[] }[];
  }>("route-tombstones.json");
  const { detail, next } = routes.find(({ path }) => path === "/api/graph/resolve")!;
  const { fetch } = mockFetch(json({ status: 410, code: "route_removed", detail, next }, 410));
  await assert.rejects(client(fetch).request("GET", "/x"), (error: unknown) => {
    assert.ok(error instanceof ContractError);
    assert.ok(error.message.includes(detail), error.message);
    assert.deepEqual(error.problem?.next, next);
    return true;
  });
});

describe("limits", () => {
  for (const [name, options] of [
    ["timeout NaN", { timeout: Number.NaN }],
    ["timeout 0", { timeout: 0 }],
    ["timeout -1", { timeout: -1 }],
    ["timeout as a string", { timeout: "500" }],
    ["timeout true", { timeout: true }],
    ["attemptTimeout Infinity", { attemptTimeout: Infinity }],
    ["attemptTimeout 0", { attemptTimeout: 0 }],
    ["maxRetries NaN", { maxRetries: Number.NaN }],
    ["maxRetries Infinity", { maxRetries: Infinity }],
    ["maxRetries 1.5", { maxRetries: 1.5 }],
    ["maxRetries -1", { maxRetries: -1 }],
    ["maxRetries 11", { maxRetries: 11 }],
    ["maxRetries true", { maxRetries: true }],
  ] as const) {
    test(`refuse ${name} when the client is built and in withOptions`, () => {
      const given = options as unknown as ClientOptions;
      const { fetch } = mockFetch();
      const refused = { name: "InvalidRequestError", code: "invalid_argument" };
      assert.throws(() => client(fetch, given), refused);
      assert.throws(() => client(fetch).withOptions(given), refused);
    });
  }

  test("read timeout null as no client bound, leaving DFO_TIMEOUT unread, here and in a copy", () => {
    const env = envFrom({ DFO_TIMEOUT: "300", DFO_MAX_RETRIES: "5" });
    const transport = new Transport({ baseUrl: BASE, apiKey: false, timeout: null, env });
    assert.equal(transport.timeout, undefined);
    // A copy reads no variable, so a limit it leaves out keeps the parent's.
    const copy = transport.withOptions({ attemptTimeout: 1000 });
    assert.deepEqual([copy.timeout, copy.maxRetries], [undefined, 5]);
    assert.equal(
      transport.withOptions({ timeout: 2000 }).withOptions({ timeout: null }).timeout,
      undefined,
    );
  });

  test("new Client with timeout null leaves DFO_TIMEOUT unread and each call its own default", async () => {
    // The client reads the process environment, and Transport's `env` option is not on Client.
    const before = process.env["DFO_TIMEOUT"];
    try {
      process.env["DFO_TIMEOUT"] = "not seconds";
      assert.ok(client(mockFetch().fetch, { timeout: null }) instanceof Client);
      // Read, a 1 ms bound would stop the lookup before its 30 ms answer.
      process.env["DFO_TIMEOUT"] = "0.001";
      const slow = (_request: unknown, init: RequestInit): Promise<Response> =>
        new Promise((resolve, reject) => {
          const answer = setTimeout(() => {
            resolve(json(ENTRY)());
          }, 30);
          init.signal?.addEventListener("abort", () => {
            clearTimeout(answer);
            reject(init.signal?.reason);
          });
        });
      const { fetch } = mockFetch(slow);
      const entry = await client(fetch, { timeout: null }).lookup.errorCode("dataset_unknown");
      assert.equal(entry.code, "dataset_unknown");
    } finally {
      if (before === undefined) delete process.env["DFO_TIMEOUT"];
      else process.env["DFO_TIMEOUT"] = before;
    }
  });

  test("take timeouts and retry counts in range", () => {
    const { fetch } = mockFetch();
    const dfo = client(fetch, { timeout: 0.5, attemptTimeout: 0.5, maxRetries: 0 }).withOptions({
      timeout: Infinity,
      attemptTimeout: 2 ** 40,
      maxRetries: 10,
    });
    assert.ok(dfo instanceof Client);
  });

  /** A request that answers nothing until its signal aborts. The timer stands in for the socket
   *  a real hung request holds open. */
  const hang = (_request: unknown, init: RequestInit): Promise<Response> =>
    new Promise((_resolve, reject) => {
      const socket = setTimeout(() => undefined, 5_000);
      init.signal?.addEventListener("abort", () => {
        clearTimeout(socket);
        reject(init.signal?.reason);
      });
    });

  for (const [name, options, call] of [
    ["the client's timeout", { timeout: 30 }, {}],
    ["a call's timeout over the client's", { timeout: 60_000 }, { timeout: 30 }],
  ] as const) {
    test(`bound a whole call, retries included, by ${name}`, async () => {
      // Each attempt would wait 60 s, and the call has two retries, so only a bound on the whole
      // call ends it after one attempt.
      const { fetch, seen } = mockFetch(hang, hang, hang);
      const dfo = client(fetch, { ...options, attemptTimeout: 60_000 });
      await assert.rejects(dfo.lookup.errorCode("dataset_unknown", call), {
        name: "DfoTimeoutError",
        code: "deadline_exceeded",
      });
      assert.equal(seen.length, 1);
    });
  }

  test("bound one attempt by attemptTimeout and retry it", async () => {
    const { fetch, seen } = mockFetch(hang, json(ENTRY));
    const { sleep } = recordingSleep();
    const dfo = clientOver(
      new Transport({ baseUrl: BASE, apiKey: false, fetch, sleep, attemptTimeout: 20 }),
    );
    assert.equal((await dfo.lookup.errorCode("dataset_unknown")).code, "dataset_unknown");
    assert.equal(seen.length, 2);
  });

  for (const [name, limits, settles] of [
    ["clears the client's timeout with timeout: null", { timeout: null }, true],
    ["keeps the client's timeout when timeout is left out", { maxRetries: 2 }, false],
  ] as const) {
    test(`withOptions ${name}`, async () => {
      // The client's 10 ms bound ends the call during its first 20 ms attempt. Without it, the
      // attempt times out on its own and the retry answers.
      const { fetch, seen } = mockFetch(hang, json(ENTRY));
      const { sleep } = recordingSleep();
      const dfo = clientOver(
        new Transport({
          baseUrl: BASE,
          apiKey: false,
          fetch,
          sleep,
          timeout: 10,
          attemptTimeout: 20,
        }),
      ).withOptions(limits);
      const call = dfo.lookup.errorCode("dataset_unknown");
      if (settles) {
        assert.equal((await call).code, "dataset_unknown");
        assert.equal(seen.length, 2);
      } else {
        await assert.rejects(call, { name: "DfoTimeoutError", code: "deadline_exceeded" });
        assert.equal(seen.length, 1);
      }
    });
  }

  test("bound a search by the client's timeout in place of its own 60 s", async () => {
    const { fetch, seen } = mockFetch(hang);
    await assert.rejects(client(fetch, { timeout: 30 }).search("aid to Kenya"), {
      name: "DfoTimeoutError",
      code: "deadline_exceeded",
    });
    assert.equal(seen.length, 1);
  });

  for (const timeout of [Number.NaN, 0, -5, "60000"]) {
    test(`refuse a search timeout of ${JSON.stringify(timeout)} before any request`, async () => {
      const { fetch, seen } = mockFetch();
      await assert.rejects(client(fetch).search("aid to Kenya", { timeout: timeout as number }), {
        name: "InvalidRequestError",
        code: "invalid_argument",
      });
      assert.equal(seen.length, 0);
    });
  }

  for (const question of ["", "   ", "\t\n", "\u00a0\u3000", "aid \ud800", "\udc00 aid", null, 5]) {
    test(`refuse a search question of ${JSON.stringify(question)} before any request`, async () => {
      const { fetch, seen } = mockFetch();
      await assert.rejects(client(fetch).search(question as string), {
        name: "InvalidRequestError",
        code: "invalid_argument",
      });
      assert.equal(seen.length, 0);
    });
  }
});

describe("withOptions", () => {
  test("shares the fetch, headers and key, with its own retry limit", async () => {
    let lookups = 0;
    const { sleep, waits } = recordingSleep();
    const { fetch, seen } = mockFetch(
      json(ENTRY),
      problem({ code: "upstream_unavailable", status: 503, retryable: true }),
      problem({ code: "upstream_unavailable", status: 503, retryable: true }),
    );
    // A transport built by hand injects the sleep, which the client's options do not offer.
    const transport = new Transport({
      baseUrl: BASE,
      apiKey: () => {
        lookups += 1;
        return "dfo_k_shared";
      },
      fetch,
      sleep,
      env: envFrom({}),
      headerProvider: () => ({ "x-token": "t" }),
    });
    const original = clientOver(transport);
    await original.lookup.errorCode("dataset_unknown");
    const copy = original.withOptions({ maxRetries: 1 });
    await assert.rejects(copy.lookup.errorCode("dataset_unknown"));
    assert.equal(lookups, 1);
    assert.equal(seen.length, 3);
    assert.equal(waits.length, 1);
    for (const request of seen) {
      assert.equal(request.headers.get("authorization"), "Bearer dfo_k_shared");
      assert.equal(request.headers.get("x-token"), "t");
    }
    assert.equal(copy.baseUrl, original.baseUrl);
  });
});

describe("DFO_BASE_URL", () => {
  const ENV_BASE = "https://env.example.org/service";
  const over = (options: ConstructorParameters<typeof Transport>[0]) =>
    clientOver(new Transport({ apiKey: false, ...options }));

  test("sets the base URL when baseUrl is left out, and String(client) names it", async () => {
    const { fetch, seen } = mockFetch(json({ ok: true }));
    const dfo = over({ fetch, env: envFrom({ DFO_BASE_URL: ENV_BASE }) });
    await dfo.request("GET", "/search/capabilities");
    assert.equal(seen[0]!.url, `${ENV_BASE}/search/capabilities`);
    assert.equal(String(dfo), `<Client ${ENV_BASE} (from DFO_BASE_URL)>`);
    assert.equal(inspect(dfo), String(dfo));
  });

  test("yields to the baseUrl argument", () => {
    const dfo = over({ baseUrl: BASE, env: envFrom({ DFO_BASE_URL: ENV_BASE }) });
    assert.equal(dfo.baseUrl, BASE);
    assert.equal(String(dfo), `<Client ${BASE}>`);
  });

  test("leaves the public API, which String(client) names, when unset", () => {
    const dfo = over({ env: envFrom({}) });
    assert.equal(dfo.baseUrl, "https://developmentfinance.org/v2");
    assert.equal(String(dfo), "<Client https://developmentfinance.org/v2>");
  });

  test("is read from process.env by default", () => {
    const before = process.env["DFO_BASE_URL"];
    process.env["DFO_BASE_URL"] = ENV_BASE;
    try {
      assert.equal(new Client({ apiKey: false }).baseUrl, ENV_BASE);
    } finally {
      if (before === undefined) delete process.env["DFO_BASE_URL"];
      else process.env["DFO_BASE_URL"] = before;
    }
  });

  test("ending /api is refused, naming the /v2 base on that host", () => {
    for (const [options, named] of [
      [
        { env: envFrom({ DFO_BASE_URL: "https://env.example.org/api" }) },
        /in DFO_BASE_URL ends in \/api,/,
      ],
      [{ baseUrl: "https://env.example.org/api/v1/" }, /^The base URL ends in \/api\/v1,/],
    ] as const) {
      const refused = (pattern: RegExp) => ({ code: "base_url_invalid", message: pattern });
      assert.throws(() => over(options), refused(named));
      assert.throws(() => over(options), refused(/https:\/\/env\.example\.org\/v2\b/));
    }
  });

  for (const value of ["ftp://env.example.org/api", "env.example.org/service", " "]) {
    test(`refuses ${JSON.stringify(value)} with base_url_invalid naming the variable`, () => {
      assert.throws(
        () => over({ env: envFrom({ DFO_BASE_URL: value }) }),
        (error: unknown) =>
          error instanceof InvalidRequestError &&
          error.code === "base_url_invalid" &&
          error.message.includes("DFO_BASE_URL"),
      );
    });
  }

  test("refuses a key over plain http to a host that is not loopback", () => {
    assert.throws(
      () =>
        over({
          apiKey: "dfo_k_test",
          env: envFrom({ DFO_BASE_URL: "http://env.example.org/service" }),
        }),
      { name: "InvalidRequestError", code: "insecure_transport" },
    );
  });

  test("is read once: a withOptions copy keeps the base URL and where it came from", () => {
    let value = ENV_BASE;
    const dfo = over({ env: (name) => (name === "DFO_BASE_URL" ? value : undefined) });
    value = "https://other.example.org/service";
    const copy = dfo.withOptions({ maxRetries: 0 });
    assert.equal(copy.baseUrl, ENV_BASE);
    assert.equal(String(copy), String(dfo));
  });
});
