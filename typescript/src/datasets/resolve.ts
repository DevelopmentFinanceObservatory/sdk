/**
 * Fetching a target: a dataset's latest version, a ref's exact versions, the dataset a recipe
 * computes, or the version a share's slot shows.
 *
 * A spec, or a dataset id, fetches the latest version through `fetchVersion` in `v2.ts`. When
 * the call narrows or converts it, the dataset is first edited in one request (`edits.ts`). A ref
 * fetches the version each member names, or with `latest` each dataset's latest version, as one
 * Dataset whose members follow the ref's order. A ref whose members were fetched from `/api/v1`,
 * which DFO does not serve, is refused before any request.
 *
 * A recipe is stored as a dataset in one request, and its id is fetched as any other. A problem that
 * points at a step or an input of it says which call that is.
 *
 * A share fetch finds the version a slot shows (`shownFrameV2` in `components.ts`) and reads that
 * exact version. The dataset's text form names the share, slot, card title and day.
 */

import { shownFrameV2 } from "./components.ts";
import { shownDataset } from "./dataset.ts";
import type { Dataset } from "./dataset.ts";
import { capped, DfoError, withHint } from "../core/errors.ts";
import {
  checkedSpec,
  FETCH_OPTIONS,
  invalid,
  narrowingOf,
  narrows,
  otherLayout,
  versionsOf,
} from "./fetch.ts";
import type { CallOptions, FetchOptions, Narrowing } from "./fetch.ts";
import { shareIdIn, shownLine } from "./publication.ts";
import type { Share } from "./publication.ts";
import { fetchVersion, fetchVersions } from "./v2.ts";
import type { V2Call } from "./v2.ts";
import { DatasetRef, OPS_ID, SPEC_ID } from "../core/ref.ts";
import type { Spec } from "../core/ref.ts";
import { checkOptions } from "../core/options.ts";
import { givenConversion } from "./convert.ts";
import type { ConversionArgs } from "./convert.ts";
import { changeOf, editedDatasets, storedEdit } from "./edits.ts";
import { Recipe, recipeHint } from "./recipe.ts";
import type { Transport } from "../http/transport.ts";
import { isRecord } from "../core/json.ts";

/**
 * Fetches a dataset's latest version, in another unit when `currency` is given, the exact
 * versions a ref names, or with `latest` the latest version of each of a ref's datasets. A share,
 * or its URL, reads the exact version its slot shows, or with `asOf` showed then.
 *
 * @throws {InvalidRequestError} The target is neither a dataset id, a ref, a recipe, a share nor a
 *   spec `checkedSpec` accepts; an option is given that its target does not take, or is malformed; or
 *   a ref names versions of an API DFO does not serve, all before any request; a share of
 *   several slots is given no `slot`, or one past its last; or `asOf` is before the slot first
 *   served data.
 * @throws {VersionUnavailableError} A version can no longer be fetched.
 * @throws {DfoError} The server refused a request.
 */
export async function fetchDataset(
  transport: Transport,
  target: Spec | DatasetRef | Share | Recipe | string,
  options: FetchOptions = {},
): Promise<Dataset> {
  const { window, entities, facets, currency, priceBasis, baseYear, latest, asOf, slot, ...rest } =
    checkOptions(FETCH_OPTIONS, options);
  const { strict, partyTotals } = rest;
  const narrowing = narrowingOf({ window, entities, facets });
  const conversion = { currency, priceBasis, baseYear };
  const callOf = () => ({
    deadline: transport.callDeadline(rest.timeout),
    signal: rest.signal,
  });
  if (target instanceof Recipe) {
    const given = [
      ...givenOptions(narrowing, rest, conversion),
      ...(latest == null || !latest ? [] : ["latest"]),
      ...(asOf == null ? [] : ["asOf"]),
      ...(slot == null ? [] : ["slot"]),
    ];
    if (given.length > 0) {
      throw invalid(
        `A fetch of a recipe takes strict, timeout and signal alone, not ${given.join(", ")}. ` +
          "Narrow or convert its inputs first, with client.edit or a filter step.",
      );
    }
    return fetchRecipe(transport, target, { ...callOf(), strict });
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
      ...(latest === undefined || !latest ? [] : ["latest"]),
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
    return fetchVersion(transport, dataset, { ...call, strict });
  }
  if (latest !== undefined && typeof latest !== "boolean") {
    throw invalid(`latest is true or false, not ${capped(JSON.stringify(latest))}.`);
  }
  if (shareIdIn(target) !== null) {
    const given = [
      ...givenOptions(narrowing, rest, conversion),
      ...(latest === true ? ["latest: true"] : []),
    ];
    if (given.length > 0) {
      throw invalid(
        `A share fetch reads the exact frame a slot shows and takes no ${given.join(", ")}; ` +
          "narrow the rows of the dataset it returns, or pick another moment with asOf.",
      );
    }
    const call = callOf();
    const shown = await shownFrameV2(transport, target, slot, asOf, call.deadline);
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
  const versions = versionsOf(target);
  const given = givenOptions(narrowing, rest, conversion);
  if (given.length > 0) {
    throw invalid(
      "A ref of /v2 versions takes latest, strict, timeout and signal alone, not " +
        `${given.join(", ")}.`,
    );
  }
  return fetchVersions(
    transport,
    versions.map(({ dataset, version }) => ({ dataset, ...(latest === true ? {} : { version }) })),
    { ...callOf(), strict },
  );
}

/**
 * Stores `recipe` as a dataset and fetches its latest version.
 *
 * @throws {DfoError} The server refused to store it or to build it. The message ends by naming the
 *   call of the step, or the id of the input, that the problem points at.
 */
async function fetchRecipe(
  transport: Transport,
  recipe: Recipe,
  call: V2Call & { strict: boolean | undefined },
): Promise<Dataset> {
  try {
    const id = await storedEdit(transport, { derive: recipe.derive() }, call);
    return await fetchVersion(transport, id, call);
  } catch (error) {
    const hint = error instanceof DfoError ? recipeHint(recipe, error.problem?.["pointer"]) : null;
    throw hint === null ? error : withHint(error as DfoError, hint, { cause: error });
  }
}

/**
 * The options a call names that convert, narrow or render a dataset, which a share and a ref
 * refuse, since each reads exact versions. An empty `entities` or `facets` names nothing, and
 * `layout: "frame"` is what every fetch returns.
 */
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
