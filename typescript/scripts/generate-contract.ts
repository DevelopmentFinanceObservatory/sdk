// Generates the client's contract tables from contract/:
//
//   src/generated/actions.ts  from actions.json and the actions it allows in actions.schema.json
//   src/generated/client-codes.ts  from client-codes.json
//   src/generated/warning-codes.ts from warning-codes.json
//   src/generated/proxy-codes.ts   from proxy-codes.json, checked against actions.json
//   src/generated/reading-order.ts from rules/reading-order.json
//   src/generated/role-keys.ts     from rules/role-keys.json
//
//   node scripts/generate-contract.ts           rewrite every file
//   node scripts/generate-contract.ts --check   exit 1 when a committed file differs
import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

import { format, resolveConfig } from "prettier";

const contract = (name: string): string =>
  fileURLToPath(new URL(`../../contract/${name}`, import.meta.url));
const output = (name: string): string =>
  fileURLToPath(new URL(`../src/generated/${name}`, import.meta.url));

const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

export function renderActions(actionsText: string, schemaText: string): Record<string, unknown> {
  const actions = JSON.parse(actionsText) as {
    codes: { code: string; action: string; gap_kind?: string }[];
  };
  const schema = JSON.parse(schemaText) as {
    properties: {
      codes: {
        items: { properties: { action: { enum: string[] }; gap_kind: { enum: string[] } } };
      };
    };
  };
  const { action, gap_kind } = schema.properties.codes.items.properties;
  if (actions.codes.length === 0) throw new Error("actions.json lists no codes");
  return {
    ACTIONS: action.enum,
    GAP_KINDS: gap_kind.enum,
    CODE_ACTIONS: Object.fromEntries(actions.codes.map((row) => [row.code, row.action])),
    CODE_GAP_KINDS: Object.fromEntries(
      actions.codes.flatMap((row) =>
        row.gap_kind === undefined ? [] : [[row.code, row.gap_kind]],
      ),
    ),
  };
}

/** The contract's codes for a file link to an unpinned version and for a computed frame that
 *  left series out. `/v2` has neither. */
const UNUSED_CODES: ReadonlySet<string> = new Set(["version_not_pinned", "series_left_out"]);

export function renderClientCodes(codesText: string): Record<string, unknown> {
  const { codes } = JSON.parse(codesText) as {
    codes: { code: string; class: string; retryable: unknown }[];
  };
  if (codes.length === 0) throw new Error("client-codes.json lists no codes");
  const classes = new Map<string, string>();
  const retryable = new Map<string, boolean | "by_status">();
  for (const row of codes) {
    if (classes.has(row.code)) throw new Error(`client-codes.json lists ${row.code} twice`);
    if (typeof row.retryable !== "boolean" && row.retryable !== "by_status") {
      throw new Error(`client-codes.json gives ${row.code} no retryable flag`);
    }
    if (UNUSED_CODES.has(row.code)) continue;
    classes.set(row.code, row.class);
    retryable.set(row.code, row.retryable);
  }
  return {
    CLIENT_CODE_CLASSES: Object.fromEntries(classes),
    CLIENT_CODE_RETRYABLE: Object.fromEntries(retryable),
  };
}

export function renderWarningCodes(codesText: string): Record<string, unknown> {
  const { codes } = JSON.parse(codesText) as { codes: { code: string; class: string }[] };
  if (codes.length === 0) throw new Error("warning-codes.json lists no codes");
  const classes = new Map<string, string>();
  for (const row of codes) {
    if (classes.has(row.code)) throw new Error(`warning-codes.json lists ${row.code} twice`);
    if (UNUSED_CODES.has(row.code)) continue;
    classes.set(row.code, row.class);
  }
  return { CLIENT_WARNING_CODES: Object.fromEntries(classes) };
}

/** The proxy's codes with their statuses, and the class name of each row that names one. A row
 *  that names a class may not share its code with a row in `actions.json`, which would take
 *  that row's class. */
export function renderProxyCodes(codesText: string, actionsText: string): Record<string, unknown> {
  const { codes } = JSON.parse(codesText) as {
    codes: { code: string; status: number; class?: string }[];
  };
  const actions = new Set(
    (JSON.parse(actionsText) as { codes: { code: string }[] }).codes.map((row) => row.code),
  );
  if (codes.length === 0) throw new Error("proxy-codes.json lists no codes");
  const statuses = new Map<string, number>();
  const classes = new Map<string, string>();
  for (const row of codes) {
    if (statuses.has(row.code)) throw new Error(`proxy-codes.json lists ${row.code} twice`);
    if (row.class !== undefined) {
      if (actions.has(row.code)) {
        throw new Error(`proxy code ${row.code} names a class and has a row in actions.json`);
      }
      classes.set(row.code, row.class);
    }
    statuses.set(row.code, row.status);
  }
  return {
    PROXY_CODE_STATUSES: Object.fromEntries(statuses),
    PROXY_CODE_CLASSES: Object.fromEntries(classes),
  };
}

/** The reading slots of the reading-order rule, each the names that fill it in order. */
export function renderReadingOrder(ruleText: string): Record<string, unknown> {
  const rule = JSON.parse(ruleText) as {
    format_version?: unknown;
    rule?: unknown;
    reading_columns?: unknown;
  };
  if (rule.format_version !== 1 || rule.rule !== "reading-order") {
    throw new Error("rules/reading-order.json is not format version 1 of the reading-order rule");
  }
  const slots = rule.reading_columns;
  const isSlot = (slot: unknown): slot is string[] =>
    Array.isArray(slot) &&
    slot.length > 0 &&
    slot.every((name) => typeof name === "string" && name !== "");
  if (!Array.isArray(slots) || slots.length === 0 || !slots.every(isSlot)) {
    throw new Error("rules/reading-order.json lists no reading_columns slots of names");
  }
  const names = slots.flat();
  if (
    new Set(names).size !== names.length ||
    names.includes("stat_var") ||
    names.includes("part")
  ) {
    throw new Error(
      "rules/reading-order.json names a column twice, or names stat_var or part in a slot",
    );
  }
  return { READING_COLUMNS: slots };
}

/** The caller key of each entity role, to the wire role a client posts it as, the flow keys
 *  among them, and the caller key each frame role column belongs to. */
export function renderRoleKeys(ruleText: string): Record<string, unknown> {
  const rule = JSON.parse(ruleText) as {
    format_version?: unknown;
    rule?: unknown;
    keys?: unknown;
    flow_keys?: unknown;
    columns?: unknown;
  };
  if (rule.format_version !== 1 || rule.rule !== "role-keys") {
    throw new Error("rules/role-keys.json is not format version 1 of the role-keys rule");
  }
  const { keys, flow_keys: flowKeys, columns } = rule;
  const isName = (name: unknown): name is string => typeof name === "string" && name !== "";
  if (
    !isRecord(keys) ||
    Object.keys(keys).length === 0 ||
    !Object.entries(keys).every(([key, wire]) => isName(key) && isName(wire))
  ) {
    throw new Error("rules/role-keys.json maps no caller keys to wire roles");
  }
  const wires = Object.values(keys);
  if (new Set(wires).size !== wires.length) {
    throw new Error("rules/role-keys.json maps two caller keys to one wire role");
  }
  if (
    !Array.isArray(flowKeys) ||
    flowKeys.length === 0 ||
    new Set(flowKeys).size !== flowKeys.length ||
    !flowKeys.every((key) => isName(key) && keys[key] === key)
  ) {
    throw new Error(
      "rules/role-keys.json lists no flow_keys, lists one twice, or lists one that is not a " +
        "caller key posted as itself",
    );
  }
  if (
    !isRecord(columns) ||
    Object.keys(columns).length === 0 ||
    !Object.entries(columns).every(
      ([column, key]) => isName(column) && isName(key) && Object.hasOwn(keys, key),
    )
  ) {
    throw new Error("rules/role-keys.json maps no frame role columns to caller keys");
  }
  return { ROLE_KEYS: keys, FLOW_KEYS: flowKeys, COLUMN_ROLE_KEYS: columns };
}

// Tables a caller looks up by an arbitrary string, so they are typed as a readonly record
// that any string can index.
const RECORD_TABLES = new Set(["COLUMN_ROLE_KEYS"]);

async function module(
  source: string,
  tables: Record<string, unknown>,
  file: string,
): Promise<string> {
  const body = Object.entries(tables)
    .map(([name, value]) =>
      RECORD_TABLES.has(name)
        ? `export const ${name}: Readonly<Record<string, string>> = ${JSON.stringify(value)};`
        : `export const ${name} = ${JSON.stringify(value)} as const;`,
    )
    .join("\n\n");
  const text = `// Generated from ${source} by \`pnpm generate\`. Do not edit by hand.\n\n${body}\n`;
  return format(text, { ...(await resolveConfig(file)), filepath: file });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const read = (name: string): Promise<string> => readFile(contract(name), "utf8");
  const files: [string, string][] = [
    [
      output("actions.ts"),
      await module(
        "contract/actions.json and contract/actions.schema.json",
        renderActions(await read("actions.json"), await read("actions.schema.json")),
        output("actions.ts"),
      ),
    ],
    [
      output("client-codes.ts"),
      await module(
        "contract/client-codes.json",
        renderClientCodes(await read("client-codes.json")),
        output("client-codes.ts"),
      ),
    ],
    [
      output("warning-codes.ts"),
      await module(
        "contract/warning-codes.json",
        renderWarningCodes(await read("warning-codes.json")),
        output("warning-codes.ts"),
      ),
    ],
    [
      output("proxy-codes.ts"),
      await module(
        "contract/proxy-codes.json and contract/actions.json",
        renderProxyCodes(await read("proxy-codes.json"), await read("actions.json")),
        output("proxy-codes.ts"),
      ),
    ],
    [
      output("reading-order.ts"),
      await module(
        "contract/rules/reading-order.json",
        renderReadingOrder(await read("rules/reading-order.json")),
        output("reading-order.ts"),
      ),
    ],
    [
      output("role-keys.ts"),
      await module(
        "contract/rules/role-keys.json",
        renderRoleKeys(await read("rules/role-keys.json")),
        output("role-keys.ts"),
      ),
    ],
  ];
  const check = process.argv.includes("--check");
  let stale = 0;
  for (const [file, rendered] of files) {
    if (!check) {
      await writeFile(file, rendered);
    } else if ((await readFile(file, "utf8").catch(() => "")) !== rendered) {
      console.error(`${file} is stale; run \`pnpm generate\` and commit the result`);
      stale += 1;
    }
  }
  if (stale > 0) process.exit(1);
}
