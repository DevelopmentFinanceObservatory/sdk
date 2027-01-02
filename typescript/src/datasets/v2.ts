/**
 * Fetching a dataset version through the `/v2` data path, as the Python client's `dfo._datasets.v2`
 * does.
 *
 * An exact version's facts come from `GET /v2/datasets/{id}/versions/{cv}`. The latest version's
 * come from `POST /v2/datasets/{id}/versions`, which answers 200 or 201 with the facts, 202 with a
 * job to poll, or a problem. A succeeded job's `result.href` names the exact version, and the
 * version request is never sent again.
 *
 * The rows URL answers 302 to a signed URL, which is fetched with no client header when it is on
 * the storage host. The file must hash to the `sha256` the facts give.
 *
 * An exact version the server moved with a 308 to its kept version is the kept version's member,
 * which records the requested ids as `movedFrom`. Requests the server moved to one version make one
 * member.
 *
 * An exact version that answers `410 version_expired` is rebuilt once, through the request the
 * problem's `next` names. A rebuild that returns another `cv_` raises `VersionUnavailableError`,
 * downloading nothing.
 *
 * A browser hides a redirect's `Location` behind an opaque redirect, so the request is sent again
 * with `follow` and the browser follows it.
 */

import {
  AuthenticationError,
  actionFor,
  clientError,
  DfoError,
  errorClassFor,
  InvalidRequestError,
  messageOf,
  NotFoundError,
  optionsOf,
  PermissionDeniedError,
  RateLimitError,
  serverCode,
  ServerError,
  DfoTimeoutError,
  VersionUnavailableError,
  withHint,
} from "../core/errors.ts";
import { isRecord, list, text } from "../core/json.ts";
import {
  CONTENT_VERSION,
  DERIVED_VERSION,
  FormatError,
  OPS_ID,
  FRAME_RENDERING,
  SPEC_ID,
} from "../core/ref.ts";
import type { Rendering, VersionRefMember } from "../core/ref.ts";
import { traceIdOf } from "../core/trace.ts";
import type { RawResponse, Transport } from "../http/transport.ts";
import type { Gap } from "../search/answer.ts";
import { Dataset, type AnswerStatements, type FetchedMember } from "./dataset.ts";
import { DIGEST_MISMATCH, digestOf, DOWNLOAD_STALL_MS, noteWarnings } from "./fetch.ts";
import type { BuildProgress } from "./fetch.ts";
import { versionStatements } from "./version-statements.ts";

export const WAIT_MAX_S = 60;
/** The longest a request waits on a build whose progress the caller follows, since a held
 *  request reports nothing until it answers. */
const PROGRESS_WAIT_S = 5;
const CHECKS_AT_ONCE = 8;
const MOVES_MAX = 5;
type ErrorClass = new (options: ConstructorParameters<typeof DfoError>[0]) => DfoError;

const STATUS_OVERRIDES: Readonly<Record<number, ErrorClass>> = {
  401: AuthenticationError,
  404: NotFoundError,
  410: VersionUnavailableError,
};

function statusClass(status: number): ErrorClass {
  if (status === 401) return AuthenticationError;
  if (status === 403) return PermissionDeniedError;
  if (status === 404) return NotFoundError;
  if (status === 408) return DfoTimeoutError;
  if (status === 410) return NotFoundError;
  if (status === 429) return RateLimitError;
  if (status >= 500) return ServerError;
  return InvalidRequestError;
}

/** A code with a row in the contract's actions takes its class from the row, whatever the
 *  status; a code without one takes it from its `action` and status. */
function problemClass(
  action: "retry" | "fix" | "stop",
  status: number,
  code: string | null,
): ErrorClass {
  if (code !== null && actionFor(code) !== undefined) return errorClassFor(code, status);
  if (action === "retry") return statusClass(status);
  return (
    STATUS_OVERRIDES[status] ?? (action === "fix" ? InvalidRequestError : PermissionDeniedError)
  );
}

/** `error` as the class `problemClass` gives its problem, retryable when the problem's `action`
 *  is `retry`. `DfoError` still refuses a retry to a code that forbids one. An error whose
 *  problem carries no action stays as it is. */
export function v2Error(error: DfoError): DfoError {
  const action = error.problem?.["action"];
  if ((action !== "retry" && action !== "fix" && action !== "stop") || error.status === null) {
    return error;
  }
  const status = error.status;
  const ErrorClass = problemClass(action, status, error.code);
  const seconds = error.problem?.["retry_after"];
  const retryAfterMs =
    error.retryAfterMs ?? (Number.isSafeInteger(seconds) ? (seconds as number) * 1000 : null);
  return new ErrorClass({
    code: error.code,
    status,
    detail: error.detail,
    message: messageOf(error),
    traceId: error.traceId,
    retryable: action === "retry",
    retryAfterMs,
    problem: error.problem,
    docsUrl: error.docsUrl,
    cause: error.cause,
  });
}

export type Sent = { response: RawResponse; url: URL };

export type V2Call = {
  deadline: number;
  signal?: AbortSignal | undefined;
  onProgress?: ((progress: BuildProgress) => unknown) | undefined;
};

function waitSeconds(transport: Transport, { deadline, onProgress }: V2Call): number {
  const longest = onProgress === undefined ? WAIT_MAX_S : PROGRESS_WAIT_S;
  if (deadline === Infinity) return longest;
  return Math.max(0, Math.min(longest, Math.floor((deadline - transport.now()) / 1000)));
}

function locationOf({ response, url }: Sent, method: string): string {
  const location = response.headers.get("location");
  if (location === null || location === "") {
    throw clientError("contract_violation", {
      status: response.status,
      detail: `${method} ${url.pathname} answered HTTP ${response.status} with no Location.`,
      traceId: traceIdOf(response.headers),
    });
  }
  return new URL(location, url).href;
}

/** Sends one `/v2` request, following a 308 and retrying a retryable refusal. `attemptTimeout`
 *  bounds one attempt that sends no `Prefer: wait`. A browser's opaque redirect is returned with
 *  `keepOpaque`, and otherwise sent again for the browser to follow. */
export async function send(
  transport: Transport,
  method: string,
  url: URL,
  call: V2Call,
  {
    json,
    wait = false,
    attemptTimeout,
    keepOpaque = false,
    maxRetries = transport.maxRetries,
  }: {
    json?: unknown;
    wait?: boolean;
    attemptTimeout?: number;
    keepOpaque?: boolean;
    maxRetries?: number;
  } = {},
): Promise<Sent> {
  let attempt = 0;
  let moves = 0;
  let follow = false;
  for (;;) {
    const seconds = wait ? waitSeconds(transport, call) : undefined;
    let response: RawResponse;
    try {
      response = await transport.requestRaw({
        url: url.href,
        method,
        ...(json === undefined ? {} : { json }),
        ...(seconds === undefined
          ? attemptTimeout === undefined
            ? {}
            : { attemptTimeout }
          : {
              headers: { prefer: `wait=${seconds}` },
              attemptTimeout: seconds * 1000 + transport.attemptTimeout,
            }),
        deadline: call.deadline,
        signal: call.signal,
        maxRetries: 0,
        ...(follow ? { follow } : {}),
      });
    } catch (failure) {
      if (!(failure instanceof DfoError)) throw failure;
      const error = v2Error(failure);
      const pause =
        error.retryable && attempt < maxRetries
          ? transport.refusalWait(error, attempt, call.deadline)
          : undefined;
      if (pause === undefined) throw error;
      await transport.sleep(pause, call.signal);
      attempt += 1;
      continue;
    }
    if (response.opaqueRedirect && !keepOpaque && !follow) {
      follow = true;
      continue;
    }
    if (response.status !== 308) return { response, url: response.endedUrl ?? url };
    moves += 1;
    if (moves > MOVES_MAX) {
      throw clientError("contract_violation", {
        status: 308,
        detail: `${method} ${url.pathname} moved more than ${MOVES_MAX} times.`,
        traceId: traceIdOf(response.headers),
      });
    }
    url = transport.originUrl(locationOf({ response, url }, method));
  }
}
export function unexpected({ response, url }: Sent, method: string): DfoError {
  return clientError("unexpected_response", {
    status: response.status,
    detail:
      `${method} ${url.pathname} answered HTTP ${response.status}, which the /v2 contract does ` +
      "not give it.",
    traceId: traceIdOf(response.headers),
  });
}

export function objectOf(sent: Sent): Record<string, unknown> {
  let body: unknown;
  try {
    body = sent.response.json();
  } catch {
    body = undefined;
  }
  if (!isRecord(body)) {
    throw clientError("contract_violation", {
      status: sent.response.status,
      detail: `${sent.url.pathname} answered a body that is not a JSON object.`,
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return body;
}

export const objectAt = (value: unknown): Record<string, unknown> => (isRecord(value) ? value : {});

const FACTS_PATH = /\/datasets\/([^/]+)\/versions(?:\/([^/]+))?$/;

function datasetIdOf(facts: Readonly<Record<string, unknown>>): unknown {
  return objectAt(facts["dataset"])["id"];
}

/** The dataset version a facts response served. The facts must name the ids in the path of the
 *  URL the response came from, after every 308 the request followed. A request the server never
 *  moved ends on the URL it named, so its facts must name the version it asked for. The version
 *  request's path names the dataset alone. */
export function servedIdentity(
  sent: Sent,
  facts: Readonly<Record<string, unknown>>,
): VersionRefMember {
  const named = FACTS_PATH.exec(sent.url.pathname);
  const dataset = datasetIdOf(facts);
  const version = facts["id"];
  if (
    named === null ||
    typeof dataset !== "string" ||
    typeof version !== "string" ||
    dataset !== named[1] ||
    (named[2] !== undefined && version !== named[2])
  ) {
    throw clientError("contract_violation", {
      detail:
        `${sent.url.pathname} answered the facts of ${JSON.stringify(dataset)} at ` +
        `${JSON.stringify(version)}, which its path does not name.`,
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return { dataset, version };
}

/** `parquet`, whose columns name the codes, or `frame`, the same rows without names, for a
 *  version whose `parquet` is not written yet. */
function parquetFormat(files: Record<string, unknown>): "frame" | "parquet" {
  return "frame" in files && !("sha256" in objectAt(files["parquet"])) ? "frame" : "parquet";
}

function rowsFile(facts: Record<string, unknown>, sent: Sent): { href: string; sha256: string } {
  const files = objectAt(facts["files"]);
  const format = parquetFormat(files);
  const entry = objectAt(files[format]);
  const href = entry["href"];
  const sha256 = entry["sha256"];
  if (typeof href !== "string" || typeof sha256 !== "string") {
    throw clientError("contract_violation", {
      detail: `The version's facts list no Parquet file with an href and a sha256 at /files/${format}.`,
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return { href, sha256 };
}

function jobProblem(transport: Transport, job: Record<string, unknown>, sent: Sent): DfoError {
  const problem = isRecord(job["problem"]) ? job["problem"] : null;
  const given = problem?.["status"];
  const status =
    typeof given === "number" && Number.isInteger(given)
      ? given
      : problem?.["action"] === "retry"
        ? 503
        : 422;
  return v2Error(
    transport.problemError(problem, {
      status,
      traceId: traceIdOf(sent.response.headers),
      untold: "The job failed",
    }),
  );
}

function progressOf(job: Record<string, unknown>): BuildProgress | null {
  const { rows_written: written, rows_estimated: estimated } = objectAt(job["progress"]);
  const dataset = datasetIdOf(job);
  if (typeof dataset !== "string" || typeof written !== "number") return null;
  return {
    dataset,
    rowsWritten: written,
    rowsEstimated: typeof estimated === "number" ? estimated : null,
  };
}

async function finishedJob(
  transport: Transport,
  job: Record<string, unknown>,
  sent: Sent,
  call: V2Call,
): Promise<string> {
  for (let reads = 0; ; reads += 1) {
    const status = job["status"];
    const progress = progressOf(job);
    if (progress !== null) await call.onProgress?.(progress);
    if (status === "succeeded") {
      const href = objectAt(job["result"])["href"];
      if (typeof href !== "string") {
        throw clientError("contract_violation", {
          detail: "A succeeded job names no version at /result/href.",
          traceId: traceIdOf(sent.response.headers),
        });
      }
      return href;
    }
    if (status === "failed") throw jobProblem(transport, job, sent);
    const jobId = job["id"];
    if (status !== "queued" && status !== "running") {
      // A status outside the four is read by `done`: a final job has a result or a problem, and an
      // unfinished one is read again.
      const done = job["done"];
      if (done === true) {
        const href = objectAt(job["result"])["href"];
        if (typeof href === "string") return href;
        if (isRecord(job["problem"])) throw jobProblem(transport, job, sent);
      }
      if (typeof done !== "boolean" || done) {
        throw clientError("contract_violation", {
          detail:
            `A job read answered status ${JSON.stringify(status)} with done ` +
            `${JSON.stringify(done)} and no problem, for job ${JSON.stringify(jobId)}.`,
          traceId: traceIdOf(sent.response.headers),
        });
      }
    }
    if (typeof jobId !== "string") {
      throw clientError("contract_violation", {
        detail: `A job read answered status ${JSON.stringify(status)} for job ${JSON.stringify(jobId)}.`,
        traceId: traceIdOf(sent.response.headers),
      });
    }
    // A read the server did not hold returns at once, so the next waits.
    if (reads > 0 && !sent.response.headers.has("preference-applied")) {
      const wait = Math.min(500 * 2 ** (reads - 1), 8_000);
      await transport.sleep(
        Math.max(0, Math.min(wait, call.deadline - transport.now())),
        call.signal,
      );
    }
    sent = await send(transport, "GET", new URL(`${transport.baseUrl.href}/jobs/${jobId}`), call, {
      wait: true,
    });
    if (sent.response.status !== 200) throw unexpected(sent, "GET");
    job = objectOf(sent);
  }
}

/** Downloads a file through its rows URL. A failure that can clear, of the request for the
 *  signed URL or of the download, is tried again through a new signed URL. Both share the
 *  `maxRetries` of one call. */
async function rows(
  transport: Transport,
  url: URL,
  call: V2Call,
): Promise<Uint8Array<ArrayBuffer>> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await signedFile(transport, url, call);
    } catch (error) {
      const pause =
        error instanceof DfoError && error.retryable && attempt < transport.maxRetries
          ? transport.refusalWait(error, attempt, call.deadline)
          : undefined;
      if (pause === undefined) throw error;
      await transport.sleep(pause, call.signal);
    }
  }
}

async function signedFile(
  transport: Transport,
  url: URL,
  call: V2Call,
): Promise<Uint8Array<ArrayBuffer>> {
  const sent = await send(transport, "GET", url, call, { keepOpaque: true, maxRetries: 0 });
  const download = {
    deadline: call.deadline,
    signal: call.signal,
    attemptTimeout: Infinity,
    stall: DOWNLOAD_STALL_MS,
  };
  if (sent.response.opaqueRedirect) {
    return transport.fetchSigned(sent.url, { ...download, follow: true });
  }
  if (sent.response.status !== 302) throw unexpected(sent, "GET");
  return transport.fetchSigned(new URL(locationOf(sent, "GET")), download);
}

export const citationManifest = (facts: Readonly<Record<string, unknown>>) => ({
  text: text(facts["cite_text"]) ?? "",
  sources: list(facts["citation"]).map((entry) => {
    const { source, ref, licence, licence_url, url, publisher, attribution } = objectAt(entry);
    return {
      ref: text(ref) ?? "",
      label: text(source) ?? "",
      licence,
      licence_url,
      url,
      publisher,
      attribution,
    };
  }),
});

export function factsManifest(facts: Readonly<Record<string, unknown>>): Record<string, unknown> {
  const warnings = list(facts["warnings"]).map((entry) => {
    const warning = objectAt(entry);
    const about = text(objectAt(warning["dataset"])["id"]);
    return {
      code: text(warning["code"]) ?? "",
      severity: text(warning["severity"]) ?? "",
      message: text(warning["detail"]) ?? "",
      ...(about === null ? {} : { spec_id: about }),
      ...(isRecord(warning["params"]) ? { params: warning["params"] } : {}),
    };
  });
  const retention = facts["retention"];
  return {
    citation: citationManifest(facts),
    warnings,
    coverage: { rows: objectAt(facts["coverage"])["rows"] },
    ...versionStatements(facts),
    // `permanent` pins the version, and `expires_at` is present exactly when it is `temporary`. Any
    // other value, `kept` included, is neither pinned nor timed.
    ...(typeof retention === "string"
      ? {
          retention: {
            state: retention,
            pinned: retention === "permanent",
            held_until: retention === "temporary" ? (facts["expires_at"] ?? null) : null,
          },
        }
      : {}),
  };
}

/**
 * The member `Dataset.create` reads for one `/v2` version: its facts and its Parquet file. Every
 * column but `value`, and the two amounts of a share, is text, `time_period` included, and
 * `stat_var` has no `dcid:` prefix.
 *
 * The facts carry no definition, so the member's spec has an empty one. A version built before its
 * citation text was recorded has an empty text, and sources with an empty `ref`. A warning's
 * `spec_id` is the id of the `dataset` it is about, absent when it names none.
 */
export function memberFromFacts(
  facts: Readonly<Record<string, unknown>>,
  data: Uint8Array,
  digest: string,
): FetchedMember {
  const version = facts["id"];
  const dataset = datasetIdOf(facts);
  if (typeof version !== "string" || !CONTENT_VERSION.test(version)) {
    throw clientError("contract_violation", {
      detail: `The version's facts name no cv_ id at /id: ${JSON.stringify(version)}.`,
    });
  }
  if (typeof dataset !== "string" || !SPEC_ID.test(dataset)) {
    throw clientError("contract_violation", {
      detail: `The version's facts name no spec_ id at /dataset/id: ${JSON.stringify(dataset)}.`,
    });
  }
  return {
    parts: [],
    spec: { spec_id: dataset, definition: {} },
    sentence: text(facts["sentence"]) ?? "",
    contentVersion: version,
    manifest: factsManifest(facts),
    digest,
    rendering: FRAME_RENDERING,
    data,
    v2: true,
  };
}

type Answered = {
  missing?: readonly Gap[] | undefined;
  question?: string | null | undefined;
  statements?: AnswerStatements | undefined;
  parts?: readonly (readonly string[])[] | undefined;
};

/**
 * Fetches a dataset's latest version, or the exact `version`, as a Dataset of one member in the
 * frame layout. `missing` and `question` are the gaps and question of the answer it is fetched for.
 *
 * @throws {DataWarning} Under `strict`, the facts' first warning above `info`.
 * @throws {ServerError} The Parquet does not match the sha256 the facts give (`digest_mismatch`).
 * @throws {VersionUnavailableError} `version` has expired and its rebuild refused, or returned
 *   another version, which `newestVersion` names (`version_expired`).
 */
export function fetchVersion(
  transport: Transport,
  datasetId: string,
  {
    version,
    missing,
    question,
    ...options
  }: { version?: string | undefined } & FetchVersionsOptions & Answered = {},
): Promise<Dataset> {
  return fetchVersions(transport, [{ dataset: datasetId, version }], {
    ...options,
    missing,
    question,
  });
}

export type FetchVersionsOptions = {
  strict?: boolean | undefined;
  stored?: boolean | undefined;
  onProgress?: V2Call["onProgress"];
  timeout?: number | undefined;
  deadline?: number | undefined;
  signal?: AbortSignal | undefined;
};

/** Fetches several dataset versions one after another under one deadline, into one Dataset of a
 *  member each in the order given. An undefined `version` fetches the dataset's latest. `parts`
 *  names the words of the answer parts each version answers, one entry per version. Versions
 *  served as one share a member that names the parts of each. */
export async function fetchVersions(
  transport: Transport,
  versions: readonly { dataset: string; version?: string | undefined }[],
  {
    strict = false,
    stored = false,
    onProgress,
    timeout,
    deadline,
    signal,
    missing,
    question,
    statements,
    parts,
  }: FetchVersionsOptions & Answered = {},
): Promise<Dataset> {
  if (versions.length === 0) {
    throw clientError("invalid_argument", { detail: "A /v2 fetch names at least one version." });
  }
  for (const { dataset, version } of versions) checkIds(dataset, version);
  const call: V2Call = {
    deadline: deadline ?? transport.callDeadline(timeout),
    signal,
    onProgress,
  };
  // Keyed by the version the server served, so requests it moved to one version make one member,
  // which answers each and downloads its file once.
  const members = new Map<string, { member: FetchedMember; requested: RequestedVersion }>();
  let fetchedAt: Date | undefined;
  for (const [index, requested] of versions.entries()) {
    const latest =
      stored && requested.version === undefined
        ? await latestVersion(transport, requested.dataset, call)
        : null;
    const read = await versionFacts(transport, latest ?? requested, call);
    const { dataset, version } = read.served;
    const moves = movesOf(requested, read.served);
    const answered = parts?.[index] ?? [];
    const held = members.get(`${dataset} ${version}`);
    if (held !== undefined) {
      members.set(`${dataset} ${version}`, {
        member: withMoves({ ...held.member, parts: [...held.member.parts, ...answered] }, moves),
        requested: held.requested,
      });
      continue;
    }
    const other = [...members.values()].find(({ member }) => member.spec.spec_id === dataset);
    if (other !== undefined) {
      throw new FormatError(
        "repeated_spec_id",
        `/members/${index}/dataset`,
        `${requestText(requested)} was served as ${dataset} at ${version}, and ` +
          `${requestText(other.requested)} as ${dataset} at ${other.member.contentVersion}; ` +
          "a ref holds each dataset once, so fetch them in separate refs",
      );
    }
    const member = await memberOf(transport, read.facts, read.sent, moves, { strict, call });
    fetchedAt ??= new Date();
    members.set(`${dataset} ${version}`, {
      member: { ...member, parts: answered, stale: latest?.stale === true },
      requested,
    });
  }
  return Dataset.create(
    [...members.values()].map(({ member }) => member),
    {
      ...(fetchedAt ? { fetchedAt } : {}),
      missing: missing ?? [],
      question: question ?? null,
      ...statements,
    },
  );
}

type RequestedVersion = { dataset: string; version?: string | undefined };

const requestText = ({ dataset, version }: RequestedVersion): string =>
  version === undefined ? `${dataset} (latest)` : `${dataset} at ${version}`;

function movesOf(requested: RequestedVersion, served: VersionRefMember): VersionRefMember[] {
  const { dataset, version } = requested;
  if (version === undefined) return [];
  return dataset === served.dataset && version === served.version ? [] : [{ dataset, version }];
}

function withMoves(member: FetchedMember, moves: readonly VersionRefMember[]): FetchedMember {
  const movedFrom = [...(member.movedFrom ?? [])];
  for (const move of moves) {
    if (
      !movedFrom.some(
        ({ dataset, version }) => dataset === move.dataset && version === move.version,
      )
    ) {
      movedFrom.push(move);
    }
  }
  return movedFrom.length === 0 ? member : { ...member, movedFrom };
}

/** A version is a `cv_` id, or under an `ops_` id also an `ocv_` id. */
export function checkIds(datasetId: unknown, version: unknown): void {
  if (typeof datasetId !== "string" || !(SPEC_ID.test(datasetId) || OPS_ID.test(datasetId))) {
    throw clientError("invalid_argument", {
      detail: `A /v2 fetch takes a spec_ or ops_ id, not ${JSON.stringify(datasetId)}.`,
    });
  }
  const named =
    typeof version === "string" &&
    (CONTENT_VERSION.test(version) || (OPS_ID.test(datasetId) && DERIVED_VERSION.test(version)));
  if (version !== undefined && !named) {
    throw clientError("invalid_argument", {
      detail: `A /v2 version is a cv_ id, or an ocv_ id of an ops_ dataset, not ${JSON.stringify(version)}.`,
    });
  }
}

type ServedFacts = { facts: Record<string, unknown>; sent: Sent; served: VersionRefMember };

async function versionFacts(
  transport: Transport,
  { dataset, version }: RequestedVersion,
  call: V2Call,
): Promise<ServedFacts> {
  if (version === undefined) {
    return servedFacts(
      await versionRequest(
        transport,
        new URL(`${transport.baseUrl.href}/datasets/${dataset}/versions`),
        {},
        call,
      ),
    );
  }
  try {
    return await storedFacts(transport, { dataset, version }, call);
  } catch (failure) {
    const rebuild = expiredRebuild(transport, failure, version);
    if (rebuild === null) throw failure;
    const rebuilt = servedFacts(await versionRequest(transport, rebuild.url, rebuild.body, call));
    if (rebuilt.served.version !== version) {
      throw rebuiltElsewhere(rebuild.expired, { dataset, version }, rebuilt.served.version);
    }
    return rebuilt;
  }
}

function servedFacts(sent: Sent): ServedFacts {
  const facts = objectOf(sent);
  return { facts, sent, served: servedIdentity(sent, facts) };
}

async function storedFacts(
  transport: Transport,
  { dataset, version }: VersionRefMember,
  call: V2Call,
): Promise<ServedFacts> {
  const url = new URL(`${transport.baseUrl.href}/datasets/${dataset}/versions/${version}`);
  const newest = "client.fetch(ref, { latest: true }) reads the newest version.";
  let sent: Sent;
  try {
    sent = await send(transport, "GET", url, call);
  } catch (error) {
    throw error instanceof DfoError && error.code === "version_unknown"
      ? withHint(error, `DFO kept no such version. ${newest}`, { cause: error })
      : error;
  }
  if (sent.response.status !== 200) throw unexpected(sent, "GET");
  const moved = DATASET_PATH.exec(sent.url.pathname);
  if (moved !== null) {
    throw clientError("version_unavailable", {
      detail: `DFO kept no version for ${version}. Its dataset is now ${moved[1]}, and ${newest}`,
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return servedFacts(sent);
}

/** The version DFO keeps for one an earlier client saved, which may have other ids. Nothing is
 *  built. */
export const keptVersion = async (
  transport: Transport,
  saved: VersionRefMember,
  call: V2Call,
): Promise<VersionRefMember> => (await storedFacts(transport, saved, call)).served;

const DATASET_PATH = /\/datasets\/([^/]+)$/;

/** The latest version of each dataset, by the id asked, or null for a dataset with no version
 *  yet. Nothing is built. An old id is followed to its dataset, as a fetch follows it. The first
 *  read to fail aborts the others, and its message names the id. */
export async function latestVersions(
  transport: Transport,
  datasetIds: readonly string[],
  { deadline, signal }: V2Call,
): Promise<Record<string, string | null>> {
  const stop = new AbortController();
  const call: V2Call = {
    deadline,
    signal: signal === undefined ? stop.signal : AbortSignal.any([signal, stop.signal]),
  };
  const versions: Record<string, string | null> = {};
  const pending = datasetIds.values();
  const work = async (): Promise<void> => {
    for (const datasetId of pending) {
      try {
        const latest = await latestVersion(transport, datasetId, call);
        versions[datasetId] = latest?.version ?? null;
      } catch (error) {
        throw error instanceof DfoError
          ? withHint(error, `The check was reading the latest version of ${datasetId}.`, {
              cause: error,
            })
          : error;
      }
    }
  };
  try {
    await Promise.all(Array.from({ length: CHECKS_AT_ONCE }, work));
  } catch (error) {
    stop.abort();
    throw error;
  }
  return versions;
}

export async function datasetObject(
  transport: Transport,
  datasetId: string,
  call: V2Call,
): Promise<Sent> {
  const sent = await send(
    transport,
    "GET",
    new URL(`${transport.baseUrl.href}/datasets/${datasetId}`),
    call,
  );
  if (sent.response.status !== 200) throw unexpected(sent, "GET");
  const id = objectOf(sent)["id"];
  const named = DATASET_PATH.exec(sent.url.pathname);
  if (named === null || id !== named[1]) {
    throw datasetViolation(sent, `the dataset ${JSON.stringify(id)}, which its path does not name`);
  }
  return sent;
}

const datasetViolation = (sent: Sent, fault: string): DfoError =>
  clientError("contract_violation", {
    detail: `${sent.url.pathname} answered ${fault}.`,
    traceId: traceIdOf(sent.response.headers),
  });

/** The dataset id is the one the answer gives, which differs from `datasetId` when the dataset
 *  moved. Null for a dataset with no version yet. */
async function latestVersion(
  transport: Transport,
  datasetId: string,
  call: V2Call,
): Promise<(VersionRefMember & { readonly stale: boolean }) | null> {
  const sent = await datasetObject(transport, datasetId, call);
  const { id: dataset, latest_version: latest } = objectOf(sent);
  if (latest === null) return null;
  const version = objectAt(latest)["id"];
  if (typeof version !== "string" || !CONTENT_VERSION.test(version)) {
    throw datasetViolation(
      sent,
      "a latest_version that is neither null nor a version with a cv_ id",
    );
  }
  return { dataset: dataset as string, version, stale: objectAt(latest)["stale"] === true };
}

/** The URL of a stored version's file in `rendering`. A Parquet rendering in the frame layout
 *  links the file a fetch reads. One read of the version's facts finds the ids the server holds
 *  it under, and nothing is built or kept. */
export async function versionFileUrl(
  transport: Transport,
  requested: VersionRefMember,
  { bundle, format: rendered, layout }: Rendering,
  call: V2Call,
): Promise<string> {
  const { facts, sent, served } = await storedFacts(transport, requested, call);
  const listed = objectAt(facts["files"]);
  const files = Object.keys(listed);
  let format: string = bundle ? "bundle" : rendered;
  if (format === "parquet" && layout === "frame") format = parquetFormat(listed);
  if (!files.includes(format)) {
    throw new NotFoundError({
      code: serverCode("not_found"),
      detail:
        `${served.dataset} at ${served.version} has no ${format} file to link to. Its files: ` +
        `${files.join(", ") || "none"}.`,
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return `${transport.baseUrl.href}/datasets/${served.dataset}/versions/${served.version}/data?format=${format}`;
}

async function versionRequest(
  transport: Transport,
  url: URL,
  body: Record<string, unknown>,
  call: V2Call,
): Promise<Sent> {
  let sent = await send(transport, "POST", url, call, { json: body, wait: true });
  if (sent.response.status === 202) {
    const href = await finishedJob(transport, objectOf(sent), sent, call);
    sent = await send(transport, "GET", transport.originUrl(href), call);
    if (sent.response.status !== 200) throw unexpected(sent, "GET");
  } else if (sent.response.status !== 200 && sent.response.status !== 201) {
    throw unexpected(sent, "POST");
  }
  return sent;
}

/** The version request a `410 version_expired` for `version` names in its problem's `next`,
 *  which the fetch sends as given: a POST on the API's origin to a dataset's `/versions` under
 *  the base URL, whose body's `rebuild` is `version`. Null for any other failure, or when `next`
 *  names no such request. */
function expiredRebuild(
  transport: Transport,
  failure: unknown,
  version: string,
): { url: URL; body: Record<string, unknown>; expired: DfoError } | null {
  if (!(failure instanceof DfoError) || failure.status !== 410) return null;
  if (failure.code !== "version_expired") return null;
  const { pathname } = transport.baseUrl;
  for (const entry of list(failure.problem?.["next"])) {
    const next = objectAt(entry);
    const href = next["href"];
    const body = next["body"];
    if (
      next["method"] !== "POST" ||
      typeof href !== "string" ||
      !isRecord(body) ||
      body["rebuild"] !== version
    ) {
      continue;
    }
    let url: URL;
    try {
      url = transport.originUrl(href);
    } catch {
      continue;
    }
    if (
      url.pathname.startsWith(`${pathname}/datasets/`) &&
      /^\/datasets\/[^/]+\/versions$/.test(url.pathname.slice(pathname.length)) &&
      url.search === ""
    ) {
      return { url, body, expired: failure };
    }
  }
  return null;
}

function rebuiltElsewhere(
  expired: DfoError,
  { dataset, version }: VersionRefMember,
  built: unknown,
): VersionUnavailableError {
  const newest = typeof built === "string" ? built : null;
  return new VersionUnavailableError({
    ...optionsOf(expired),
    detail:
      `${dataset} at ${version} can no longer be fetched: its rebuild returned ` +
      `${JSON.stringify(built)}. Fetch the dataset's latest version to read newer data.`,
    retryable: false,
    retryAfterMs: null,
    newestVersion: newest,
  });
}

/** The member of a version's facts and the Parquet file they name, recording as `movedFrom` the
 *  requested exact versions the server moved to this one. A file read that answers
 *  `410 version_expired` rebuilds the version once, as `versionFacts` does, and reads the
 *  rebuilt file. */
async function memberOf(
  transport: Transport,
  facts: Record<string, unknown>,
  sent: Sent,
  movedFrom: readonly VersionRefMember[],
  { strict, call }: { strict: boolean; call: V2Call },
): Promise<FetchedMember> {
  let { href, sha256 } = rowsFile(facts, sent);
  noteWarnings(
    transport,
    { manifest: factsManifest(facts), traceId: traceIdOf(sent.response.headers) },
    strict,
  );
  let data: Uint8Array<ArrayBuffer>;
  try {
    data = await rows(transport, transport.originUrl(href), call);
  } catch (failure) {
    const served = servedIdentity(sent, facts);
    const rebuild = expiredRebuild(transport, failure, served.version);
    if (rebuild === null) throw failure;
    const rebuiltSent = await versionRequest(transport, rebuild.url, rebuild.body, call);
    facts = objectOf(rebuiltSent);
    const rebuilt = servedIdentity(rebuiltSent, facts);
    if (rebuilt.version !== served.version) {
      throw rebuiltElsewhere(rebuild.expired, served, rebuilt.version);
    }
    ({ href, sha256 } = rowsFile(facts, rebuiltSent));
    data = await rows(transport, transport.originUrl(href), call);
  }
  const digest = await digestOf(data);
  if (digest !== `sha256:${sha256}`) {
    throw clientError(DIGEST_MISMATCH, {
      detail:
        `The Parquet file hashes to ${digest}, not the sha256 its version's facts give, ` +
        `${sha256}.`,
    });
  }
  const member = memberFromFacts(facts, data, digest);
  return movedFrom.length === 0 ? member : { ...member, movedFrom };
}
