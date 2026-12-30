// The live journey against `DFO_BASE_URL`, the DFO API's `/v2`, through the package's public
// surface. Each step asserts on what the wire carries: codes, ids, digests, row counts and years.
// The place choice skips with what the server served when it offers no option. The client sends no
// key, so step 13 checks that a pin asks for one.
//
//   DFO_BASE_URL=https://.../v2 pnpm test:e2e
//
// `DFO_E2E_DIR` names a directory both clients share: this suite writes `ref-typescript.json` and
// `provenance-typescript.json` there, and reads `ref-python.json` and `provenance-python.json`
// when the Python suite has written them.
//
// `DFO_E2E_ID_TOKEN`, when set, is a Google ID token the client sends, for a target Cloud Run keeps
// private.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { describe, test } from "node:test";

import { Ajv2020 } from "ajv/dist/2020.js";

import {
  AuthenticationError,
  IncompleteAnswerError,
  InvalidRequestError,
  NotFoundError,
} from "../../src/errors.ts";
import { analysis, Client, Dataset, DatasetRef, Provenance } from "../../src/index.ts";
import type { Answer } from "../../src/index.ts";
import { isVersionMember } from "../../src/types.ts";
import type { Row } from "../../src/types.ts";
import { contractJson, idTokenHeaders } from "../support.ts";

const baseUrl = process.env["DFO_BASE_URL"];
if (baseUrl === undefined || baseUrl === "") {
  throw new Error("Set DFO_BASE_URL to the API's base URL, such as https://<host>/v2.");
}
const e2eDir = process.env["DFO_E2E_DIR"];

/** One request the client made and the JSON the server answered with. */
type Exchange = { method: string; url: string; json: unknown };

const wire: Exchange[] = [];

/** The platform's fetch, recording every exchange; JSON bodies are read from a clone. */
const recording: typeof fetch = async (input, init) => {
  const url = input instanceof URL ? input.href : input instanceof Request ? input.url : input;
  const response = await fetch(input, init);
  const isJson = response.headers.get("content-type")?.includes("json") === true;
  const json: unknown = isJson ? await response.clone().json() : null;
  wire.push({ method: init?.method ?? "GET", url, json });
  return response;
};

const client = new Client({
  baseUrl,
  apiKey: false,
  fetch: recording,
  headers: idTokenHeaders(),
});

/** The exchanges made while `run` ran. */
async function exchangesOf<T>(run: () => Promise<T>): Promise<{ value: T; exchanges: Exchange[] }> {
  const start = wire.length;
  const value = await run();
  return { value, exchanges: wire.slice(start) };
}

/** The fields of an answer's part the steps read from the wire. */
type WirePart = {
  status: string;
  question?: string;
  dataset?: { id: string };
  names?: { kind: string; text: string; exact?: boolean; node?: string }[];
  candidates?: { dataset: { id: `spec_${string}` } }[];
  refusal?: { code: string };
};

const wireParts = (answer: Answer): WirePart[] =>
  (JSON.parse(JSON.stringify(answer.raw)) as { parts: WirePart[] }).parts;

/** The fields of a stored version's facts the steps read. */
type Facts = {
  id: string;
  dataset: { id: string };
  sentence: string;
  coverage: { rows: number };
  files: Record<string, { sha256?: string }>;
  retention: string;
  expires_at?: string | null;
  inputs?: Record<string, string>;
};

/** The dataset and version ids the one member of `data.ref` names. */
function versionOf(data: Dataset): [dataset: string, version: string] {
  const [member] = data.ref.members;
  assert.ok(member && isVersionMember(member) && data.ref.members.length === 1);
  return [member.dataset, member.version];
}

/** What the server says of the stored version `data` holds. */
async function factsOf(data: Dataset): Promise<Facts> {
  const [dataset, version] = versionOf(data);
  return (await client.request("GET", `/datasets/${dataset}/versions/${version}`)).json() as Facts;
}

/** What the server says a dataset holds. A version's sentence is its title, which states no years
 *  and no unit, so they are read here. */
async function definitionOf(dataset: string): Promise<Record<string, unknown>> {
  const body = (await client.request("GET", `/datasets/${dataset}`)).json();
  return (body as { definition: Record<string, unknown> }).definition;
}

const versions = (data: Dataset): string[][] =>
  data.members.map((member) => [member.spec.spec_id, member.contentVersion, member.digest]);

const sha256 = (bytes: Uint8Array): string =>
  `sha256:${createHash("sha256").update(bytes).digest("hex")}`;

// A period starts with its year.
const yearOf = (row: Row): number => Number(`${row["time_period"] as string | number}`.slice(0, 4));

/** Each row's year and value, in an order both sides of a comparison share. */
const valuesOf = (rows: readonly Row[]): [year: number, value: number][] =>
  rows
    .map((row): [number, number] => [yearOf(row), Number(row["value"])])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);

/** The error a promise rejects with; the step fails when it resolves. */
async function rejection(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  return assert.fail("the call resolved");
}

/** Validates a provenance record against the contract's schema, with the schemas it names. */
async function provenanceValidator() {
  const ajv = new Ajv2020({ strict: false, allErrors: true });
  for (const name of ["actions", "dataset-ref", "saved-file", "stored-versions"]) {
    ajv.addSchema(await contractJson<object>(`${name}.schema.json`));
  }
  const schema = await contractJson<{ $id: string }>("provenance.schema.json");
  // Some revisions of the contract take the gap kinds from this schema. Ajv resolves every
  // reference as it compiles, and no gap kind is checked here, since the dataset lacks nothing.
  ajv.addSchema({
    $id: schema.$id.replace("provenance.schema.json", "scenario.schema.json"),
    $defs: { gap_kind: { type: "string" } },
  });
  return ajv.compile(schema);
}

const FRAME_COLUMNS = ["stat_var", "time_period", "value", "unit"];
const SPEC_ID = /^spec_[0-9a-f]{32}$/;
const CONTENT_VERSION = /^cv_[0-9a-f]{32}$/;
const STEP_TIMEOUT = 300_000;

// State the later steps read from the earlier ones.
let health: Answer | undefined;
let healthData: Dataset | undefined;

describe(`the journey against ${baseUrl}`, { concurrency: false }, () => {
  test("1. a definite answer carries the wire's sentence", { timeout: STEP_TIMEOUT }, async () => {
    const { value: answer, exchanges } = await exchangesOf(() =>
      client.search("ODA disbursements from Germany to Nigeria for basic health care"),
    );
    const search = exchanges.find(({ url }) => new URL(url).pathname.endsWith("/search/resolve"));
    assert.ok(search, "the search posted to /search/resolve");
    const body = search.json as { status: string; sentence: string; parts: WirePart[] };
    assert.equal(body.status, "definite");
    assert.equal(answer.status, "definite");
    assert.ok(answer.complete);
    assert.equal(answer.sentence, body.sentence);
    assert.deepEqual(
      answer.datasets,
      body.parts.map((part) => part.dataset?.id),
    );
    health = answer;
  });

  test(
    "2. the answer's dataset, its ref, and the ref fetched again",
    { timeout: STEP_TIMEOUT },
    async (t) => {
      assert.ok(health, "step 1 gave an answer");
      const dataset = await health.fetch();
      healthData = dataset;
      const [member] = dataset.members;
      assert.ok(member);
      const [id, version] = versionOf(dataset);
      const facts = await factsOf(dataset);
      assert.deepEqual(health.datasets, [id]);
      assert.deepEqual([facts.dataset.id, facts.id], [id, version]);
      assert.deepEqual([member.spec.spec_id, member.contentVersion], [id, version]);
      assert.match(version, CONTENT_VERSION);
      assert.ok(dataset.rowCount > 0);
      assert.equal(dataset.rowCount, facts.coverage.rows);
      assert.equal(member.sentence, facts.sentence);
      for (const column of FRAME_COLUMNS) assert.ok(dataset.columns.includes(column), column);
      assert.equal(sha256(dataset.memberBytes(0)), member.digest);
      const digests = Object.values(facts.files).map((file) => `sha256:${file.sha256}`);
      assert.ok(digests.includes(member.digest), member.digest);

      const ref = DatasetRef.fromJSON(JSON.stringify(dataset.ref));
      assert.ok(ref.equals(dataset.ref));

      const { value: again, exchanges } = await exchangesOf(() => client.fetch(ref));
      assert.ok(
        !exchanges.some((exchange) => exchange.method === "POST"),
        "a ref fetch reads the stored version and builds nothing",
      );
      assert.deepEqual(versions(again), versions(dataset));
      assert.equal(sha256(again.memberBytes(0)), member.digest);
      t.diagnostic(`${dataset.rowCount} rows, ${version}`);
    },
  );

  test(
    "3. several readings, and the first fetched by choice and by its id",
    { timeout: STEP_TIMEOUT },
    async () => {
      // The step needs a question Search reads several ways.
      const answer = await client.search("government education spending Kenya");
      const error = await rejection(answer.fetch());
      assert.ok(error instanceof IncompleteAnswerError, String(error));
      assert.equal(error.code, "answer_incomplete");
      const candidates = wireParts(answer)[0]?.candidates ?? [];
      assert.ok(candidates.length >= 2, error.message);
      const numbered = error.message.split("\n").filter((line) => /^\s+\[\d+\] /.test(line));
      assert.deepEqual(
        numbered.map((line) => /\[(\d+)\]/.exec(line)?.[1]),
        candidates.map((_, i) => String(i)),
        error.message,
      );

      const chosen = await (await answer.choose(0)).fetch();
      assert.ok(chosen.rowCount > 0);
      const { id } = candidates[0]!.dataset;
      assert.equal(chosen.members[0]?.spec.spec_id, id);
      const direct = await client.fetch(id);
      assert.equal(direct.members[0]?.contentVersion, chosen.members[0].contentVersion);
    },
  );

  test(
    "4. a part with no reading raises, and a partial fetch takes the rest",
    { timeout: STEP_TIMEOUT },
    async () => {
      const answer = await client.search("debt service of Kenya and the price of tea in Kenya");
      const error = await rejection(answer.fetch());
      assert.ok(error instanceof IncompleteAnswerError, String(error));
      const dataset = await answer.fetch({ partial: true });
      assert.equal(dataset.members.length, 1);
      assert.equal(dataset.complete, false);
      assert.equal(dataset.missing.length, 1);
      assert.ok(dataset.rowCount > 0);
    },
  );

  test(
    "5. several readings stack into one dataset with a part column",
    { timeout: STEP_TIMEOUT },
    async () => {
      const answer = await client.search(
        "ODA disbursements for health and for education from Germany to Kenya, and GDP of Kenya",
      );
      const dataset = await answer.fetch();
      assert.ok(answer.datasets.length > 1, `the answer reads as ${answer.datasets.length}`);
      assert.deepEqual(
        dataset.members.map((member) => member.spec.spec_id),
        answer.datasets,
      );
      assert.equal(dataset.columns[0], "part");
      const rows = await dataset.toRows();
      assert.equal(rows.length, dataset.rowCount);
      const partValues = new Set(rows.map((row) => row["part"]));
      assert.equal(partValues.size, dataset.members.length);
      // Each member names the parts of the question its dataset answers.
      const asked = answer.datasets.map((id) =>
        wireParts(answer).flatMap(({ dataset: read, question }) =>
          read?.id === id ? [question] : [],
        ),
      );
      assert.deepEqual(
        dataset.members.map((member) => member.parts),
        asked,
      );
      assert.deepEqual(partValues, new Set(asked.map((words) => words.join("; "))));
    },
  );

  test(
    "6. a calculation is a dataset of its own, read back by its ref",
    { timeout: STEP_TIMEOUT },
    async () => {
      assert.ok(healthData, "step 2 gave a dataset");
      const values = valuesOf(await healthData.toRows());
      const from = Math.max(...values.map(([year]) => year)) - 2;
      const data = await client.fetch(
        analysis.filter(healthData.ref, { where: ["period", ">=", from] }),
      );
      assert.deepEqual(
        valuesOf(await data.toRows()),
        values.filter(([year]) => year >= from),
      );

      const [id, version] = versionOf(healthData);
      const [computed] = versionOf(data);
      assert.match(computed, SPEC_ID);
      assert.notEqual(computed, id);
      // The calculation read the exact version its input ref names.
      assert.deepEqual(Object.values((await factsOf(data)).inputs ?? {}), [version]);

      const again = await client.fetch(DatasetRef.fromJSON(JSON.stringify(data.ref)));
      assert.deepEqual(versions(again), versions(data));
    },
  );

  test("7. a place choice settles the Congo", { timeout: STEP_TIMEOUT }, async (t) => {
    const answer = await client.search("ODA disbursements from Germany to Congo");
    const [gap] = answer.gaps;
    assert.ok(gap && answer.gaps.length === 1);
    assert.equal(gap.kind, "choice");
    if (gap.options.length === 0) {
      t.skip(`the server offers no place options: the gap says "${gap.message}"`);
      return;
    }
    // An option is the reading of one of the two countries, named in its sentence.
    const named = gap.options.flatMap(({ label }) =>
      label?.includes("Democratic Republic of the Congo") === true ? [label] : [],
    );
    assert.equal(named.length, 1);
    const chosen = await answer.choose(named[0]!, { part: gap.partIndex });
    assert.equal(chosen.status, "definite");
    const [part] = wireParts(chosen);
    assert.ok(part?.names?.some((name) => name.node === "country/COD"));
  });

  test(
    "8. a window builds a new dataset over those years only",
    { timeout: STEP_TIMEOUT },
    async () => {
      const id = health?.datasets[0];
      assert.ok(id, "step 1 gave a dataset");
      const dataset = await client.fetch(id, { window: [2020, 2023] });
      const [narrowed] = versionOf(dataset);
      assert.match(narrowed, SPEC_ID);
      assert.notEqual(narrowed, id);
      assert.equal(dataset.rowCount, (await factsOf(dataset)).coverage.rows);
      const years = new Set((await dataset.toRows()).map(yearOf));
      assert.ok(years.size > 0);
      for (const year of years) assert.ok(year >= 2020 && year <= 2023, `year ${year}`);
      const window = { kind: "range", from: 2020, to: 2023 };
      assert.deepEqual((await definitionOf(narrowed))["window"], window);
      assert.equal(dataset.members[0]!.sentence, (await factsOf(dataset)).sentence);
    },
  );

  test(
    "9. an unknown version and a malformed request raise their codes",
    { timeout: STEP_TIMEOUT },
    async () => {
      assert.ok(healthData, "step 2 gave a dataset");
      const [dataset] = versionOf(healthData);
      const unknown = new DatasetRef([{ dataset, version: `cv_${"0".repeat(32)}` }]);
      const missing = await rejection(client.fetch(unknown));
      assert.ok(missing instanceof NotFoundError, String(missing));
      assert.equal(missing.code, "version_unknown");

      const id = health!.datasets[0]!;
      const malformed = await rejection(client.fetch(id, { facets: { colour: "blue" } }));
      assert.ok(malformed instanceof InvalidRequestError, String(malformed));
      assert.equal(malformed.code, "request_invalid");
    },
  );

  test(
    "10. a ref crosses between the Python and TypeScript clients",
    { timeout: STEP_TIMEOUT },
    async (t) => {
      if (e2eDir === undefined || e2eDir === "") {
        t.skip("DFO_E2E_DIR is unset, so there is no directory the two clients share");
        return;
      }
      assert.ok(healthData, "step 2 gave a dataset");
      await mkdir(e2eDir, { recursive: true });
      await writeFile(join(e2eDir, "ref-typescript.json"), JSON.stringify(healthData.ref, null, 2));
      await writeFile(
        join(e2eDir, "provenance-typescript.json"),
        JSON.stringify(healthData.provenance),
      );

      let text: string;
      try {
        text = await readFile(join(e2eDir, "ref-python.json"), "utf8");
      } catch {
        t.skip(`wrote ref-typescript.json; ${e2eDir} holds no ref-python.json to fetch`);
        return;
      }
      const ref = DatasetRef.fromJSON(text);
      const dataset = await client.fetch(ref);
      assert.ok(dataset.ref.equals(ref));
      // The provenance Python wrote beside its ref names the same versions.
      let provenance: string;
      try {
        provenance = await readFile(join(e2eDir, "provenance-python.json"), "utf8");
      } catch {
        t.skip(`read ref-python.json; ${e2eDir} holds no provenance-python.json`);
        return;
      }
      assert.ok(Provenance.fromJSON(provenance).ref?.equals(ref));
    },
  );

  test(
    "11. a search by codes answers each code held and names the rest",
    { timeout: STEP_TIMEOUT },
    async () => {
      // Two IDS codes DFO holds as their series alone, and one no source holds.
      const codes = ["DT.TDS.MLAT.CD", "DT.TDS.BLAT.CD", "XX.NOPE.CD"];
      const answer = await client.search({
        codes,
        entities: { destination: ["country/KEN"] },
        window: [2015, 2020],
      });
      assert.deepEqual(
        answer.parts.map((part) => part.status),
        ["definite", "definite", "no_data"],
      );
      const parts = wireParts(answer);
      for (const [index, part] of parts.slice(0, 2).entries()) {
        assert.equal(part.question, codes[index]);
        const named = part.names?.filter((name) => name.kind === "code");
        assert.deepEqual(
          named?.map((name) => [name.text, name.exact]),
          [[codes[index], true]],
        );
      }
      assert.equal(parts[2]?.refusal?.code, "source_code_not_held");
      assert.deepEqual(
        answer.gaps.map((gap) => [gap.partIndex, gap.kind]),
        [[2, "no_data"]],
      );
      const error = await rejection(answer.fetch());
      assert.ok(error instanceof IncompleteAnswerError, String(error));
      const dataset = await answer.fetch({ partial: true });
      assert.deepEqual(
        dataset.members.map((member) => member.parts),
        [[codes[0]], [codes[1]]],
      );
      assert.deepEqual(
        dataset.missing.map((gap) => gap.partIndex),
        [2],
      );
      const years = new Set((await dataset.toRows()).map(yearOf));
      assert.ok(years.size > 0);
      assert.ok(
        [...years].every((year) => year >= 2015 && year <= 2020),
        [...years].join(", "),
      );
    },
  );

  test(
    "12. the dataset's provenance reads back and states each member's retention",
    { timeout: STEP_TIMEOUT },
    async () => {
      assert.ok(healthData, "step 2 gave a dataset");
      const text = JSON.stringify(healthData.provenance);
      const validate = await provenanceValidator();
      assert.ok(validate(JSON.parse(text)), JSON.stringify(validate.errors));
      const provenance = Provenance.fromJSON(text);
      assert.ok(provenance.equals(healthData.provenance));
      assert.ok(provenance.ref?.equals(healthData.ref));

      // The member's retention is the one its version's facts serve, which give an `expires_at` to
      // a temporary version alone.
      const facts = await factsOf(healthData);
      const served = [facts.retention === "permanent", facts.expires_at?.slice(0, 10) ?? null];
      const record = provenance.toJSON();
      assert.deepEqual(
        record.members.map((member) => [member.pinned, member.held_until]),
        [served],
      );
      assert.deepEqual([record.pinned, record.held_until], served);
    },
  );

  test(
    "13. a reading fetched in constant euros saves and fetches again",
    { timeout: STEP_TIMEOUT },
    async (t) => {
      const answer = await client.search("bilateral ODA from Germany to Kenya 2015 to 2022");
      const request = { currency: "EUR", priceBasis: "constant", baseYear: 2022 } as const;
      const dataset = await answer.fetch(request);
      const [member] = dataset.members;
      assert.ok(member && dataset.members.length === 1);
      assert.notEqual(member.spec.spec_id, answer.datasets[0], "the converted reading is new");
      const unit = { currency: "EUR", prices: "constant", base_year: 2022 };
      assert.deepEqual((await definitionOf(member.spec.spec_id))["unit"], unit);
      const rows = await dataset.toRows();
      assert.ok(rows.length > 0);
      for (const row of rows) assert.match(row["unit_label"] as string, /2022 euros/);

      const saved = await Dataset.fromBytes(await dataset.toBytes());
      assert.ok(saved.ref.equals(dataset.ref));
      assert.equal(saved.members[0]!.sentence, member.sentence);
      const again = await client.fetch(saved.ref);
      assert.deepEqual(versions(again), versions(dataset));

      // A pin belongs to an account, and this client sends no key.
      const refused = await rejection(client.pin(dataset));
      assert.ok(refused instanceof AuthenticationError, String(refused));

      const gap = await rejection(answer.fetch({ ...request, baseYear: 1900 }));
      assert.ok(gap instanceof InvalidRequestError, String(gap));
      assert.equal(gap.code, "rate_coverage_gap");
      t.diagnostic(`${rows.length} rows in ${member.spec.spec_id}`);
    },
  );
});
