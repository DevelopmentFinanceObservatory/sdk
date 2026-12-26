import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { readdir, readFile } from "node:fs/promises";

import { envFrom } from "../src/config/env.ts";
import type { EntityGroups, Narrowing } from "../src/datasets/fetch.ts";
import type { LongBuild } from "../src/datasets/operation.ts";
import type { Layout, Spec } from "../src/core/ref.ts";
import { CLIENT_HEADER, ownIdentity } from "../src/http/client-identity.ts";
import { Transport } from "../src/http/transport.ts";
import type { TransportOptions } from "../src/http/transport.ts";

/** The route an analysis step posts to, whose 202s ask for a pending wait. */
const ANALYSIS_PATH = "/datasets/analysis";

/** The base URL a replay serves its scenario at when its options name none. */
export const REPLAY_BASE_URL = "https://api.replay.test/api";

/** The base URLs the contract suite replays every scenario under, beside the record's own:
 *  the recorded path on another host, as the contract's validator replays it, and two other
 *  base URL forms. */
export const REPLAY_BASE_URLS = {
  "api-path": "https://replay.example.org/api",
  "path-trailing-slash": "https://developmentfinance.org/api/v1/",
  "bare-origin": "http://127.0.0.1:8083",
} as const;

/** The key every replay's client sends, one that passes the key-format check so it issues no
 *  warning. */
export const REPLAY_KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe";

type Json = Record<string, unknown>;

/** The scenario record format, as `contract/scenario.schema.json` defines it, except that a
 *  step's spec is in the wire `Spec`'s shape (see `readScenario`). */
export type Scenario = {
  name: string;
  description: string;
  origin: { kind: "recorded"; base_url: string } | { kind: "synthetic"; derived_from: string };
  call: Step[];
  exchanges: Exchange[];
  expect: Outcome[];
};

/** A fetch of the previous step's answer, or of the spec or ref the step names. */
export type FetchStep = Narrowing & {
  op: "fetch";
  partial?: boolean;
  strict?: boolean;
  party_totals?: boolean;
  layout?: Layout;
  spec?: Spec;
  ref?: unknown;
};

export type Step =
  | { op: "search"; question: string }
  | { op: "choose"; part?: number | string; option: number | string }
  | { op: "follow_source"; part: number; source: number | string }
  | FetchStep
  | { op: "newest_version"; spec: Spec }
  | { op: "mint"; spec: Spec; layout?: Layout; party_totals?: boolean }
  | { op: "operation"; operation_id: string; layout?: Layout }
  | { op: "result" }
  | { op: "analysis"; tree: Json; latest?: boolean | "stored"; include?: string[] }
  | { op: "stored_versions"; targets: StoredTargetJson[]; built?: unknown };

/** One target of a stored-versions step: a spec, a ref as JSON, or a recipe tree. */
export type StoredTargetJson = { spec: Spec } | { ref: unknown } | { tree: Json };

/** A stored-versions check: one head per spec, sorted, and with `built` the specs changed. */
export type StoredVersionsSummary = StepSummary & {
  heads: { spec_id: string; content_version: string | null }[];
  changed?: string[];
};

export type Exchange = {
  request: { method: string; path?: string; origin_path?: string; url?: string; json?: Json };
  response: {
    status: number;
    headers?: Record<string, string>;
    json?: unknown;
    body_file?: string;
  };
};

export type AnswerSummary = StepSummary & {
  kind: string;
  status?: string;
  sentence: string | null;
  complete: boolean;
  specs: string[];
  gaps: { part: number; kind: string; options: number }[];
  /** A follow_source step's: the key of the one row the followed part marks current, and the
   *  other parts the click changed. */
  followed?: { current_source: string | null; changed_parts: number[] };
  /** A choose step's that posted: the other parts the choice changed. */
  chosen?: { changed_parts: number[] };
};

/** How the client followed one long build: `poll_waits` in seconds. */
export type LongBuildSummary = {
  operation_id: string;
  poll_waits: number[];
  resubmissions: number;
};

/** What any step's outcome may also give: the seconds before each retry of a refused request
 *  other than a poll, and the codes of the warnings its API responses issued. */
export type StepSummary = {
  retry_waits?: number[];
  warnings?: string[];
};

export type DatasetSummary = StepSummary & {
  rows: number;
  columns: string[];
  complete: boolean;
  members: { parts: string[]; spec_id: string; content_version: string; sentence: string }[];
  missing: { part: number; kind: string }[];
  search_warning?: boolean;
  long_builds?: LongBuildSummary[];
};

/** A ready analysis answer: its derived member, its rows, the roots it summed and the roots it
 *  rendered as versions of their own, as served, and the seconds waited after each 202; for a
 *  stored post the worst freshness its roots resolved to, and for a post that asks for the
 *  manifest the number of series the manifest's `left_out` lists, null when it is null. */
export type AnalysisSummary = StepSummary & {
  spec_id: string;
  content_version: string;
  rows: number;
  stat_vars_summed: { spec_id: string; content_version: string; count: number }[];
  derived_roots: {
    spec_id: string;
    content_version: string;
    base_content_version?: string | null;
  }[];
  pending_waits?: number[];
  freshness?: string | null;
  left_out_series?: number | null;
};

export type ErrorSummary = StepSummary & {
  class: string;
  code: string | null;
  trace_id: string | null;
  newest_version?: string | null;
  long_builds?: LongBuildSummary[];
};

export type Outcome =
  | { answer: AnswerSummary }
  | { dataset: DatasetSummary }
  | { operation: StepSummary & Json }
  | { newest_version: StepSummary & { content_version: string | null } }
  | { analysis: AnalysisSummary }
  | { stored_versions: StoredVersionsSummary }
  | { error: ErrorSummary };

const scenarioUrl = (file: string): URL =>
  new URL(`../../contract/scenarios/${file}`, import.meta.url);

/** A step's spec as the scenario format holds it, with the sentence and the entity groups at
 *  the top level. */
type ScenarioSpec = Spec & { sentence?: string; entity_groups?: EntityGroups };

/** A scenario spec in the wire `Spec`'s shape, the one `client.fetch` and `client.mint` take:
 *  the sentence and the groups move under `resolved`. */
function wireSpec({ sentence, entity_groups, ...spec }: ScenarioSpec): Spec {
  if (sentence === undefined && entity_groups === undefined) return spec;
  return {
    ...spec,
    // The fetch reads only these two members of Search's reading.
    resolved: {
      ...(sentence === undefined ? {} : { rendered_sentence: sentence }),
      ...(entity_groups === undefined ? {} : { entity_groups }),
    },
  };
}

/** A scenario record, its fetch and mint specs read into the wire `Spec`'s shape. */
async function readScenario(file: string): Promise<Scenario> {
  const record = JSON.parse(await readFile(scenarioUrl(file), "utf8")) as Scenario;
  const call = record.call.map((step) =>
    (step.op === "fetch" || step.op === "mint" || step.op === "newest_version") &&
    step.spec !== undefined
      ? { ...step, spec: wireSpec(step.spec as ScenarioSpec) }
      : step,
  );
  return { ...record, call };
}

/** Every scenario record in the contract. */
export async function scenarios(): Promise<Scenario[]> {
  const files = (await readdir(scenarioUrl(""))).filter((file) => file.endsWith(".json"));
  const records = await Promise.all(files.map(readScenario));
  assert.ok(records.length > 0, "the contract holds no scenarios");
  return records;
}

export const scenario = (name: string): Promise<Scenario> => readScenario(`${name}.json`);

export const scenarioBytes = async (file: string): Promise<Uint8Array<ArrayBuffer>> =>
  Uint8Array.from(await readFile(scenarioUrl(file)));

/** A scenario with no exchanges, whose replay fails any request. */
export const NO_EXCHANGES: Scenario = {
  name: "no-exchanges",
  description: "Any request fails the replay.",
  origin: { kind: "synthetic", derived_from: "none" },
  call: [],
  exchanges: [],
  expect: [],
};

/** A scenario's step, checked to be the operation the test reads it as. */
export function stepOf<TOp extends Step["op"]>(
  record: Scenario,
  index: number,
  op: TOp,
): Extract<Step, { op: TOp }> {
  const step = record.call[index];
  assert.equal(step?.op, op, `${record.name}: step ${index}`);
  return step as Extract<Step, { op: TOp }>;
}

/** The base URL a scenario was recorded at: its own, or for a synthetic scenario the
 *  recording's it derives from. */
export function recordedBaseUrl(record: Scenario): string {
  let { origin } = record;
  while (origin.kind === "synthetic") {
    const parent = JSON.parse(
      readFileSync(scenarioUrl(`${origin.derived_from}.json`), "utf8"),
    ) as Scenario;
    origin = parent.origin;
  }
  return origin.base_url;
}

/** The URL a recorded request went to, under the replay's base URL. */
function expectedUrl(base: URL, request: Exchange["request"]): string {
  if (request.url !== undefined) return new URL(request.url).href;
  if (request.origin_path !== undefined) return new URL(request.origin_path, base.origin).href;
  return new URL(`${base.pathname.replace(/\/$/, "")}${request.path ?? ""}`, base.origin).href;
}

/**
 * A transport whose `fetch` answers a scenario's exchanges in order, checking each request's
 * method, URL and listed JSON members against the record. A request on the API, a `path` or an
 * `origin_path`, carries `X-DFO-Client` and the replay's key, and a `url` request on the storage
 * host carries no header at all, `X-DFO-Client` included; a replay whose `options` name another
 * key skips the key check. Sleeps advance a fake clock and are
 * recorded, not waited: `waits` holds every sleep, `pendingWaits` the sleeps that follow a 202
 * from the analysis route, and `retryWaits` the sleeps that are neither those nor a long build's
 * poll wait. A poller records each poll wait just before it sleeps it, so a sleep is a poll wait
 * when the long builds' poll waits grew since the last sleep. `lastJson` gives the JSON body of
 * the last response served. `remaining` lists the exchanges no request reached. A recorded scenario's request posts exactly the body members
 * the record lists. The replay serves the scenario at `options.baseUrl`, `REPLAY_BASE_URL` when
 * it names none, and a response body or header that names the recorded API origin names the
 * replay's origin instead, as the server under the replay's base URL would. `options` override
 * the transport's; a `fetch` among them replaces the replay.
 */
export function replay(
  record: Scenario,
  options: TransportOptions = {},
): {
  transport: Transport;
  waits: number[];
  retryWaits: number[];
  pendingWaits: number[];
  lastJson: () => unknown;
  remaining: () => Exchange[];
  urls: string[];
} {
  const configuredBase = new URL(options.baseUrl ?? REPLAY_BASE_URL);
  const base = ["", "/v2"].includes(configuredBase.pathname.replace(/\/+$/, ""))
    ? new URL("/api/v1", configuredBase.origin)
    : configuredBase;
  const recorded =
    record.exchanges.length === 0 ? base.origin : new URL(recordedBaseUrl(record)).origin;
  const onReplayOrigin = (text: string): string =>
    text.replaceAll(`${recorded}/`, `${base.origin}/`);
  const queue = [...record.exchanges];
  const waits: number[] = [];
  const retryWaits: number[] = [];
  const pendingWaits: number[] = [];
  const urls: string[] = [];
  let answered: Exchange | undefined;
  const longBuilds: LongBuild[] = [];
  let pollWaitsSeen = 0;
  let clock = 0;
  const fetch: typeof globalThis.fetch = async (input, init = {}) => {
    const url = input instanceof URL ? input.href : input instanceof Request ? input.url : input;
    urls.push(url);
    const exchange = queue.shift();
    assert.ok(exchange, `${record.name}: unexpected request ${init.method ?? "GET"} ${url}`);
    answered = exchange;
    const { request, response } = exchange;
    assert.equal(init.method ?? "GET", request.method, `${record.name}: method of ${url}`);
    assert.equal(url, expectedUrl(base, request), `${record.name}: request URL`);
    const sentHeaders = new Headers(init.headers);
    assert.equal(
      sentHeaders.get(CLIENT_HEADER),
      request.url === undefined ? ownIdentity() : null,
      `${record.name}: ${url} names the client only on the API`,
    );
    if (options.apiKey === undefined) {
      if (request.url === undefined) {
        assert.equal(
          sentHeaders.get("authorization"),
          `Bearer ${REPLAY_KEY}`,
          `${record.name}: ${url} carries the key`,
        );
      } else {
        assert.deepEqual([...sentHeaders], [], `${record.name}: ${url} is bare`);
      }
    }
    if (request.json !== undefined) {
      assert.equal(typeof init.body, "string", `${record.name}: ${url} has no JSON body`);
      const sent = JSON.parse(init.body as string) as Json;
      for (const [key, value] of Object.entries(request.json)) {
        assert.deepEqual(sent[key], value, `${record.name}: ${url} body member ${key}`);
      }
      if (record.origin.kind === "recorded") {
        assert.deepEqual(
          Object.keys(sent).sort(),
          Object.keys(request.json).sort(),
          `${record.name}: ${url} body members`,
        );
      }
    }
    const body =
      response.body_file !== undefined
        ? await scenarioBytes(response.body_file)
        : response.json === undefined
          ? null
          : onReplayOrigin(JSON.stringify(response.json));
    const headers = new Headers(
      Object.fromEntries(
        Object.entries(response.headers ?? {}).map(([name, value]) => [
          name,
          onReplayOrigin(value),
        ]),
      ),
    );
    return new Response(body, { status: response.status, headers });
  };
  const transport = new Transport({
    baseUrl: configuredBase.href,
    dataApi: "v1",
    apiKey: REPLAY_KEY,
    env: envFrom({}),
    readCredentialsFile: () => null,
    fetch,
    now: () => clock,
    sleep: (ms) => {
      waits.push(ms);
      const pollWaits = longBuilds.reduce((sum, build) => sum + build.pollWaits.length, 0);
      const pending = answered?.request.path === ANALYSIS_PATH && answered.response.status === 202;
      if (pollWaits === pollWaitsSeen) (pending ? pendingWaits : retryWaits).push(ms);
      pollWaitsSeen = pollWaits;
      clock += ms;
      return Promise.resolve();
    },
    onWarning: () => undefined,
    ...options,
    onLongBuild: (build) => {
      longBuilds.push(build);
      options.onLongBuild?.(build);
    },
  });
  return {
    transport,
    waits,
    retryWaits,
    pendingWaits,
    lastJson: () => answered?.response.json,
    remaining: () => [...queue],
    urls,
  };
}
