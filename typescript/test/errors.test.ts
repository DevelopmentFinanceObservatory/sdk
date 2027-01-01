import assert from "node:assert/strict";
import { test } from "node:test";

import {
  actionFor,
  AuthenticationError,
  clientError,
  ContractError,
  DfoError,
  DfoTimeoutError,
  errorClassFor,
  IncompleteAnswerError,
  InvalidRequestError,
  isDfoError,
  NotFoundError,
  optionsOf,
  PermissionDeniedError,
  problemAt200,
  RateLimitError,
  ServerError,
  serverCode,
  VersionUnavailableError,
  withHint,
} from "../src/core/errors.ts";
import type { RaisedClientCode } from "../src/core/errors.ts";
import { CLIENT_WARNING_CODES } from "../src/generated/warning-codes.ts";
import { clientWarning, warnOnce } from "../src/core/warnings.ts";
import type { ClientWarningCode } from "../src/core/warnings.ts";
import { Client, clientOver } from "../src/client.ts";
import { DatasetRef, FormatError } from "../src/core/ref.ts";
import type { FormatErrorReason } from "../src/core/ref.ts";
import { envFrom } from "../src/config/env.ts";
import { v2Error } from "../src/datasets/v2.ts";
import { RawResponse, Transport } from "../src/http/transport.ts";
import { Answer } from "../src/search/answer.ts";
import { contractJson, mockFetch } from "./support.ts";
import { NEVER_RETRIED } from "./v2-bodies.ts";

test("every code in contract/actions.json maps to a class below DfoError", async () => {
  const { codes } = await contractJson<{ codes: { code: string; action: string }[] }>(
    "actions.json",
  );
  assert.ok(codes.length > 0);
  for (const { code, action } of codes) {
    assert.equal(actionFor(code), action, code);
    const ErrorClass = errorClassFor(code, 400);
    assert.notEqual(ErrorClass, DfoError, code);
    assert.ok(new ErrorClass({ code: serverCode(code) }) instanceof DfoError, code);
  }
});

const transport = (): Transport =>
  new Transport({
    baseUrl: "https://api.example/v2",
    apiKey: false,
    env: envFrom({}),
    fetch: mockFetch().fetch,
  });

// Every way the client builds an error from a code a server can send, with a retry stated each
// time.
const stated = { action: "retry", retryable: true };
const refusedWith = (code: string): DfoError =>
  transport().problemError({ code, ...stated }, { status: 503, traceId: null, untold: "Refused." });
const builders: Record<string, (code: string) => DfoError | undefined> = {
  DfoError: (code) => new DfoError({ code: serverCode(code), retryable: true }),
  problemError: refusedWith,
  problemAt200: (code) => problemAt200({ code, ...stated }, null),
  v2Error: (code) => v2Error(refusedWith(code)),
  optionsOf: (code) => new ServerError({ ...optionsOf(refusedWith(code)), retryable: true }),
  withHint: (code) => withHint(refusedWith(code), "Try again later.", { retryable: true }),
};
for (const [name, build] of Object.entries(builders)) {
  for (const code of NEVER_RETRIED) {
    test(`${name} never makes ${code} retryable`, () => {
      const error = build(code);
      assert.deepEqual([error?.code, error?.retryable], [code, false]);
      // The same builder keeps the retry a server states for any other code.
      const other = build("internal_error");
      assert.deepEqual([other?.code, other?.retryable], ["internal_error", true]);
    });
  }
}

test("a code maps on its action before its HTTP status", () => {
  assert.equal(errorClassFor("snapshot_revoked", 404), VersionUnavailableError);
  assert.equal(errorClassFor("artifact_not_found", 500), NotFoundError);
  assert.equal(errorClassFor("internal_error", 400), ServerError);
  assert.equal(errorClassFor("unsupported_schema_version", 400), ContractError);
  assert.equal(errorClassFor("entity_ambiguous", 422), IncompleteAnswerError);
});

test("a write token that does not fit stops the caller with a PermissionDeniedError", () => {
  assert.equal(actionFor("write_token_invalid"), "stop");
  assert.equal(errorClassFor("write_token_invalid", 400), PermissionDeniedError);
});

test("an extend_deadline action raises DfoTimeoutError", () => {
  assert.equal(actionFor("deadline_exceeded"), "extend_deadline");
  assert.equal(errorClassFor("deadline_exceeded", 504), DfoTimeoutError);
});

test("a proxy code takes its row's class, else its action's, else its status's", () => {
  assert.equal(errorClassFor("route_removed", 410), ContractError);
  assert.equal(errorClassFor("invalid_api_key", 401), AuthenticationError);
  assert.equal(errorClassFor("transient_unavailable", 502), ServerError);
});

for (const [status, expected] of [
  [400, InvalidRequestError],
  [401, AuthenticationError],
  [403, PermissionDeniedError],
  [404, NotFoundError],
  [408, DfoTimeoutError],
  [409, InvalidRequestError],
  [410, NotFoundError],
  [429, RateLimitError],
  [502, ServerError],
] as const) {
  test(`an unknown code with HTTP ${status} maps to ${expected.name}`, () => {
    assert.equal(errorClassFor("code_from_a_newer_server", status), expected);
  });
}

/** The contract's codes no `/v2` call gives. */
const UNUSED = new Set(["version_not_pinned", "series_left_out"]);

test("every code in contract/client-codes.json builds an error of its class and flag", async () => {
  const { codes } = await contractJson<{
    codes: { code: string; class: string; retryable: boolean | "by_status" }[];
  }>("client-codes.json");
  assert.ok(codes.length > 0);
  for (const { code, class: name, retryable } of codes) {
    if (UNUSED.has(code)) continue;
    if (name === "by_status" || name === "FormatError" || name === "BundleError") continue;
    const error = clientError(code as Exclude<RaisedClientCode, "refusal_without_code">, {});
    assert.ok(error instanceof DfoError, code);
    assert.equal(error.name, name, code);
    assert.equal(error.code, code, code);
    assert.equal(error.retryable, retryable, code);
  }
});

test("the client's warning codes are exactly contract/warning-codes.json's, each of its class", async () => {
  const listed = await contractJson<{ codes: { code: string; class: string }[] }>(
    "warning-codes.json",
  );
  const codes = listed.codes.filter(({ code }) => !UNUSED.has(code));
  assert.deepEqual(
    { ...CLIENT_WARNING_CODES },
    Object.fromEntries(codes.map(({ code, class: name }) => [code, name])),
  );
  for (const { code, class: name } of codes) {
    const warning = clientWarning(code as ClientWarningCode, "message");
    assert.equal(warning.name, name, code);
    assert.equal(warning.code, code, code);
  }
});

test("a refusal with no code takes the class and retryable flag its status maps to", () => {
  for (const [status, expected, retryable] of [
    [400, InvalidRequestError, false],
    [408, DfoTimeoutError, true],
    [410, NotFoundError, false],
    [501, ServerError, false],
    [503, ServerError, true],
  ] as const) {
    const error = clientError("refusal_without_code", { status });
    assert.ok(error instanceof expected, String(status));
    assert.equal(error.code, "refusal_without_code");
    assert.equal(error.status, status);
    assert.equal(error.retryable, retryable, String(status));
  }
});

test("isDfoError holds across copies of the package and rejects look-alikes", () => {
  const error = new NotFoundError({ code: serverCode("snapshot_not_found"), status: 404 });
  assert.ok(isDfoError(error));
  assert.equal(error.name, "NotFoundError");
  // A second copy of the package brands its errors with the same registered symbol.
  const fromOtherCopy = Object.assign(new Error("x"), { [Symbol.for("dfo.error")]: true });
  assert.ok(isDfoError(fromOtherCopy));
  assert.ok(!isDfoError(Object.assign(new Error("x"), { code: "snapshot_not_found" })));
  assert.ok(!isDfoError(null));
});

test("a transport failure keeps the platform's error as the cause", () => {
  const cause = new TypeError("fetch failed");
  const error = new DfoError({ code: "network_error", cause });
  assert.equal(error.cause, cause);
  assert.equal(error.message, "network_error [network_error]");
});

test("an error the client raises takes a code from ClientErrorCode", () => {
  // @ts-expect-error -- a server's code reaches an error only through serverCode.
  const error = new ServerError({ code: "not_a_client_code" });
  assert.equal(error.code, "not_a_client_code");
});

test("warnOnce forgets what it has seen once it holds 1,024 keys", () => {
  const shown: string[] = [];
  const once = (key: string): void => {
    warnOnce(key, clientWarning("ref_digest_changed", key), (warning) => {
      shown.push(warning.message);
    });
  };
  once("cap:first");
  once("cap:first");
  assert.deepEqual(shown, ["cap:first [ref_digest_changed]"]);
  for (let index = 0; index < 1024; index += 1) once(`cap:${index}`);
  once("cap:first");
  assert.equal(shown.length, 1026);
  assert.equal(shown.at(-1), "cap:first [ref_digest_changed]");
});

test("the public entry points that take caller input throw only DfoError", async () => {
  const client = clientOver(transport());
  const notJson = new RawResponse(200, new Headers(), new TextEncoder().encode("<html>"));
  // Each row calls one entry point with input it refuses, and the code the refusal carries.
  const rows: [string, () => unknown, string][] = [
    ["DatasetRef.fromJSON", () => DatasetRef.fromJSON("{"), "format_invalid"],
    ["Answer.fromJSON", () => Answer.fromJSON("{", client), "format_invalid"],
    ["RawResponse.json", () => notJson.json(), "unexpected_response"],
    ["new Client", () => new Client({ timeout: -1 }), "invalid_argument"],
    ["client.fetch", () => client.fetch({ spec_id: "spec_1" } as never), "invalid_argument"],
  ];
  for (const [name, call, code] of rows) {
    await assert.rejects(
      async () => {
        await call();
      },
      (error: unknown) => {
        assert.ok(error instanceof DfoError, name);
        assert.equal(error.code, code, name);
        return true;
      },
    );
  }
});

test("a FormatError carries its reason as its code", async () => {
  assert.throws(() => DatasetRef.fromJSON("{"), {
    name: "FormatError",
    code: "format_invalid",
    reason: "format_invalid",
    message: "/: not JSON [format_invalid]",
  });
  const { codes } = await contractJson<{ codes: { code: string; class: string }[] }>(
    "client-codes.json",
  );
  const reasons = codes.filter(({ class: name }) => name === "FormatError").map(({ code }) => code);
  for (const reason of reasons) {
    const error = new FormatError(reason as FormatErrorReason, "/x", "bad");
    assert.equal(error.code, reason);
    assert.equal(error.retryable, false);
  }
});
