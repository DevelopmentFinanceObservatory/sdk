// Builds the package into a scratch node_modules that has its dependencies but no apache-arrow,
// then typechecks a consumer with skipLibCheck off and reads the built declarations. Two tsc runs
// and a program over the declarations make this the suite's slowest test, a few seconds.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { copyFile, mkdir, mkdtemp, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

import ts from "typescript";

const run = promisify(execFile);
const PACKAGE = fileURLToPath(new URL("..", import.meta.url));
const TSC = join(PACKAGE, "node_modules", "typescript", "bin", "tsc");

const CONSUMER = `
import { Client, Dataset, latestYear } from "@developmentfinance/client";
import type { Answer, Spec } from "@developmentfinance/client";
import {
  InvalidRequestError,
  isDfoError,
  SeriesLeftOutWarning,
} from "@developmentfinance/client/errors";
import { isDatasetMember, isDerived, partFacts } from "@developmentfinance/client/types";
import type {
  AnswerKind,
  AnswerStatus,
  Card,
  CardKind,
  Code,
  Departure,
  GapKind,
  KeptSeries,
  LeftOutSeries,
  Lookup,
  Notice,
  Part,
  PartFacts,
  PartyTotalsLeftOut,
  Served,
  Severity,
  Share,
  StatVar,
  StatVars,
} from "@developmentfinance/client/types";

export async function rows(question: string): Promise<number> {
  const client = new Client({ baseUrl: "https://example.org", apiKey: false });
  const answer: Answer = await client.search(question);
  const parts: readonly Part[] = answer.parts;
  const dataset: Dataset = await client.fetch(answer.datasets[0]!);
  const bytes: Uint8Array = await dataset.toBytes();
  const lookup: Lookup = client.lookup;
  const meaning: Code = await lookup.errorCode("dataset_unknown");
  const ours: StatVars = await lookup.statVars({ origin: "dfo", dataset: "dataset/IDS" });
  const first: StatVar | undefined = ours.items[0];
  const datasets: readonly string[] = first?.datasets ?? [];
  const total: number | null = ours.total;
  return parts.length + dataset.rowCount + bytes.length + meaning.code.length + datasets.length + (total ?? 0);
}

// An answer's dataset and one named by its id are both a Dataset.
export async function either(answer: Answer, client: Client, whole: boolean): Promise<Dataset> {
  const dataset: Dataset = await answer.fetch({ partial: true });
  return whole ? dataset : client.fetch(answer.datasets[0]!);
}

// An answer's kind and status are closed.
export function described(answer: Answer): string {
  const kind: AnswerKind = answer.kind;
  const status: AnswerStatus = answer.status;
  const kinds: readonly GapKind[] = answer.gaps.map((gap) => gap.kind);
  return [kind, status, kinds.join()].join(" ");
}

// The facts an answer's parts state are typed from the types entry point.
export function stated(answer: Answer): number {
  const facts: readonly PartFacts[] = answer.facts;
  const first: PartFacts = partFacts(answer.parts[0]!);
  const kinds: readonly string[] = (facts[0]?.assumptions ?? []).map((item) => item.kind);
  const codes: readonly string[] = first.departures.map((item) => item.code);
  const verbs: readonly string[] = first.operations.map((item) => item.verb);
  const severities: readonly string[] = first.warnings.map((item) => item.severity);
  const byReading = [...first.readingAssumptions.values()].flat().length;
  return kinds.length + codes.length + verbs.length + severities.length + byReading;
}

export const known = (error: unknown): boolean => isDfoError(error);

// What a client reads is open: a value a newer server sends typechecks, and the known ones
// complete. Answer and dataset warnings are both notices.
export function loud(answer: Answer, dataset: Dataset): boolean {
  const notices: readonly Notice[] = [...answer.warnings, ...dataset.warnings];
  const severe: Severity = "degraded";
  const unseen: Departure["code"] = "a_code_this_release_does_not_list";
  return notices.some((notice) => notice.severity === severe) || unseen === "closest_match";
}

// A pin fixes the versions a dataset holds, and a dataset names what its totals left out.
export async function pinned(client: Client, dataset: Dataset): Promise<number> {
  const kept = await client.pin(dataset);
  const newest = await client.fetch(kept.ref, { latest: true });
  const dropped: readonly LeftOutSeries[] = newest.leftOut;
  const totals: readonly PartyTotalsLeftOut[] = kept.partyTotalsLeftOut;
  const series: readonly KeptSeries[] = totals.flatMap(({ keptIn }) => keptIn);
  const loud = new SeriesLeftOutWarning("series_left_out", "x").code === "series_left_out";
  return dropped.length + totals.length + series.length + (kept.pinned && loud ? 1 : 0);
}

// A member's spec is a Spec or a DerivedSpec; the guards narrow it, and only a Spec fetches.
export async function newest(client: Client, dataset: Dataset): Promise<string> {
  const member = dataset.members[0]!;
  if (isDerived(member)) return member.spec.recipe.replay_key + member.citation.text;
  const spec: Spec = member.spec;
  const fetched: Dataset = await client.fetch(spec);
  const ref = (await client.fetch(dataset.ref)).ref.members[0]!;
  return isDatasetMember(ref) ? Object.keys(ref.spec.definition).join() : fetched.sentence;
}

// A card draws a dataset, a share publishes it, and history lists what it served.
export async function published(client: Client, dataset: Dataset): Promise<number> {
  const chart: Card = await client.cards.line(dataset, {
    window: [latestYear(-9), latestYear()],
    title: "German ODA",
  });
  const kind: CardKind = chart.kind;
  const tile: Share = await client.share(chart, { latest: true });
  const stat = await client.cards.stat(dataset.ref, {
    year: latestYear(),
    compareTo: latestYear(-1),
    change: "percent",
  });
  const swapped = await client.share([stat], { latest: true, replace: tile });
  const fixed = await client.snapshot(swapped.url);
  const embedded: Served[] = [...(await client.history(fixed.embedUrl))];
  const served: readonly Served[] = await client.history(fixed);
  const shown: Dataset = await client.fetch(fixed, { slot: 1, asOf: "2026-10-28" });
  await client.unshare(fixed);
  return served.length + embedded.length + kind.length + shown.rowCount;
}

// The mistakes a type check should catch, each of which fails to compile.
export async function mistakes(client: Client, answer: Answer): Promise<void> {
  const spec = answer.datasets[0]!;
  // @ts-expect-error A misspelt option.
  await client.fetch(spec, { windw: "all" });
  // @ts-expect-error A layout the client does not have.
  await client.fetch(spec, { layout: "wide" });
  // @ts-expect-error A window that is not a year, a range, "all" or "latest".
  await client.fetch(spec, { window: "recent" });
  // @ts-expect-error A string where a role takes a list of dcids.
  await client.fetch(spec, { entities: { recipient: "country/NGA" } });
  // @ts-expect-error Options as a positional string.
  await client.fetch(spec, "all");
  // @ts-expect-error A slot as text.
  await client.fetch("https://developmentfinance.org/s/k3Qx8vTa", { slot: "2" });
  // @ts-expect-error A timeout as a string.
  await client.search("x", { timeout: "30" });
  const dataset = await client.fetch(spec);
  // @ts-expect-error A member a dataset does not have.
  console.log(dataset.rows);
  // @ts-expect-error A misspelt gap kind.
  for (const gap of answer.gaps) if (gap.kind === "nodata") console.log(gap);
  // @ts-expect-error An origin the StatVar list does not have.
  await client.lookup.statVars({ origin: "oecd" });
  // @ts-expect-error A StatVar list is not an array; its StatVars are its items.
  (await client.lookup.statVars()).map((item: unknown) => item);
  // @ts-expect-error A retry count as a string.
  new Client({ maxRetries: "3" });
  // @ts-expect-error A change the stat card does not have.
  await client.cards.stat(dataset, { change: "relative" });
  // @ts-expect-error A layout of an older client: a dataset takes the frame layout alone.
  await client.fetch("spec_123", { layout: "long" });
  // @ts-expect-error A share without latest.
  await client.share(await client.cards.source(dataset), {});
  // @ts-expect-error A share takes no title.
  await client.share(await client.cards.source(dataset), { latest: true, title: "Aid" });
  // @ts-expect-error A member's spec may be a DerivedSpec, which a fetch does not take.
  await client.fetch(dataset.members[0]!.spec);
  // @ts-expect-error A severity the contract does not list: the named unions are closed.
  const severity: Severity = "fatal";
  console.log(severity);
}
`;

const ARROW_CONSUMER = `
import { toArrow } from "@developmentfinance/client/arrow";
export { toArrow };
`;

let root: string;
let installed: string;

const tsconfig = (files: string[]) =>
  JSON.stringify({
    compilerOptions: {
      target: "ES2023",
      lib: ["ES2023", "DOM", "DOM.Iterable"],
      module: "NodeNext",
      moduleResolution: "NodeNext",
      types: [],
      strict: true,
      skipLibCheck: false,
      noEmit: true,
    },
    files,
  });

async function typecheck(project: string): Promise<{ ok: boolean; output: string }> {
  try {
    await run(process.execPath, [TSC, "-p", project], { cwd: root });
    return { ok: true, output: "" };
  } catch (error) {
    return { ok: false, output: String((error as { stdout?: string }).stdout ?? error) };
  }
}

before(async () => {
  root = await mkdtemp(join(tmpdir(), "dfo-consumer-"));
  installed = join(root, "node_modules", "@developmentfinance", "client");
  await mkdir(installed, { recursive: true });
  await run(
    process.execPath,
    [
      TSC,
      "-p",
      join(PACKAGE, "tsconfig.build.json"),
      "--outDir",
      join(installed, "dist"),
      "--sourceMap",
      "false",
      "--declarationMap",
      "false",
    ],
    { cwd: PACKAGE },
  );
  await copyFile(join(PACKAGE, "package.json"), join(installed, "package.json"));
  // The package's dependencies, as an install gives them; its optional peer stays out.
  for (const dependency of ["hyparquet", "hyparquet-writer"]) {
    const source = await realpath(join(PACKAGE, "node_modules", dependency));
    await symlink(source, join(root, "node_modules", dependency), "dir");
  }
  await writeFile(join(root, "consumer.ts"), CONSUMER);
  await writeFile(join(root, "arrow-consumer.ts"), ARROW_CONSUMER);
  await writeFile(join(root, "package.json"), JSON.stringify({ type: "module" }));
  await writeFile(join(root, "tsconfig.json"), tsconfig(["consumer.ts"]));
  await writeFile(join(root, "tsconfig.arrow.json"), tsconfig(["arrow-consumer.ts"]));
});

after(async () => {
  await rm(root, { recursive: true, force: true });
});

test("a consumer without apache-arrow typechecks with skipLibCheck off", async () => {
  const { ok, output } = await typecheck(join(root, "tsconfig.json"));
  assert.ok(ok, output);
});

test("only the arrow entry point needs apache-arrow", async () => {
  // The control: the scratch install lacks apache-arrow, so the entry that needs it fails.
  const { ok, output } = await typecheck(join(root, "tsconfig.arrow.json"));
  assert.equal(ok, false);
  assert.match(output, /Cannot find module 'apache-arrow'/);
});

/** The types the entries' exports name in their public declarations that no entry exports, each
 *  with the exports that name it. A member marked `@internal`, a private member and the generated
 *  `components`, `paths` and `operations` maps are not read. */
function unexported(entries: string[]): Map<string, Set<string>> {
  const program = ts.createProgram(entries, { strict: true, noEmit: true, types: [] });
  const checker = program.getTypeChecker();
  const resolve = (symbol: ts.Symbol): ts.Symbol =>
    symbol.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(symbol) : symbol;
  const exported = new Set(
    entries.flatMap((entry) =>
      checker
        .getExportsOfModule(checker.getSymbolAtLocation(program.getSourceFile(entry)!)!)
        .map(resolve),
    ),
  );
  const opaque = new Set(["components", "paths", "operations"]);
  const missing = new Map<string, Set<string>>();
  const hidden = (node: ts.Node): boolean =>
    ts.getJSDocTags(node).some((tag) => tag.tagName.text === "internal") ||
    (ts.canHaveModifiers(node) &&
      (ts.getModifiers(node) ?? []).some(
        (modifier) =>
          modifier.kind === ts.SyntaxKind.PrivateKeyword ||
          modifier.kind === ts.SyntaxKind.ProtectedKeyword,
      )) ||
    ((ts.isPropertyDeclaration(node) || ts.isMethodDeclaration(node)) &&
      ts.isPrivateIdentifier(node.name));
  const visit = (node: ts.Node, owner: string): void => {
    if (hidden(node)) return;
    const name = ts.isTypeReferenceNode(node)
      ? node.typeName
      : ts.isExpressionWithTypeArguments(node)
        ? node.expression
        : undefined;
    const symbol = name === undefined ? undefined : checker.getSymbolAtLocation(name);
    if (symbol !== undefined) {
      const target = resolve(symbol);
      const own = target.declarations?.[0]?.getSourceFile().fileName.startsWith(installed);
      if (
        own === true &&
        !(target.flags & ts.SymbolFlags.TypeParameter) &&
        !opaque.has(target.name) &&
        !exported.has(target)
      ) {
        missing.set(target.name, (missing.get(target.name) ?? new Set()).add(owner));
      }
    }
    ts.forEachChild(node, (child) => {
      visit(child, owner);
    });
  };
  for (const symbol of exported) {
    for (const declaration of symbol.declarations ?? []) visit(declaration, symbol.name);
  }
  return missing;
}

test("the root, types and errors entries export every type their public members take or return", () => {
  const missing = unexported(
    ["index", "types", "errors"].map((entry) => join(installed, "dist", `${entry}.d.ts`)),
  );
  const named = [...missing].map(
    ([name, owners]) => `${name} (named by ${[...owners].join(", ")})`,
  );
  assert.deepEqual(named, []);
});
