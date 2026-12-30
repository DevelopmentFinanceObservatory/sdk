// The dashboard journey against the dfo-apis local stack at `DFO_BASE_URL`, shorter than the
// Python one where that one covers the server's behaviour, plus the ref crossing between the
// two languages. `pnpm test:e2e:local` brings the stack up, seeds it, runs this journey and
// brings the stack down (`DFO_APIS_DIR` names the dfo-apis checkout);
// `scripts/local-stack-journeys.sh both` in the repository root runs the Python journey first and
// the Python crossing back after.
//
// The journey reads two settings the script makes. `DFO_E2E_SEEDED` names the file the stack's seed
// writes, which lists each reading by name with its dataset id. `DFO_E2E_OWNER_TOKEN` is an account
// token the stack accepts, since DFO gives a pin, a card and a page an owner who can change them
// only when an account makes them.
//
// `DFO_E2E_DIR` names a directory both journeys share: this one reads `derived-python.json`,
// which the Python journey writes, and writes `derived-typescript.json`. Without it, or before
// the Python journey has run, the crossing steps skip.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { describe, test } from "node:test";

import { AuthenticationError, NotFoundError } from "../../src/errors.ts";
import { analysis, Client, DatasetRef } from "../../src/index.ts";
import type { Dataset } from "../../src/index.ts";
import { isVersionMember } from "../../src/types.ts";
import type { Card, Row, Share } from "../../src/types.ts";

function setting(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is unset; scripts/local-stack-journeys.sh sets it.`);
  return value;
}

const baseUrl = setting("DFO_BASE_URL");
const e2eDir = process.env["DFO_E2E_DIR"];
const readings = JSON.parse(await readFile(setting("DFO_E2E_SEEDED"), "utf8")) as {
  name: string;
  spec_id: `spec_${string}`;
  rows: number;
}[];

// The names the stack's seed gives the readings the journey uses.
const ODA = "oda_germany_to_kenya_ghana_nigeria";
const POPULATION = "kenya_population";
const GNI = "kenya_gni";
const PAIRING = { recipient: "place" };
const KENYA = { recipient: ["country/KEN"] };
const ROW_COLUMNS = ["time_period", "financingRecipient", "value"] as const;

// A direct call names its caller from the rightmost X-Forwarded-For entry, which Cloud Run
// appends in production.
const CALLER = { "X-Forwarded-For": "127.0.0.1" };
const anonymous = new Client({ baseUrl, apiKey: false, headers: CALLER, onWarning: () => {} });
const client = new Client({
  baseUrl,
  apiKey: false,
  headers: { ...CALLER, Authorization: `Bearer ${setting("DFO_E2E_OWNER_TOKEN")}` },
  onWarning: () => {},
});

/** The dataset and version ids the one member of `data.ref` names. */
function versionOf(data: Dataset): [dataset: string, version: string] {
  const [member] = data.ref.members;
  assert.ok(member && isVersionMember(member) && data.ref.members.length === 1);
  return [member.dataset, member.version];
}

/** The reading the stack's seed registered under `name`, built when it is new. */
async function seeded(name: string): Promise<Dataset> {
  const reading = readings.find((entry) => entry.name === name);
  assert.ok(reading, `the seed registered no ${name}`);
  const data = await client.fetch(reading.spec_id);
  assert.equal(versionOf(data)[0], reading.spec_id);
  assert.equal(data.rowCount, reading.rows);
  return data;
}

/** The journey's columns of every row, by recipient and year, the order Python writes. */
const rowsOf = async (data: Dataset): Promise<Row[]> =>
  (await data.toRows())
    .map((row) => Object.fromEntries(ROW_COLUMNS.map((key) => [key, row[key] ?? null])))
    .sort((a, b) => {
      const [x, y] = [a, b].map((row) =>
        JSON.stringify([row["financingRecipient"], row["time_period"]]),
      );
      return x! < y! ? -1 : 1;
    });

const IDS: ReadonlySet<string> = new Set(["id", "component_id", "created_at", "generated_at"]);

/** A card's payload without what differs between two creates of one card. */
const withoutIds = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(withoutIds);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(([key]) => !IDS.has(key))
      .map(([key, item]) => [key, withoutIds(item)]),
  );
};

const payloadOf = async (card: Card): Promise<unknown> =>
  ((await client.request("GET", `/components/${card.id}`)).json() as { payload: unknown }).payload;

/** The error a promise rejects with; the step fails when it resolves. */
async function rejection(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  return assert.fail("the call resolved");
}

/** The bytes a plain GET of `url` answers, with no key and no header. */
async function linked(url: string): Promise<Uint8Array> {
  const response = await fetch(url);
  assert.equal(response.status, 200);
  return new Uint8Array(await response.arrayBuffer());
}

const sha256 = (bytes: Uint8Array): string =>
  `sha256:${createHash("sha256").update(bytes).digest("hex")}`;

type FromPython = {
  ref: unknown;
  rows: Row[];
  join_ref: unknown;
  join_card: unknown;
};

/** What the Python journey wrote, or the reason a crossing step skips. */
async function fromPython(): Promise<FromPython | string> {
  if (e2eDir === undefined) return "DFO_E2E_DIR is unset";
  const path = join(e2eDir, "derived-python.json");
  try {
    return JSON.parse(await readFile(path, "utf8")) as FromPython;
  } catch {
    return `${path} is absent; the Python journey writes it`;
  }
}

// State the later steps read from the earlier ones.
let quotient: Dataset;
let chained: Dataset;

describe(`the local-stack journey against ${baseUrl}`, { concurrency: false }, () => {
  test("quotientOf and a two-step recipe answer the same rows", async () => {
    const oda = await seeded(ODA);
    const population = await seeded(POPULATION);
    quotient = await client.fetch(analysis.quotientOf(oda, population, { by: PAIRING }));
    const [dataset, version] = versionOf(quotient);
    assert.deepEqual(quotient.ref.toJSON(), {
      format_version: 3,
      members: [{ dataset, version }],
    });
    assert.match(dataset, /^spec_/);
    assert.equal(quotient.rowCount, 6);
    // Ghana and Nigeria have no population beside them.
    assert.ok(quotient.warnings.some((notice) => notice.code === "members_left_out"));
    assert.ok(DatasetRef.fromJSON(quotient.ref.toJSON()).equals(quotient.ref));

    chained = await client.fetch(
      analysis.filter(oda, { keep: KENYA }).quotientOf(population, { by: PAIRING }),
    );
    assert.notDeepEqual(versionOf(chained), versionOf(quotient));
    assert.deepEqual(await rowsOf(chained), await rowsOf(quotient));

    const latest = await client.fetch(quotient.ref, { latest: true });
    assert.deepEqual(versionOf(latest), versionOf(quotient));
  });

  test("cards, a live share, a stranger's withdrawal and unshare", async () => {
    const cards: [Card, Card] = [
      await client.cards.line(quotient, { title: "Aid per person" }),
      await client.cards.stat(quotient, { year: 2023, compareTo: 2018, change: "percent" }),
    ];
    assert.deepEqual(
      cards.map((card) => card.kind),
      ["line", "stat"],
    );
    assert.ok(cards.every((card) => card.ref.equals(quotient.ref)));

    const share: Share = await client.share(cards, { latest: true });
    const [site, code] = share.url.split("/s/");
    assert.equal(share.embedUrl, `${site}/embed/${code}`);
    assert.deepEqual(
      share.dataUrls,
      [1, 2].map((slot) => `${share.url}/data.csv?slot=${slot}`),
    );
    const shown = await client.fetch(share, { slot: 1 });
    assert.deepEqual(await rowsOf(shown), await rowsOf(quotient));

    const replaced = await client.share([cards[1], cards[0]], { latest: true, replace: share });
    assert.deepEqual([replaced.id, replaced.revision], [share.id, 2]);
    // Anyone reads the page, and only its owner takes it down.
    const read = await anonymous.fetch(share, { slot: 2 });
    assert.deepEqual(await rowsOf(read), await rowsOf(quotient));
    const refused = await rejection(anonymous.unshare(share.url));
    assert.ok(refused instanceof AuthenticationError, String(refused));

    const today = new Date().toISOString().slice(0, 10);
    const then = await client.fetch(share, { slot: 1, asOf: today });
    assert.deepEqual(await rowsOf(then), await rowsOf(quotient));
    const served = await client.history(share);
    assert.ok(served.some((entry) => entry.slot === 1));

    await client.unshare(share);
    const gone = await rejection(client.fetch(share, { slot: 1 }));
    assert.ok(gone instanceof NotFoundError, String(gone));
    assert.equal(gone.code, "component_withdrawn");
  });

  test("a derived version pins", async () => {
    const pinned = await client.pin(quotient);
    assert.equal(pinned.pinned, true);
    assert.ok(pinned.ref.equals(quotient.ref));
  });

  test("fileUrl links a file any client reads, and a pin keeps the link", async () => {
    const data = await seeded(GNI);
    const [member] = data.members;
    assert.ok(member);
    const [dataset, version] = versionOf(data);
    const url = await client.fileUrl(member);
    assert.ok(url.startsWith(`${client.baseUrl}/datasets/${dataset}/versions/${version}/data?`));
    assert.equal(sha256(await linked(url)), member.digest);

    const pinned = await client.pin(data);
    assert.equal(await client.fileUrl(pinned.members[0]!), url);
  });

  test("a ref the Python journey wrote reads the same rows and data", async (t) => {
    const written = await fromPython();
    if (typeof written === "string") {
      t.skip(written);
      return;
    }
    const ref = DatasetRef.fromJSON(written.ref);
    const data = await client.fetch(ref);
    assert.ok(ref.sameData(quotient.ref));
    assert.deepEqual(await rowsOf(data), written.rows);
    assert.deepEqual(await rowsOf(data), await rowsOf(quotient));
  });

  test("a card of the frame the Python journey drew resolves to its payload", async (t) => {
    const written = await fromPython();
    if (typeof written === "string") {
      t.skip(written);
      return;
    }
    const joined = await client.fetch(DatasetRef.fromJSON(written.join_ref));
    const card = await client.cards.table(joined, { title: "Kenya" });
    assert.deepEqual(withoutIds(await payloadOf(card)), written.join_card);
  });

  test("a sum by recipient keeps its version through a card and a snapshot share", async () => {
    const oda = await seeded(ODA);
    const data = await client.fetch(
      analysis.aggregate(oda, { by: "recipient" }).filter({ keep: KENYA }),
    );
    const kenya = (await rowsOf(oda)).filter((row) => row["financingRecipient"] === "country/KEN");
    assert.deepEqual(await rowsOf(data), kenya);

    const card = await client.cards.line(data, { title: "ODA to Kenya" });
    assert.ok(card.ref.equals(data.ref));
    const share = await client.share(card, { latest: false });
    try {
      const shown = await client.fetch(share, { slot: 1 });
      assert.ok(shown.ref.sameData(data.ref));
      assert.deepEqual(await rowsOf(shown), await rowsOf(data));
    } finally {
      await client.unshare(share);
    }
  });

  test("writes the two-step recipe's ref for the Python journey", async (t) => {
    if (e2eDir === undefined) {
      t.skip("DFO_E2E_DIR is unset");
      return;
    }
    const written = { ref: chained.ref.toJSON(), rows: await rowsOf(chained) };
    await writeFile(join(e2eDir, "derived-typescript.json"), JSON.stringify(written));
  });
});
