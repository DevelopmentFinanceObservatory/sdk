/**
 * Fetching a target: a dataset's latest version, a ref's exact versions, the dataset a recipe
 * computes, or the version a share's slot shows.
 *
 * `latest: "stored"` reads the version DFO stores as each dataset's latest, and builds one only
 * where it stores none. A ref saved from `/api/v1` sends the ids it names, and the server answers
 * with the version it kept for them. For the latest version of a reading saved without its group
 * totals, the dataset is first edited to leave them out.
 */

import { shownFrameV2 } from "./components.ts";
import { shownDataset } from "./dataset.ts";
import type { Dataset } from "./dataset.ts";
import { capped, DfoError, withHint } from "../core/errors.ts";
import { checkedSpec, FETCH_OPTIONS, invalid, narrowingOf, narrows, otherLayout } from "./fetch.ts";
import type { CallOptions, FetchOptions, Narrowing } from "./fetch.ts";
import { shareIdIn, shownLine } from "./publication.ts";
import type { Share } from "./publication.ts";
import { fetchVersion, fetchVersions, keptVersion } from "./v2.ts";
import type { V2Call } from "./v2.ts";
import { DatasetRef, isDatasetMember, memberVersion, OPS_ID, SPEC_ID } from "../core/ref.ts";
import type { Spec } from "../core/ref.ts";
import { checkOptions } from "../core/options.ts";
import { givenConversion } from "./convert.ts";
import type { ConversionArgs } from "./convert.ts";
import { changeOf, editedDatasets, storedEdit } from "./edits.ts";
import { Recipe, recipeHint, withKeptVersions } from "./recipe.ts";
import type { Transport } from "../http/transport.ts";
import { isRecord } from "../core/json.ts";

const LATEST: readonly unknown[] = [undefined, false, true, "stored"];

export async function fetchDataset(
  transport: Transport,
  target: Spec | DatasetRef | Share | Recipe | string,
  options: FetchOptions = {},
): Promise<Dataset> {
  const { window, entities, facets, currency, priceBasis, baseYear, asOf, slot, ...rest } =
    checkOptions(FETCH_OPTIONS, options);
  const latest = rest.latest ?? undefined;
  const { strict, partyTotals, onProgress } = rest;
  if (!LATEST.includes(latest)) {
    throw invalid(`latest is true, false or "stored", not ${capped(JSON.stringify(latest))}.`);
  }
  const stored = latest === "stored";
  const narrowing = narrowingOf({ window, entities, facets });
  const conversion = { currency, priceBasis, baseYear };
  const callOf = () => ({
    deadline: transport.callDeadline(rest.timeout),
    signal: rest.signal,
    onProgress,
  });
  if (target instanceof Recipe) {
    const given = [
      ...givenOptions(narrowing, rest, conversion),
      ...(latest === true ? ["latest: true"] : []),
      ...(asOf == null ? [] : ["asOf"]),
      ...(slot == null ? [] : ["slot"]),
    ];
    if (given.length > 0) {
      throw invalid(
        `A fetch of a recipe takes no ${given.join(", ")}. It reads the latest version of the ` +
          "result. " +
          "Narrow or convert its inputs first, with client.edit or a filter step.",
      );
    }
    return fetchRecipe(transport, target, { ...callOf(), stored, strict });
  }
  const datasetId =
    typeof target === "string"
      ? target
      : isRecord(target) && "spec_id" in target
        ? checkedSpec(target).spec_id
        : null;
  if (datasetId !== null && (SPEC_ID.test(datasetId) || OPS_ID.test(datasetId))) {
    const given = [
      ...(otherLayout(rest.layout) ? ["layout"] : []),
      ...(latest === true ? ["latest: true"] : []),
      ...(asOf === undefined || asOf === null ? [] : ["asOf"]),
      ...(slot === undefined || slot === null ? [] : ["slot"]),
    ];
    if (given.length > 0) {
      throw invalid(
        `A /v2 fetch of a dataset takes no ${given.join(", ")}. It reads the latest version in ` +
          "the frame layout.",
      );
    }
    const change = changeOf({ ...narrowing, ...conversion, partyTotals });
    const call = callOf();
    const [dataset = datasetId] =
      change === null ? [] : await editedDatasets(transport, [datasetId], change, call);
    return fetchVersion(transport, dataset, { ...call, stored, strict });
  }
  if (shareIdIn(target) !== null) {
    const given = [
      ...givenOptions(narrowing, rest, conversion),
      ...(latest ? [`latest: ${JSON.stringify(latest)}`] : []),
    ];
    if (given.length > 0) {
      throw invalid(
        `A share fetch reads the exact frame a slot shows and takes no ${given.join(", ")}; ` +
          "narrow the rows of the dataset it returns, or pick another moment with asOf.",
      );
    }
    const call = callOf();
    const shown = await shownFrameV2(transport, target, slot, asOf, call);
    const dataset = await fetchVersion(transport, shown.specId, {
      ...call,
      version: shown.contentVersion,
      strict,
    });
    return shownDataset(dataset, shownLine(shown));
  }
  if ([asOf, slot].some((given) => given !== undefined && given !== null)) {
    throw invalid(
      "asOf and slot pick what a share showed, so they go with a Share or its URL, such as " +
        "client.fetch(share, { slot: 1 }).",
    );
  }
  if (!(target instanceof DatasetRef)) {
    const { spec_id: specId } = checkedSpec(target);
    throw invalid(
      `A fetch takes a spec whose spec_id is a spec_ or ops_ id, not ${capped(JSON.stringify(specId))}.`,
    );
  }
  const given = givenOptions(narrowing, rest, conversion);
  if (given.length > 0) {
    throw invalid(
      "A ref takes latest, strict, onProgress, timeout and signal alone, not " +
        `${given.join(", ")}.`,
    );
  }
  const call = callOf();
  const versions = latest
    ? await latestDatasets(transport, target, call)
    : target.members.map((member) => {
        const [dataset, version] = memberVersion(member);
        return { dataset, version };
      });
  return fetchVersions(transport, versions, { ...call, stored, strict });
}

async function latestDatasets(
  transport: Transport,
  ref: DatasetRef,
  call: V2Call,
): Promise<{ dataset: string }[]> {
  // A reading saved from `/api/v1` left its totals out by its rendering, which the dataset its id
  // moved to does not state.
  const cut = ref.members.flatMap((member) =>
    isDatasetMember(member) && member.rendering.without_party_totals === true
      ? [member.spec.spec_id]
      : [],
  );
  const change = changeOf({ partyTotals: false });
  const edited =
    cut.length === 0 || change === null ? [] : await editedDatasets(transport, cut, change, call);
  const moved = new Map(cut.map((dataset, index) => [dataset, edited[index]!]));
  return ref.members.map((member) => {
    const [dataset] = memberVersion(member);
    return { dataset: moved.get(dataset) ?? dataset };
  });
}

/** Stores `recipe` as a dataset and fetches its latest version. A refusal's message ends by
 *  naming the call of the step, or the id of the input, that the problem points at. */
async function fetchRecipe(
  transport: Transport,
  recipe: Recipe,
  call: V2Call & { stored: boolean; strict: boolean | undefined },
): Promise<Dataset> {
  recipe = await withKeptVersions(recipe, (saved) => keptVersion(transport, saved, call));
  try {
    const id = await storedEdit(transport, { derive: recipe.derive() }, call);
    return await fetchVersion(transport, id, call);
  } catch (error) {
    const hint = error instanceof DfoError ? recipeHint(recipe, error.problem?.["pointer"]) : null;
    throw hint === null ? error : withHint(error as DfoError, hint, { cause: error });
  }
}

/** The options a call names that convert, narrow or render a dataset, which a share and a ref
 *  refuse, since each reads exact versions. An empty `entities` or `facets` names nothing, and
 *  `layout: "frame"` is what every fetch returns. */
function givenOptions(
  narrowing: Narrowing,
  options: CallOptions,
  conversion: ConversionArgs,
): string[] {
  return [
    ...givenConversion(conversion),
    narrowing.window !== undefined && "window",
    narrows({ entities: narrowing.entities }) && "entities",
    narrows({ facets: narrowing.facets }) && "facets",
    options.partyTotals !== undefined && "partyTotals",
    otherLayout(options.layout) && `layout: ${capped(JSON.stringify(options.layout))}`,
  ].filter((name) => name !== false);
}
