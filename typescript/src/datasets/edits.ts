/**
 * Editing a dataset through `POST /v2/datasets`, which stores the edited definition and answers
 * its dataset id, as the Python client's `dfo._datasets.edits` does.
 *
 * `changeOf` reads a fetch's narrowing, conversion and `partyTotals` into a `Change`, checked
 * before any request, and `editedDatasets` applies one to each dataset. The server checks what
 * only it can: whether a dataset takes a role, whether a dcid is a node, and whether it has the
 * rates of a conversion.
 *
 * A role bound to dcids is closed in the same edit, since a definition binds a role or leaves it
 * open. `party_totals` speaks of the open roles alone: a definition of aid to Kenya that says
 * nothing of the provider holds the group totals, such as DAC countries, beside their members
 * whatever it states. So a dropped `provider` or `recipient` is opened, and `partyTotals: false`
 * opens each party the dataset takes and says nothing of, which gives it a row for each one. `open_roles` is replaced whole, so both
 * first read the dataset's definition.
 */

import { checkedConversion } from "./convert.ts";
import type { Conversion, ConversionArgs } from "./convert.ts";
import { dcidsOf, facetScope, invalid, mapOf, windowScope } from "./fetch.ts";
import type { Narrowing } from "./fetch.ts";
import { checkIds, datasetObject, objectAt, objectOf, send, unexpected } from "./v2.ts";
import type { V2Call } from "./v2.ts";
import { clientError, DfoError, InvalidRequestError, withHint } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { declareOptions } from "../core/options.ts";
import { SPEC_ID } from "../core/ref.ts";
import { traceIdOf } from "../core/trace.ts";
import type { Transport } from "../http/transport.ts";

/** Route 5, which stores a definition or applies an edit. */
const DATASETS_V2_PATH = "/datasets";
/** The roles a definition can leave open. */
const PARTIES = ["provider", "recipient"];
/** The `/v2` facet axis each `/api/v1` axis names. */
const V2_FACETS = new Map([["measurementMethod", "measurement_method"]]);
const V2_ROLES = new Map([
  ["origin", "provider"],
  ["destination", "recipient"],
]);

/** The `/v2` role a `/api/v1` role key names. Any other key stays as given. */
export const v2Role = (role: string): string => V2_ROLES.get(role) ?? role;

/** What `client.edit` changes in a dataset, and how it is sent. */
export type EditOptions = Narrowing &
  Conversion & {
    /** true keeps the rows of group totals, such as DAC countries, on a role the dataset leaves
     *  open. false leaves them out, with a row for each provider or recipient the dataset said
     *  nothing of. Left out, the dataset keeps its own choice. */
    partyTotals?: boolean;
    /** The longest the call takes, in milliseconds. */
    timeout?: number;
    signal?: AbortSignal;
  };

/** The keys `client.edit` takes. */
export const EDIT_OPTIONS = declareOptions<EditOptions>("client.edit", {
  window: true,
  entities: true,
  facets: true,
  currency: true,
  priceBasis: true,
  baseYear: true,
  partyTotals: true,
  timeout: true,
  signal: true,
});

/** What an edit changes, in the names `/v2` takes. */
export type Change = {
  /** The members of the edit's `set`, without `open_roles`. */
  readonly members: Readonly<Record<string, unknown>>;
  readonly roles: Readonly<Record<string, readonly string[]>>;
  /** The roles to drop. */
  readonly dropped: readonly string[];
};

/**
 * The change a fetch's options ask for, or null when they ask for none. `{}` as `entities` or
 * `facets` asks for none. `entities` holds dcids, as `withEntityDcids` reads them.
 *
 * @throws {InvalidRequestError} An option breaks its rule, `entities` names one role by two keys,
 *   or `partyTotals` is not a boolean (`invalid_argument`).
 */
export function changeOf(
  options: ConversionArgs & {
    readonly [K in keyof Narrowing]?: unknown;
  } & { readonly partyTotals?: unknown },
): Change | null {
  const { window, entities, facets, partyTotals } = options;
  const unit = checkedConversion(options, facets);
  const members: Record<string, unknown> = {};
  if (window !== undefined && window !== null) {
    const { kind, start_year: from, end_year: to } = windowScope(window);
    members["window"] = kind === "range" ? { kind, from, to } : { kind };
  }
  const roles: Record<string, readonly string[]> = {};
  const dropped: string[] = [];
  const named = new Set<string>();
  for (const [key, given] of Object.entries(mapOf("entities", entities ?? {}))) {
    const role = v2Role(key);
    if (named.has(role)) {
      throw invalid(
        "entities names one role by two keys: origin is provider, and destination is recipient.",
      );
    }
    named.add(role);
    if (given === null) {
      dropped.push(role);
      continue;
    }
    const dcids = dcidsOf(given);
    if (dcids === undefined) {
      throw invalid(
        `entities.${key} is not a list of dcids; bind the role to a list such as ` +
          '["country/FRA"], or to null to drop it.',
      );
    }
    roles[role] = dcids;
  }
  if (Object.keys(roles).length > 0) members["roles"] = roles;
  const axes = Object.entries(facetScope(mapOf("facets", facets ?? {})));
  if (axes.length > 0) {
    members["facets"] = Object.fromEntries(
      axes.map(([axis, { ref }]) => [V2_FACETS.get(axis) ?? axis, ref]),
    );
  }
  if (unit !== undefined) members["unit"] = unit;
  if (partyTotals !== undefined) {
    if (typeof partyTotals !== "boolean") {
      throw invalid(`partyTotals is true or false, not ${JSON.stringify(partyTotals)}.`);
    }
    members["party_totals"] = partyTotals ? "kept" : "left_out";
  }
  return Object.keys(members).length > 0 || dropped.length > 0 ? { members, roles, dropped } : null;
}

/**
 * The id of each dataset with `change` applied, each id once, in order.
 *
 * @throws {InvalidRequestError} A malformed id, or no v2 base URL (`invalid_argument`); no
 *   request is sent.
 * @throws {DfoError} The server refused an edit, or `partyTotals: false` asks for what a dataset
 *   of one variable cannot leave out. The message names the dataset.
 * @throws {ContractError} A response the contract does not give.
 */
export async function editedDatasets(
  transport: Transport,
  datasets: readonly string[],
  change: Change,
  call: V2Call,
): Promise<`spec_${string}`[]> {
  for (const dataset of datasets) checkIds(dataset, undefined);
  const base = transport.v2BaseUrl;
  if (base === null) {
    throw invalid('An edit of a dataset needs a client built with dataApi: "v2".');
  }
  const edited = new Set<`spec_${string}`>();
  for (const dataset of datasets) {
    try {
      const edit = await editOf(transport, base, dataset, change, call);
      edited.add(await storedEdit(transport, base, edit, call));
    } catch (error) {
      throw error instanceof DfoError
        ? withHint(error, `The edit was of ${dataset}.`, { cause: error })
        : error;
    }
  }
  return [...edited];
}

/** The body of `change` as an edit of `dataset`. */
async function editOf(
  transport: Transport,
  base: URL,
  dataset: string,
  { members, roles, dropped }: Change,
  call: V2Call,
): Promise<Record<string, unknown>> {
  const set = { ...members };
  const clear = dropped.map((role) => `roles.${role}`);
  const bound = PARTIES.filter((role) => Object.hasOwn(roles, role));
  const parties = PARTIES.filter((role) => dropped.includes(role));
  const withoutTotals = members["party_totals"] === "left_out";
  let opened: string[] | null = null;
  if (parties.length > 0 || withoutTotals) {
    const sent = await datasetObject(transport, base, dataset, call);
    const body = objectOf(sent);
    const definition = body["definition"];
    if (!isRecord(definition)) {
      throw clientError("contract_violation", {
        detail: `${sent.url.pathname} answered no definition to edit.`,
        pointer: "/definition",
        traceId: traceIdOf(sent.response.headers),
      });
    }
    const listed = definition["open_roles"];
    const held = Array.isArray(listed) ? listed.map(String) : [];
    // A definition of one variable takes no open role, and its options cannot be read, so what the
    // dataset states of its columns names its parties.
    const oneVariable = Object.hasOwn(objectAt(definition["shape"]), "variable");
    if (withoutTotals) {
      const columns = oneVariable ? columnsOf(body) : [];
      const named = Object.keys(objectAt(definition["roles"])).concat(bound, held);
      for (const role of PARTIES) {
        if (parties.includes(role) || (named.includes(role) && !dropped.includes(role))) continue;
        const taken = oneVariable
          ? columns.includes(role)
          : await takes(transport, base, dataset, role, call);
        if (taken) parties.push(role);
      }
    }
    if (!oneVariable) {
      if (parties.length > 0) {
        const kept = held.filter((role) => !bound.includes(role));
        opened = [...new Set([...kept, ...parties])].sort();
      }
    } else if (withoutTotals && parties.length > 0) {
      throw invalid(
        `partyTotals: false cannot leave out the group totals of ${parties.sort().join(" and ")} ` +
          "here, since a dataset of one variable opens no role. Fetch it without partyTotals, " +
          "and drop the rows whose _party_kind column is total.",
      );
    }
  }
  if (opened === null) clear.push(...bound.map((role) => `open_roles.${role}`));
  else set["open_roles"] = opened;
  return {
    base: dataset,
    ...(Object.keys(set).length > 0 ? { set } : {}),
    ...(clear.length > 0 ? { clear } : {}),
  };
}

/** The names of the columns a dataset states, at `as_input.columns`. */
function columnsOf(body: Readonly<Record<string, unknown>>): unknown[] {
  const columns = objectAt(body["as_input"])["columns"];
  return Array.isArray(columns) ? columns.map((column) => objectAt(column)["name"]) : [];
}

/** Whether the rows of `dataset` have the party `role`. Germany's total ODA has no recipient, and
 *  a build of it with one open is refused. */
async function takes(
  transport: Transport,
  base: URL,
  dataset: string,
  role: string,
  call: V2Call,
): Promise<boolean> {
  const url = new URL(`${base.href}${DATASETS_V2_PATH}/${dataset}/options`);
  url.search = new URLSearchParams({ axis: role, page_size: "1" }).toString();
  try {
    await send(transport, "GET", url, call);
  } catch (error) {
    if (error instanceof InvalidRequestError && error.code === "request_invalid") return false;
    throw error;
  }
  return true;
}

/**
 * Posts an edit to `POST /v2/datasets` and returns the stored dataset's id.
 *
 * @throws {DfoError} The server answered a problem, mapped by its `action`.
 * @throws {ContractError} The answer is not a dataset with a `spec_` id (`contract_violation`),
 *   or has a status the contract does not give (`unexpected_response`).
 */
export async function storedEdit(
  transport: Transport,
  base: URL,
  edit: Readonly<Record<string, unknown>>,
  call: V2Call,
): Promise<`spec_${string}`> {
  const url = new URL(`${base.href}${DATASETS_V2_PATH}`);
  const sent = await send(transport, "POST", url, call, { json: edit });
  if (sent.response.status !== 200 && sent.response.status !== 201) {
    throw unexpected(sent, "POST");
  }
  const id = objectOf(sent)["id"];
  if (typeof id !== "string" || !SPEC_ID.test(id)) {
    throw clientError("contract_violation", {
      detail: `POST ${sent.url.pathname} answered no spec_ id at /id.`,
      pointer: "/id",
      traceId: traceIdOf(sent.response.headers),
    });
  }
  return id as `spec_${string}`;
}
