// Checked by `pnpm typecheck` and never run: each `@ts-expect-error` line passes an option its
// target does not take, so the check fails if the option types ever accept it.
import type { Answer } from "../src/search/answer.ts";
import type { Client } from "../src/client.ts";
import type { DatasetRef, Spec } from "../src/core/ref.ts";
import type { Share } from "../src/datasets/publication.ts";
import { analysis } from "../src/index.ts";
import type { Match, Recipe } from "../src/types.ts";

export async function specOptions(client: Client, spec: Spec): Promise<void> {
  await client.fetch(spec, {
    window: [2015, 2024],
    entities: { place: ["country/NGA", "country/KEN"] },
    facets: { unit: "USDollar" },
    partyTotals: true,
    layout: "frame",
    timeout: 60_000,
    strict: true,
  });
  // @ts-expect-error A fetch returns the frame layout.
  await client.fetch(spec, { layout: "long" });
  // @ts-expect-error latest is for a ref.
  await client.fetch(spec, { latest: true });
  // @ts-expect-error asOf is for a share.
  await client.fetch(spec, { asOf: "2026-10-28" });
  // @ts-expect-error slot is for a share.
  await client.fetch(spec, { slot: 1 });
}

export async function datasetIdOptions(client: Client): Promise<void> {
  const id = await client.edit("spec_123", {
    window: "latest",
    entities: { place: ["country/KEN"] },
  });
  await client.fetch(id, { currency: "EUR", partyTotals: true, layout: "frame" });
  // @ts-expect-error An edit builds nothing to lay out.
  await client.edit(id, { layout: "frame" });
}

export async function refOptions(client: Client, ref: DatasetRef): Promise<void> {
  await client.fetch(ref, { latest: true, layout: "frame", strict: true });
  await client.fetch(ref, { latest: "stored", onProgress: ({ rowsWritten }) => rowsWritten });
  // @ts-expect-error latest is true, false or "stored".
  await client.fetch(ref, { latest: "newest" });
  // @ts-expect-error A ref takes no window.
  await client.fetch(ref, { window: "latest" });
  // @ts-expect-error A ref takes no entities.
  await client.fetch(ref, { entities: { place: ["country/NGA"] } });
  // @ts-expect-error A ref takes no facets.
  await client.fetch(ref, { facets: { unit: "USDollar" } });
  // @ts-expect-error A ref holds its own party totals.
  await client.fetch(ref, { partyTotals: true });
  // @ts-expect-error slot is for a share.
  await client.fetch(ref, { slot: 1 });
}

export async function recipeOptions(client: Client, recipe: Recipe): Promise<void> {
  await client.fetch(recipe, { latest: "stored", strict: true, timeout: 60_000 });
  // @ts-expect-error A recipe takes no window; a filter step or an edit narrows its inputs.
  await client.fetch(recipe, { window: "latest" });
  // @ts-expect-error A recipe reads the latest version of its result.
  await client.fetch(recipe, { latest: true });
}

export function recipeCalls(match: Match, id: `spec_${string}`): Recipe[] {
  // @ts-expect-error A join states the columns it matches on.
  analysis.join(id, id, {});
  // @ts-expect-error A calculation reads a dataset, and a question is not one.
  analysis.rank("ODA to Kenya");
  // @ts-expect-error The comparison is one of six.
  analysis.filter(id, { where: ["period", "==", 2015] });
  return [analysis.filter(id, { keep: { recipient: [match, "country/GHA"] } }).growth()];
}

export async function shareOptions(client: Client, share: Share): Promise<void> {
  await client.fetch(share, { slot: 1, asOf: new Date() });
  await client.fetch("https://developmentfinance.org/s/k3Qx8vTa", { slot: 2 });
  // @ts-expect-error A share shows its frame as it is.
  await client.fetch(share, { latest: true });
  // @ts-expect-error A share takes no narrowing.
  await client.fetch(share, { entities: { place: ["country/NGA"] } });
  // @ts-expect-error A share takes no party totals.
  await client.fetch(share, { partyTotals: false });
  // @ts-expect-error A share's frame is in the frame layout.
  await client.fetch("https://developmentfinance.org/s/k3Qx8vTa", { layout: "long" });
}

export async function anyTarget(
  client: Client,
  target: Spec | DatasetRef | Recipe | Share,
): Promise<void> {
  await client.fetch(target, { timeout: 60_000, strict: true });
  // @ts-expect-error A target of unknown kind takes only the options every target shares.
  await client.fetch(target, { latest: true });
}

export async function answerOptions(answer: Answer): Promise<void> {
  await answer.fetch({ entities: { place: ["country/KEN"] }, partial: true, partyTotals: true });
  // @ts-expect-error An answer fetches its readings' newest versions.
  await answer.fetch({ latest: true });
  // @ts-expect-error asOf is for a share.
  await answer.fetch({ asOf: "2026-10-28" });
}
