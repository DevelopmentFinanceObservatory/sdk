// Every `analysis` operation against `DFO_BASE_URL`, its `/v2`. Each step fetches the dataset DFO
// computed, reads the versions its facts say it was computed from, fetches those versions,
// computes the figures again from their rows, and compares every row to a relative 1e-9.
// `test/compute-cases.ts` holds the recipes and the checks.
//
//   DFO_BASE_URL=https://.../v2 pnpm test:e2e
//
// `DFO_E2E_DIR` names a directory shared with the Python run. This one writes
// `compute-typescript.json` there: `inputs`, the dataset id of each input, and `recipes`, the
// `dataset` and `rows_sha256` of each recipe by name. When `compute-python.json` exists, the
// recipes start from the inputs it names, and the ids and digests must be equal.
//
// `DFO_E2E_ID_TOKEN`, when set, is a Google ID token the client sends, for a target Cloud Run
// keeps private. The card and the pin need an account key in `DFO_API_KEY`, and skip without one.
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";

import { Client, DatasetRef } from "../../src/index.ts";
import type { Dataset } from "../../src/index.ts";
import type { VersionRefMember } from "../../src/types.ts";
import type { VersionFacts } from "../../src/wire.ts";
import { CASES, FIRST, LAST } from "../compute-cases.ts";
import type { Ids, InputName, Tables } from "../compute-cases.ts";
import { idTokenHeaders } from "../support.ts";

const baseUrl = process.env["DFO_BASE_URL"];
if (baseUrl === undefined || baseUrl === "") {
  throw new Error("Set DFO_BASE_URL to the API's base URL, such as https://<host>/v2.");
}
const apiKey = process.env["DFO_API_KEY"] ?? "";
const client = new Client({
  baseUrl,
  apiKey: apiKey === "" ? false : apiKey,
  headers: idTokenHeaders(),
});

type Computed = { dataset: string; rows_sha256: string };
type Run = { inputs: Ids; recipes: Record<string, Computed> };

const e2eDir = process.env["DFO_E2E_DIR"];
const shared = (language: string): string | null =>
  e2eDir === undefined || e2eDir === "" ? null : join(e2eDir, `compute-${language}.json`);

/** What the Python run wrote, or null when it did not run. */
async function pythonRun(): Promise<Run | null> {
  const path = shared("python");
  if (path === null) return null;
  try {
    return JSON.parse(await readFile(path, "utf8")) as Run;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}

const window = [FIRST, LAST] as const;

/** The one dataset an answer reads. */
async function found(question: string): Promise<`spec_${string}`> {
  const answer = await client.search(question);
  assert.equal(answer.datasets.length, 1, String(answer));
  return answer.datasets[0] as `spec_${string}`;
}

async function flow(
  question: string,
  provider: string[],
  recipient: string[],
): Promise<`spec_${string}`> {
  const entities = {
    provider: provider.map((code) => `country/${code}`),
    recipient: recipient.map((code) => `country/${code}`),
  };
  return client.edit(await found(question), { window, entities, partyTotals: false });
}

/** The dataset id of each input. A bound window and bound parties settle what a search leaves
 *  open, so a second run gets the same ids. */
async function searched(): Promise<Ids> {
  return {
    aid: await flow(
      "ODA disbursements from Germany to Kenya, Ghana and Nigeria, 2018 to 2023",
      ["DEU"],
      ["KEN", "GHA", "NGA"],
    ),
    donors: await flow(
      "ODA disbursements to Ethiopia from Germany, France, the United Kingdom, Japan and the " +
        "United States, 2018 to 2023",
      ["DEU", "FRA", "GBR", "JPN", "USA"],
      ["ETH"],
    ),
    people: await client.edit(await found("Total population of Kenya, 2018 to 2023"), { window }),
    purposes: await flow(
      "CRS ODA disbursements from Germany to Kenya for basic health care, primary education and " +
        "basic drinking water supply, 2018 to 2023",
      ["DEU"],
      ["KEN"],
    ),
  };
}

function versionOf(data: Dataset): VersionRefMember {
  const [member] = data.ref.members;
  assert.ok(data.ref.members.length === 1 && member !== undefined && !("spec" in member));
  return member;
}

const TIMEOUT = 300_000;
const needsKey = apiKey === "" && "DFO_API_KEY is unset, and this needs an account key";

describe(`computing against ${baseUrl}`, { concurrency: false }, () => {
  let python: Run | null = null;
  let ids: Ids;
  const recipes: Record<string, Computed> = {};

  before(
    async () => {
      python = await pythonRun();
      ids = python?.inputs ?? (await searched());
    },
    { timeout: TIMEOUT },
  );
  after(async () => {
    const path = shared("typescript");
    if (path === null || Object.keys(recipes).length === 0) return;
    await mkdir(join(path, ".."), { recursive: true });
    await writeFile(path, `${JSON.stringify({ inputs: ids, recipes }, null, 2)}\n`);
  });

  test("one input has several variables", { timeout: TIMEOUT }, async () => {
    const rows = await (await client.fetch(ids.purposes)).toRows();
    assert.ok(new Set(rows.map((row) => row["stat_var"])).size > 1);
  });

  for (const [name, { recipe: recipeOf, check }] of Object.entries(CASES)) {
    test(`${name} gives the figures its rows do`, { timeout: TIMEOUT }, async () => {
      const recipe = recipeOf(ids);
      const data = await client.fetch(recipe);
      const { dataset, version } = versionOf(data);
      const reply = await client.request("GET", `/datasets/${dataset}/versions/${version}`);
      const facts = reply.json() as VersionFacts;
      recipes[name] = { dataset, rows_sha256: facts.rows_sha256 };

      const inputs: { -readonly [Name in keyof Tables]: Tables[Name] } = {};
      for (const [wireName, input] of Object.entries(recipe.derive().inputs)) {
        const read = facts.inputs?.[wireName];
        const [each] = Object.entries(ids).find(([, id]) => id === input) ?? [];
        assert.ok(typeof input === "string" && read !== undefined && each !== undefined);
        const ref = new DatasetRef([{ dataset: input, version: read }]);
        inputs[each as InputName] = await (await client.fetch(ref)).toRows();
      }
      check(await data.toRows(), inputs);
      if (python !== null) assert.deepEqual(recipes[name], python.recipes[name]);
    });
  }

  test("a card draws a result", { timeout: TIMEOUT, skip: needsKey }, async () => {
    const data = await client.fetch(CASES["share_pooled"]!.recipe(ids));
    assert.match((await client.cards.line(data)).id, /^comp_/);
  });

  test("a result is pinned", { timeout: TIMEOUT, skip: needsKey }, async () => {
    const data = await client.fetch(CASES["rank_year"]!.recipe(ids));
    assert.equal((await client.pin(data)).pinned, true);
  });
});
