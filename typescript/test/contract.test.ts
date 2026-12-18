// Replays every scenario in `contract/scenarios` through `clientOver(transport)` under its
// recorded base URL and under each of `REPLAY_BASE_URLS`, one step at a time, and checks every
// member of each step's expected outcome. A member this replay does not know fails the scenario,
// so a contract that grows an expectation fails here until the replay checks it. Every recorded exchange must be requested. A step's retry waits and warnings are
// checked on every outcome, as none when the outcome gives none. Each scenario starts as a fresh
// process does, with no warning emitted.
import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { isDeepStrictEqual } from "node:util";

import { Answer, SearchWarning } from "../src/search/answer.ts";
import { gapNamed, onlyChoice } from "../src/search/choices.ts";
import type { ChoiceKey } from "../src/search/choices.ts";
import { askedCode } from "../src/search/structured.ts";
import { clientOver } from "../src/client.ts";
import type { Client } from "../src/client.ts";
import { Dataset } from "../src/datasets/dataset.ts";
import { analyse } from "../src/datasets/analysis.ts";
import type { Analysed } from "../src/datasets/analysis.ts";
import { newestVersion } from "../src/datasets/resolve.ts";
import { recipeOverTree } from "../src/datasets/recipe.ts";
import { StoredVersions } from "../src/datasets/stored-versions.ts";
import type { StoredTarget } from "../src/datasets/stored-versions.ts";
import type { FetchOptions, Narrowing } from "../src/datasets/fetch.ts";
import type { LongBuild } from "../src/datasets/operation.ts";
import { DatasetRef } from "../src/core/ref.ts";
import { isRecord, list } from "../src/core/json.ts";
import type { Transport } from "../src/http/transport.ts";
import { DfoError, isDfoError, VersionUnavailableError } from "../src/core/errors.ts";
import { CLIENT_CODE_CLASSES } from "../src/generated/client-codes.ts";
import { DataWarning, DfoWarning, forgetEmittedWarnings } from "../src/core/warnings.ts";
import { mint, resume } from "./builds.ts";
import type { StartedBuild } from "./builds.ts";
import { recordedBaseUrl, replay, REPLAY_BASE_URLS, scenarios } from "./replay.ts";
import type {
  AnswerSummary,
  LongBuildSummary,
  Outcome,
  Scenario,
  Step,
  StoredTargetJson,
} from "./replay.ts";

const all = await scenarios();

/** A `newest_version` step's version. */
type NewestVersion = { readonly newestVersion: string | null };

/** An `analysis` step's ready answer, as the client read it. */
type AnalysisReached = { readonly analysed: Analysed };

/** A `stored_versions` step's check, and the specs changed since its `built`, if it has one. */
type StoredReached = { readonly stored: StoredVersions; readonly changed?: string[] };

type Reached = Answer | Dataset | StartedBuild | NewestVersion | AnalysisReached | StoredReached;

/** A stored-versions target as the client takes it: a tree as a recipe that sends it. */
function storedTarget(target: StoredTargetJson): StoredTarget {
  if ("spec" in target) return target.spec;
  if ("ref" in target) return DatasetRef.fromJSON(target.ref);
  return recipeOverTree(target.tree);
}

const isStartedBuild = (reached: Reached | undefined): reached is StartedBuild =>
  reached !== undefined && "poller" in reached;

const WARNING_CLASSES = new Set(["SearchWarning", "DataWarning"]);

/** The step members a fetch reads, each with the call option it stands for. */
const CALL_OPTIONS = {
  window: "window",
  entities: "entities",
  facets: "facets",
  layout: "layout",
  strict: "strict",
  partial: "partial",
  party_totals: "partyTotals",
} as const;

/** The narrowing, layout, strictness and party-totals members a step sets, as call options. */
function callOptions(step: Narrowing & { layout?: unknown; strict?: unknown }) {
  const options: Record<string, unknown> = {};
  for (const [member, key] of Object.entries(CALL_OPTIONS)) {
    const value = (step as Record<string, unknown>)[member];
    if (value !== undefined) options[key] = value;
  }
  return options;
}

/** What a step issued beside its outcome: its warnings, the long builds it polled, its waits
 *  before retries other than polls and its waits after an analysis's 202s, in seconds, and the
 *  JSON body of the last response it read. */
type Observed = {
  warnings: unknown[];
  longBuilds: LongBuild[];
  retryWaits: number[];
  pendingWaits: number[];
  body?: unknown;
  /** A follow_source step's `followed`, which no other step gives. */
  followed?: AnswerSummary["followed"];
  /** A choose step's `chosen`, which no other step gives. */
  chosen?: AnswerSummary["chosen"];
};

type RawPart = Readonly<Record<string, unknown>>;

/** A member of `holder` as an object, or an empty one. */
const objectOf = (holder: unknown, name: string): RawPart => {
  const value = isRecord(holder) ? holder[name] : undefined;
  return isRecord(value) ? value : {};
};

/** What a sibling's choice or click leaves a part holding: its `status`, `spec_id`, `asked`,
 *  `origin`, source rows without their `request`, candidate set (spec_ids in order, `ordering`
 *  and `truncated`) and option keys (each no_data option's `label`, `mentions`, `entity_choice`
 *  and `data_query`). An absent member reads as null. */
function partReading(part: RawPart): unknown[] {
  const candidates = objectOf(part, "candidates");
  const rows = part["sources"];
  const specs = candidates["specs"];
  const options = objectOf(part, "no_data")["options"];
  return [
    part["status"] ?? null,
    objectOf(part, "spec")["spec_id"] ?? null,
    part["asked"] ?? null,
    part["origin"] ?? null,
    Array.isArray(rows)
      ? rows.map((row: unknown) => {
          if (!isRecord(row)) return row;
          return Object.fromEntries(Object.entries(row).filter(([key]) => key !== "request"));
        })
      : (rows ?? null),
    (Array.isArray(specs) ? specs : []).map((item: unknown) =>
      isRecord(item) ? (item["spec_id"] ?? null) : item,
    ),
    candidates["ordering"] ?? null,
    candidates["truncated"] ?? null,
    (Array.isArray(options) ? options : [])
      .filter(isRecord)
      .map((option) =>
        Object.fromEntries(
          ["label", "mentions", "entity_choice", "data_query"].map((key) => [
            key,
            option[key] ?? null,
          ]),
        ),
      ),
  ];
}

/** The `asked` of each ready entry a candidates part serves, by spec_id. */
const readingAsks = (part: RawPart): Map<string, unknown> =>
  new Map(
    Object.entries(objectOf(part, "reading_entries")).flatMap(([specId, entry]) =>
      isRecord(entry) ? [[specId, entry["asked"] ?? null]] : [],
    ),
  );

/** The series code each part of `answer` is checked against: the codes a choice or follow
 *  carried into it, else each part's asked code. */
const checks = (answer: Answer): readonly (string | null)[] => {
  const written = answer.toJSON();
  return "codes" in written ? written.codes : answer.parts.map(askedCode);
};

/** The index of each part other than `part` whose reading (`partReading`), ready entries'
 *  `asked` or series code differs between the two answers, or that only one of them holds, as
 *  the API repository's `contract/tools/validate_client_contract.py` `changed_parts` gives it. The series codes are
 *  those each answer checks its parts against, so the client's own carried codes are compared. */
function changedParts(before: Answer, after: Answer, part: number): number[] {
  const held = checks(before);
  const codes = checks(after);
  const count = Math.max(before.parts.length, after.parts.length);
  return Array.from({ length: count }, (_, index) => index).filter((index) => {
    if (index === part) return false;
    const was = before.parts[index];
    const is = after.parts[index];
    if (was === undefined || is === undefined) return true;
    const asks = readingAsks(was);
    const kept = readingAsks(is);
    return (
      !isDeepStrictEqual(partReading(was), partReading(is)) ||
      [...asks.keys()].some(
        (specId) => kept.has(specId) && !isDeepStrictEqual(asks.get(specId), kept.get(specId)),
      ) ||
      held[index] !== codes[index]
    );
  });
}

/** What a click on a row of part `part` of `before` made of `after`: the key of the one row the
 *  followed part marks current, or null when none or several are, and `changedParts`. */
function followed(before: Answer, after: Answer, part: number): AnswerSummary["followed"] {
  const marked = (after.facts[part]?.sources ?? []).flatMap((row, index) =>
    row.current ? [list(after.parts[part]!["sources"])[index]] : [],
  );
  const key = marked.length === 1 && isRecord(marked[0]) ? marked[0]["key"] : undefined;
  return {
    current_source: typeof key === "string" ? key : null,
    changed_parts: changedParts(before, after, part),
  };
}

/** What a choice on `before`, naming `part` or none, made of `after`: `changedParts` beside
 *  the part whose gap it settled. */
function chosen(
  before: Answer,
  after: Answer,
  part: ChoiceKey | undefined,
): AnswerSummary["chosen"] {
  const gap = part === undefined ? onlyChoice(before) : gapNamed(before, part);
  return { changed_parts: changedParts(before, after, gap.partIndex) };
}

/** A long build as the contract states it, its waits in seconds. */
const longBuildSummary = (build: LongBuild): LongBuildSummary => ({
  operation_id: build.operationId ?? "",
  poll_waits: build.pollWaits.map((ms) => ms / 1000),
  resubmissions: build.resubmissions,
});

/** Runs one step from the previous step's outcome. */
async function run(
  client: Client,
  transport: Transport,
  step: Step,
  previous: Reached | undefined,
): Promise<Reached> {
  switch (step.op) {
    case "search":
      return client.search(step.question);
    case "choose":
      assert.ok(previous instanceof Answer, "a choice follows an answer");
      return previous.choose(step.option, step.part === undefined ? {} : { part: step.part });
    case "follow_source":
      assert.ok(previous instanceof Answer, "a click on a source row follows an answer");
      return previous.follow(step.source, { part: step.part });
    case "fetch": {
      const { spec, ref, ...rest } = step;
      const options = callOptions(rest) as FetchOptions;
      if (ref !== undefined) return client.fetch(DatasetRef.fromJSON(ref), options);
      if (spec !== undefined) return client.fetch(spec, options);
      assert.ok(previous instanceof Answer, "a fetch of no spec or ref follows an answer");
      return previous.fetch(options);
    }
    case "newest_version":
      return {
        newestVersion: await newestVersion(transport, step.spec.spec_id, { deadline: Infinity }),
      };
    // The client has no mint or operation call: a fetch waits. These steps drive the poller
    // under it, as `newest_version` drives the version lookup.
    case "mint":
      return mint(transport, step.spec, step.layout, step.party_totals);
    case "operation":
      return resume(transport, step.operation_id, step.layout);
    case "result":
      assert.ok(isStartedBuild(previous), "a result follows a mint");
      return previous.result();
    // `client.analysis` and `runRecipe` read the frame after the post, which the scenario does
    // not record, so the step drives the post and its 202 loop alone.
    case "analysis": {
      const body = {
        tree: step.tree,
        latest: step.latest ?? false,
        ...(step.include === undefined ? {} : { include: step.include }),
      };
      return { analysed: await analyse(transport, body, { deadline: Infinity }) };
    }
    // The step's `built` is an earlier check's saved form, read back as a page reads it.
    case "stored_versions": {
      const stored = await client.storedVersions(step.targets.map(storedTarget));
      if (step.built === undefined) return { stored };
      return { stored, changed: stored.changedSince(StoredVersions.fromJSON(step.built)) };
    }
    default:
      assert.fail(`the replay does not know the step ${JSON.stringify(step)}`);
  }
}

/** The number of series an embedded manifest's `left_out` lists, or null when it is null. */
function leftOutSeries(manifest: Readonly<Record<string, unknown>>): number | null {
  const leftOut = manifest["left_out"];
  return Array.isArray(leftOut) ? leftOut.length : null;
}

/** The members every outcome may give, with the value a step that gives none has. */
const STEP_MEMBERS = { retry_waits: [], warnings: [] };

/** The codes of the warnings a step's API responses issued: every warning but a
 *  `SearchWarning` or a `DataWarning`, which come from an answer or a manifest. */
const responseWarnings = (warnings: readonly unknown[]): (string | null)[] =>
  warnings
    .filter(
      (warning): warning is DfoWarning =>
        warning instanceof DfoWarning &&
        !(warning instanceof SearchWarning) &&
        !(warning instanceof DataWarning),
    )
    .map((warning) => warning.code);

/** Checks each expected member against the value the step reached for it, failing on a member
 *  the replay does not know, and the step's retry waits and warnings, which an outcome that
 *  leaves them out expects none of. */
function checkMembers(
  name: string,
  expected: Record<string, unknown>,
  reached: Record<string, unknown>,
  observed: Observed,
): void {
  const step = {
    retry_waits: observed.retryWaits,
    warnings: responseWarnings(observed.warnings),
  };
  for (const [member, none] of Object.entries(STEP_MEMBERS)) {
    assert.deepEqual(
      step[member as keyof typeof step],
      expected[member] ?? none,
      `${name}: ${member}`,
    );
  }
  for (const [member, want] of Object.entries(expected)) {
    if (Object.hasOwn(STEP_MEMBERS, member)) continue;
    assert.ok(
      Object.hasOwn(reached, member),
      `${name}: the replay does not know the expected member ${member}`,
    );
    assert.deepEqual(reached[member], want, `${name}: ${member}`);
  }
}

function checkAnswer(
  answer: Answer,
  expected: Record<string, unknown>,
  name: string,
  observed: Observed,
): void {
  checkMembers(
    name,
    expected,
    {
      kind: answer.kind,
      status: answer.status,
      sentence: answer.sentence,
      complete: answer.complete,
      specs: answer.specs.map((spec) => spec.spec_id),
      gaps: answer.gaps.map((gap) => ({
        part: gap.partIndex,
        kind: gap.kind,
        options: gap.options.length,
      })),
      ...(observed.followed === undefined ? {} : { followed: observed.followed }),
      ...(observed.chosen === undefined ? {} : { chosen: observed.chosen }),
    },
    observed,
  );
  assert.equal(
    observed.followed === undefined,
    expected["followed"] === undefined,
    `${name}: followed`,
  );
  assert.equal(observed.chosen === undefined, expected["chosen"] === undefined, `${name}: chosen`);
}

/** Checks a dataset, its decoded rows included. */
async function checkDataset(
  dataset: Dataset,
  expected: Record<string, unknown>,
  name: string,
  observed: Observed,
): Promise<void> {
  const rows = await dataset.toRows();
  assert.equal(rows.length, dataset.rowCount, `${name}: decoded rows`);
  assert.deepEqual(Object.keys(rows[0] ?? {}), dataset.columns, `${name}: decoded columns`);
  const partRows = new Map<string, number>();
  for (const row of rows) {
    const part = row["part"] as string;
    partRows.set(part, (partRows.get(part) ?? 0) + 1);
  }
  // An entry keeps `provenance` as served, null included, and leaves it out where the manifest
  // does, and gives `kept_in` where the manifest does. The outcome leaves the key out when no
  // member's manifest names totals, so its absence is checked too.
  const partyTotals = dataset.partyTotalsLeftOut.map(
    ({ specId, role, entities, provenance, everyProvenance, keptIn }) => ({
      spec_id: specId,
      role,
      entities: [...entities],
      ...(everyProvenance ? {} : { provenance }),
      ...(keptIn.length === 0
        ? {}
        : {
            kept_in: keptIn.map(({ series, timePeriods }) => ({
              series: { ...series },
              time_periods: [...timePeriods],
            })),
          }),
    }),
  );
  assert.deepEqual(
    partyTotals.length === 0 ? undefined : partyTotals,
    expected["party_totals_left_out"],
    `${name}: party_totals_left_out`,
  );
  checkMembers(
    name,
    expected,
    {
      rows: dataset.rowCount,
      columns: dataset.columns,
      complete: dataset.complete,
      members: dataset.members.map((member) => ({
        parts: [...member.parts],
        spec_id: member.spec.spec_id,
        content_version: member.contentVersion,
        sentence: member.sentence,
      })),
      missing: dataset.missing.map((gap) => ({ part: gap.partIndex, kind: gap.kind })),
      part_rows: [...partRows].map(([part, count]) => ({ part, rows: count })),
      party_totals_left_out: partyTotals,
      search_warning: observed.warnings.some((warning) => warning instanceof SearchWarning),
      long_builds: observed.longBuilds.map(longBuildSummary),
    },
    observed,
  );
}

/** Checks a refusal's class and code, and a `VersionUnavailableError`'s newest version. A
 *  strict fetch throws a `SearchWarning` or a `DataWarning`, each a `DfoWarning`; a
 *  `SearchWarning`'s code is null when the readings differ in several ways. */
function checkError(
  error: unknown,
  expected: Record<string, unknown>,
  name: string,
  observed: Observed,
): void {
  assert.ok(isDfoError(error) || error instanceof DfoWarning, `${name}: ${String(error)}`);
  if (!WARNING_CLASSES.has(String(expected["class"]))) {
    assert.ok(error instanceof DfoError, `${name}: ${String(error)}`);
  }
  checkMembers(
    name,
    expected,
    {
      class: error.name,
      code: error.code,
      trace_id: error.traceId,
      ...(error instanceof VersionUnavailableError ? { newest_version: error.newestVersion } : {}),
      long_builds: observed.longBuilds.map(longBuildSummary),
    },
    observed,
  );
}

/** Checks a step's outcome; the outcome's own kind must be one the replay knows. */
async function checkOutcome(
  reached: Reached,
  expected: Outcome,
  name: string,
  observed: Observed,
): Promise<void> {
  const [kind, ...extra] = Object.keys(expected);
  assert.deepEqual(extra, [], `${name}: an outcome names one kind`);
  if ("answer" in expected) {
    assert.ok(reached instanceof Answer, `${name}: gave an answer`);
    checkAnswer(reached, expected.answer, name, observed);
    return;
  }
  if ("dataset" in expected) {
    assert.ok(reached instanceof Dataset, `${name}: gave a dataset`);
    return checkDataset(reached, expected.dataset, name, observed);
  }
  if ("operation" in expected) {
    assert.ok(isStartedBuild(reached), `${name}: gave an operation`);
    checkMembers(
      name,
      expected.operation,
      {
        operation_id: reached.poller.operationId,
        status: reached.poller.status,
      },
      observed,
    );
    return;
  }
  if ("analysis" in expected) {
    assert.ok("analysed" in reached, `${name}: gave an analysis`);
    const { member, summed, freshness, manifest } = reached.analysed;
    const body = (observed.body ?? {}) as Record<string, unknown>;
    const pendingWaits = observed.pendingWaits;
    assert.deepEqual(
      pendingWaits.length === 0 ? undefined : pendingWaits,
      expected.analysis.pending_waits,
      `${name}: pending_waits`,
    );
    checkMembers(
      name,
      expected.analysis,
      {
        spec_id: member.spec.spec_id,
        content_version: member.contentVersion,
        rows: body["rows"],
        stat_vars_summed: summed.map(({ specId, contentVersion, count }) => ({
          spec_id: specId,
          content_version: contentVersion,
          count,
        })),
        // The client keeps no `derived_roots`; the replay reads the body.
        derived_roots: body["derived_roots"] ?? [],
        pending_waits: pendingWaits,
        ...(freshness === undefined ? {} : { freshness }),
        ...(manifest === undefined ? {} : { left_out_series: leftOutSeries(manifest) }),
      },
      observed,
    );
    return;
  }
  if ("stored_versions" in expected) {
    assert.ok("stored" in reached, `${name}: gave stored versions`);
    const { stored, changed } = reached;
    assert.deepEqual(changed, expected.stored_versions.changed, `${name}: changed`);
    checkMembers(
      name,
      expected.stored_versions,
      { heads: stored.toJSON().heads, changed },
      observed,
    );
    return;
  }
  if ("newest_version" in expected) {
    assert.ok("newestVersion" in reached, `${name}: gave a newest version`);
    checkMembers(
      name,
      expected.newest_version,
      {
        content_version: reached.newestVersion,
      },
      observed,
    );
    return;
  }
  assert.fail(`${name}: the replay does not know the outcome ${kind}`);
}

/** Replays a scenario step by step. With `revive`, each answer a step reads goes through
 *  `toJSON`, `JSON.stringify` and `Answer.fromJSON` first, as an answer a web page posts back. */
async function replayScenario(record: Scenario, baseUrl?: string, revive = false): Promise<void> {
  assert.equal(record.expect.length, record.call.length, `${record.name}: one outcome per step`);
  forgetEmittedWarnings();
  const observed: Observed = { warnings: [], longBuilds: [], retryWaits: [], pendingWaits: [] };
  const { transport, retryWaits, pendingWaits, lastJson, remaining } = replay(record, {
    ...(baseUrl === undefined ? {} : { baseUrl }),
    onWarning: (warning) => observed.warnings.push(warning),
    onLongBuild: (build) => observed.longBuilds.push(build),
  });
  const client = clientOver(transport);
  let previous: Reached | undefined;
  for (const [index, step] of record.call.entries()) {
    const expected = record.expect[index]!;
    const name = `${record.name}: step ${index} (${step.op})`;
    observed.warnings.length = 0;
    observed.longBuilds.length = 0;
    const retriesBefore = retryWaits.length;
    const pendingBefore = pendingWaits.length;
    // The answer as Search gave it: the answer format cuts members such as `asked` and
    // `origin`, which `changedParts` compares.
    const before = previous;
    if (revive && previous instanceof Answer) {
      previous = Answer.fromJSON(JSON.stringify(previous), client);
    }
    let reached: Reached;
    try {
      reached = await run(client, transport, step, previous);
    } catch (error) {
      observed.retryWaits = retryWaits.slice(retriesBefore).map((ms) => ms / 1000);
      observed.pendingWaits = pendingWaits.slice(pendingBefore).map((ms) => ms / 1000);
      if (!("error" in expected)) throw error;
      checkError(error, expected.error, name, observed);
      assert.deepEqual(observed.pendingWaits, [], `${name}: pending_waits on an error`);
      continue;
    }
    observed.retryWaits = retryWaits.slice(retriesBefore).map((ms) => ms / 1000);
    observed.pendingWaits = pendingWaits.slice(pendingBefore).map((ms) => ms / 1000);
    observed.body = lastJson();
    observed.followed =
      step.op === "follow_source" && before instanceof Answer && reached instanceof Answer
        ? followed(before, reached, step.part)
        : undefined;
    observed.chosen =
      step.op === "choose" && before instanceof Answer && reached instanceof Answer
        ? chosen(before, reached, step.part)
        : undefined;
    assert.ok(!("error" in expected), `${name}: expected ${JSON.stringify(expected)}`);
    await checkOutcome(reached, expected, name, observed);
    previous = reached;
  }
  assert.deepEqual(remaining(), [], `${record.name}: exchanges left unrequested`);
}

describe("every contract scenario", () => {
  for (const record of all) {
    const baseUrls = { recorded: recordedBaseUrl(record), ...REPLAY_BASE_URLS };
    for (const [form, baseUrl] of Object.entries(baseUrls)) {
      test(`${record.name} at the ${form} base URL`, () => replayScenario(record, baseUrl));
    }
  }
});

// An answer revived from its JSON chooses, follows a source and fetches as the original does: the
// replay checks every request it posts against the recorded one, and every outcome against the
// expected one.
describe("an answer revived from JSON replays every scenario that reads an answer", () => {
  const reading = all.filter((record) =>
    record.call.some(
      (step) =>
        step.op === "choose" ||
        step.op === "follow_source" ||
        (step.op === "fetch" && !step.spec && !step.ref),
    ),
  );
  for (const op of ["choose", "follow_source"]) {
    assert.ok(
      reading.some((record) => record.call.some((step) => step.op === op)),
      `a scenario that reads an answer has a ${op} step`,
    );
  }
  for (const record of reading) {
    test(record.name, () => replayScenario(record, undefined, true));
  }
});

/** The client codes of errors that describe a response; every other client code describes the
 *  caller's input or a storage-host fetch. A server's code always describes its refusal. */
const DESCRIBING_CODES = new Set([
  "unexpected_response",
  "contract_violation",
  "answer_declined",
  "answer_incomplete",
  "refusal_without_code",
]);

const describesResponse = (error: DfoError | DfoWarning): boolean =>
  error instanceof DfoWarning ||
  (error.code !== null &&
    (!Object.hasOwn(CLIENT_CODE_CLASSES, error.code) || DESCRIBING_CODES.has(error.code)));

// Each API response of an error scenario gains its own x-dfo-trace-id where it names none, so
// every error that describes a response must carry the trace id of the last API response the
// client read before raising it: the refusal, the body it read, or for an error about a held
// answer, the Search response that answered it. Any other error carries none.
describe("every error carries the trace id of the response it describes", () => {
  const traced = (index: number): string => (index + 1).toString(16).padStart(32, "a");
  for (const original of all.filter((record) =>
    record.expect.some((outcome) => "error" in outcome),
  )) {
    test(original.name, async () => {
      const record = structuredClone(original);
      for (const [index, { request, response }] of record.exchanges.entries()) {
        const body = response.json as { trace_id?: unknown } | undefined;
        const named = response.headers?.["x-dfo-trace-id"] ?? body?.trace_id;
        if (request.url === undefined && named === undefined) {
          response.headers = { ...response.headers, "x-dfo-trace-id": traced(index) };
        }
      }
      forgetEmittedWarnings();
      const { transport, urls } = replay(record, { onWarning: () => undefined });
      const client = clientOver(transport);
      let previous: Reached | undefined;
      for (const [index, step] of record.call.entries()) {
        const expected = record.expect[index]!;
        try {
          previous = await run(client, transport, step, previous);
          continue;
        } catch (error) {
          if (!("error" in expected)) throw error;
          assert.ok(isDfoError(error) || error instanceof DfoWarning, String(error));
          const read = record.exchanges
            .slice(0, urls.length)
            .findLastIndex((exchange) => exchange.request.url === undefined);
          const lastRead = read === -1 ? null : record.exchanges[read]!;
          const want =
            expected.error.trace_id ??
            (describesResponse(error) && lastRead !== null
              ? (lastRead.response.headers?.["x-dfo-trace-id"] ?? null)
              : null);
          assert.equal(error.traceId, want, `${record.name}: step ${index} trace id`);
        }
      }
    });
  }
});

describe("an error's trace id is the one of the response it describes", () => {
  const BODY_TRACE = "b".repeat(32);
  const HEADER_TRACE = "c".repeat(32);
  type Row = {
    name: string;
    scenario: string;
    edit: (record: Scenario) => void;
    code: string;
    traceId: string;
  };
  const named = (record: Scenario, index: number): void => {
    const { response } = record.exchanges[index]!;
    response.headers = { ...response.headers, "x-dfo-trace-id": HEADER_TRACE };
  };
  const rows: Row[] = [
    {
      name: "a stored version answered as another version",
      scenario: "fetch-ref",
      edit: (record) => {
        record.exchanges = record.exchanges.slice(0, 1);
        named(record, 0);
        (record.exchanges[0]!.response.json as Record<string, unknown>)["content_version"] =
          `cv_${"0".repeat(32)}`;
      },
      code: "contract_violation",
      traceId: HEADER_TRACE,
    },
    {
      name: "an operation resource without its status, by its body's trace id over the header",
      scenario: "fetch-spec-async-build",
      edit: (record) => {
        record.exchanges = record.exchanges.slice(0, 1);
        named(record, 0);
        const resource = record.exchanges[0]!.response.json as Record<string, unknown>;
        resource["trace_id"] = BODY_TRACE;
        delete (resource["operation"] as Record<string, unknown>)["status"];
      },
      code: "contract_violation",
      traceId: BODY_TRACE,
    },
  ];
  for (const row of rows) {
    test(row.name, async () => {
      const record = structuredClone(all.find((each) => each.name === row.scenario)!);
      row.edit(record);
      const { transport, remaining } = replay(record, { onWarning: () => undefined });
      const client = clientOver(transport);
      const steps = record.call;
      let previous: Reached | undefined;
      for (const step of steps.slice(0, -1))
        previous = await run(client, transport, step, previous);
      await assert.rejects(run(client, transport, steps.at(-1)!, previous), {
        code: row.code,
        traceId: row.traceId,
      });
      assert.deepEqual(remaining(), []);
    });
  }
});

describe("the replay refuses what it cannot check", () => {
  const definite = all.find((record) => record.name === "answer-definite-fetch")!;
  const edited = (edit: (record: Scenario) => void): Scenario => {
    const copy = structuredClone(definite);
    edit(copy);
    return copy;
  };

  test("an expected member it does not know", async () => {
    const record = edited((copy) => {
      Object.assign((copy.expect[0] as { answer: object }).answer, { labels: [] });
    });
    await assert.rejects(replayScenario(record), /does not know the expected member/);
  });

  test("an outcome it does not know", async () => {
    const record = edited((copy) => {
      copy.expect[1] = { table: {} } as unknown as Outcome;
    });
    await assert.rejects(replayScenario(record), /does not know the outcome table/);
  });

  test("a step it does not know", async () => {
    const record = edited((copy) => {
      copy.call[0] = { op: "explain" } as unknown as Step;
    });
    await assert.rejects(replayScenario(record), /does not know the step/);
  });
});

describe("an analysis counts its pending waits apart from its retries", () => {
  test("a 202 before the 200 is waited as its Retry-After and given as pending_waits", async () => {
    const record = structuredClone(all.find((each) => each.name === "analysis-rank-partitioned")!);
    const ready = record.exchanges[0]!;
    record.exchanges.unshift({
      request: ready.request,
      response: {
        status: 202,
        headers: { "content-type": "application/json", "retry-after": "7" },
        json: { status: "pending", retry_after_s: 30 },
      },
    });
    (record.expect[0] as { analysis: { pending_waits?: number[] } }).analysis.pending_waits = [7];
    await replayScenario(record);
  });
});
