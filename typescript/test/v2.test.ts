/** The `/v2` data path: the version request, the job, the rows URL, and the Dataset made from a
 *  version's facts and canonical Parquet, as the Python client's tests/_async/datasets/test_v2.py
 *  checks them. */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import { describe, test } from "node:test";

import { parquetWriteBuffer } from "hyparquet-writer";

import { clientOver } from "../src/client.ts";
import { PARQUET_COMPRESSORS, ZSTD_PAGE_MAX_BYTES } from "../src/datasets/parquet.ts";
import { envFrom } from "../src/config/env.ts";
import {
  DfoError,
  DfoTimeoutError,
  errorClassFor,
  InvalidRequestError,
  NotFoundError,
  PermissionDeniedError,
  RateLimitError,
  ServerError,
  VersionUnavailableError,
} from "../src/core/errors.ts";
import { DatasetRef, FormatError, isVersionMember } from "../src/core/ref.ts";
import type { Spec } from "../src/core/ref.ts";
import { DataWarning } from "../src/core/warnings.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import { Cards } from "../src/datasets/cards.ts";
import { Dataset, Provenance } from "../src/datasets/dataset.ts";
import type { EditOptions } from "../src/datasets/edits.ts";
import { fetchDataset } from "../src/datasets/resolve.ts";
import { StoredVersions } from "../src/datasets/stored-versions.ts";
import { factsManifest, fetchVersion } from "../src/datasets/v2.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import { contractJson, json, mockFetch, recordedJson, recordingSleep } from "./support.ts";
import type { Seen } from "./support.ts";
import { offContract } from "./served.ts";
import { NEVER_RETRIED, problemBody, v2Problem } from "./v2-bodies.ts";

const ORIGIN = "https://api.example.org";
const BASE = `${ORIGIN}/api/v1`;
const V2 = `${ORIGIN}/v2`;
const SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted";
const DATASET = "spec_0c41acf54a7c0d2e74ef665e261f5cfa";
const OLD_ID = "spec_774d6c001a6250aa67ca676ab067895e";
const VERSION = "cv_e41f0eed4c2657bedc73118f49f188cd";
const JOB = "job_01JF8Z6Q3R4S5T6V7W8X9Y0ZAB";
const VERSIONS = `${V2}/datasets/${DATASET}/versions`;
const VERSION_URL = `${VERSIONS}/${VERSION}`;
const ROWS = `${VERSION_URL}/data?format=parquet`;

/** The posted spec of search-1.json, whose sentence both paths give the member. */
const POSTED = (await recordedJson<{ parts: { spec: Spec }[] }>("search-1.json")).parts[0]!.spec;
const SENTENCE = String(POSTED.resolved?.["rendered_sentence"]);

/** A canonical frame of four rows: one column per axis, node ids, no label. */
const FILE = new Uint8Array(
  parquetWriteBuffer({
    columnData: [
      { name: "time_period", data: ["2020", "2021", "2022", "2023"] },
      { name: "financingProvider", data: Array<string>(4).fill("country/DEU") },
      { name: "financingRecipient", data: Array<string>(4).fill("country/NGA") },
      { name: "value", data: [12.5, 14.0, 9.25, 11.0] },
      { name: "unit", data: Array<string>(4).fill("USDollar") },
      {
        name: "provenance",
        data: Array<string>(4).fill("provenance/OECDCreditorReportingSystem"),
      },
      {
        name: "stat_var",
        data: Array<string>(4).fill("dcid:Amount_FinancialFlow_Gross_Disbursement"),
      },
    ],
  }),
);
/** The rows of `FILE` as the `parquet` file states them: names beside the codes, and `stat_var`
 *  without its `dcid:` prefix. */
const NAMED = new Uint8Array(
  parquetWriteBuffer({
    columnData: Object.entries({
      time_period: ["2020", "2021", "2022", "2023"],
      financingProvider: Array<string>(4).fill("country/DEU"),
      financingRecipient: Array<string>(4).fill("country/NGA"),
      value: [12.5, 14.0, 9.25, 11.0],
      unit: Array<string>(4).fill("USDollar"),
      stat_var: Array<string>(4).fill("Amount_FinancialFlow_Gross_Disbursement"),
      financingProvider_label: Array<string>(4).fill("Germany"),
      financingRecipient_label: Array<string>(4).fill("Nigeria"),
      unit_label: Array<string>(4).fill("US dollars"),
    }).map(([name, data]) => ({ name, data })),
  }),
);
const sha256 = (data: Uint8Array): string => createHash("sha256").update(data).digest("hex");

/** The facts of `VERSION`, as a build and a stored read answer them. Their warning is at
 *  `severity`, and only one above `info` is issued. */
function facts({
  data = FILE,
  dataset = DATASET,
  severity = "info",
}: { data?: Uint8Array; dataset?: string; severity?: string } = {}): Record<string, unknown> {
  const parquet: Record<string, unknown> = {
    href: `/v2/datasets/${dataset}/versions/${VERSION}/data?format=parquet`,
    bytes: data.byteLength,
    sha256: sha256(data),
    state: "stored",
  };
  return {
    id: VERSION,
    dataset: { id: dataset, href: `/v2/datasets/${dataset}` },
    built_at: "2026-12-12T11:30:00Z",
    release: "a".repeat(64),
    sentence: SENTENCE,
    rows_sha256: "0".repeat(64),
    coverage: { places: 1, from: 2020, to: 2023, series: 1, rows: 4 },
    series: [],
    series_total: 1,
    citation: [
      {
        source: "OECD Creditor Reporting System (CRS)",
        level: "processed",
        licence: "OECD Terms and Conditions",
        url: "https://data-explorer.oecd.org/",
      },
    ],
    warnings: [
      {
        code: "coverage_below_scope",
        severity,
        detail: "The served coverage falls short of the requested scope.",
        dataset: { id: DATASET, href: `/v2/datasets/${DATASET}` },
      },
    ],
    files: { parquet },
    cite_as: `https://developmentfinance.org/v/${VERSION}`,
    retention: "temporary",
    expires_at: "2027-01-11T11:30:00Z",
  };
}

const job = (status: string, members: Record<string, unknown> = {}) => ({
  id: JOB,
  kind: "build",
  dataset: { id: DATASET, href: `/v2/datasets/${DATASET}` },
  status,
  done: status === "succeeded" || status === "failed",
  progress: { rows_written: 0, rows_estimated: null },
  created_at: "2026-12-12T11:29:00Z",
  ...members,
});

const problemOf =
  (
    status: number,
    code: string,
    action: string,
    headers: Record<string, string> = {},
    extra = {},
  ) =>
  () =>
    v2Problem(code, { status, action, ...extra }, headers);

/** A finished build's result: the version, its facts and its files. */
const jobResult = (version = VERSION) => ({
  kind: "version",
  version,
  href: `${VERSIONS}/${version}`,
  files: { parquet: { href: `${VERSIONS}/${version}/data?format=parquet`, state: "pending" } },
});

const moved = (location: string, status: number) => () =>
  new Response(null, { status, headers: { location } });
const signedRedirect = moved(SIGNED, 302);
const file =
  (data: Uint8Array = FILE) =>
  () =>
    new Response(data.slice(), {
      status: 200,
      headers: { "content-type": "application/vnd.apache.parquet" },
    });

function transportOf(
  fetch: typeof globalThis.fetch,
  options: Partial<TransportOptions> = {},
  warnings: DfoWarning[] = [],
): Transport {
  return new Transport({
    baseUrl: BASE,
    apiKey: "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe",
    env: envFrom({}),
    readCredentialsFile: () => null,
    dataApi: "v2",
    sleep: () => Promise.resolve(),
    onWarning: (warning) => warnings.push(warning),
    fetch,
    ...options,
  });
}

const calls = (seen: Seen[]): string[] => seen.map(({ method, url }) => `${method} ${url}`);

async function rejection(promise: Promise<unknown>): Promise<DfoError> {
  try {
    await promise;
  } catch (error) {
    assert.ok(error instanceof DfoError, String(error));
    return error;
  }
  return assert.fail("the call resolved");
}

/** `data` is `VERSION` of `DATASET`, read from `FILE` and the facts. */
async function assertVersion(data: Dataset, { pinned = false }: { pinned?: boolean | null } = {}) {
  const [member] = data.members;
  assert.ok(member !== undefined && "spec" in member);
  assert.deepEqual([member.spec.spec_id, member.contentVersion], [DATASET, VERSION]);
  assert.equal(member.digest, `sha256:${sha256(FILE)}`);
  assert.deepEqual(member.rendering, { format: "parquet", bundle: false, layout: "frame" });
  assert.equal(member.pinned, pinned);
  assert.deepEqual(member.heldUntil, pinned === false ? new Date("2027-01-11T00:00:00Z") : null);
  assert.equal(data.sentence, SENTENCE);
  assert.equal(data.layout, "frame");
  assert.deepEqual(
    data.citation.sources.map((source) => source.label),
    ["OECD Creditor Reporting System (CRS)"],
  );
  assert.deepEqual(
    data.warnings.map(({ code, severity, spec_id }) => [code, severity, spec_id]),
    [["coverage_below_scope", "info", DATASET]],
  );
  assert.equal(data.complete, true);
  assert.equal((await data.toRows()).length, 4);
}

test("a facts warning names only the dataset it is about", () => {
  const body = facts();
  const [named] = body["warnings"] as { dataset: Record<string, unknown> }[];
  const { dataset, ...unnamed } = named!;
  const warnings = [named, unnamed, { ...unnamed, dataset: { ...dataset, id: 7 } }];
  const read = factsManifest({ ...body, warnings })["warnings"] as { spec_id?: unknown }[];
  assert.deepEqual(
    read.map((each) => each.spec_id),
    [DATASET, undefined, undefined],
  );
});

/** The members as a saved file keeps them: the retention value is not saved. */
const unkept = (members: Dataset["members"]) =>
  members.map((member) =>
    Object.fromEntries(Object.entries(member).filter(([key]) => key !== "retention")),
  );

describe("a /v2 fetch", () => {
  for (const asSpec of [false, true]) {
    test(`a default client fetches a dataset through /v2 (Spec: ${asSpec})`, async () => {
      const { fetch, seen } = mockFetch(json(facts()), signedRedirect, file(), json(facts()));
      const client = clientOver(transportOf(fetch, { baseUrl: ORIGIN, dataApi: undefined }));
      const data = await (asSpec
        ? client.fetch({ ...POSTED, spec_id: DATASET })
        : client.fetch(DATASET));
      assert.equal(await client.fileUrl(data.members[0]!), ROWS);
      assert.deepEqual(calls(seen), [
        `POST ${VERSIONS}`,
        `GET ${ROWS}`,
        `GET ${SIGNED}`,
        `GET ${VERSION_URL}`,
      ]);
      await assertVersion(data);
    });
  }

  for (const status of [200, 201]) {
    test(`follows ${status} facts to the canonical Parquet`, async () => {
      const { fetch, seen } = mockFetch(json(facts(), status), signedRedirect, file());
      const data = await fetchVersion(transportOf(fetch), DATASET);
      assert.deepEqual(calls(seen), [`POST ${VERSIONS}`, `GET ${ROWS}`, `GET ${SIGNED}`]);
      const [post, , signed] = seen;
      assert.equal(post!.body, "{}");
      assert.equal(post!.headers.get("content-type"), "application/json");
      assert.equal(post!.headers.get("prefer"), "wait=60");
      assert.equal(signed!.headers.get("authorization"), null);
      assert.equal(signed!.headers.get("x-dfo-client"), null);
      await assertVersion(data);
    });
  }

  test("follows a job to its version without a second version request", async () => {
    const { fetch, seen } = mockFetch(
      json(job("running"), 202, { location: `/v2/jobs/${JOB}` }),
      json(job("running"), 200, { "preference-applied": "wait=60" }),
      json(job("succeeded", { result: jobResult() }), 200, {
        "preference-applied": "wait=60",
      }),
      json(facts()),
      signedRedirect,
      file(),
    );
    const data = await fetchVersion(transportOf(fetch), DATASET);
    assert.deepEqual(calls(seen), [
      `POST ${VERSIONS}`,
      `GET ${V2}/jobs/${JOB}`,
      `GET ${V2}/jobs/${JOB}`,
      `GET ${VERSION_URL}`,
      `GET ${ROWS}`,
      `GET ${SIGNED}`,
    ]);
    assert.deepEqual(
      seen.slice(1, 3).map((request) => request.headers.get("prefer")),
      ["wait=60", "wait=60"],
    );
    await assertVersion(data);
  });

  for (const [name, retention, expiresAt, pinned, heldUntil] of [
    ["temporary", "temporary", "2027-01-11T11:30:00Z", false, new Date("2027-01-11T00:00:00Z")],
    ["kept", "kept", undefined, false, null],
    ["permanent", "permanent", undefined, true, null],
    ["an unknown value", "held_for_review", "2027-01-11T11:30:00Z", false, null],
  ] as const) {
    test(`reads ${name} retention as pinned ${pinned}`, async () => {
      const rest = { ...facts(), expires_at: undefined };
      const body = {
        ...rest,
        retention,
        ...(expiresAt === undefined ? {} : { expires_at: expiresAt }),
      };
      const reply =
        retention === "held_for_review"
          ? () => offContract("a retention value the client does not know", json(body)())
          : json(body);
      const { fetch } = mockFetch(reply, signedRedirect, file());
      const data = await fetchVersion(transportOf(fetch), DATASET);
      const [member] = data.members;
      assert.ok(member !== undefined && "spec" in member);
      assert.deepEqual(
        ["retention" in member ? member.retention : undefined, member.pinned, member.heldUntil],
        [retention, pinned, heldUntil],
      );
    });
  }

  for (const [name, members, outcome] of [
    ["is not done", { status: "cancelling", done: false }, "polls"],
    [
      "is done with a problem",
      {
        status: "cancelled",
        done: true,
        problem: problemBody("build_cancelled", { status: 503, action: "retry" }),
      },
      "build_cancelled",
    ],
    ["is done with no problem", { status: "cancelled", done: true }, "contract_violation"],
    ["has no done", { status: "cancelled", done: null }, "contract_violation"],
  ] as const) {
    test(`reads a job in an unknown status that ${name} by done`, async () => {
      const finished = job("succeeded", { result: jobResult() });
      const { fetch, seen } = mockFetch(
        json(job("running"), 202),
        members.done === null
          ? () => offContract("a job whose done is null", json(job("running", members), 200)())
          : json(job("running", members), 200),
        json(finished, 200),
        json(facts()),
        signedRedirect,
        file(),
      );
      if (outcome === "polls") {
        await fetchVersion(transportOf(fetch), DATASET);
        assert.equal(seen.length, 6);
        return;
      }
      const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
      assert.equal(error.code, outcome);
      assert.equal(seen.length, 2);
    });
  }

  test("reads the result of a final job in an unknown status", async () => {
    const { fetch, seen } = mockFetch(
      json(job("running"), 202),
      json(
        job("running", {
          status: "cancelled",
          done: true,
          result: jobResult(),
        }),
        200,
      ),
      json(facts()),
      signedRedirect,
      file(),
    );
    await fetchVersion(transportOf(fetch), DATASET);
    assert.equal(seen.length, 5);
  });

  test("caps a poll delay at the time the call has left", async () => {
    const { sleep, waits } = recordingSleep();
    const { fetch } = mockFetch(
      json(job("running"), 202, { location: `/v2/jobs/${JOB}` }),
      json(job("running"), 200),
      json(job("succeeded", { result: jobResult() }), 200),
      json(facts()),
      signedRedirect,
      file(),
    );
    await fetchVersion(transportOf(fetch, { sleep, now: () => 0 }), DATASET, { timeout: 200 });
    assert.deepEqual(waits, [200]);
  });

  test("raises a failed job's problem and asks nothing more", async () => {
    const failure = problemBody("job_stopped", { status: 422, action: "stop" });
    const { fetch, seen } = mockFetch(
      json(job("running"), 202),
      json(job("failed", { problem: failure })),
    );
    const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
    assert.ok(error instanceof PermissionDeniedError);
    assert.deepEqual([error.code, error.status, error.retryable], ["job_stopped", 422, false]);
    assert.equal(seen.length, 2);
  });

  const mapped: [number, string, string, typeof DfoError][] = [
    [422, "too_many_rows", "fix", InvalidRequestError],
    [404, "dataset_unknown", "fix", NotFoundError],
    [403, "forbidden", "stop", PermissionDeniedError],
    [410, "version_withdrawn", "stop", VersionUnavailableError],
    [410, "dataset_not_carried_over", "stop", NotFoundError],
    [422, "population_empty", "stop", InvalidRequestError],
  ];
  for (const [status, code, action, ErrorClass] of mapped) {
    test(`maps ${status} ${code} by its action ${action} and does not retry it`, async () => {
      const { fetch, seen } = mockFetch(problemOf(status, code, action));
      const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
      assert.ok(error instanceof ErrorClass, error.constructor.name);
      assert.deepEqual([error.code, error.status, error.retryable], [code, status, false]);
      assert.equal(seen.length, 1);
    });
  }

  const retried: [number, string, typeof DfoError][] = [
    [503, "capacity_exhausted", ServerError],
    [429, "rate_limited", RateLimitError],
    [504, "deadline_exceeded", DfoTimeoutError],
  ];
  for (const [status, code, ErrorClass] of retried) {
    test(`waits a retry problem's Retry-After, then raises ${code}`, async () => {
      const { sleep, waits } = recordingSleep();
      const refused = problemOf(status, code, "retry", { "retry-after": "4" }, { retry_after: 4 });
      const { fetch, seen } = mockFetch(refused, refused, refused);
      const error = await rejection(
        fetchVersion(transportOf(fetch, { sleep, maxRetries: 2 }), DATASET),
      );
      assert.ok(error instanceof ErrorClass, error.constructor.name);
      assert.deepEqual([error.code, error.retryable], [code, true]);
      assert.deepEqual(waits, [4000, 4000]);
      assert.equal(seen.length, 3);
    });
  }

  for (const code of NEVER_RETRIED) {
    const failed = json(job("failed", { problem: problemBody(code) }));
    // No job read lists the code among its refusals.
    const refused = () =>
      offContract(
        "a code the operation does not list",
        v2Problem(code, {}, { "retry-after": "1" }),
      );
    for (const [name, answer] of [
      ["a refused job read", refused],
      ["a failed job", failed],
    ] as const) {
      test(`raises ${name} whose code ${code} forbids a retry at once`, async () => {
        const { fetch, seen } = mockFetch(json(job("running"), 202), answer, answer, answer);
        const error = await rejection(fetchVersion(transportOf(fetch, { maxRetries: 2 }), DATASET));
        assert.deepEqual([error.code, error.retryable], [code, false]);
        assert.deepEqual(calls(seen), [`POST ${VERSIONS}`, `GET ${V2}/jobs/${JOB}`]);
      });
    }
  }

  test("some code is never retried", () => {
    assert.ok(NEVER_RETRIED.includes("allowance_exhausted"));
  });
  for (const code of NEVER_RETRIED) {
    test(`raises a retry problem whose code forbids a retry at once (${code})`, async () => {
      const { sleep, waits } = recordingSleep();
      const refused = () => v2Problem(code, {}, { "retry-after": "1" });
      const { fetch, seen } = mockFetch(refused, refused, refused);
      const error = await rejection(
        fetchVersion(transportOf(fetch, { sleep, maxRetries: 2 }), DATASET),
      );
      assert.equal(error.problem?.["action"], "retry");
      assert.equal(error.constructor, errorClassFor(code, error.status ?? 0));
      assert.deepEqual([error.code, error.retryable], [code, false]);
      assert.deepEqual(waits, []);
      assert.equal(seen.length, 1);
    });
  }

  test("asks for a pending file again after its Retry-After", async () => {
    const { sleep, waits } = recordingSleep();
    const { fetch, seen } = mockFetch(
      json(facts()),
      problemOf(
        503,
        "service_unavailable",
        "retry",
        { "retry-after": "20" },
        { cause: "file_pending", retry_after: 20 },
      ),
      signedRedirect,
      file(),
    );
    const data = await fetchVersion(transportOf(fetch, { sleep }), DATASET);
    assert.deepEqual(calls(seen).slice(1, 3), [`GET ${ROWS}`, `GET ${ROWS}`]);
    assert.deepEqual(waits, [20_000]);
    await assertVersion(data);
  });

  test("follows a permanent redirect with the same method and body", async () => {
    const { fetch, seen } = mockFetch(
      moved(`/v2/datasets/${DATASET}/versions`, 308),
      json(facts()),
      signedRedirect,
      file(),
    );
    const data = await fetchVersion(transportOf(fetch), OLD_ID);
    assert.deepEqual(calls(seen).slice(0, 2), [
      `POST ${V2}/datasets/${OLD_ID}/versions`,
      `POST ${VERSIONS}`,
    ]);
    assert.deepEqual(
      seen.slice(0, 2).map((request) => [request.body, request.headers.get("prefer")]),
      [
        ["{}", "wait=60"],
        ["{}", "wait=60"],
      ],
    );
    assert.equal(data.members[0]!.spec.spec_id, DATASET);
  });

  for (const location of [
    "https://elsewhere.example/object",
    "/api/v1/files/legacy",
    "/%61pi/v1/files/legacy",
  ]) {
    test(`a rows 302 to ${location} is refused before downloading`, async () => {
      const { fetch, seen } = mockFetch(json(facts()), moved(location, 302), file());
      const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
      assert.equal(error.code, "contract_violation");
      assert.deepEqual(calls(seen), [`POST ${VERSIONS}`, `GET ${ROWS}`]);
    });
  }

  /** `body` listing a stored `frame` file beside its `parquet` file. */
  const withFrame = (body: Record<string, unknown>, parquet = {}) => {
    const { parquet: stored } = facts()["files"] as { parquet: { href: string } };
    const frame = { ...stored, href: stored.href.replace("=parquet", "=frame") };
    const files = { ...(body["files"] as object), ...parquet, frame };
    return () =>
      offContract("the pinned contract lists no `frame` file", json({ ...body, files })());
  };

  test("reads the names the parquet file states", async () => {
    const { fetch, seen } = mockFetch(
      withFrame(facts({ data: NAMED })),
      signedRedirect,
      file(NAMED),
    );
    const data = await fetchVersion(transportOf(fetch), DATASET);
    assert.equal(calls(seen)[1], `GET ${ROWS}`);
    assert.deepEqual(data.columns.slice(0, 5), [
      "time_period",
      "financingProvider_label",
      "financingRecipient_label",
      "value",
      "unit_label",
    ]);
    assert.equal((await data.toRows())[0]!["financingProvider_label"], "Germany");
  });

  test("reads the frame of a version with no parquet written", async () => {
    const pending = { href: `/v2/datasets/${DATASET}/versions/${VERSION}/data`, state: "pending" };
    const { fetch, seen } = mockFetch(
      withFrame(facts(), { parquet: pending }),
      signedRedirect,
      file(),
    );
    const data = await fetchVersion(transportOf(fetch), DATASET);
    assert.equal(calls(seen)[1], `GET ${ROWS.replace("=parquet", "=frame")}`);
    await assertVersion(data);
  });

  test("a v1 card of a v2 dataset names variables as its frame does", async () => {
    const { fetch, seen } = mockFetch(
      json(facts({ data: NAMED })),
      signedRedirect,
      file(NAMED),
      json({ code: "intent_invalid", detail: "No." }, 400),
    );
    const transport = transportOf(fetch, { componentApi: "v1" });
    const data = await fetchVersion(transport, DATASET);
    await rejection(new Cards(transport).line(data));
    const { intent } = JSON.parse(String(seen.at(-1)!.body)) as { intent: { select: unknown } };
    assert.deepEqual(intent.select, { stat_var: "dcid:Amount_FinancialFlow_Gross_Disbursement" });
  });

  test("a v2 mount under /api serves v2 calls", async () => {
    const mounted = (text: string) => text.replaceAll("/v2/", "/api/v2/");
    const body = JSON.parse(mounted(JSON.stringify(facts()))) as Record<string, unknown>;
    const { fetch, seen } = mockFetch(json(body), signedRedirect, file());
    const transport = transportOf(fetch, {
      baseUrl: new URL("/api/v2", BASE).href,
      dataApi: undefined,
    });
    const data = await fetchVersion(transport, DATASET);
    assert.deepEqual(calls(seen).slice(0, 2), [
      mounted(`POST ${VERSIONS}`),
      mounted(`GET ${ROWS}`),
    ]);
    await assertVersion(data);
  });

  test("refuses a file that misses its digest", async () => {
    const { fetch } = mockFetch(json(facts()), signedRedirect, file(new Uint8Array([1, 2, 3])));
    const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
    assert.ok(error instanceof ServerError);
    assert.equal(error.code, "digest_mismatch");
  });

  for (const broken of [{ files: {} }, { id: "version-1" }, { dataset: "dataset-1" }]) {
    test(`refuses facts with ${JSON.stringify(broken)}`, async () => {
      const reply = () =>
        offContract("facts the client refuses as malformed", json({ ...facts(), ...broken })());
      const { fetch } = mockFetch(
        "files" in broken ? json({ ...facts(), ...broken }) : reply,
        signedRedirect,
        file(),
      );
      const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
      assert.equal(error.code, "contract_violation");
    });
  }

  test("raises the facts' first warning under strict before the download", async () => {
    const { fetch, seen } = mockFetch(json(facts({ severity: "warn" })));
    await assert.rejects(
      fetchVersion(transportOf(fetch), DATASET, { strict: true }),
      (error: unknown) => error instanceof DataWarning && error.code === "coverage_below_scope",
    );
    assert.equal(seen.length, 1);
  });

  test("puts every v2 path under a v2 base URL", async () => {
    const base = `${ORIGIN}/w/T01-run/v2`;
    const body = facts();
    (body["files"] as { parquet: { href: string } }).parquet.href =
      `/w/T01-run/v2/datasets/${DATASET}/versions/${VERSION}/data?format=parquet`;
    const { fetch, seen } = mockFetch(json(body), signedRedirect, file());
    await fetchVersion(transportOf(fetch, { v2BaseUrl: `${base}/` }), DATASET);
    assert.deepEqual(calls(seen).slice(0, 2), [
      `POST ${base}/datasets/${DATASET}/versions`,
      `GET ${base}/datasets/${DATASET}/versions/${VERSION}/data?format=parquet`,
    ]);
  });
});

describe("the data path option", () => {
  const rows: [Partial<TransportOptions>, Record<string, string>, string | null][] = [
    [{}, {}, null],
    [{ dataApi: "v1" }, { DFO_DATA_API: "v2" }, null],
    [{}, { DFO_DATA_API: "v2" }, V2],
    [{ dataApi: "v2" }, { DFO_V2_BASE_URL: `${ORIGIN}/w/x/v2/` }, `${ORIGIN}/w/x/v2`],
  ];
  for (const [options, env, expected] of rows) {
    test(`resolves ${JSON.stringify(options)} with ${JSON.stringify(env)}`, () => {
      const transport = new Transport({
        baseUrl: BASE,
        apiKey: false,
        env: envFrom(env),
        ...options,
      });
      assert.equal(transport.v2BaseUrl?.href ?? null, expected);
      assert.equal(transport.withOptions({ maxRetries: 0 }).v2BaseUrl?.href ?? null, expected);
    });
  }

  const refused: [Partial<TransportOptions>, string][] = [
    [{ dataApi: "v3" as "v2" }, "invalid_argument"],
    [{ dataApi: "v2", v2BaseUrl: "https://elsewhere.example/v2" }, "base_url_invalid"],
  ];
  for (const [options, code] of refused) {
    test(`refuses ${JSON.stringify(options)}`, () => {
      assert.throws(
        () => new Transport({ baseUrl: BASE, apiKey: false, env: envFrom({}), ...options }),
        (error: unknown) => error instanceof InvalidRequestError && error.code === code,
      );
    });
  }
});

test("a Zstandard page expands no further than the length it declares", () => {
  // 64 run-length blocks of 128 KiB: 8 MiB from 262 bytes.
  const block = 128 * 1024;
  const blocks = Array.from({ length: 64 }, (_, index) => {
    const header = (block << 3) | (1 << 1) | (index === 63 ? 1 : 0);
    return [header & 255, (header >> 8) & 255, header >> 16, 7];
  });
  const bytes = Uint8Array.from([0x28, 0xb5, 0x2f, 0xfd, 0, 0x38, ...blocks.flat()]);
  const decode = PARQUET_COMPRESSORS.ZSTD!;
  const page = decode(bytes, 64 * block);
  assert.equal(page.length, 64 * block);
  assert.ok(page.every((byte) => byte === 7));
  assert.throws(() => decode(bytes, 2 * block), /more than the 262144 bytes/);
  assert.throws(() => decode(bytes, ZSTD_PAGE_MAX_BYTES + 1), /past 268435456/);
});

describe("client.fetch of a dataset id", () => {
  test("reads Zstandard pages from the API's canonical Parquet writer", async () => {
    const data = new Uint8Array(
      await readFile(new URL("data/v2-dataset-zstd.parquet", import.meta.url)),
    );
    assert.equal(sha256(data), "01a4355d9d4eafebb9aaff4ca718a0dcb7d60a0284fd15170a629acd6f453bfa");
    const version = facts({ data });
    version["coverage"] = { places: 3, from: 2018, to: 2023, series: 3, rows: 18 };
    const { fetch } = mockFetch(json(version), signedRedirect, file(data));
    const result = await clientOver(transportOf(fetch)).fetch(DATASET);
    const rows = await result.toRows();
    assert.equal(rows.length, 18);
    assert.ok(
      rows.some(
        (row) =>
          row["financingRecipient"] === "country/GHA" &&
          row["time_period"] === "2018" &&
          row["value"] === 109300000,
      ),
    );
  });

  test("goes through /v2 on a v2 client", async () => {
    const { fetch, seen } = mockFetch(json(facts()), signedRedirect, file());
    const data = await clientOver(transportOf(fetch)).fetch(DATASET);
    assert.equal(calls(seen)[0], `POST ${VERSIONS}`);
    await assertVersion(data);
  });

  test("is refused without a request on a v1 client", async () => {
    const { fetch, seen } = mockFetch();
    const error = await rejection(clientOver(transportOf(fetch, { dataApi: "v1" })).fetch(DATASET));
    assert.equal(error.code, "invalid_argument");
    assert.equal(seen.length, 0);
  });

  for (const options of [{ layout: "long" }, { latest: true }, { onProgress: () => undefined }]) {
    test(`refuses ${Object.keys(options)[0]} on a v2 client`, async () => {
      const { fetch, seen } = mockFetch();
      const error = await rejection(fetchDataset(transportOf(fetch), DATASET, options as never));
      assert.equal(error.code, "invalid_argument");
      assert.equal(seen.length, 0);
    });
  }
});

describe("an edit of a dataset", () => {
  const EDITED = "spec_8e410000000000000000000000000001";
  const FLOW = { measure: "amount", population_type: "FinancialFlow" };
  const dataset = (id: string) => ({
    id,
    kind: "base",
    latest_version: null,
    links: { versions: `/v2/datasets/${id}/versions` },
  });
  const stored = json(dataset(EDITED), 201);
  const bodyOf = (request: Seen | undefined): unknown => JSON.parse(String(request?.body));

  const forms: [string, EditOptions, Record<string, unknown>][] = [
    ["latest", { window: "latest" }, { set: { window: { kind: "latest" } } }],
    [
      "years",
      { window: [2015, 2020] },
      { set: { window: { kind: "range", from: 2015, to: 2020 } } },
    ],
    [
      "bound roles",
      { entities: { destination: ["country/NGA"], place: ["country/KEN"] } },
      {
        set: { roles: { recipient: ["country/NGA"], place: ["country/KEN"] } },
        clear: ["open_roles.recipient"],
      },
    ],
    ["a dropped place", { entities: { place: null } }, { clear: ["roles.place"] }],
    [
      "facets",
      { facets: { measurementMethod: null, provenance: "dataset/Aid" } },
      { set: { facets: { measurement_method: null, provenance: "dataset/Aid" } } },
    ],
    ["currency", { currency: "EUR" }, { set: { unit: { currency: "EUR", prices: "current" } } }],
    [
      "constant prices",
      { currency: "EUR", priceBasis: "constant", baseYear: 2022 },
      { set: { unit: { currency: "EUR", prices: "constant", base_year: 2022 } } },
    ],
    ["totals kept", { partyTotals: true }, { set: { party_totals: "kept" } }],
  ];
  for (const [name, options, edit] of forms) {
    test(`sends the /v2 form of ${name}`, async () => {
      const { fetch, seen } = mockFetch(stored);
      assert.equal(await clientOver(transportOf(fetch)).edit(DATASET, options), EDITED);
      assert.deepEqual(calls(seen), [`POST ${V2}/datasets`]);
      assert.deepEqual(bodyOf(seen[0]), { base: DATASET, ...edit });
    });
  }

  // A party a definition says nothing of keeps its group totals, which a sum would count twice,
  // so a dropped one is opened where the shape allows it.
  const drops: [string, Record<string, unknown>, EditOptions["entities"], unknown][] = [
    [
      "the other party open",
      { open_roles: ["provider"] },
      { destination: null },
      { set: { open_roles: ["provider", "recipient"] }, clear: ["roles.recipient"] },
    ],
    [
      "the other party bound",
      { open_roles: ["provider"] },
      { provider: ["country/FRA"], recipient: null },
      {
        set: { roles: { provider: ["country/FRA"] }, open_roles: ["recipient"] },
        clear: ["roles.recipient"],
      },
    ],
    [
      "one variable",
      { shape: { variable: "Aid_Total" } },
      { recipient: null },
      { clear: ["roles.recipient"] },
    ],
  ];
  for (const [name, definition, entities, edit] of drops) {
    test(`leaves a dropped party open: ${name}`, async () => {
      const read = {
        ...dataset(DATASET),
        definition: { identity_version: 2, shape: FLOW, ...definition },
      };
      const { fetch, seen } = mockFetch(json(read), stored);
      await clientOver(transportOf(fetch)).edit(DATASET, { entities: entities! });
      assert.deepEqual(calls(seen), [`GET ${V2}/datasets/${DATASET}`, `POST ${V2}/datasets`]);
      assert.deepEqual(bodyOf(seen[1]), { base: DATASET, ...(edit as object) });
    });
  }

  // The dataset's definition, the parties it has rows for, the call's roles, and the edit, or null
  // where the client refuses it.
  const totals: [string, object, string[], EditOptions["entities"], object | null][] = [
    [
      "an unstated party",
      { roles: { recipient: ["country/ETH"] } },
      ["provider", "recipient"],
      {},
      { set: { party_totals: "left_out", open_roles: ["provider"] } },
    ],
    [
      "a party it does not take",
      { roles: { provider: ["country/DEU"] } },
      ["provider"],
      {},
      { set: { party_totals: "left_out" } },
    ],
    [
      "an open party",
      { roles: { recipient: ["country/ETH"] }, open_roles: ["provider"] },
      ["provider", "recipient"],
      {},
      { set: { party_totals: "left_out" } },
    ],
    [
      "a dropped party",
      { roles: { recipient: ["country/ETH"] } },
      ["provider", "recipient"],
      { recipient: null },
      {
        set: { party_totals: "left_out", open_roles: ["provider", "recipient"] },
        clear: ["roles.recipient"],
      },
    ],
    [
      "one variable",
      { shape: { variable: "Aid_Total" }, roles: { recipient: ["country/ETH"] } },
      ["provider", "recipient"],
      {},
      null,
    ],
    [
      "one variable of a place",
      { shape: { variable: "Gdp" }, roles: { place: ["country/KEN"] } },
      ["place"],
      {},
      { set: { party_totals: "left_out" } },
    ],
  ];
  for (const [name, definition, takes, entities, edit] of totals) {
    test(`leaving totals out opens what a dataset says nothing of: ${name}`, async () => {
      const read = {
        ...dataset(DATASET),
        definition: { identity_version: 2, shape: FLOW, ...definition },
        as_input: {
          columns: takes.map((role) => ({ name: role, state: "unstated" })),
          kind: "points",
          spans: false,
          one_period: false,
          depth: 0,
        },
      };
      // A dataset of one variable has no options.
      const listed = "variable" in read.definition.shape ? [] : takes;
      const { fetch, seen } = mockFetch(
        ...Array<(request: Seen) => Response>(4).fill((request) => {
          if (request.method === "POST") return stored();
          const { pathname, searchParams } = new URL(request.url);
          if (!pathname.endsWith("/options")) return json(read)();
          return listed.includes(searchParams.get("axis") ?? "")
            ? json({ items: [], partial: false })()
            : v2Problem("request_invalid");
        }),
      );
      const call = clientOver(transportOf(fetch)).edit(DATASET, {
        entities: entities!,
        partyTotals: false,
      });
      const posted = () => seen.filter((request) => request.method === "POST").map(bodyOf);
      if (edit === null) {
        assert.equal((await rejection(call)).code, "invalid_argument");
        assert.deepEqual(posted(), []);
      } else {
        await call;
        assert.deepEqual(posted(), [{ base: DATASET, ...edit }]);
      }
    });
  }

  for (const options of [
    {},
    { entities: {}, facets: {} },
    { window: [2020, 2015] },
    { entities: { origin: ["country/FRA"], provider: ["country/DEU"] } },
    { entities: { origin: ["country/FRA"], provider: null } },
    { entities: { origin: "country/FRA" } },
    { priceBasis: "constant" },
    { partyTotals: "kept" },
    { layout: "frame" },
  ]) {
    test(`refuses ${JSON.stringify(options)} before any request`, async () => {
      const { fetch, seen } = mockFetch();
      const error = await rejection(
        clientOver(transportOf(fetch)).edit(DATASET, options as EditOptions),
      );
      assert.equal(error.code, "invalid_argument");
      assert.equal(seen.length, 0);
    });
  }

  test("needs a dataset id and the /v2 data path", async () => {
    const { fetch, seen } = mockFetch();
    const change: EditOptions = { window: "latest" };
    const unread = clientOver(transportOf(fetch)).edit("Aid to Kenya" as "spec_", change);
    const legacy = clientOver(transportOf(fetch, { dataApi: "v1" })).edit(DATASET, change);
    for (const call of [unread, legacy]) {
      assert.equal((await rejection(call)).code, "invalid_argument");
    }
    assert.equal(seen.length, 0);
  });

  test("a narrowed fetch reads the edited dataset", async () => {
    const { fetch, seen } = mockFetch(
      stored,
      json(facts({ dataset: EDITED })),
      signedRedirect,
      file(),
    );
    const data = await clientOver(transportOf(fetch)).fetch(DATASET, {
      window: "latest",
      currency: "EUR",
    });
    assert.deepEqual(calls(seen).slice(0, 2), [
      `POST ${V2}/datasets`,
      `POST ${V2}/datasets/${EDITED}/versions`,
    ]);
    assert.deepEqual(bodyOf(seen[0]), {
      base: DATASET,
      set: { window: { kind: "latest" }, unit: { currency: "EUR", prices: "current" } },
    });
    const [member] = data.members;
    assert.ok(member !== undefined && "spec" in member);
    assert.equal(member.spec.spec_id, EDITED);
  });

  test("a refused edit names its dataset and builds nothing", async () => {
    const { fetch, seen } = mockFetch(() => v2Problem("rate_coverage_gap"));
    const error = await rejection(
      clientOver(transportOf(fetch)).fetch(DATASET, { currency: "EUR" }),
    );
    assert.equal(error.code, "rate_coverage_gap");
    assert.ok(error instanceof InvalidRequestError);
    assert.ok(error.message.includes(DATASET));
    assert.equal(seen.length, 1);
  });
});

describe("one version through /api/v1 and /v2", () => {
  // The members differ where the facts carry less than a v1 manifest: the citation has no text,
  // and its sources no node ref and no licence page. A v2 member's spec has no definition.
  // `fetchedAt` is each download's own time.
  test("gives the same frame and public members", async () => {
    const manifest = await recordedJson("probe-mint-narrowed.json");
    (manifest["definition"] as Record<string, unknown>)["spec_id"] = POSTED.spec_id;
    manifest["content_version"] = VERSION;
    manifest["retention"] = { pinned: false, held_until: "2027-01-11" };
    manifest["warnings"] = [
      {
        code: "coverage_below_scope",
        severity: "warn",
        message: "The served coverage falls short of the requested scope.",
        spec_id: DATASET,
      },
    ];
    const citation = manifest["citation"] as { sources: Record<string, unknown>[] };
    citation.sources[0]!["url"] = "https://data-explorer.oecd.org/";
    const digest = `sha256:${sha256(FILE)}`;
    manifest["artifacts"] = [
      {
        artifact_digest: digest,
        rendering: { format: "parquet", bundle: false, layout: "frame" },
        url: `/api/datasets/${POSTED.spec_id}/${VERSION}/files/${digest}`,
      },
    ];
    const v1Warnings: DfoWarning[] = [];
    const v1 = mockFetch(json(manifest), signedRedirect, file());
    const one = await fetchDataset(transportOf(v1.fetch, { dataApi: "v1" }, v1Warnings), POSTED, {
      layout: "frame",
      partyTotals: true,
    });
    const v2Warnings: DfoWarning[] = [];
    const v2 = mockFetch(
      json(facts({ dataset: POSTED.spec_id, severity: "warn" })),
      signedRedirect,
      file(),
    );
    const two = await fetchVersion(transportOf(v2.fetch, {}, v2Warnings), POSTED.spec_id);

    assert.deepEqual(await two.toRows(), await one.toRows());
    assert.deepEqual(
      v2Warnings.map((warning) => warning.code),
      v1Warnings.map((warning) => warning.code),
    );
    const [v1Member] = one.members;
    const [v2Member] = two.members;
    assert.ok(v1Member !== undefined && "definition" in v1Member.spec);
    assert.ok(v2Member !== undefined && "definition" in v2Member.spec);
    for (const name of [
      "parts",
      "contentVersion",
      "sentence",
      "digest",
      "rendering",
      "pinned",
      "heldUntil",
    ] as const) {
      assert.deepEqual(v2Member[name], v1Member[name], name);
    }
    assert.equal(v2Member.spec.spec_id, v1Member.spec.spec_id);
    for (const name of [
      "sentence",
      "warnings",
      "departures",
      "requestedOperations",
      "assumptions",
      "complete",
      "missing",
      "heldUntil",
      "pinned",
      "question",
      "freshness",
      "layout",
      "layoutVersion",
      "leftOut",
      "statVarsSummed",
      "partyTotalsLeftOut",
    ] as const) {
      assert.deepEqual(two[name], one[name], name);
    }
    const [v1Source] = one.citation.sources;
    const [v2Source] = two.citation.sources;
    assert.deepEqual(
      [v2Source?.label, v2Source?.licence, v2Source?.url],
      [v1Source?.label, v1Source?.licence, v1Source?.url],
    );
    assert.notEqual(one.citation.text, "");
    assert.deepEqual(
      [two.citation.text, v2Source?.ref, v2Source?.licenceUrl, v2Member.spec.definition],
      ["", "", null, {}],
    );
  });
});

describe("an expired exact version", () => {
  const expired = problemOf(
    410,
    "version_expired",
    "fix",
    {},
    {
      next: [
        { method: "GET", href: `/v2/datasets/${DATASET}` },
        { method: "POST", href: `/v2/datasets/${DATASET}/versions`, body: { rebuild: VERSION } },
      ],
    },
  );
  const rebuild = `POST ${VERSIONS}`;

  test("an expired exact version rebuilds through next", async () => {
    const { fetch, seen } = mockFetch(expired, json(facts(), 201), signedRedirect, file());
    const data = await fetchVersion(transportOf(fetch), DATASET, { version: VERSION });
    assert.deepEqual(calls(seen), [`GET ${VERSION_URL}`, rebuild, `GET ${ROWS}`, `GET ${SIGNED}`]);
    assert.deepEqual(JSON.parse(seen[1]!.body as string), { rebuild: VERSION });
    assert.equal(seen[1]!.headers.get("prefer"), "wait=60");
    await assertVersion(data);
  });

  test("an expired file after the facts rebuilds through next and reads the rebuilt file", async () => {
    const { fetch, seen } = mockFetch(
      json(facts()),
      expired,
      json(facts(), 201),
      signedRedirect,
      file(),
    );
    const data = await fetchVersion(transportOf(fetch), DATASET, { version: VERSION });
    assert.deepEqual(calls(seen), [
      `GET ${VERSION_URL}`,
      `GET ${ROWS}`,
      rebuild,
      `GET ${ROWS}`,
      `GET ${SIGNED}`,
    ]);
    await assertVersion(data);
  });

  test("raises a rebuild's version_replaced and asks once", async () => {
    const { fetch, seen } = mockFetch(expired, problemOf(410, "version_replaced", "fix"));
    const error = await rejection(fetchVersion(transportOf(fetch), DATASET, { version: VERSION }));
    assert.ok(error instanceof VersionUnavailableError);
    assert.equal(error.code, "version_replaced");
    assert.deepEqual(calls(seen), [`GET ${VERSION_URL}`, rebuild]);
  });

  test("raises a rebuild that returns another version and downloads nothing", async () => {
    const other = `cv_${"5".repeat(32)}`;
    const { fetch, seen } = mockFetch(expired, json({ ...facts(), id: other }, 201));
    const error = await rejection(fetchVersion(transportOf(fetch), DATASET, { version: VERSION }));
    assert.ok(error instanceof VersionUnavailableError);
    assert.equal(error.code, "version_expired");
    assert.equal(error.newestVersion, other);
    assert.deepEqual(calls(seen), [`GET ${VERSION_URL}`, rebuild]);
  });

  const versions = `/v2/datasets/${DATASET}/versions`;
  const rebuilding = { rebuild: VERSION };
  for (const [name, next] of [
    [
      "another origin",
      { method: "POST", href: `https://elsewhere.example${versions}`, body: rebuilding },
    ],
    ["another cv_", { method: "POST", href: versions, body: { rebuild: `cv_${"6".repeat(32)}` } }],
    ["no rebuild", { method: "POST", href: versions, body: {} }],
    [
      "rebuild in the query",
      { method: "POST", href: `${versions}?rebuild=${VERSION}`, body: rebuilding },
    ],
    ["the rows path", { method: "POST", href: `${versions}/${VERSION}/data`, body: rebuilding }],
    ["a GET", { method: "GET", href: versions, body: rebuilding }],
  ] as const) {
    test(`raises the 410 when next names ${name}, asking nothing more`, async () => {
      const { fetch, seen } = mockFetch(
        next.method === "GET"
          ? () =>
              offContract(
                "a GET in next with the rebuild body, which only its method rules out",
                problemOf(410, "version_expired", "fix", {}, { next: [next] })(),
              )
          : problemOf(410, "version_expired", "fix", {}, { next: [next] }),
      );
      const error = await rejection(
        fetchVersion(transportOf(fetch), DATASET, { version: VERSION }),
      );
      assert.ok(error instanceof VersionUnavailableError);
      assert.equal(error.code, "version_expired");
      assert.equal(seen.length, 1);
    });
  }
});

describe("a ref of a /v2 version", () => {
  /** `VERSION` of `DATASET`, fetched through the version request. */
  async function v2Dataset(): Promise<Dataset> {
    const { fetch } = mockFetch(json(facts()), signedRedirect, file());
    return fetchVersion(transportOf(fetch), DATASET);
  }

  test("is written in format 3 as the version's ids", async () => {
    const data = await v2Dataset();
    assert.deepEqual(JSON.parse(JSON.stringify(data.ref)), {
      format_version: 3,
      members: [{ dataset: DATASET, version: VERSION }],
    });
    assert.deepEqual(data.ref.members, [{ dataset: DATASET, version: VERSION }]);
  });

  test("read back from JSON fetches the same version at its own route", async () => {
    const data = await v2Dataset();
    const ref = DatasetRef.fromJSON(JSON.stringify(data.ref));
    assert.ok(ref.equals(data.ref));
    const { fetch, seen } = mockFetch(json(facts()), signedRedirect, file());
    const again = await clientOver(transportOf(fetch)).fetch(ref);
    assert.deepEqual(calls(seen), [`GET ${VERSION_URL}`, `GET ${ROWS}`, `GET ${SIGNED}`]);
    assert.ok(again.ref.equals(data.ref));
    assert.deepEqual(await again.toRows(), await data.toRows());
    assert.equal(again.sentence, data.sentence);
    assert.equal(again.members[0]!.digest, data.members[0]!.digest);
    assert.deepEqual(again.citation, data.citation);
  });

  test("with latest fetches the dataset through the version request", async () => {
    const data = await v2Dataset();
    const { fetch, seen } = mockFetch(json(facts()), signedRedirect, file());
    const newest = await clientOver(transportOf(fetch)).fetch(data.ref, { latest: true });
    assert.equal(calls(seen)[0], `POST ${VERSIONS}`);
    assert.ok(newest.ref.equals(data.ref));
  });

  test("refuses the facts of another version than it names", async () => {
    const ref = new DatasetRef([{ dataset: DATASET, version: `cv_${"1".repeat(32)}` }]);
    const { fetch } = mockFetch(json(facts()));
    const error = await rejection(clientOver(transportOf(fetch)).fetch(ref));
    assert.equal(error.code, "contract_violation");
  });

  test("fetch of an old cv follows the move to the kept version", async () => {
    const oldVersion = `cv_${"3".repeat(32)}`;
    const old = new DatasetRef([{ dataset: OLD_ID, version: oldVersion }]);
    const { fetch, seen } = mockFetch(
      moved(`/v2/datasets/${DATASET}/versions/${VERSION}`, 308),
      json(facts()),
      signedRedirect,
      file(),
    );
    const data = await clientOver(transportOf(fetch)).fetch(old);
    assert.deepEqual(calls(seen).slice(0, 2), [
      `GET ${V2}/datasets/${OLD_ID}/versions/${oldVersion}`,
      `GET ${VERSION_URL}`,
    ]);
    assert.deepEqual(
      data.members.map((member) => [member.spec.spec_id, member.contentVersion]),
      [[DATASET, VERSION]],
    );
    assert.deepEqual(data.ref.members, [
      { dataset: DATASET, version: VERSION, movedFrom: [{ dataset: OLD_ID, version: oldVersion }] },
    ]);
    assert.deepEqual(JSON.parse(JSON.stringify(data.ref)), {
      format_version: 3,
      members: [{ dataset: DATASET, version: VERSION }],
    });
    assert.ok(data.ref.sameData(old));
    assert.ok(old.sameData(data.ref));
    assert.ok(!data.ref.equals(old));
  });

  test("two refs that move to one dataset save and load", async () => {
    const olds = [`cv_${"3".repeat(32)}`, `cv_${"4".repeat(32)}`];
    const second = "spec_5d1c0e3f2b4a69788796a5b4c3d2e1f0";
    const ref = new DatasetRef([
      { dataset: OLD_ID, version: olds[0]! },
      { dataset: second, version: olds[1]! },
    ]);
    const { fetch, seen } = mockFetch(
      moved(`/v2/datasets/${DATASET}/versions/${VERSION}`, 308),
      json(facts()),
      signedRedirect,
      file(),
      moved(`/v2/datasets/${DATASET}/versions/${VERSION}`, 308),
      json(facts()),
    );
    const data = await clientOver(transportOf(fetch)).fetch(ref);
    assert.equal(calls(seen).filter((call) => call === `GET ${SIGNED}`).length, 1);
    assert.equal(data.members.length, 1);
    assert.deepEqual(data.ref.members, [
      {
        dataset: DATASET,
        version: VERSION,
        movedFrom: [
          { dataset: OLD_ID, version: olds[0] },
          { dataset: second, version: olds[1] },
        ],
      },
    ]);
    const reopened = DatasetRef.fromJSON(JSON.stringify(data.ref));
    assert.deepEqual(reopened.members, [{ dataset: DATASET, version: VERSION }]);
    assert.ok((await Dataset.fromBytes(await data.toBytes())).ref.equals(reopened));
  });

  test("two refs that move to one dataset at two versions are refused", async () => {
    const olds = [`cv_${"3".repeat(32)}`, `cv_${"4".repeat(32)}`];
    const second = "spec_5d1c0e3f2b4a69788796a5b4c3d2e1f0";
    const ref = new DatasetRef([
      { dataset: OLD_ID, version: olds[0]! },
      { dataset: second, version: olds[1]! },
    ]);
    const { fetch, seen } = mockFetch(
      moved(`/v2/datasets/${DATASET}/versions/${VERSION}`, 308),
      json(facts()),
      signedRedirect,
      file(),
      moved(`/v2/datasets/${DATASET}/versions/${OTHER_VERSION}`, 308),
      json({ ...facts(), id: OTHER_VERSION }),
    );
    const error = await rejection(clientOver(transportOf(fetch)).fetch(ref));
    assert.ok(error instanceof FormatError);
    assert.equal(error.code, "repeated_spec_id");
    assert.equal(error.pointer, "/members/1/dataset");
    for (const id of [OLD_ID, olds[0]!, second, olds[1]!, DATASET, VERSION, OTHER_VERSION]) {
      assert.ok(error.message.includes(id), id);
    }
    assert.equal(seen.length, 6);
  });

  test("is refused on a v1 client, which names dataApi, without a request", async () => {
    const data = await v2Dataset();
    const { fetch, seen } = mockFetch();
    const error = await rejection(
      clientOver(transportOf(fetch, { dataApi: "v1" })).fetch(data.ref),
    );
    assert.ok(error instanceof InvalidRequestError);
    assert.equal(error.code, "invalid_argument");
    assert.match(error.message, /dataApi: "v2"/);
    assert.equal(seen.length, 0);
  });

  for (const options of [
    { layout: "long" },
    { latest: "stored" },
    { onProgress: () => undefined },
  ] as const) {
    test(`refuses ${JSON.stringify(Object.keys(options)[0])} without a request`, async () => {
      const data = await v2Dataset();
      const { fetch, seen } = mockFetch();
      const error = await rejection(fetchDataset(transportOf(fetch), data.ref, options));
      assert.ok(error instanceof InvalidRequestError);
      assert.equal(error.code, "invalid_argument");
      assert.equal(seen.length, 0);
    });
  }

  test("saved in format 4 loads with its ref, members and provenance", async () => {
    const data = await v2Dataset();
    const loaded = await Dataset.fromBytes(await data.toBytes());
    assert.ok(loaded.ref.equals(data.ref));
    assert.deepEqual(loaded.members, unkept(data.members));
    assert.deepEqual(await loaded.toRows(), await data.toRows());
    const provenance = Provenance.fromJSON(JSON.stringify(data.provenance));
    assert.ok(provenance.equals(data.provenance));
    assert.deepEqual(provenance.members, unkept(data.members));
  });
});

/** A response a browser gives for a redirect it hid: an opaque redirect, whose `Location` no code
 *  can read. Node's `Response` takes no status 0, so the double keeps 200 and sets the type. */
const opaqueRedirect = (): Response =>
  Object.defineProperty(new Response(null, { status: 200 }), "type", { value: "opaqueredirect" });

/** `response` as the browser gives it after following a redirect to `url`. */
const endedAt = (response: Response, url: string): Response =>
  Object.defineProperty(response, "url", { value: url });

describe("a /v2 fetch in a browser", () => {
  test("lets the browser follow the rows URL's hidden 302 to the file", async () => {
    const modes: (RequestRedirect | undefined)[] = [];
    const { fetch, seen } = mockFetch(
      json(facts()),
      (_, init) => {
        modes.push(init.redirect);
        return opaqueRedirect();
      },
      (_, init) => {
        modes.push(init.redirect);
        return endedAt(file()(), SIGNED);
      },
    );
    const data = await fetchVersion(transportOf(fetch), DATASET);
    assert.deepEqual(calls(seen), [`POST ${VERSIONS}`, `GET ${ROWS}`, `GET ${ROWS}`]);
    assert.deepEqual(modes, ["manual", "follow"]);
    assert.equal(seen[2]!.headers.get("x-dfo-client"), null);
    await assertVersion(data);
  });

  test("lets the browser follow a hidden 308 with the same method and body", async () => {
    const modes: (RequestRedirect | undefined)[] = [];
    const { fetch, seen } = mockFetch(
      (_, init) => {
        modes.push(init.redirect);
        return opaqueRedirect();
      },
      (_, init) => {
        modes.push(init.redirect);
        return endedAt(json(facts())(), VERSIONS);
      },
      signedRedirect,
      file(),
    );
    const data = await fetchVersion(transportOf(fetch), OLD_ID);
    const post = `POST ${V2}/datasets/${OLD_ID}/versions`;
    assert.deepEqual(calls(seen), [post, post, `GET ${ROWS}`, `GET ${SIGNED}`]);
    assert.deepEqual(modes, ["manual", "follow"]);
    assert.equal(seen[1]!.body, "{}");
    await assertVersion(data);
  });

  test("a followed request carries no caller header", async () => {
    const { fetch, seen } = mockFetch(
      opaqueRedirect,
      () => endedAt(json(facts())(), VERSIONS),
      signedRedirect,
      file(),
    );
    const transport = transportOf(fetch, {
      defaultHeaders: { "x-team": "research" },
      headerProvider: () => ({ "x-session": "s1" }),
    });
    await fetchVersion(transport, OLD_ID);
    const [first, followed] = seen;
    assert.equal(first!.headers.get("x-team"), "research");
    assert.equal(first!.headers.get("x-session"), "s1");
    const allowed = new Set(["authorization", "accept", "content-type", "prefer"]);
    const sent = [...followed!.headers.keys()];
    assert.deepEqual(
      sent.filter((name) => !allowed.has(name)),
      [],
    );
    assert.equal(followed!.headers.get("prefer"), "wait=60");
  });

  test("refuses a followed 308 that ends off the API's origin", async () => {
    const { fetch, seen } = mockFetch(opaqueRedirect, () =>
      endedAt(json(facts())(), "https://elsewhere.example/v2/x"),
    );
    const error = await rejection(fetchVersion(transportOf(fetch), OLD_ID));
    assert.equal(error.code, "contract_violation");
    assert.equal(seen.length, 2);
  });
});

/** A canonical frame of two rows whose `stat_var` names `dataset`, so each version's rows
 *  differ. */
const memberFile = (dataset: string): Uint8Array =>
  new Uint8Array(
    parquetWriteBuffer({
      columnData: [
        { name: "time_period", data: ["2022", "2023"] },
        { name: "value", data: [1.5, 2.5] },
        { name: "stat_var", data: [`dcid:${dataset}`, `dcid:${dataset}`] },
      ],
    }),
  );

const VERSION_PATH = /^\/v2\/datasets\/(spec_\w+)\/versions(?:\/(cv_\w+))?(\/data)?$/;

/** A `fetch` that serves the facts and canonical Parquet of any version a request names, at its
 *  exact id or through the version request, which answers `latest`. Any other request gets a
 *  404 problem. */
function versionServer(latest = VERSION): { fetch: typeof globalThis.fetch; seen: Seen[] } {
  const seen: Seen[] = [];
  const fetch: typeof globalThis.fetch = (input, init = {}) => {
    const url = new URL(input instanceof Request ? input.url : input);
    seen.push({
      url: url.href,
      method: init.method ?? "GET",
      headers: new Headers(init.headers),
      body: typeof init.body === "string" ? init.body : undefined,
    });
    if (url.host === "storage.googleapis.com") {
      return Promise.resolve(file(memberFile(url.pathname.split("/").at(-2)!))());
    }
    const found = VERSION_PATH.exec(url.pathname);
    if (found === null) return Promise.resolve(problemOf(404, "not_found", "stop")());
    const [, dataset, version, rowsPath] = found as unknown as [string, string, string?, string?];
    if (rowsPath !== undefined) {
      return Promise.resolve(
        moved(`https://storage.googleapis.com/bucket/${dataset}/${version}`, 302)(),
      );
    }
    const id = version ?? latest;
    const body = facts({ data: memberFile(dataset), dataset });
    const parquet = (body["files"] as { parquet: Record<string, unknown> }).parquet;
    parquet["href"] = `/v2/datasets/${dataset}/versions/${id}/data?format=parquet`;
    return Promise.resolve(json({ ...body, id, sentence: `The rows of ${dataset}.` })());
  };
  return { fetch, seen };
}

const SECOND = "spec_cb5baa4161de718f18583060674dbca6";
const OTHER_VERSION = "cv_fedcba9876543210fedcba9876543210";
const TWO = new DatasetRef([
  { dataset: DATASET, version: VERSION },
  { dataset: SECOND, version: OTHER_VERSION },
]);

describe("a ref of several /v2 versions", () => {
  test("fetches each version into one dataset in the ref's order", async () => {
    const { fetch, seen } = versionServer();
    const data = await clientOver(transportOf(fetch)).fetch(TWO);
    assert.deepEqual(calls(seen), [
      `GET ${VERSION_URL}`,
      `GET ${ROWS}`,
      `GET https://storage.googleapis.com/bucket/${DATASET}/${VERSION}`,
      `GET ${V2}/datasets/${SECOND}/versions/${OTHER_VERSION}`,
      `GET ${V2}/datasets/${SECOND}/versions/${OTHER_VERSION}/data?format=parquet`,
      `GET https://storage.googleapis.com/bucket/${SECOND}/${OTHER_VERSION}`,
    ]);
    assert.deepEqual(
      data.members.map((member) => [member.spec.spec_id, member.contentVersion]),
      [
        [DATASET, VERSION],
        [SECOND, OTHER_VERSION],
      ],
    );
    assert.ok(data.ref.equals(TWO));
    const rows = await data.toRows();
    assert.deepEqual(
      rows.map((row) => [row["part"], row["stat_var"]]),
      [
        [`The rows of ${DATASET}.`, `dcid:${DATASET}`],
        [`The rows of ${DATASET}.`, `dcid:${DATASET}`],
        [`The rows of ${SECOND}.`, `dcid:${SECOND}`],
        [`The rows of ${SECOND}.`, `dcid:${SECOND}`],
      ],
    );
    const loaded = await Dataset.fromBytes(await data.toBytes());
    assert.ok(loaded.ref.equals(TWO));
    assert.deepEqual(loaded.members, unkept(data.members));
    assert.deepEqual(await loaded.toRows(), rows);
  });

  test("with latest fetches each dataset's latest version in the ref's order", async () => {
    const latest = `cv_${"2".repeat(32)}`;
    const { fetch, seen } = versionServer(latest);
    const data = await clientOver(transportOf(fetch)).fetch(TWO, { latest: true });
    assert.deepEqual(
      seen.filter(({ method }) => method === "POST").map(({ url }) => url),
      [`${V2}/datasets/${DATASET}/versions`, `${V2}/datasets/${SECOND}/versions`],
    );
    assert.deepEqual(
      data.members.map((member) => [member.spec.spec_id, member.contentVersion]),
      [
        [DATASET, latest],
        [SECOND, latest],
      ],
    );
  });
});

describe("every DatasetRef the contract accepts", async () => {
  const names = (await readdir(new URL("../../contract/refs/", import.meta.url))).filter((name) =>
    name.endsWith(".json"),
  );
  const records = await Promise.all(
    names.map((name) =>
      contractJson<{ name: string; ref: unknown; expect?: string }>(`refs/${name}`),
    ),
  );
  const accepted = records.filter((record) => record.expect === "accept");
  assert.ok(accepted.length > 0, "the contract accepts no ref");
  for (const record of accepted) {
    // A ref of versions fetches to a Dataset of each version in the ref's order, and any other
    // ref as far as the server's refusal of the versions it names, never refused before a request.
    test(`is fetched: ${record.name}`, async () => {
      const ref = DatasetRef.fromJSON(JSON.stringify(record.ref));
      const { fetch, seen } = versionServer();
      const client = clientOver(transportOf(fetch));
      if (!ref.members.every(isVersionMember)) {
        const error = await rejection(client.fetch(ref));
        assert.equal(error.code, "invalid_argument");
        assert.equal(seen.length, 0);
        const legacyServer = versionServer();
        const legacy = clientOver(transportOf(legacyServer.fetch, { dataApi: "v1" }));
        const refusal = await rejection(legacy.fetch(ref));
        assert.ok(legacyServer.seen.length > 0, String(refusal));
        return;
      }
      const data = await client.fetch(ref);
      assert.ok(data.ref.equals(ref));
      assert.ok((await Dataset.fromBytes(await data.toBytes())).ref.equals(ref));
    });
  }
});

describe("a stored-versions check on /v2", () => {
  const SAME = `spec_${"a".repeat(32)}`;
  const EMPTY = `spec_${"b".repeat(32)}`;
  const NEWER = `cv_${"2".repeat(32)}`;
  const spec = (specId: string): Spec => ({ spec_id: specId, definition: {} });

  /** The dataset `GET /v2/datasets/{id}` answers, at its latest `version`. */
  const datasetBody = (dataset: string, version: string | null) => ({
    id: dataset,
    kind: "base",
    latest_version:
      version === null
        ? null
        : {
            id: version,
            built_at: "2026-12-12T11:30:00Z",
            retention: "permanent",
            href: `/v2/datasets/${dataset}/versions/${version}`,
          },
    links: { versions: `/v2/datasets/${dataset}/versions` },
  });

  /** A fetch that answers each dataset read by its id, whatever the order. */
  const byId = (answer: (id: string) => Response | Promise<Response>) => {
    const asked: string[] = [];
    const fetch: typeof globalThis.fetch = async (input) => {
      const url = String(input instanceof Request ? input.url : input);
      asked.push(url);
      return answer(url.slice(url.lastIndexOf("/") + 1));
    };
    return { fetch, asked };
  };

  test("reads each latest version", async () => {
    const replies: Record<string, () => Response> = {
      [DATASET]: json(datasetBody(DATASET, NEWER)),
      [SAME]: json(datasetBody(SAME, VERSION)),
      [EMPTY]: json(datasetBody(EMPTY, null)),
      [OLD_ID]: moved(`/v2/datasets/${DATASET}`, 308),
    };
    const { fetch, asked } = byId((id) => replies[id]!());
    const ids = [DATASET, SAME, EMPTY, OLD_ID];
    const client = clientOver(transportOf(fetch, { baseUrl: ORIGIN, dataApi: undefined }));
    const found = await client.storedVersions(ids.map(spec));
    assert.equal(found.dataApi, "v2");
    const heads = { [DATASET]: NEWER, [SAME]: VERSION, [EMPTY]: null, [OLD_ID]: NEWER };
    assert.deepEqual({ ...found.heads }, heads);
    const built = StoredVersions.fromJSON({
      format_version: 2,
      heads: Object.entries({ ...heads, [DATASET]: VERSION }).map(([spec_id, content_version]) => ({
        spec_id,
        content_version,
      })),
    });
    assert.deepEqual(found.changedSince(built), [DATASET]);
    assert.deepEqual(asked.sort(), [...ids, DATASET].map((id) => `${V2}/datasets/${id}`).sort());
  });

  test("raises for a dataset DFO does not know", async () => {
    const next = [
      { method: "POST", href: "/v2/search/resolve", body: { question: "Aid to Kenya" } },
    ];
    const { fetch } = byId((id) =>
      id === DATASET ? v2Problem("dataset_unknown", { next }) : json(datasetBody(id, VERSION))(),
    );
    const error = await rejection(
      clientOver(transportOf(fetch)).storedVersions([spec(SAME), spec(DATASET)]),
    );
    assert.ok(error instanceof NotFoundError);
    assert.equal(error.code, "dataset_unknown");
    assert.ok(error.message.includes(DATASET));
    assert.deepEqual(error.problem?.["next"], next);
  });

  for (const changes of [{ id: OLD_ID }, { latest_version: {} }, { latest_version: "none" }]) {
    test(`refuses ${JSON.stringify(changes)}`, async () => {
      const body = { ...datasetBody(DATASET, VERSION), ...changes };
      const { fetch } = byId(() =>
        offContract("a dataset the client refuses as malformed", json(body)()),
      );
      const error = await rejection(clientOver(transportOf(fetch)).storedVersions([spec(DATASET)]));
      assert.ok(error instanceof DfoError);
      assert.equal(error.code, "contract_violation");
    });
  }

  test("reads at most 8 at once, and stops at the first failure", async () => {
    const ids = Array.from({ length: 20 }, (_, i) => `spec_${String(i).padStart(32, "0")}`);
    let running = 0;
    let most = 0;
    const slowly = async (reply: Response): Promise<Response> => {
      most = Math.max(most, (running += 1));
      await new Promise((resolve) => setTimeout(resolve, 1));
      running -= 1;
      return reply;
    };
    const all = byId((id) => slowly(json(datasetBody(id, VERSION))()));
    await clientOver(transportOf(all.fetch)).storedVersions(ids.map(spec));
    assert.equal(all.asked.length, 20);
    assert.equal(most, 8);

    const failing = byId((id) =>
      id === ids[0] ? v2Problem("dataset_unknown") : slowly(json(datasetBody(id, VERSION))()),
    );
    await rejection(clientOver(transportOf(failing.fetch)).storedVersions(ids.map(spec)));
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.ok(failing.asked.length < 20);
  });

  test("shares one timeout between its reads", async () => {
    let now = 0;
    const { fetch } = byId((id) => {
      now += 2_000;
      return json(datasetBody(id, VERSION))();
    });
    const ids = Array.from({ length: 12 }, (_, i) => `spec_${String(i).padStart(32, "0")}`);
    const client = clientOver(transportOf(fetch, { now: () => now }));
    const error = await rejection(client.storedVersions(ids.map(spec), { timeout: 5_000 }));
    assert.ok(error instanceof DfoTimeoutError);
  });

  test("a v1 client sends one heads request", async () => {
    const { fetch, seen } = mockFetch(
      json({ heads: [{ spec_id: OLD_ID, content_version: VERSION }] }),
    );
    const found = await clientOver(transportOf(fetch, { dataApi: "v1" })).storedVersions([
      spec(OLD_ID),
    ]);
    assert.deepEqual(calls(seen), [`GET ${BASE}/datasets/heads?spec_id=${OLD_ID}`]);
    assert.equal(found.dataApi, "v1");
    assert.deepEqual({ ...found.heads }, { [OLD_ID]: VERSION });
  });
});
