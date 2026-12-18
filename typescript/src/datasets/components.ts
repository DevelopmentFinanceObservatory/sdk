/**
 * The v2 component and page operations over the existing publication values.
 *
 * Each operation takes one `deadline`, the clock reading the client's `timeout` sets for the whole
 * call, and passes it to every request, whose retry waits it bounds.
 *
 * The server keys a create by its owner and body for 24 hours, so a second `share` of the same
 * cards in that time answers the page the first one made. A withdrawn page is not answered again.
 * `shareV2` refuses a page that has changed since (`edit_conflict`), naming its id and URL.
 */

import {
  clientError,
  DfoError,
  DfoTimeoutError,
  InvalidRequestError,
  NetworkError,
  serverCode,
  ServerError,
  withHint,
} from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { DatasetRef, memberVersion } from "../core/ref.ts";
import type { JsonResponse, Transport } from "../http/transport.ts";
import {
  Card,
  Share,
  Served,
  asOfMoment,
  cardTitle,
  checkSlot,
  chosenSlot,
  shareIdOf,
  today,
} from "./publication.ts";
import type { CardKind, ServedFields, ShareUrl, ShownFrame } from "./publication.ts";

const ID = /^comp_[0-9A-HJKMNP-TV-Z]{26}$/;
const VERSION = /^cv_[0-9a-f]{32}$/;
const SAVED_VERSION = /^(?:cv|ocv)_[a-z0-9]{1,128}$/;
const EDITABLE = { "accept-encoding": "identity" };
/** The code of a share the server answered with an earlier page, since edited. */
const EDITED = "edit_conflict";

type Component = Record<string, unknown> & { id: string; kind: string; revision: number };

export type ComponentCitation = { readonly text: string; readonly url: string };

export class LegacyShareNotMappedError extends Error {}

function base(transport: Transport): string {
  if (transport.componentBaseUrl === null)
    throw clientError("invalid_argument", {
      detail: 'Use componentApi: "v2" for this operation.',
    });
  return transport.componentBaseUrl.href.replace(/\/$/, "");
}

function targetId(target: unknown): string {
  return typeof target === "string" && ID.test(target)
    ? target
    : shareIdOf(target, { components: true });
}

function invalid(detail: string): never {
  throw clientError("contract_violation", { detail });
}

function component(value: unknown): Component {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    !ID.test(value.id) ||
    typeof value.kind !== "string" ||
    typeof value.revision !== "number" ||
    !Number.isSafeInteger(value.revision) ||
    value.revision < 1
  ) {
    return invalid("The component reply names an invalid id or revision.");
  }
  return value as Component;
}

async function get(
  transport: Transport,
  id: string,
  options: { deadline: number; expand?: boolean; legacyRead?: boolean; revision?: number },
): Promise<{ body: Component; response: JsonResponse }> {
  const prefix = `${base(transport)}/components/`;
  const { deadline } = options;
  let response: JsonResponse;
  try {
    response = await transport.request({
      url: prefix + id,
      headers: EDITABLE,
      returnRedirect: true,
      query: { expand: options.expand ? "items" : undefined, revision: options.revision },
      deadline,
    });
  } catch (error) {
    if (
      options.legacyRead &&
      /^[A-Za-z0-9]{8}$/.test(id) &&
      error instanceof DfoError &&
      error.status === 404 &&
      error.code === "not_found"
    )
      throw new LegacyShareNotMappedError(undefined, { cause: error });
    throw error;
  }
  if (response.status === 0) {
    response = await transport.request({
      url: prefix + id,
      headers: EDITABLE,
      follow: true,
      query: { expand: options.expand ? "items" : undefined, revision: options.revision },
      deadline,
    });
    if (
      !response.url.href.startsWith(prefix) ||
      !ID.test(response.url.pathname.split("/").at(-1) ?? "")
    )
      return invalid("An old component redirects outside the component route.");
  } else if (response.status === 308) {
    const location = response.headers.get("location");
    if (!location) return invalid("An old component redirect has no Location.");
    const moved = transport.originUrl(location);
    if (!moved.href.startsWith(prefix) || !ID.test(moved.pathname.split("/").at(-1) ?? ""))
      return invalid("An old component redirects outside the component route.");
    response = await transport.request({ url: moved.href, headers: EDITABLE, deadline });
  }
  return { body: component(response.body), response };
}

export async function makeComponent(
  transport: Transport,
  state: Record<string, unknown>,
  deadline: number,
): Promise<Component> {
  return component(
    (await transport.request({ url: `${base(transport)}/components`, json: state, deadline })).body,
  );
}

/**
 * The dataset and version the one member of `ref` names.
 *
 * @throws {InvalidRequestError} The member is data DFO computed, which a v2 component cannot name
 *   (`invalid_argument`).
 */
export function storedVersion(ref: DatasetRef): readonly [string, string] {
  const [dataset, version] = memberVersion(ref.members[0]!);
  if (version.startsWith("ocv_")) {
    throw clientError("invalid_argument", {
      detail:
        `A v2 card or citation names a dataset version, and ${dataset} at ${version} is data DFO ` +
        'computed. A client without componentApi: "v2" makes cards of computed data, and ' +
        "data.toBytes() keeps its rows.",
    });
  }
  return [dataset, version];
}

/**
 * Creates a card on the exact version, with the drawing controls v2 defines.
 *
 * @throws {InvalidRequestError} `ref` names data DFO computed (`invalid_argument`), and no request
 *   is sent.
 */
export async function createCardV2(
  transport: Transport,
  kind: CardKind,
  ref: DatasetRef,
  intent: Readonly<Record<string, unknown>>,
  deadline: number,
  published = true,
): Promise<Card> {
  const [dataset, version] = storedVersion(ref);
  const { title, ...editor } = intent;
  const saved = await makeComponent(
    transport,
    {
      kind: kind === "stat" ? "key_number" : kind,
      source: { dataset, version },
      published,
      ...(title === undefined ? {} : { title }),
      ...(kind === "source" ? {} : { select: { intent: editor } }),
    },
    deadline,
  );
  const payload = isRecord(saved.payload) ? saved.payload : {};
  const chart = isRecord(payload.chart) ? payload.chart : {};
  const summary = isRecord(chart.fact_summary) ? chart.fact_summary : {};
  const seriesCut =
    typeof summary.series_cut === "number" &&
    Number.isSafeInteger(summary.series_cut) &&
    summary.series_cut >= 0
      ? summary.series_cut
      : 0;
  return new Card({
    id: saved.id,
    revision: saved.revision,
    kind,
    ref,
    title: typeof saved.title === "string" ? saved.title : cardTitle(chart),
    writeToken: "",
    heldUntil: null,
    pinned: false,
    series: (Array.isArray(summary.series) ? summary.series.length : 0) + seriesCut,
    seriesCut,
  });
}

function items(page: Component): unknown[] {
  if (page.kind !== "page" || !Array.isArray(page.items))
    throw clientError("invalid_argument", {
      detail: "This component is not a share page.",
    });
  return page.items;
}

type SnapshotDrawing = { revision: number; version: string };

function holds(page: Component, expected: readonly unknown[]): boolean {
  const actual = items(page);
  return (
    actual.length === expected.length &&
    actual.every((item, index) => (isRecord(item) ? item.id : item) === expected[index])
  );
}

function checkPage(page: Component, expected: readonly unknown[]): void {
  if (!holds(page, expected)) invalid("The page no longer matches the requested share.");
}

const pageUrl = (transport: Transport, id: string): ShareUrl =>
  `${transport.baseUrl.origin}/s/${id}` as ShareUrl;

/** Whether an expanded page item keeps one drawing (true) or follows new data (false). Null when
 *  it says neither, as a note or an unavailable card does. */
function isFixed(item: unknown): boolean | null {
  if (!isRecord(item)) return null;
  if (isRecord(item.drawn_on)) return !("since" in item.drawn_on);
  const version = isRecord(item.source) ? item.source.version : undefined;
  return version === undefined || version === null ? null : true;
}

function drawnVersion(item: Component): unknown {
  const drawn = isRecord(item.drawn_on) ? item.drawn_on.version : undefined;
  const source = isRecord(item.source) ? item.source.version : undefined;
  return drawn ?? source;
}

function shareValue(transport: Transport, page: Component, latest: boolean): Share {
  const site = transport.baseUrl.origin;
  const dataUrls = items(page).flatMap((one, index) => {
    if (isRecord(one)) {
      if (!latest && isRecord(one.drawn_on) && "since" in one.drawn_on)
        return invalid("The snapshot contains an unfrozen slot.");
      if (one.kind === "note") return [];
    }
    if (latest) {
      const id = isRecord(one) ? one.id : one;
      return typeof id === "string" && ID.test(id)
        ? [`${site}/s/${page.id}/data.csv?slot=${index + 1}`]
        : [];
    }
    // An unavailable saved drawing is represented by its component ID.
    if (typeof one === "string" && ID.test(one)) return [];
    const saved = component(one);
    const version = drawnVersion(saved);
    if (typeof version !== "string" || !SAVED_VERSION.test(version))
      return invalid("The snapshot slot names no saved drawing.");
    const query = new URLSearchParams({
      page_revision: String(page.revision),
      component_id: saved.id,
      revision: String(saved.revision),
      content_version: version,
      slot: String(index + 1),
    });
    return [`${site}/s/${page.id}/data.csv?${query}`];
  });
  return new Share({
    id: page.id,
    url: pageUrl(transport, page.id),
    embedUrl: `${site}/embed/${page.id}` as ShareUrl,
    dataUrls,
    revision: page.revision,
    latest,
    writeToken: null,
  });
}

/** The current page `target` names and the strong ETag an edit of it sends. */
async function editable(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<{ page: Component; tag: string }> {
  const { body, response } = await get(transport, targetId(target), { deadline });
  items(body);
  const tag = response.headers.get("etag");
  if (tag === null || !/^"[^"\r\n]+"$/.test(tag))
    return invalid("The editable component read has no strong ETag.");
  return { page: body, tag };
}

async function change(
  transport: Transport,
  { page, tag }: { page: Component; tag: string },
  patch: Record<string, unknown>,
  deadline: number,
): Promise<Component> {
  const { body } = await transport.request({
    url: `${base(transport)}/components/${page.id}`,
    method: "PATCH",
    headers: { ...EDITABLE, "if-match": tag, "content-type": "application/merge-patch+json" },
    json: patch,
    deadline,
  });
  return component(body);
}

/**
 * The live page `target` names and its ETag. The edit sends the ETag of the revision checked here,
 * so the server refuses it when the page was fixed in between.
 *
 * @throws {InvalidRequestError} The page is a snapshot, or its URL or id was given and no slot
 *   shows whether it is live (`share_not_replaceable`).
 */
async function replaceable(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<{ page: Component; tag: string }> {
  if (target instanceof Share && !target.latest)
    throw notReplaceable(target.id, "is a snapshot, which keeps its cards");
  const edit = await editable(transport, target, deadline);
  const states = items(await readRevision(transport, edit.page, deadline)).map(isFixed);
  if (states.includes(true))
    throw notReplaceable(edit.page.id, "is a snapshot, which keeps its cards");
  if (states.length > 0 && !states.includes(false) && !(target instanceof Share))
    throw notReplaceable(
      edit.page.id,
      "draws no card now, so its URL does not say whether it is live. Pass the live Share that " +
        "share returned as replace",
    );
  return edit;
}

const notReplaceable = (id: string, reason: string): InvalidRequestError =>
  new InvalidRequestError({
    code: serverCode("share_not_replaceable"),
    detail: `Share ${id} ${reason}; share the cards without replace for a new page.`,
  });

/**
 * Publishes `cards` on a new page, or on the live page `replace` names. Every read and check comes
 * before the first write.
 *
 * @throws {InvalidRequestError} An argument is malformed, or a card is unpublished or has a newer
 *   revision (`invalid_argument`); `replace` names a snapshot (`share_not_replaceable`); or the
 *   server answered with the page of an earlier, identical share that has changed since
 *   (`edit_conflict`).
 */
export async function shareV2(
  transport: Transport,
  cards: unknown,
  latest: unknown,
  replace: unknown,
  deadline: number,
): Promise<Share> {
  const shown: unknown[] = cards instanceof Card ? [cards] : Array.isArray(cards) ? cards : [];
  if (shown.length < 1 || shown.length > 24)
    throw clientError("invalid_argument", { detail: "Supply one to 24 cards for the page." });
  if (!shown.every((card): card is Card => card instanceof Card))
    throw clientError("invalid_argument", { detail: "A page item must be a Card." });
  if (typeof latest !== "boolean" || (replace !== undefined && !latest))
    throw clientError("invalid_argument", {
      detail: "Replace a page with latest: true, or create a snapshot with latest: false.",
    });
  const edit = replace === undefined ? undefined : await replaceable(transport, replace, deadline);
  const chosen: { item: Component; copied: boolean; dataset: string }[] = [];
  const drawings: SnapshotDrawing[] = [];
  for (const card of shown) {
    const item = await currentCard(transport, card, deadline);
    const { source } = item;
    if (!isRecord(source) || typeof source.dataset !== "string")
      return invalid("A card needs a source dataset.");
    // A live page shows a published copy of a card that names its version.
    const copied = latest && "version" in source;
    if (item.published === false && !copied)
      throw clientError("invalid_argument", {
        detail:
          `Card ${card.id} is unpublished, so a page cannot show it. Make a published card of the ` +
          "data with client.cards, such as client.cards.source(data).",
      });
    if (!latest) {
      const version = drawnVersion(item);
      if (typeof version !== "string" || !VERSION.test(version))
        return invalid("The card names no exact v2 version to freeze.");
      drawings.push({ revision: item.revision, version });
    }
    chosen.push({ item, copied, dataset: source.dataset });
  }
  const selected: string[] = [];
  for (const { item, copied, dataset } of chosen) {
    const placed = copied
      ? await makeComponent(
          transport,
          { kind: item.kind, source: { dataset }, title: item.title, select: item.select },
          deadline,
        )
      : item;
    selected.push(placed.id);
  }
  if (edit !== undefined)
    return shareValue(
      transport,
      await change(transport, edit, { items: selected }, deadline),
      true,
    );
  const page = await createPage(transport, selected, latest ? undefined : drawings, deadline);
  try {
    return await createdShare(transport, page, selected, latest ? undefined : drawings, deadline);
  } catch (error) {
    if (!(error instanceof DfoError) || error.code === EDITED) throw error;
    const url = pageUrl(transport, page.id);
    throw withHint(
      error,
      `DFO published the page ${page.id} at ${url} before this error, and ` +
        `client.unshare("${url}") takes it down.`,
    );
  }
}

/** The current revision of `card`, which must be the one the caller holds. */
async function currentCard(transport: Transport, card: Card, deadline: number): Promise<Component> {
  const canonical = ID.test(card.id);
  const { body } = await get(transport, card.id, {
    deadline,
    ...(canonical ? {} : { revision: card.revision }),
  });
  const head = canonical ? body : (await get(transport, body.id, { deadline })).body;
  if (head.revision !== body.revision || body.revision !== card.revision)
    throw clientError("invalid_argument", {
      detail: "Use the current card revision to add a page item.",
    });
  return head;
}

async function createPage(
  transport: Transport,
  selected: readonly string[],
  snapshot: readonly SnapshotDrawing[] | undefined,
  deadline: number,
): Promise<Component> {
  const state = { kind: "page", items: selected, ...(snapshot ? { snapshot } : {}) };
  try {
    return await makeComponent(transport, state, deadline);
  } catch (error) {
    const unsettled =
      error instanceof NetworkError ||
      error instanceof DfoTimeoutError ||
      error instanceof ServerError;
    if (!unsettled || error.code === "offline") throw error;
    throw withHint(
      error,
      "DFO may have published the page before this error. The same share call within 24 hours " +
        "answers that page and makes no second one.",
    );
  }
}

/** The share a create answered, once the page holds what was asked for. A page past revision 1 is
 *  one an earlier, identical create made. */
async function createdShare(
  transport: Transport,
  page: Component,
  selected: readonly string[],
  drawings: readonly SnapshotDrawing[] | undefined,
  deadline: number,
): Promise<Share> {
  const earlier = page.revision > 1;
  if (!holds(page, selected)) throw editedPage(transport, page);
  if (drawings === undefined) {
    if (earlier && items(await readRevision(transport, page, deadline)).some(isFixed))
      throw editedPage(transport, page);
    return shareValue(transport, page, true);
  }
  const expanded = await readRevision(transport, page, deadline);
  checkPage(expanded, selected);
  for (const [index, item] of items(expanded).entries()) {
    const saved = component(item);
    const expected = drawings[index];
    if (
      saved.revision !== expected?.revision ||
      drawnVersion(saved) !== expected.version ||
      !isFixed(saved)
    ) {
      if (earlier) throw editedPage(transport, page);
      return invalid("The snapshot drew another card revision or version.");
    }
  }
  return shareValue(transport, expanded, false);
}

function editedPage(transport: Transport, page: Component): InvalidRequestError {
  const url = pageUrl(transport, page.id);
  return new InvalidRequestError({
    code: serverCode(EDITED),
    detail:
      `DFO answered with the page an earlier, identical share made, ${page.id} at ${url}, and that ` +
      `page has changed since. client.unshare("${url}") takes it down, and the same share call ` +
      "then makes a new page.",
  });
}

/** The page revision `page` names, with its items expanded. */
async function readRevision(
  transport: Transport,
  page: Component,
  deadline: number,
): Promise<Component> {
  const { body } = await get(transport, page.id, {
    expand: true,
    revision: page.revision,
    deadline,
  });
  if (body.id !== page.id || body.revision !== page.revision)
    return invalid("The snapshot read named another page revision.");
  return body;
}

export async function snapshotV2(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<Share> {
  const edit = await editable(transport, target, deadline);
  const page = await change(transport, edit, { fix: true, require_snapshot: true }, deadline);
  const expanded = await readRevision(transport, page, deadline);
  checkPage(expanded, items(page));
  return shareValue(transport, expanded, false);
}

/** Withdraws the page. One already withdrawn counts as done. */
export async function withdrawV2(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<void> {
  try {
    const { page, tag } = await editable(transport, target, deadline);
    await transport.requestRaw({
      url: `${base(transport)}/components/${page.id}`,
      method: "DELETE",
      headers: { "if-match": tag },
      deadline,
    });
  } catch (error) {
    if (!(error instanceof DfoError) || error.code !== "component_withdrawn") throw error;
  }
}

function timestamp(value: unknown): Date {
  if (typeof value !== "string") return invalid("The component history has no timestamp.");
  const date = new Date(value);
  if (!Number.isFinite(date.getTime()))
    return invalid("The component history has an invalid timestamp.");
  return date;
}

function itemFrames(page: Component): ServedFields[] {
  return items(page)
    .flatMap((item, index) => {
      if (!isRecord(item) || !isRecord(item.source) || typeof item.source.dataset !== "string")
        return [];
      const card = component(item);
      const specId = item.source.dataset;
      const drawn = isRecord(item.drawn_on) ? item.drawn_on : {};
      const revisions: unknown[] = Array.isArray(item.revisions) ? item.revisions : [];
      const entry = revisions.find((one) => isRecord(one) && one.revision === card.revision);
      const revision = isRecord(entry) ? entry : {};
      const version = drawn.version ?? item.source.version ?? revision.version;
      const history: unknown[] =
        Array.isArray(item.history) && item.history.length > 0
          ? item.history
          : typeof version === "string"
            ? [
                {
                  version,
                  revision: card.revision,
                  since: drawn.since ?? revision.created_at ?? item.created_at,
                },
              ]
            : [];
      return history.map((row) => {
        if (!isRecord(row) || typeof row.version !== "string" || typeof row.revision !== "number")
          return invalid("The component history contains an invalid draw.");
        return {
          slot: index + 1,
          cardId: card.id,
          cardRevision: row.revision,
          specId,
          contentVersion: row.version,
          firstServed: timestamp(row.since),
          pinned: false,
          heldUntil: null,
          fetchable: true,
        };
      });
    })
    .sort((a, b) => b.firstServed.getTime() - a.firstServed.getTime() || a.slot - b.slot);
}

function intervalFrames(page: Component, start: Date, end: Date | undefined): ServedFields[] {
  const frames: ServedFields[] = [];
  const initialSlots = new Set<number>();
  for (const row of itemFrames(page)) {
    if (end !== undefined && row.firstServed >= end) continue;
    if (row.firstServed <= start) {
      if (initialSlots.has(row.slot)) continue;
      initialSlots.add(row.slot);
      frames.push({ ...row, firstServed: start });
    } else {
      frames.push(row);
    }
  }
  return frames.reverse();
}

async function historyFrames(
  transport: Transport,
  page: Component,
  datasets: Map<string, string>,
  rows: ServedFields[],
  deadline: number,
): Promise<Served[]> {
  const frames: Served[] = [];
  const expanded = items(page);
  for (const row of rows) {
    const item = component(expanded[row.slot - 1]);
    if (row.cardId === null || row.cardRevision === null || row.cardRevision === item.revision) {
      frames.push(new Served(row));
      continue;
    }
    const key = `${row.cardId}/${row.cardRevision}`;
    let dataset = datasets.get(key);
    if (dataset === undefined) {
      const { body } = await get(transport, row.cardId, {
        revision: row.cardRevision,
        deadline,
      });
      if (!isRecord(body.source) || typeof body.source.dataset !== "string")
        return invalid("The saved component revision has no source dataset.");
      dataset = body.source.dataset;
      datasets.set(key, dataset);
    }
    frames.push(new Served({ ...row, specId: dataset }));
  }
  return frames;
}

export async function historyV2(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<readonly Served[]> {
  const { body } = await get(transport, targetId(target), {
    expand: true,
    legacyRead: true,
    deadline,
  });
  const revisions = new Map<number, Date>();
  for (const entry of Array.isArray(body.revisions) ? body.revisions : []) {
    if (isRecord(entry) && typeof entry.revision === "number")
      revisions.set(entry.revision, timestamp(entry.created_at));
  }
  if (!revisions.has(body.revision)) revisions.set(body.revision, timestamp(body.created_at));
  const timeline = [...revisions].sort(([first], [second]) => first - second);
  const datasets = new Map<string, string>();
  const active = new Map<number, Served>();
  const frames: Served[] = [];
  for (const [index, [revision, start]] of timeline.entries()) {
    const end = timeline[index + 1]?.[1];
    if (end !== undefined && start >= end) continue;
    const page =
      revision === body.revision
        ? body
        : (await get(transport, body.id, { expand: true, revision, deadline })).body;
    const rows = await historyFrames(
      transport,
      page,
      datasets,
      intervalFrames(page, start, end),
      deadline,
    );
    const slotItems = items(page);
    for (const [slot, previous] of active) {
      const item = slotItems[slot - 1];
      if (slot > slotItems.length) {
        frames.push(
          new Served({
            slot,
            cardId: null,
            cardRevision: null,
            specId: null,
            contentVersion: null,
            firstServed: start,
            pinned: false,
            heldUntil: null,
            fetchable: false,
          }),
        );
        active.delete(slot);
      } else if (!isRecord(item) || item.id !== previous.cardId) {
        active.delete(slot);
      }
    }
    for (const row of rows) {
      const previous = active.get(row.slot);
      if (
        previous === undefined ||
        previous.cardId !== row.cardId ||
        previous.cardRevision !== row.cardRevision ||
        previous.specId !== row.specId ||
        previous.contentVersion !== row.contentVersion
      )
        frames.push(row);
      active.set(row.slot, row);
    }
  }
  return Object.freeze(
    frames.sort((a, b) => b.firstServed.getTime() - a.firstServed.getTime() || a.slot - b.slot),
  );
}

export async function shownFrameV2(
  transport: Transport,
  target: unknown,
  slot: unknown,
  asOf: unknown,
  deadline: number,
): Promise<ShownFrame> {
  checkSlot(slot);
  const asked = asOf === undefined || asOf === null ? null : asOfMoment(asOf);
  let { body: page } = await get(transport, targetId(target), {
    expand: true,
    legacyRead: true,
    deadline,
  });
  // A live page can draw another frame later, whichever revision `asOf` reads.
  const live = items(page).some((item) => isFixed(item) === false);
  if (asked !== null) {
    const revisions: unknown[] = Array.isArray(page.revisions) ? page.revisions : [];
    const eligible = revisions.flatMap((revision) =>
      isRecord(revision) &&
      typeof revision.revision === "number" &&
      timestamp(revision.created_at) <= asked.moment
        ? [revision.revision]
        : [],
    );
    if (eligible.length === 0)
      throw clientError("invalid_argument", {
        detail: "The page has no revision as of that date.",
      });
    const revision = Math.max(...eligible);
    if (revision !== page.revision)
      ({ body: page } = await get(transport, page.id, { expand: true, revision, deadline }));
  }
  const slotItems = items(page);
  const number = chosenSlot(slot ?? undefined, slotItems.length, page.id);
  const drawn = itemFrames(page).find(
    (row) => row.slot === number && (asked === null || row.firstServed <= asked.moment),
  );
  if (drawn === undefined || drawn.specId === null || drawn.contentVersion === null)
    throw clientError("invalid_argument", {
      detail: "The selected slot has no drawn version at that date.",
    });
  const item = component(slotItems[number - 1]);
  const drawing =
    asked !== null && drawn.cardRevision !== null && drawn.cardRevision !== item.revision
      ? (await get(transport, item.id, { revision: drawn.cardRevision, deadline })).body
      : item;
  return {
    shareId: page.id,
    slot: number,
    title: typeof drawing.title === "string" ? drawing.title : null,
    specId:
      isRecord(drawing.source) && typeof drawing.source.dataset === "string"
        ? drawing.source.dataset
        : drawn.specId,
    contentVersion: drawn.contentVersion,
    on: asked?.day ?? today(),
    newerNow: asked !== null && live,
  };
}

export async function citeVersion(
  transport: Transport,
  dataset: string,
  version: string,
  deadline: number,
): Promise<ComponentCitation> {
  const citation = await makeComponent(
    transport,
    { kind: "source", source: { dataset, version }, published: true, cite: true },
    deadline,
  );
  const links = citation.links;
  if (!isRecord(links) || typeof links.version !== "string")
    return invalid("The citation reply has no permanent link.");
  const url = transport.originUrl(links.version).href;
  const facts = (await transport.request({ url, deadline })).body;
  if (!isRecord(facts) || !isRecord(citation.source) || facts.id !== citation.source.version)
    return invalid("The citation link named another version.");
  const name =
    typeof facts.title === "string"
      ? facts.title
      : typeof facts.label === "string"
        ? facts.label
        : dataset;
  const sources: unknown[] = Array.isArray(facts.citation) ? facts.citation : [];
  const publishers = sources
    .flatMap((source) =>
      isRecord(source) && typeof source.source === "string" ? [source.source] : [],
    )
    .join("; ");
  return Object.freeze({
    text: `${name} (${String(facts.id)}). Development Finance Observatory. ${publishers ? `${publishers}. ` : ""}${url}`,
    url,
  });
}
