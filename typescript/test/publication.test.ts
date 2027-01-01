// What a card, a share and a dated read refuse or read before any request.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { envFrom } from "../src/config/env.ts";
import { latestYear } from "../src/core/periods.ts";
import { DatasetRef } from "../src/core/ref.ts";
import { Cards, statIntent } from "../src/datasets/cards.ts";
import type { StatOptions } from "../src/datasets/cards.ts";
import { asOfMoment, Card, shareIdOf } from "../src/datasets/publication.ts";
import { share } from "../src/datasets/shares.ts";
import { Transport } from "../src/http/transport.ts";
import { mockFetch, recordedJson } from "./support.ts";

const SHARE_ID = "lBm1RKBw";
const SHARE_URL = `https://site.example/s/${SHARE_ID}`;
const SPEC_ID = `spec_${"a".repeat(32)}`;
const member = { dataset: SPEC_ID, version: `cv_${"b".repeat(32)}` };
const loose = (value: unknown): never => value as never;

/** A transport that answers nothing: a request fails the test. */
function silent() {
  const { fetch, seen } = mockFetch();
  const transport = new Transport({
    apiKey: false,
    env: envFrom({}),
    readCredentialsFile: () => null,
    fetch,
  });
  return { transport, seen };
}

const refused = { name: "InvalidRequestError", code: "invalid_argument" };

describe("a card", () => {
  for (const [name, data] of [
    ["a spec", { spec_id: SPEC_ID, definition: {} }],
    ["a dataset id", SPEC_ID],
    ["two versions", new DatasetRef([member, { ...member, dataset: `spec_${"c".repeat(32)}` }])],
  ] as const) {
    test(`of ${name} is refused unsent`, async () => {
      const { transport, seen } = silent();
      await assert.rejects(new Cards(transport).line(loose(data)), refused);
      assert.equal(seen.length, 0);
    });
  }
});

describe("a stat card", () => {
  const LATEST = { anchor: "latest", offset: 0 };
  const BEFORE = { anchor: "latest", offset: -1 };
  for (const [name, options, intent] of [
    ["newest", {}, {}],
    ["year", { year: 2020 }, { window: { start: "2020", end: "2020" } }],
    [
      "change",
      { year: latestYear(), compareTo: latestYear(-1) },
      { window: { start: BEFORE, end: LATEST }, change: { basis: [BEFORE, LATEST] } },
    ],
    [
      "percent",
      { year: latestYear(), compareTo: 2015, change: "percent", title: "Aid to Kenya" },
      {
        title: "Aid to Kenya",
        window: { start: "2015", end: LATEST },
        change: { basis: ["2015", LATEST], derivation: "percent_change" },
      },
    ],
  ] as const) {
    test(`shows its year and counts its change from compareTo (${name})`, () => {
      assert.deepEqual(statIntent(options as StatOptions), intent);
    });
  }

  for (const [name, options] of [
    ["compare without year", { compareTo: latestYear(-1) }],
    ["change without compare", { year: latestYear(), change: "percent" }],
    ["unknown change", { year: latestYear(), compareTo: 2015, change: "ratio" }],
    ["change in the old word", { year: latestYear(), compareTo: 2015, change: "percent_change" }],
    ["text year", { year: "2020" }],
    ["empty title", { title: " " }],
  ] as const) {
    test(`is refused when malformed (${name})`, () => {
      assert.throws(() => statIntent(options as unknown as StatOptions), {
        name: "InvalidRequestError",
        code: "invalid_argument",
      });
    });
  }
});

describe("a share", () => {
  const one = new Card({
    id: `comp_${"0".repeat(25)}1`,
    revision: 1,
    kind: "line",
    ref: new DatasetRef([member]),
    title: null,
  });
  for (const [name, cards, options] of [
    ["no cards", [], { latest: true }],
    ["a card id", one.id, { latest: true }],
    ["a card and a card id", [one, one.id], { latest: true }],
    ["a latest that is not a boolean", one, { latest: "yes" }],
    ["no latest", one, {}],
    ["a snapshot to replace a share", one, { latest: false, replace: SHARE_URL }],
    ["a bare id to replace", one, { latest: true, replace: SHARE_ID }],
    ["a key it does not take", one, { latest: true, name: "Aid" }],
  ] as const) {
    test(`with ${name} is refused unsent`, async () => {
      const { transport, seen } = silent();
      await assert.rejects(share(transport, loose(cards), loose(options)), refused);
      assert.equal(seen.length, 0);
    });
  }
});

describe("a share's URL", () => {
  for (const url of [
    "https://developmentfinance.org/s/k3Qx8vTa",
    "https://developmentfinance.org/embed/k3Qx8vTa?theme=dark",
    "http://localhost:3000/s/k3Qx8vTa/",
  ]) {
    test(`names its share (${url})`, () => {
      assert.equal(shareIdOf(url), "k3Qx8vTa");
    });
  }

  test("names its share where URL.parse is missing, as on Node 22.0 and older browsers", () => {
    const parse = Object.getOwnPropertyDescriptor(URL, "parse")!;
    Object.defineProperty(URL, "parse", { value: undefined, configurable: true });
    try {
      assert.equal(shareIdOf("https://developmentfinance.org/s/k3Qx8vTa"), "k3Qx8vTa");
      assert.throws(() => shareIdOf("http://[bad"), { name: "InvalidRequestError" });
    } finally {
      Object.defineProperty(URL, "parse", parse);
    }
  });

  for (const target of [
    "k3Qx8vTa",
    "https://developmentfinance.org/s/k3Qx8vT",
    "https://developmentfinance.org/data/k3Qx8vTa",
    "https://developmentfinance.org/s/k3Qx8vTa/../x",
    null,
  ]) {
    test(`is refused when it names no share (${String(target)})`, () => {
      assert.throws(() => shareIdOf(target), {
        name: "InvalidRequestError",
        message: /client\.share\(cards/,
      });
    });
  }
});

type AsOfCase = { text: string; moment: string | null; day: string | null };
/** The text rows python/tests/datasets/test_publication.py reads too, so both clients read
 *  `asOf` text by one grammar. */
const AS_OF_CASES = await recordedJson<AsOfCase[]>("as-of-cases.json");

describe("asOf", () => {
  for (const { text, moment, day } of AS_OF_CASES) {
    test(`text reads by the grammar both clients share (${JSON.stringify(text)})`, () => {
      if (moment === null) {
        assert.throws(() => asOfMoment(text), { code: "invalid_argument" });
        return;
      }
      const read = asOfMoment(text);
      assert.deepEqual(
        [read.moment.toISOString(), read.day.toISOString().slice(0, 10)],
        [moment, day],
      );
    });
  }

  test("a Date reads as the instant it holds, on its UTC day", () => {
    const read = asOfMoment(new Date("2026-10-28T23:30:00-05:00"));
    assert.deepEqual(
      [read.moment.toISOString(), read.day.toISOString()],
      ["2026-10-29T04:30:00.000Z", "2026-10-29T00:00:00.000Z"],
    );
  });
});
