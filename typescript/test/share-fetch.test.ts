// Fetching what a share shows: the slot's frame now or at a moment, read as the exact version,
// and every refusal of a slot, moment or option.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { envFrom } from "../src/config/env.ts";
import { DatasetRef, isVersionMember } from "../src/core/ref.ts";
import type { Spec } from "../src/core/ref.ts";
import { dayText } from "../src/datasets/dataset.ts";
import type { FetchOptions } from "../src/datasets/fetch.ts";
import { Share, today } from "../src/datasets/publication.ts";
import { fetchDataset } from "../src/datasets/resolve.ts";
import { Transport } from "../src/http/transport.ts";
import { digestOf, FLOWS } from "./datasets.ts";
import { componentReply, versionFacts } from "./v2-bodies.ts";

const ORIGIN = "https://api.example";
const PAGE = `comp_${"0".repeat(25)}1`;
const DATASET = `spec_${"1".repeat(32)}`;
const EARLIER = `cv_${"2".repeat(32)}`;
const LATEST = `cv_${"3".repeat(32)}`;
const TITLE = "Malaria grants by year";
const SHARE_URL = `https://site.example/s/${PAGE}`;

const share = new Share({
  id: PAGE,
  url: `https://site.example/s/${PAGE}`,
  embedUrl: `https://site.example/embed/${PAGE}`,
  dataUrls: [],
  revision: 1,
  latest: true,
});

const cardId = (slot: number): string => `comp_${"0".repeat(24)}1${slot}`;

/** A chart whose slot drew `EARLIER` from January 2026 and `LATEST` from March. */
const chart = (slot: number): Record<string, unknown> => ({
  id: cardId(slot),
  kind: "line",
  revision: 1,
  source: { dataset: { id: DATASET } },
  title: TITLE,
  drawn_on: { version: LATEST, since: "2026-03-01T00:00:00Z" },
  history: [
    { version: LATEST, since: "2026-03-01T00:00:00Z", revision: 1 },
    { version: EARLIER, since: "2026-01-01T00:00:00Z", revision: 1 },
  ],
});
const NOTE = { id: cardId(9), kind: "note", revision: 1, text: "Read me" };

/** A transport over a server that holds a page of `items` and both versions, and the paths it
 *  is asked for. */
function served(items: readonly Record<string, unknown>[] = [chart(1), chart(2), chart(3)]) {
  const asked: string[] = [];
  const transport = new Transport({
    baseUrl: `${ORIGIN}/v2`,
    apiKey: false,
    env: envFrom({}),
    readCredentialsFile: () => null,
    maxRetries: 0,
    onWarning: () => undefined,
    fetch: (input) => {
      const { pathname } = new URL(input instanceof Request ? input.url : input);
      asked.push(pathname);
      if (pathname === `/v2/components/${PAGE}`) {
        const page = { id: PAGE, kind: "page", revision: 1, live: true, items: [...items] };
        return Promise.resolve(componentReply(page));
      }
      const version = [EARLIER, LATEST].find((id) => pathname.includes(id));
      assert.ok(version !== undefined, pathname);
      if (pathname.endsWith("/data")) {
        const location = `https://storage.googleapis.com/bucket/${version}?X-Goog-Signature=redacted`;
        return Promise.resolve(new Response(null, { status: 302, headers: { location } }));
      }
      if (!pathname.startsWith("/v2/")) return Promise.resolve(new Response(FLOWS));
      const parquet = {
        href: `${versionPath(version)}/data?format=parquet`,
        bytes: FLOWS.byteLength,
        sha256: digestOf(FLOWS).slice("sha256:".length),
        state: "stored",
      };
      return Promise.resolve(
        Response.json(versionFacts(DATASET, version, { files: { parquet }, sentence: "Aid." })),
      );
    },
  });
  return { transport, asked };
}

const versionPath = (version: string): string => `/v2/datasets/${DATASET}/versions/${version}`;
const reads = (version: string): string[] => [
  `/v2/components/${PAGE}`,
  versionPath(version),
  `${versionPath(version)}/data`,
  `/bucket/${version}`,
];

const refused = { name: "InvalidRequestError", code: "invalid_argument" };

describe("a share fetch", () => {
  for (const held of ["the page", "a card the page shows as its id"]) {
    test(`stops at the signal while ${held} is read`, async () => {
      const controller = new AbortController();
      const reason = new Error("stop");
      const transport = new Transport({
        baseUrl: `${ORIGIN}/v2`,
        apiKey: false,
        env: envFrom({}),
        readCredentialsFile: () => null,
        fetch: (input, init) => {
          const { pathname } = new URL(input instanceof Request ? input.url : input);
          if (held !== "the page" && pathname === `/v2/components/${PAGE}`) {
            const page = { id: PAGE, kind: "page", revision: 1, live: true, items: [cardId(1)] };
            return Promise.resolve(componentReply(page));
          }
          return new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(init.signal?.reason);
            });
            controller.abort(reason);
          });
        },
      });
      const call = fetchDataset(transport, share, { signal: controller.signal, timeout: 1000 });
      await assert.rejects(call, (error: unknown) => error === reason);
    });
  }

  for (const [name, target] of [
    ["share", share],
    ["url", SHARE_URL],
    ["embed url", `https://site.example/embed/${PAGE}/?x=1`],
  ] as const) {
    test(`of a ${name} reads the exact version its slot shows now, on the day it read`, async () => {
      const { transport, asked } = served();
      const before = dayText(today());
      const data = await fetchDataset(transport, target, { slot: 2, entities: {}, facets: {} });
      const after = dayText(today());

      assert.deepEqual(asked, reads(LATEST));
      const [member] = data.ref.members;
      assert.ok(member !== undefined && isVersionMember(member));
      assert.deepEqual([member.dataset, member.version], [DATASET, LATEST]);
      const shown = `Shown by: share ${PAGE}, slot 2 "${TITLE}", on `;
      const text = String(data);
      assert.ok(text.includes(shown + before) || text.includes(shown + after), text);
    });
  }

  for (const [name, asOf, version, day] of [
    ["a date reads the version it ended on", "2026-03-01", LATEST, "1 March 2026"],
    ["an earlier date reads the earlier version", "2026-02-28", EARLIER, "28 February 2026"],
    [
      "a Date reads the version of its moment",
      new Date("2026-02-28T23:59:59.999Z"),
      EARLIER,
      "28 February 2026",
    ],
    [
      "an RFC 3339 date-time reads the version of its moment",
      "2026-03-01T01:00:00+02:00",
      EARLIER,
      "1 March 2026",
    ],
  ] as const) {
    test(`asOf as ${name}`, async () => {
      const { transport, asked } = served();
      const data = await fetchDataset(transport, share, { slot: 2, asOf });
      assert.deepEqual(asked, reads(version));
      assert.ok(String(data).includes(`slot 2 "${TITLE}", on ${day}`), String(data));
    });
  }

  for (const [name, target, slot] of [
    ["a Share given no slot", share, undefined],
    ["a Share given slot 4", share, 4],
    ["a URL given no slot", SHARE_URL, undefined],
    ["a URL given slot 4", SHARE_URL, 4],
  ] as const) {
    test(`of ${name} is refused with its numbering`, async () => {
      const { transport, asked } = served();
      await assert.rejects(fetchDataset(transport, target, slot === undefined ? {} : { slot }), {
        ...refused,
        message: /slot: 1 to slot: 3/,
      });
      assert.deepEqual(asked, [`/v2/components/${PAGE}`]);
    });
  }

  for (const [name, items, options] of [
    ["asOf before the page was made", [chart(1)], { asOf: "2025-12-31" }],
    ["a slot showing a note", [NOTE], {}],
  ] as const) {
    test(`of ${name} is refused after the page is read`, async () => {
      const { transport, asked } = served(items);
      await assert.rejects(fetchDataset(transport, share, options), refused);
      assert.deepEqual(asked, [`/v2/components/${PAGE}`]);
    });
  }

  for (const [name, options] of [
    ["slot 0", { slot: 0 }],
    ["slot 1.5", { slot: 1.5 }],
    ["slot as text", { slot: "2" }],
    ["asOf as words", { asOf: "last week" }],
    ["asOf as a number", { asOf: 20261028 }],
    ["asOf on a day that does not exist", { asOf: "2026-02-30" }],
    ["asOf as an invalid Date", { asOf: new Date(Number.NaN) }],
    ["window", { window: "latest" }],
    ["entities", { entities: { recipient: ["country/ETH"] } }],
    ["facets", { facets: { unit: null } }],
    ["partyTotals", { partyTotals: false }],
    ["layout long", { layout: "long" }],
    ["latest", { latest: true }],
  ] as const) {
    test(`given ${name} is refused unsent`, async () => {
      const { transport, asked } = served();
      await assert.rejects(
        fetchDataset(transport, SHARE_URL, options as unknown as FetchOptions),
        refused,
      );
      assert.deepEqual(asked, []);
    });
  }
});

describe("a share option or a bare share id without a share", () => {
  const spec: Spec = { spec_id: DATASET, definition: {} };
  const ref = DatasetRef.fromJSON({
    format_version: 3,
    members: [{ dataset: DATASET, version: LATEST }],
  });
  for (const [name, target, options] of [
    ["slot on a spec", spec, { slot: 1 }],
    ["asOf on a ref", ref, { asOf: "2026-10-28" }],
    ["a bare share id", PAGE, {}],
  ] as const) {
    test(`is refused unsent: ${name}`, async () => {
      const { transport, asked } = served();
      await assert.rejects(fetchDataset(transport, target, options), refused);
      assert.deepEqual(asked, []);
    });
  }
});
