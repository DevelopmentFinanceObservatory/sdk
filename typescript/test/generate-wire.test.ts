import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { renderWire } from "../scripts/generate-wire.ts";

const DOCUMENT = fileURLToPath(new URL("../../contract/v2/openapi.strict.json", import.meta.url));

/** The document's wire types with `extra` schemas added beside its own, each reached from a path
 *  of its own: a schema no public path reaches is left out. */
async function renderWith(extra: Record<string, unknown>): Promise<string> {
  const document = JSON.parse(await readFile(DOCUMENT, "utf8")) as {
    paths: Record<string, unknown>;
    components: { schemas: Record<string, unknown> };
  };
  Object.assign(document.components.schemas, extra);
  for (const name of Object.keys(extra)) document.paths[`/v2/${name}`] = readOf(name);
  return renderWire(JSON.stringify(document));
}

/** A path whose GET answers the schema `name`. */
const readOf = (name: string): Record<string, unknown> => ({
  get: {
    responses: {
      200: {
        description: "The probe.",
        content: { "application/json": { schema: { $ref: `#/components/schemas/${name}` } } },
      },
    },
  },
});

const probe = (properties: Record<string, unknown>): Record<string, unknown> => ({
  type: "object",
  required: Object.keys(properties),
  properties,
});

test("an integer enum is typed as its closed literal union and a string enum stays open", async () => {
  const source = await renderWith({
    VersionedProbe: probe({
      format_version: { type: "integer", enum: [1, 2] },
      layout: { type: "string", enum: ["long", "frame"] },
    }),
  });
  const members = /VersionedProbe: \{([\s\S]*?)\n\s*\};/.exec(source)?.[1] ?? "";
  assert.match(members, /format_version: 1 \| 2;/);
  assert.match(members, /layout: \("long" \| "frame"\) \| \(string & \{\}\);/);
});

test("a schema named with a leading underscore takes the alias prefix Field", async () => {
  const source = await renderWith({
    AliasProbe: probe({ a: { type: "string" } }),
    _AliasProbe: probe({ b: { type: "string" } }),
  });
  assert.match(source, /export type AliasProbe = components\["schemas"\]\["AliasProbe"\];/);
  assert.match(source, /export type FieldAliasProbe = components\["schemas"\]\["_AliasProbe"\];/);
});

test("an internal path and a schema only it reaches are left out", async () => {
  const document = JSON.parse(await readFile(DOCUMENT, "utf8")) as {
    paths: Record<string, unknown>;
    components: { schemas: Record<string, unknown> };
  };
  document.components.schemas["HiddenProbe"] = probe({ a: { type: "string" } });
  document.paths["/internal/probe"] = readOf("HiddenProbe");
  const source = await renderWire(JSON.stringify(document));
  assert.doesNotMatch(source, /HiddenProbe|"\/internal\//);
});
