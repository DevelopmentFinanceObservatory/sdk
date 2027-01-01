/** The `/v2` data path: the version request, the job, the rows URL, and the Dataset made from a
 *  version's facts and canonical Parquet, as the Python client's tests/_async/datasets/test_v2.py
 *  checks them. */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import { describe, test } from "node:test";

import { parquetMetadata } from "hyparquet";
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
import {
  DatasetRef,
  FormatError,
  isDerived,
  isVersionMember,
  memberVersion,
} from "../src/core/ref.ts";
import type { Spec } from "../src/core/ref.ts";
import { DataWarning } from "../src/core/warnings.ts";
import type { DfoWarning } from "../src/core/warnings.ts";
import { Dataset, mergeCitations, Provenance } from "../src/datasets/dataset.ts";
import type { CitationSource } from "../src/datasets/dataset.ts";
import type { EditOptions } from "../src/datasets/edits.ts";
import type { BuildProgress } from "../src/datasets/fetch.ts";
import { fetchDataset } from "../src/datasets/resolve.ts";
import { StoredVersions } from "../src/datasets/stored-versions.ts";
import { factsManifest, fetchVersion, memberFromFacts } from "../src/datasets/v2.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";
import { contractJson, json, mockFetch, recordingSleep } from "./support.ts";
import type { Seen } from "./support.ts";
import { offContract } from "./served.ts";
import { NEVER_RETRIED, problemBody, v2Problem } from "./v2-bodies.ts";

const ORIGIN = "https://api.example.org";
const V2 = `${ORIGIN}/v2`;
const SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted";
const DATASET = "spec_0c41acf54a7c0d2e74ef665e261f5cfa";
const OLD_ID = "spec_774d6c001a6250aa67ca676ab067895e";
const VERSION = "cv_e41f0eed4c2657bedc73118f49f188cd";
const JOB = "job_01JF8Z6Q3R4S5T6V7W8X9Y0ZAB";
const VERSIONS = `${V2}/datasets/${DATASET}/versions`;
const VERSION_URL = `${VERSIONS}/${VERSION}`;
const ROWS = `${VERSION_URL}/data?format=parquet`;

const SENTENCE =
  "Gross ODA disbursements from Germany to Nigeria, in US dollars (OECD Creditor Reporting System)";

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

/** The dataset `GET /v2/datasets/{id}` answers, at its latest `version`. */
const datasetBody = (
  dataset: string,
  version: string | null,
  members: Record<string, unknown> = {},
) => ({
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
          ...members,
        },
  links: { versions: `/v2/datasets/${dataset}/versions` },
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
    baseUrl: ORIGIN,
    apiKey: "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe",
    env: envFrom({}),
    readCredentialsFile: () => null,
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
  // These facts are of a version built before `cite_text` and `ref` were recorded, and no facts
  // carry a definition.
  assert.deepEqual(
    [
      data.citation.text,
      data.citation.sources[0]?.ref,
      data.citation.sources[0]?.licenceUrl,
      "definition" in member.spec ? member.spec.definition : undefined,
    ],
    ["", "", null, {}],
  );
  for (const name of ["departures", "requestedOperations", "assumptions", "missing"] as const) {
    assert.deepEqual(data[name], [], name);
  }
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
      const client = clientOver(transportOf(fetch));
      const data = await (asSpec
        ? client.fetch({ spec_id: DATASET, definition: {} })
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

  test("rejects with the signal's reason when aborted while it waits on a job", async () => {
    const controller = new AbortController();
    const reason = new Error("stop");
    const { fetch, seen } = mockFetch(
      json(job("queued"), 202, { location: `/v2/jobs/${JOB}` }),
      (_request, init) =>
        new Promise((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => {
            reject(init.signal?.reason);
          });
          controller.abort(reason);
        }),
    );
    const call = fetchVersion(transportOf(fetch), DATASET, { signal: controller.signal });
    await assert.rejects(call, (error: unknown) => error === reason);
    assert.equal(seen.length, 2);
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

  test("tries a download that breaks again through a new signed URL", async () => {
    const { sleep, waits } = recordingSleep();
    const fresh = `${SIGNED}&again=1`;
    const { fetch, seen } = mockFetch(
      json(facts()),
      signedRedirect,
      () => new Response(null, { status: 503 }),
      moved(fresh, 302),
      file(),
    );
    const data = await fetchVersion(transportOf(fetch, { sleep }), DATASET);
    assert.deepEqual(calls(seen).slice(1), [
      `GET ${ROWS}`,
      `GET ${SIGNED}`,
      `GET ${ROWS}`,
      `GET ${fresh}`,
    ]);
    assert.equal(waits.length, 1);
    await assertVersion(data);
  });

  test("tries a download as often as the retries allow", async () => {
    const broken = () => new Response(null, { status: 503 });
    const { fetch, seen } = mockFetch(
      json(facts()),
      signedRedirect,
      broken,
      signedRedirect,
      broken,
    );
    const error = await rejection(fetchVersion(transportOf(fetch, { maxRetries: 1 }), DATASET));
    assert.ok(error instanceof ServerError);
    assert.equal(error.code, "download_failed");
    assert.equal(calls(seen).filter((call) => call === `GET ${SIGNED}`).length, 2);
  });

  test("shares the retries between a download and the request for its URL", async () => {
    const busy = () => v2Problem("service_unavailable");
    const { fetch, seen } = mockFetch(
      json(facts()),
      busy,
      signedRedirect,
      () => new Response(null, { status: 503 }),
      busy,
    );
    const { sleep } = recordingSleep();
    const error = await rejection(
      fetchVersion(transportOf(fetch, { maxRetries: 2, sleep }), DATASET),
    );
    assert.ok(error instanceof ServerError);
    assert.equal(calls(seen).filter((call) => call === `GET ${ROWS}`).length, 3);
  });

  test("awaits an async progress handler", async () => {
    const { fetch } = mockFetch(
      json(job("queued", { progress: { rows_written: 5, rows_estimated: null } }), 202, {
        location: `/v2/jobs/${JOB}`,
      }),
    );
    const onProgress = () => Promise.reject(new Error("the handler failed"));
    await assert.rejects(clientOver(transportOf(fetch)).fetch(DATASET, { onProgress }), {
      message: "the handler failed",
    });
  });

  test("reports the progress of its build", async () => {
    const at = (written: number, estimated: number | null) => ({
      progress: { rows_written: written, rows_estimated: estimated },
    });
    const { fetch, seen } = mockFetch(
      json(job("queued", at(0, null)), 202, { location: `/v2/jobs/${JOB}` }),
      json(job("running", at(500, 900)), 200, { "preference-applied": "wait=5" }),
      json(job("succeeded", { ...at(900, 900), result: jobResult() }), 200, {
        "preference-applied": "wait=5",
      }),
      json(facts()),
      signedRedirect,
      file(),
    );
    const reported: BuildProgress[] = [];
    await clientOver(transportOf(fetch)).fetch(DATASET, {
      onProgress: (progress) => reported.push(progress),
    });
    assert.deepEqual(reported, [
      { dataset: DATASET, rowsWritten: 0, rowsEstimated: null },
      { dataset: DATASET, rowsWritten: 500, rowsEstimated: 900 },
      { dataset: DATASET, rowsWritten: 900, rowsEstimated: 900 },
    ]);
    // A request held for a minute would report nothing for that minute.
    assert.deepEqual(
      seen.slice(0, 3).map((request) => request.headers.get("prefer")),
      ["wait=5", "wait=5", "wait=5"],
    );
  });

  test("reads the stored latest without a build, and says if it is stale", async () => {
    const { fetch, seen } = mockFetch(
      json(datasetBody(DATASET, VERSION, { stale: true })),
      json(facts()),
      signedRedirect,
      file(),
    );
    const data = await clientOver(transportOf(fetch)).fetch(DATASET, { latest: "stored" });
    assert.deepEqual(calls(seen).slice(0, 2), [
      `GET ${V2}/datasets/${DATASET}`,
      `GET ${VERSION_URL}`,
    ]);
    assert.ok(data.stale);
    assert.match(String(data), /\n {2}Stale: /);
    assert.ok((await Dataset.fromBytes(await data.toBytes())).stale);
  });

  test("builds a dataset that has no stored version", async () => {
    const { fetch, seen } = mockFetch(
      json(datasetBody(DATASET, null)),
      json(facts()),
      signedRedirect,
      file(),
    );
    const data = await clientOver(transportOf(fetch)).fetch(DATASET, { latest: "stored" });
    assert.equal(calls(seen)[1], `POST ${VERSIONS}`);
    await assertVersion(data);
  });

  test("keeps the facts of a computed version through save and load", async () => {
    const inputs = { in0: `cv_${"1".repeat(32)}` };
    const resolved = {
      period: "2022",
      rule: "half1",
      left_out: [{ input: "in0", label: "Ghana" }],
      from: { step0: "2015" },
    };
    const totals = [{ id: "World", label: "World (total)" }];
    const { fetch } = mockFetch(
      json({ ...facts(), inputs, resolved_periods: resolved, party_totals_left_out: totals }),
      signedRedirect,
      file(),
    );
    const data = await clientOver(transportOf(fetch)).fetch(DATASET);
    const link = facts()["cite_as"];
    for (const each of [data, await Dataset.fromBytes(await data.toBytes())]) {
      const [member] = each.members;
      assert.ok(member !== undefined && !isDerived(member));
      assert.deepEqual([each.citeAs, member.citeAs], [link, link]);
      assert.deepEqual([member.inputs, member.resolvedPeriods], [inputs, resolved]);
      assert.deepEqual(
        each.partyTotalsLeftOut.map(({ specId, role, entities, labels }) => [
          specId,
          role,
          entities,
          labels,
        ]),
        [[DATASET, null, ["World"], { World: "World (total)" }]],
      );
      assert.match(String(each), /\n {2}Party totals left out: 1/);
    }
    const [recorded] = data.provenance.toJSON().members;
    assert.deepEqual(
      [recorded!.cite_as, recorded!.inputs, recorded!.resolved_periods],
      [link, inputs, resolved],
    );
    const record = Provenance.fromJSON(JSON.stringify(data.provenance));
    assert.ok(record.equals(data.provenance));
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

  test("a rows 302 to another host is refused before downloading", async () => {
    const elsewhere = moved("https://elsewhere.example/object", 302);
    const { fetch, seen } = mockFetch(json(facts()), elsewhere, file());
    const error = await rejection(fetchVersion(transportOf(fetch), DATASET));
    assert.equal(error.code, "contract_violation");
    assert.deepEqual(calls(seen), [`POST ${VERSIONS}`, `GET ${ROWS}`]);
  });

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

  test("a v2 mount under /api serves v2 calls", async () => {
    const mounted = (text: string) => text.replaceAll("/v2/", "/api/v2/");
    const body = JSON.parse(mounted(JSON.stringify(facts()))) as Record<string, unknown>;
    const { fetch, seen } = mockFetch(json(body), signedRedirect, file());
    const transport = transportOf(fetch, { baseUrl: `${ORIGIN}/api/v2` });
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

  test("puts every path under the base URL", async () => {
    const base = `${ORIGIN}/w/T01-run/v2`;
    const body = facts();
    (body["files"] as { parquet: { href: string } }).parquet.href =
      `/w/T01-run/v2/datasets/${DATASET}/versions/${VERSION}/data?format=parquet`;
    const { fetch, seen } = mockFetch(json(body), signedRedirect, file());
    await fetchVersion(transportOf(fetch, { baseUrl: `${base}/` }), DATASET);
    assert.deepEqual(calls(seen).slice(0, 2), [
      `POST ${base}/datasets/${DATASET}/versions`,
      `GET ${base}/datasets/${DATASET}/versions/${VERSION}/data?format=parquet`,
    ]);
  });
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

  test("goes through the version request", async () => {
    const { fetch, seen } = mockFetch(json(facts()), signedRedirect, file());
    const data = await clientOver(transportOf(fetch)).fetch(DATASET);
    assert.equal(calls(seen)[0], `POST ${VERSIONS}`);
    await assertVersion(data);
  });

  for (const options of [{ layout: "long" }, { latest: true }]) {
    test(`refuses ${Object.keys(options)[0]} without a request`, async () => {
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

  test("needs a dataset id", async () => {
    const { fetch, seen } = mockFetch();
    const change: EditOptions = { window: "latest" };
    const unread = clientOver(transportOf(fetch)).edit("Aid to Kenya" as "spec_", change);
    assert.equal((await rejection(unread)).code, "invalid_argument");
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

describe("a citation the facts state", () => {
  const text = "OECD CRS (2026), via the Development Finance Observatory";
  const stated = { publisher: "OECD", attribution: "OECD (2026), Creditor Reporting System." };
  const entry = {
    source: "OECD Creditor Reporting System (CRS)",
    ref: "dc/OECDCRS",
    level: "processed",
    licence: "OECD Terms and Conditions",
    licence_url: "https://www.oecd.org/termsandconditions/",
    url: "https://data-explorer.oecd.org/",
    ...stated,
  };
  const fetched = (body: Record<string, unknown>): Promise<Dataset> => {
    const { fetch } = mockFetch(json(body), signedRedirect, file());
    return fetchVersion(transportOf(fetch), DATASET);
  };
  const cited = () => fetched({ ...facts(), cite_text: text, citation: [entry] });
  const metadataOf = async (data: Dataset) =>
    new Map(
      (parquetMetadata((await data.toBytes()).slice().buffer).key_value_metadata ?? []).map(
        ({ key, value }) => [key, value ?? ""],
      ),
    );

  test("is kept, shown and saved", async () => {
    const data = await cited();
    const source = {
      ref: "dc/OECDCRS",
      label: "OECD Creditor Reporting System (CRS)",
      licence: "OECD Terms and Conditions",
      licenceUrl: "https://www.oecd.org/termsandconditions/",
      url: "https://data-explorer.oecd.org/",
      ...stated,
    };
    assert.deepEqual(data.citation, { text, sources: [source] });
    assert.deepEqual(data.members[0]!.citation, data.citation);
    assert.ok(String(data).includes(`\n  Cite: ${text}\n`));

    const again = await Dataset.fromBytes(await data.toBytes());
    assert.deepEqual(again.citation, data.citation);
    assert.deepEqual(again.members[0]!.citation, data.citation);
    assert.ok(Provenance.fromJSON(JSON.stringify(data.provenance)).equals(data.provenance));
    // The closed sources keep the keys an earlier release reads. Python's `test_v2.py` holds
    // the same key.
    const metadata = await metadataOf(data);
    const saved = JSON.parse(metadata.get("dfo.citation")!) as { sources: object[] };
    assert.deepEqual(Object.keys(saved.sources[0]!), [
      "ref",
      "label",
      "licence",
      "licence_url",
      "url",
    ]);
    assert.deepEqual(JSON.parse(metadata.get("dfo.attributions")!), {
      citation: [stated],
      member_citations: [[stated]],
    });
  });

  test("is no saved key for a version that states no attribution", async () => {
    assert.equal((await metadataOf(await fetched(facts()))).has("dfo.attributions"), false);
  });
});

describe("a joined citation keeps what every version states", () => {
  const source = (members: Partial<CitationSource>): CitationSource => ({
    ref: "",
    label: "CRS",
    licence: null,
    licenceUrl: null,
    url: "u",
    ...members,
  });
  const recent = { ref: "dc/CRS", attribution: "OECD (2026)." };
  const wdi = source({ label: "WDI", url: null });
  // Python's `test_v2.py` holds the same table.
  const cases: [
    string,
    [string, CitationSource[]],
    [string, CitationSource[]],
    string,
    CitationSource[],
  ][] = [
    [
      "old and new",
      ["", [source({ licence: "L" }), wdi]],
      ["CRS (2026)", [source(recent)]],
      "CRS; WDI; CRS (2026)",
      [source({ ...recent, licence: "L" }), wdi],
    ],
    ["two old", ["", [source({})]], ["", [source({})]], "", [source({})]],
    [
      "attributions differ",
      ["A", [source(recent)]],
      ["B", [source({ ...recent, attribution: "OECD (2025)." })]],
      "A; B",
      [source(recent), source({ ...recent, attribution: "OECD (2025)." })],
    ],
    [
      "licences differ",
      ["", [source({ licence: "Old" })]],
      ["A", [source({ ...recent, licence: "New" })]],
      "CRS; A",
      [source({ licence: "Old" }), source({ ...recent, licence: "New" })],
    ],
    [
      "licence filled",
      ["A", [source({ ref: "dc/CRS", licence: "L" })]],
      ["A", [source(recent)]],
      "A",
      [source({ ...recent, licence: "L" })],
    ],
    [
      "refs differ",
      ["A", [source(recent)]],
      ["B", [source({ ...recent, ref: "dc/CRS2" })]],
      "A; B",
      [source(recent), source({ ...recent, ref: "dc/CRS2" })],
    ],
  ];
  for (const [name, first, second, text, sources] of cases)
    test(name, async () => {
      const merged = mergeCitations([first, second].map(([text, sources]) => ({ text, sources })));
      assert.deepEqual(merged, { text, sources });
      const manifest = {
        citation: {
          text,
          sources: sources.map(({ licenceUrl, ...rest }) => ({ ...rest, licence_url: licenceUrl })),
        },
      };
      const data = await Dataset.create([
        { ...memberFromFacts(facts(), FILE, `sha256:${sha256(FILE)}`), manifest },
      ]);
      const labels = [...new Set(sources.map(({ label }) => label))].join("; ");
      assert.ok(String(data).includes(`\n  Source: ${labels}\n`));
    });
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

  for (const options of [{ layout: "long" }, { latest: "newest" }, { slot: 1 }] as const) {
    test(`refuses ${JSON.stringify(Object.keys(options)[0])} without a request`, async () => {
      const data = await v2Dataset();
      const { fetch, seen } = mockFetch();
      const error = await rejection(fetchDataset(transportOf(fetch), data.ref, options as never));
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

const VERSION_PATH = /^\/v2\/datasets\/((?:spec|ops)_\w+)\/versions(?:\/(o?cv_\w+))?(\/data)?$/;

/** A `fetch` that serves the facts and canonical Parquet of any version a request names, at its
 *  exact id or through the version request, which answers `latest`. A version in `kept` is
 *  answered with a 308 to the one it maps to. Any other request gets a 404 problem. */
function versionServer(
  latest = VERSION,
  kept: ReadonlyMap<string, readonly [dataset: string, version: string]> = new Map(),
): { fetch: typeof globalThis.fetch; seen: Seen[] } {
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
    const asked = url.pathname.split("/").at(-1)!;
    if ([...kept.values()].some(([dataset]) => dataset === asked)) {
      return Promise.resolve(json(datasetBody(asked, null))());
    }
    if (found === null) return Promise.resolve(problemOf(404, "not_found", "stop")());
    const [, dataset, version, rowsPath] = found as unknown as [string, string, string?, string?];
    const target = kept.get(version ?? "");
    if (target !== undefined) {
      // The API moves a computed version to the dataset alone.
      const kept = version!.startsWith("ocv_") ? "" : `/versions/${target[1]}`;
      return Promise.resolve(moved(`/v2/datasets/${target[0]}${kept}`, 308)());
    }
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
    // A ref of `/v2` versions reads them, and one of `/api/v1` the versions DFO kept for them,
    // which it does for no computed one.
    test(`is fetched: ${record.name}`, async () => {
      const ref = DatasetRef.fromJSON(JSON.stringify(record.ref));
      const id = (index: number) => index.toString(16).padStart(32, "0");
      const kept = new Map(
        ref.members
          .filter((member) => !isVersionMember(member))
          .map((member, index) => [
            memberVersion(member)[1],
            [`spec_${id(index)}`, `cv_${id(index)}`] as const,
          ]),
      );
      const { fetch } = versionServer(VERSION, kept);
      const read = clientOver(transportOf(fetch)).fetch(ref);
      if (ref.members.some((member) => memberVersion(member)[1].startsWith("ocv_"))) {
        assert.ok((await rejection(read)) instanceof VersionUnavailableError);
        return;
      }
      const data = await read;
      assert.deepEqual(
        data.ref.members.map((member) => memberVersion(member)),
        ref.members.map((member) => {
          const named = memberVersion(member);
          return kept.get(named[1]) ?? named;
        }),
      );
      assert.ok(data.ref.sameData(ref));
      assert.ok(ref.sameData(data.ref));
      const saved = await Dataset.fromBytes(await data.toBytes());
      assert.ok(saved.ref.equals(DatasetRef.fromJSON(JSON.stringify(data.ref))));
    });
  }

  const refOf = (name: string): DatasetRef =>
    DatasetRef.fromJSON(JSON.stringify(records.find((record) => record.name === name)!.ref));

  test("the latest of an old ref is the latest of each dataset", async () => {
    const ref = refOf("ref-one-member");
    const { fetch, seen } = versionServer(OTHER_VERSION);
    const data = await clientOver(transportOf(fetch)).fetch(ref, { latest: true });
    const [dataset] = memberVersion(ref.members[0]!);
    assert.equal(calls(seen)[0], `POST ${V2}/datasets/${dataset}/versions`);
    assert.equal(data.members[0]!.contentVersion, OTHER_VERSION);
  });

  test("the latest of an old ref saved without totals leaves them out", async () => {
    const ref = refOf("ref-without-party-totals");
    const [dataset] = memberVersion(ref.members[0]!);
    const edited = `spec_${"e".repeat(32)}`;
    const versions = versionServer();
    const edits: unknown[] = [];
    const fetch: typeof globalThis.fetch = (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input);
      if (url.pathname === "/v2/datasets") {
        edits.push(JSON.parse(init!.body as string));
        return Promise.resolve(json(datasetBody(edited, null), 201)());
      }
      if (url.pathname === `/v2/datasets/${dataset}`) {
        const shape = { measure: "amount", population_type: "FinancialFlow" };
        const roles = { provider: ["country/DEU"], recipient: ["country/NGA"] };
        const definition = { identity_version: 2, shape, roles };
        return Promise.resolve(json({ ...datasetBody(dataset, null), definition })());
      }
      return versions.fetch(input, init);
    };
    const data = await clientOver(transportOf(fetch)).fetch(ref, { latest: true });
    assert.deepEqual(edits, [{ base: dataset, set: { party_totals: "left_out" } }]);
    assert.equal(calls(versions.seen)[0], `POST ${V2}/datasets/${edited}/versions`);
    assert.equal(data.members[0]!.contentVersion, VERSION);
  });

  test("a computed version of the old API names the dataset it moved to", async () => {
    const old = { dataset: `ops_${"5".repeat(32)}`, version: `ocv_${"6".repeat(32)}` };
    const { fetch, seen } = versionServer(
      VERSION,
      new Map([[old.version, [DATASET, VERSION] as const]]),
    );
    const error = await rejection(
      fetchVersion(transportOf(fetch), old.dataset, { version: old.version }),
    );
    assert.ok(error instanceof VersionUnavailableError);
    assert.equal(error.code, "version_unavailable");
    for (const named of [old.version, DATASET, "latest: true"]) {
      assert.ok(error.message.includes(named), named);
    }
    assert.ok(!calls(seen).some((call) => call.includes("/data?")));
  });

  test("a version DFO did not keep says how to read the latest", async () => {
    const { fetch } = mockFetch(() => v2Problem("version_unknown"));
    const error = await rejection(fetchVersion(transportOf(fetch), DATASET, { version: VERSION }));
    assert.ok(error instanceof NotFoundError);
    assert.equal(error.code, "version_unknown");
    assert.match(error.message, /latest: true/);
  });

  test("a latest of null is one not given", async () => {
    const plain = versionServer();
    const given = versionServer();
    await clientOver(transportOf(plain.fetch)).fetch(TWO);
    await clientOver(transportOf(given.fetch)).fetch(TWO, { latest: null });
    assert.deepEqual(calls(given.seen), calls(plain.seen));
  });
});

describe("a stored-versions check on /v2", () => {
  const SAME = `spec_${"a".repeat(32)}`;
  const EMPTY = `spec_${"b".repeat(32)}`;
  const NEWER = `cv_${"2".repeat(32)}`;
  const spec = (specId: string): Spec => ({ spec_id: specId, definition: {} });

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
    const client = clientOver(transportOf(fetch));
    const found = await client.storedVersions(ids.map(spec));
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
});
