/** `lookup.resolve`, `lookup.node` and `lookup.members`, on `GET /v2/graph/node`. */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { Client } from "../src/client.ts";
import { ContractError, NotFoundError } from "../src/core/errors.ts";
import { offContract } from "./served.ts";
import { json, mockFetch } from "./support.ts";
import { v2Problem } from "./v2-bodies.ts";

const KENYA = { id: "country/KEN", kind: "place", label: "Kenya", origin: "base" };
const CONGOS = [
  { id: "country/COD", kind: "place", label: "Congo [DRC]", origin: "base" },
  { id: "country/COG", kind: "place", label: "Congo [Republic]", origin: "base" },
];

function lookupOf(...handlers: Parameters<typeof mockFetch>) {
  const { fetch, seen } = mockFetch(...handlers);
  const client = new Client({
    baseUrl: "https://api.example.org",
    apiKey: false,
    maxRetries: 0,
    fetch,
  });
  return { lookup: client.lookup, seen };
}

const asked = (url: string): [string, [string, string][]] => {
  const { pathname, searchParams } = new URL(url);
  return [pathname, [...searchParams]];
};

describe("lookup.resolve", () => {
  test("gives one match per name, in order, whatever each resolved to", async () => {
    const items = [
      { name: "Congo", status: "ambiguous", choices: CONGOS },
      { name: "Kenya", status: "found", node: { ...KENYA, description: "A country." } },
      { name: "Atlantis", status: "not_held" },
      { name: "Kenyaa", status: "not_held", near_matches: [KENYA] },
    ];
    const { lookup, seen } = lookupOf(json({ mode: "lookup", items }));
    const matches = await lookup.resolve(["Congo", "Kenya", "Atlantis", "Kenyaa"]);
    assert.deepEqual(asked(seen[0]!.url), [
      "/v2/graph/node",
      [
        ["name", "Congo"],
        ["name", "Kenya"],
        ["name", "Atlantis"],
        ["name", "Kenyaa"],
      ],
    ]);
    const [congo, kenya, atlantis, kenyaa] = matches;
    assert.deepEqual(atlantis?.nearMatches, []);
    assert.deepEqual(
      kenyaa?.nearMatches.map((node) => node.id),
      ["country/KEN"],
    );
    assert.deepEqual(
      matches.map(({ name, status }) => [name, status]),
      items.map(({ name, status }) => [name, status]),
    );
    assert.deepEqual(
      congo?.choices.map((node) => node.id),
      ["country/COD", "country/COG"],
    );
    assert.equal(congo.node, null);
    assert.deepEqual(
      [kenya?.node?.id, kenya?.node?.kind, kenya?.node?.label, kenya?.node?.description],
      ["country/KEN", "place", "Kenya", "A country."],
    );
    assert.deepEqual([atlantis.node, atlantis.choices, atlantis.raw], [null, [], items[2]]);
  });

  test("passes through a kind and a status it does not know", async () => {
    const { lookup } = lookupOf(() =>
      offContract(
        "a newer server's status",
        json({
          mode: "lookup",
          items: [{ name: "Kenya", status: "retired", node: { ...KENYA, kind: "river" } }],
        })(),
      ),
    );
    const [match] = await lookup.resolve(["Kenya"]);
    assert.deepEqual([match?.status, match?.node?.kind], ["retired", "river"]);
  });

  for (const [name, names] of [
    ["none", []],
    ["26", Array<string>(26).fill("Kenya")],
    ["an empty one", ["Kenya", ""]],
    ["one of 201 characters", ["x".repeat(201)]],
    ["a string in place of an array", "Kenya" as unknown as string[]],
  ] as [string, string[]][]) {
    test(`refuses ${name} before any request`, async () => {
      const { lookup, seen } = lookupOf();
      await assert.rejects(lookup.resolve(names), { code: "invalid_argument" });
      assert.deepEqual(seen, []);
    });
  }

  test("a name of 200 characters outside the BMP is within the bound", async () => {
    const name = "𝐱".repeat(200);
    const { lookup } = lookupOf(json({ mode: "lookup", items: [{ name, status: "not_held" }] }));
    assert.equal((await lookup.resolve([name]))[0]?.name, name);
  });

  test("a null node reads as none", async () => {
    const items = [{ name: "x", status: "not_held", node: null }];
    const { lookup } = lookupOf(() =>
      offContract("the contract leaves the node out", json({ mode: "lookup", items })()),
    );
    const [match] = await lookup.resolve(["x"]);
    assert.equal(match?.node, null);
  });

  test("a reply of another number of results than names breaks the contract", async () => {
    const items = Array(2).fill({ name: "Kenya", status: "not_held" });
    const { lookup } = lookupOf(() =>
      offContract("more results than names", json({ mode: "lookup", items })()),
    );
    await assert.rejects(lookup.resolve(["Kenya"]), {
      name: "ContractError",
      message: /The lookup of 1 name lists 2 results\./,
    });
  });

  for (const [name, items] of [
    ["a node that is no object", [{ name: "Kenya", status: "found", node: "country/KEN" }]],
    ["a node with no id", [{ name: "Kenya", status: "found", node: { label: "Kenya" } }]],
    ["a choice with no label", [{ name: "x", status: "ambiguous", choices: [{ id: "a" }] }]],
    [
      "a near match with no label",
      [{ name: "x", status: "not_held", near_matches: [{ id: "a" }] }],
    ],
  ] as const) {
    test(`a reply of ${name} breaks the contract`, async () => {
      const { lookup } = lookupOf(() =>
        offContract("a body the contract refuses", json({ mode: "lookup", items })()),
      );
      await assert.rejects(lookup.resolve(["Kenya"]), ContractError);
    });
  }
});

describe("lookup.node", () => {
  test("reads one node, with the detail in raw", async () => {
    const detail = { ...KENYA, coverage: { place: "country/KEN", years: [2020], complete: true } };
    const { lookup, seen } = lookupOf(json(detail));
    const node = await lookup.node("country/KEN");
    assert.deepEqual(asked(seen[0]!.url), ["/v2/graph/node/detail", [["id", "country/KEN"]]]);
    assert.deepEqual([node.id, node.description, node.raw], ["country/KEN", null, detail]);
  });

  test("raises NotFoundError for an id the graph does not hold", async () => {
    const { lookup } = lookupOf(() => v2Problem("not_found"));
    await assert.rejects(lookup.node("country/XXX"), NotFoundError);
  });

  test("raises a problem document sent with a 200", async () => {
    const { lookup } = lookupOf(() =>
      offContract(
        "a proxy's problem with a 200",
        json({ code: "internal_error", status: 500, detail: "down" })(),
      ),
    );
    await assert.rejects(lookup.node("country/KEN"), { name: "ServerError", detail: "down" });
  });

  for (const id of ["", "..", "country/../x", "country/KEN?x=1", "country/\n"]) {
    test(`refuses the id ${JSON.stringify(id)} before any request`, async () => {
      const { lookup, seen } = lookupOf();
      await assert.rejects(lookup.node(id), { code: "invalid_argument" });
      await assert.rejects(lookup.members(id), { code: "invalid_argument" });
      assert.deepEqual(seen, []);
    });
  }
});

describe("lookup.members", () => {
  test("follows every page and carries what the listing lacks", async () => {
    const { lookup, seen } = lookupOf(
      json({
        items: [{ id: "country/KEN", label: "Kenya" }],
        count: 2,
        gaps: ["undated_members"],
        next_page_token: "t1",
      }),
      json({
        items: [{ id: "purpose/12220", label: "Basic health care", code: "12220", parent: null }],
        count: 2,
        gaps: ["undated_members"],
      }),
    );
    const members = await lookup.members("undata-geo/G00403000", {
      asOf: "2020-01-01",
      projection: "territories",
    });
    const query: [string, string][] = [
      ["id", "undata-geo/G00403000"],
      ["relation", "includes"],
      ["as_of", "2020-01-01"],
      ["projection", "territories"],
      ["page_size", "500"],
    ];
    assert.deepEqual(
      seen.map(({ url }) => asked(url)),
      [
        ["/v2/graph/node/members", query],
        ["/v2/graph/node/members", [...query, ["page_token", "t1"]]],
      ],
    );
    assert.deepEqual(
      members.items.map(({ id, label, code, parent }) => [id, label, code, parent]),
      [
        ["country/KEN", "Kenya", null, null],
        ["purpose/12220", "Basic health care", "12220", null],
      ],
    );
    assert.deepEqual([members.count, members.gaps], [2, ["undated_members"]]);
  });

  test("a listing with no count or gaps has neither", async () => {
    const { lookup, seen } = lookupOf(json({ items: [] }));
    const members = await lookup.members("dataset/CRS", { relation: "variable" });
    assert.deepEqual([members.items, members.count, members.gaps], [[], null, []]);
    assert.equal(new URL(seen[0]!.url).searchParams.get("relation"), "variable");
  });

  for (const tokens of [
    ["A", "A"],
    ["A", "B", "A"],
  ]) {
    test(`next pages ${tokens.join(", ")} break the contract`, async () => {
      const pages = tokens.map((token) => json({ items: [], next_page_token: token }));
      const { lookup, seen } = lookupOf(...pages);
      await assert.rejects(lookup.members("country/KEN"), ContractError);
      assert.equal(seen.length, tokens.length);
    });
  }
});
