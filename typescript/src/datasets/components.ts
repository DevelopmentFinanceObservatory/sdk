/**
 * The component routes that store cards, pages and citations.
 *
 * Each operation takes one `deadline`, the clock reading the client's `timeout` sets for the whole
 * call, and passes it to every request, whose retry waits it bounds.
 *
 * Each create sends its own random `Idempotency-Key`, which every retry of that create repeats.
 * The server keeps a key for 24 hours, or until its create settles when that is later, and answers
 * the same caller's repeat with the component the first request made, so a reply lost in transit
 * leaves one component. A later call sends new keys and makes new components.
 */

import {
  clientError,
  DfoError,
  InvalidRequestError,
  markLanded,
  mayHaveLanded,
  serverCode,
  withHint,
} from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { DatasetRef, memberVersion } from "../core/ref.ts";
import { trimEnd } from "../core/text.ts";
import type { JsonResponse, Transport } from "../http/transport.ts";
import {
  Card,
  SHARE_ID,
  Share,
  Served,
  asOfMoment,
  checkSlot,
  chosenSlot,
  shareIdOf,
  today,
} from "./publication.ts";
import type { CardKind, ServedFields, ShareUrl, ShownFrame } from "./publication.ts";
import { citationOf } from "./dataset.ts";
import type { CitationSource } from "./dataset.ts";
import { citationManifest } from "./v2.ts";
import type { V2Call } from "./v2.ts";

const ID = /^comp_[0-9A-HJKMNP-TV-Z]{26}$/;
const VERSION = /^cv_[0-9a-f]{32}$/;
const SAVED_VERSION = /^(?:cv|ocv)_[a-z0-9]{1,128}$/;
const ETAG = /^"[^"\r\n]+"$/;
const EDITABLE = { "accept-encoding": "identity" };

type Component = Record<string, unknown> & { id: string; kind: string; revision: number };

/** The citation text and the permanent URL of the cited version, and its sources, each with the
 *  `attribution` its publisher asks for. */
export type ComponentCitation = {
  readonly text: string;
  readonly url: string;
  readonly sources: readonly CitationSource[];
};

function targetId(target: unknown): string {
  return typeof target === "string" && ID.test(target) ? target : shareIdOf(target);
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

/** The component a write answered. DFO did the work even when it cannot be read. */
function written(body: unknown): Component {
  try {
    return component(body);
  } catch (error) {
    throw markLanded(error);
  }
}

async function get(
  transport: Transport,
  id: string,
  options: V2Call & { expand?: boolean; revision?: number },
): Promise<{ body: Component; response: JsonResponse }> {
  const prefix = `${transport.baseUrl.href}/components/`;
  const { deadline, signal } = options;
  let response = await transport.request({
    url: prefix + id,
    headers: EDITABLE,
    returnRedirect: true,
    query: { expand: options.expand ? "items" : undefined, revision: options.revision },
    deadline,
    signal,
  });
  if (response.status === 0) {
    response = await transport.request({
      url: prefix + id,
      headers: EDITABLE,
      follow: true,
      query: { expand: options.expand ? "items" : undefined, revision: options.revision },
      deadline,
      signal,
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
    response = await transport.request({ url: moved.href, headers: EDITABLE, deadline, signal });
  }
  return { body: component(response.body), response };
}

/** A fresh `Idempotency-Key`: 16 random bytes in unpadded URL-safe base64, as Python's
 *  `secrets.token_urlsafe(16)`. */
function idempotencyKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const base64 = btoa(String.fromCharCode(...bytes));
  return trimEnd(base64.replace(/\+/g, "-").replace(/\//g, "_"), "=");
}

/** Creates one component. The transport's retries all repeat the one key made here. */
export async function makeComponent(
  transport: Transport,
  state: Record<string, unknown>,
  deadline: number,
): Promise<Component> {
  const url = `${transport.baseUrl.href}/components`;
  try {
    const { body } = await transport.request({
      url,
      headers: { "idempotency-key": idempotencyKey() },
      json: state,
      deadline,
    });
    return written(body);
  } catch (error) {
    // DFO stored the component before a refusal that carries its validator.
    if (error instanceof DfoError && error.problem?.["current"] !== undefined) markLanded(error);
    if (!(error instanceof DfoError) || error.code !== "subject_inactive") throw error;
    throw withHint(
      error,
      "This guest's components are moving to an account, or the account was deleted. With the " +
        `account's token, read ${url}?owner=me, and create the component again only once the move ` +
        "has finished and the component is not there.",
    );
  }
}

/**
 * The dataset and version the one member of `ref` names.
 *
 * @throws {InvalidRequestError} The member is data DFO computed, which a component cannot name
 *   (`invalid_argument`).
 */
export function storedVersion(ref: DatasetRef): readonly [string, string] {
  const [dataset, version] = memberVersion(ref.members[0]!);
  if (version.startsWith("ocv_")) {
    throw clientError("invalid_argument", {
      detail:
        `A card or citation names a dataset version, and ${dataset} at ${version} is data DFO ` +
        "computed for an analysis. data.toBytes() keeps its rows.",
    });
  }
  return [dataset, version];
}

/**
 * Creates a card on the exact version, with its drawing controls.
 *
 * @throws {InvalidRequestError} `ref` names data DFO computed, or the title is longer than 120
 *   characters (`invalid_argument`), and no request is sent.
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
  if (typeof title === "string" && characters(title) > TITLE_LIMIT)
    throw clientError("invalid_argument", {
      detail:
        `title is at most ${TITLE_LIMIT} characters, ` + `and this one has ${characters(title)}.`,
    });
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
  ).catch((error: unknown) => {
    if (error instanceof DfoError && error.problem?.["current"] !== undefined) {
      // DFO stored the card, then could not draw it.
      throw withHint(
        error,
        "DFO stored the card but could not draw it, under an id this client does not know. " +
          `Read ${transport.baseUrl.href}/components?owner=me before you create it again, since ` +
          "another call makes a second card.",
      );
    }
    throw error;
  });
  return new Card({
    id: saved.id,
    revision: saved.revision,
    kind,
    ref,
    title: typeof saved.title === "string" ? saved.title : null,
  });
}

function items(page: Component): unknown[] {
  if (page.kind !== "page" || !Array.isArray(page.items))
    throw clientError("invalid_argument", {
      detail: "This component is not a share page.",
    });
  return page.items;
}

const TITLE_LIMIT = 120; // the most characters a create takes in a title

/** The length of `text` in Unicode characters, as the server counts it. */
const characters = (text: string): number => Array.from(text).length;

type SnapshotDrawing = { revision: number; version: string; dataset: string };

function checkPage(page: Component, expected: readonly unknown[]): void {
  const actual = items(page);
  if (
    actual.length !== expected.length ||
    actual.some((item, index) => (isRecord(item) ? item.id : item) !== expected[index])
  )
    invalid("The page no longer matches the requested share.");
}

/** What the website's addresses name `page` by: its `share_code`, or its id from an API that gives
 *  pages no code. */
const addressOf = ({ id, share_code: code }: Component): string =>
  typeof code === "string" && SHARE_ID.test(code) ? code : id;

const pageUrl = (transport: Transport, page: Component): ShareUrl =>
  `${transport.baseUrl.origin}/s/${addressOf(page)}` as ShareUrl;

/** Whether an item recorded in this page revision has no fixed revision. Notes, withdrawn and
 *  unpublished items, and the items of an inner page at a fixed revision all count. False for a
 *  snapshot and an empty page. */
function isLive(page: Component): boolean {
  return typeof page.live === "boolean"
    ? page.live
    : invalid("The page reply does not say whether it is live.");
}

function drawnVersion(item: Component): unknown {
  const drawn = isRecord(item.drawn_on) ? item.drawn_on.version : undefined;
  const source = isRecord(item.source) ? item.source.version : undefined;
  return drawn ?? source;
}

/** The copies of cards `shareV2` made for each page, which `withdrawV2` withdraws. A Share
 *  that a replace or a snapshot of another returned holds the same list. */
const copiesMade = new WeakMap<Share, string[]>();

/** The ids of the copies made for the page of `target`, which only a `Share` knows. */
const copiesOf = (target: unknown): string[] =>
  (target instanceof Share ? copiesMade.get(target) : undefined) ?? [];

function shareValue(
  transport: Transport,
  page: Component,
  latest: boolean,
  copies: string[],
): Share {
  if (!latest && isLive(page)) return invalid("The page DFO saved as a snapshot is still live.");
  const url = pageUrl(transport, page);
  const dataUrls = items(page).flatMap((one, index) => {
    if (isRecord(one) && one.kind === "note") return [];
    if (latest) {
      const id = isRecord(one) ? one.id : one;
      return typeof id === "string" && ID.test(id) ? [`${url}/data.csv?slot=${index + 1}`] : [];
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
    return [`${url}/data.csv?${query}`];
  });
  const share = new Share({
    id: page.id,
    url,
    embedUrl: `${transport.baseUrl.origin}/embed/${addressOf(page)}` as ShareUrl,
    dataUrls,
    revision: page.revision,
    latest,
  });
  copiesMade.set(share, copies);
  return share;
}

/** The current page `target` names and the strong ETag an edit of it sends. */
async function editable(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<{ page: Component; tag: string }> {
  const { body, tag } = await validated(transport, targetId(target), deadline);
  items(body);
  return { page: body, tag };
}

/** The current component and its strong ETag. */
async function validated(
  transport: Transport,
  id: string,
  deadline: number,
): Promise<{ body: Component; tag: string }> {
  const { body, response } = await get(transport, id, { deadline });
  const tag = response.headers.get("etag");
  if (tag === null || !ETAG.test(tag))
    return invalid("The editable component read has no strong ETag.");
  return { body, tag };
}

/** The dataset id a response's component `source` names, at `dataset.id`, or undefined. */
function datasetIdOf(source: unknown): string | undefined {
  if (!isRecord(source) || !isRecord(source.dataset)) return undefined;
  return typeof source.dataset.id === "string" ? source.dataset.id : undefined;
}

/**
 * Changes one page and returns it, and adds to `left` that DFO may have changed it when the request
 * throws and may have landed. `payload` is a merge patch of the page, or with `fix` the body of its
 * fix.
 */
async function change(
  transport: Transport,
  { page, tag }: { page: Component; tag: string },
  payload: Record<string, unknown>,
  left: string[],
  deadline: number,
  fix = false,
): Promise<Component> {
  const url = pageUrl(transport, page);
  try {
    const { body } = await transport.request({
      url: `${transport.baseUrl.href}/components/${page.id}${fix ? "/fix" : ""}`,
      method: fix ? "POST" : "PATCH",
      headers: {
        ...EDITABLE,
        "if-match": tag,
        "content-type": fix ? "application/json" : "application/merge-patch+json",
      },
      json: payload,
      deadline,
    });
    return written(body);
  } catch (error) {
    if (mayHaveLanded(error))
      left.push(
        `DFO may have changed the page ${page.id} at ${url}. Read it before you withdraw a copy ` +
          "or try again.",
      );
    throw error;
  }
}

/**
 * The live page `target` names and its ETag. The edit sends the ETag of the revision checked here,
 * so the server refuses it when the page was fixed in between.
 *
 * @throws {InvalidRequestError} The page is not live (`share_not_replaceable`).
 */
async function replaceable(
  transport: Transport,
  target: unknown,
  deadline: number,
): Promise<{ page: Component; tag: string }> {
  if (target instanceof Share && !target.latest) throw notReplaceable(target.id);
  const edit = await editable(transport, target, deadline);
  if (!isLive(edit.page)) throw notReplaceable(edit.page.id);
  return edit;
}

const notReplaceable = (id: string): InvalidRequestError =>
  new InvalidRequestError({
    code: serverCode("share_not_replaceable"),
    detail:
      `Share ${id} is not live, so it keeps its cards; share the cards without replace for a ` +
      "new page.",
  });

/**
 * Publishes `cards` on a new page, or on the live page `replace` names. Every read and check comes
 * before the first write.
 *
 * @throws {InvalidRequestError} An argument is malformed, or a card is unpublished, has a newer
 *   revision, or has a title its live copy cannot take (`invalid_argument`); or `replace` names a
 *   page that is not live (`share_not_replaceable`).
 * @throws {DfoError} Whatever a write threw. The message names the copies of cards this call
 *   published before it, and says when DFO may hold a component whose id the client
 *   never saw or may have changed the page. An error that is not a `DfoError`, such as one the
 *   caller's own warning handler throws, gets no added text.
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
  const chosen: Chosen[] = [];
  const drawings: SnapshotDrawing[] = [];
  for (const card of shown) {
    const item = await currentCard(transport, card, deadline);
    const { source } = item;
    const sourceDataset = datasetIdOf(source);
    if (!isRecord(source) || sourceDataset === undefined)
      return invalid("A card needs a source dataset.");
    // A live page shows a published copy of a card that names its version.
    const copied = latest && "version" in source;
    if (item.published === false && !copied)
      throw clientError("invalid_argument", {
        detail:
          `Card ${card.id} is unpublished, so a page cannot show it. Make a published card of the ` +
          "data with client.cards, such as client.cards.source(data).",
      });
    const length = typeof item.title === "string" ? characters(item.title) : undefined;
    if (copied && length !== undefined && (length < 1 || length > TITLE_LIMIT))
      throw clientError("invalid_argument", {
        detail:
          `The title of card ${card.id} has ${length} characters, and the live copy a live page ` +
          `shows takes 1 to ${TITLE_LIMIT}. Share the card with latest: false, or make one with a ` +
          "title in that range.",
      });
    if (!latest) {
      const version = drawnVersion(item);
      if (typeof version !== "string" || !VERSION.test(version))
        return invalid("The card names no exact version to freeze.");
      drawings.push({ revision: item.revision, version, dataset: sourceDataset });
    }
    chosen.push({ item, copied, dataset: sourceDataset });
  }
  const copies = copiesOf(replace);
  const made: string[] = [];
  const left: string[] = [];
  return await telling(transport, made, left, () =>
    publish(
      transport,
      chosen,
      latest ? undefined : drawings,
      { copies, made, left },
      edit,
      deadline,
    ),
  );
}

type Chosen = { item: Component; copied: boolean; dataset: string };

/** Puts `chosen` on the page `edit` names, or on a new page. The id of each live copy made for it
 *  goes into `copies` and `made` at once, and what else an error would leave behind into
 *  `left`. */
async function publish(
  transport: Transport,
  chosen: readonly Chosen[],
  drawings: readonly SnapshotDrawing[] | undefined,
  { copies, made, left }: { copies: string[]; made: string[]; left: string[] },
  edit: { page: Component; tag: string } | undefined,
  deadline: number,
): Promise<Share> {
  const selected: string[] = [];
  for (const { item, copied, dataset } of chosen) {
    const placed = copied
      ? await makeSeen(
          transport,
          { kind: item.kind, source: { dataset }, title: item.title, select: item.select },
          "a live copy of a card",
          left,
          deadline,
        )
      : item;
    if (copied) {
      copies.push(placed.id);
      made.push(placed.id);
    }
    selected.push(placed.id);
  }
  if (edit !== undefined)
    return shareValue(
      transport,
      await change(transport, edit, { items: selected }, left, deadline),
      true,
      copies,
    );
  // A snapshot saves each card at its revision and at the version it draws now.
  const placed = drawings
    ? drawings.map(({ revision }, index) => ({ from: selected[index], revision, saved: true }))
    : selected;
  const state = { kind: "page", items: placed };
  const what = drawings ? "the page, and copies of cards you do not own," : "the page";
  const page = await makeSeen(transport, state, what, left, deadline);
  const url = pageUrl(transport, page);
  left.push(
    `DFO published the page ${page.id} at ${url} before this error. Its owner can take it ` +
      `down with client.unshare("${url}").`,
  );
  if (drawings !== undefined) {
    const savedCopies = serverCopies(page, selected);
    copies.push(...savedCopies);
    made.push(...savedCopies);
  }
  return await createdShare(transport, page, selected, drawings, copies, deadline);
}

/** The ids of the copies DFO made for a page of saved items: it saves a card another owner holds as
 *  a copy the caller owns, under a new id. */
function serverCopies(page: Component, sent: readonly string[]): string[] {
  const copied = items(page).filter(
    (item, index): item is string =>
      index < sent.length &&
      typeof item === "string" &&
      ID.test(item) &&
      item !== sent[index] &&
      !sent.includes(item),
  );
  return [...new Set(copied)];
}

/** The ids of the page saved from the cards `sent`, in order: each card's own, or that of the copy
 *  DFO made for that item alone. */
function savedIds(page: Component, sent: readonly string[]): unknown[] {
  const ids: unknown[] = items(page);
  const copied: unknown[] = serverCopies(page, sent);
  const differs = (id: unknown, index: number): boolean =>
    id !== sent[index] && (!copied.includes(id) || ids.indexOf(id) !== ids.lastIndexOf(id));
  if (ids.length !== sent.length || ids.some(differs))
    return invalid("The page no longer matches the requested share.");
  return ids;
}

/** The current revision of `card`, which must be the one the caller holds. */
async function currentCard(transport: Transport, card: Card, deadline: number): Promise<Component> {
  const { body } = await get(transport, card.id, { deadline });
  if (body.revision !== card.revision)
    throw clientError("invalid_argument", {
      detail: "Use the current card revision to add a page item.",
    });
  return body;
}

/** Creates one component, and adds to `left` that DFO may hold `what` when the create throws and may
 *  have landed. */
async function makeSeen(
  transport: Transport,
  state: Record<string, unknown>,
  what: string,
  left: string[],
  deadline: number,
): Promise<Component> {
  try {
    return await makeComponent(transport, state, deadline);
  } catch (error) {
    if (mayHaveLanded(error))
      left.push(
        `DFO may have published ${what} under an id the client does not know. Another share call ` +
          "makes a new one.",
      );
    throw error;
  }
}

/** Runs `call`, and says in the message of an error it throws what the error leaves behind. */
async function telling<T>(
  transport: Transport,
  copies: readonly string[],
  left: readonly string[],
  call: () => Promise<T>,
): Promise<T> {
  try {
    return await call();
  } catch (error) {
    const hint = leftBehind(transport, copies, left);
    throw error instanceof DfoError && hint !== "" ? withHint(error, hint) : error;
  }
}

/** The share a create answered, once the page holds what was asked for. A snapshot holds a copy, at
 *  revision 1, in place of a card another owner holds. The read leaves a card
 *  whose drawing is too large to expand as its id. Its slot links to the drawing the create asked
 *  for. */
async function createdShare(
  transport: Transport,
  page: Component,
  selected: readonly string[],
  drawings: readonly SnapshotDrawing[] | undefined,
  copies: string[],
  deadline: number,
): Promise<Share> {
  if (drawings === undefined) {
    checkPage(page, selected);
    return shareValue(transport, page, true, copies);
  }
  const placed = savedIds(page, selected);
  const expanded = await readRevision(transport, page, deadline);
  checkPage(expanded, placed);
  const shown = items(expanded).map((item, index) => {
    const expected = drawings[index];
    const copied = (isRecord(item) ? item.id : item) !== selected[index];
    const revision = copied ? 1 : expected?.revision;
    if (typeof item === "string" && expected !== undefined) {
      const drawn = { version: expected.version };
      return { id: item, kind: "", revision: revision!, drawn_on: drawn };
    }
    const saved = component(item);
    if (
      saved.revision !== revision ||
      drawnVersion(saved) !== expected?.version ||
      (copied && datasetIdOf(saved.source) !== expected?.dataset)
    )
      return invalid("The snapshot drew another card revision or version.");
    return saved;
  });
  return shareValue(transport, { ...expanded, items: shown }, false, copies);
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
  const copies = copiesOf(target);
  const left: string[] = [];
  return await telling(transport, copies, left, async () => {
    const strict = { require_snapshot: true };
    const page = await change(transport, edit, strict, left, deadline, true);
    // The page is fixed for good, so an error from the read-back says so.
    left.push(
      `DFO fixed the page ${edit.page.id} at ${pageUrl(transport, edit.page)} as a snapshot ` +
        "before this error.",
    );
    const expanded = await readRevision(transport, page, deadline);
    checkPage(expanded, items(page));
    return shareValue(transport, expanded, false, copies);
  });
}

export type UnshareOptions = {
  /** The `shw_` token that release 0.11 or earlier returned for the share. It stands in for the
   *  key, and takes down a share that no account owns. */
  writeToken?: string;
};

const UNSHARE = declareOptions<UnshareOptions>("client.unshare", { writeToken: true });

async function remove(
  transport: Transport,
  id: string,
  proof: Record<string, string>,
  deadline: number,
): Promise<void> {
  await transport.requestRaw({
    url: `${transport.baseUrl.href}/components/${id}`,
    method: "DELETE",
    headers: proof,
    deadline,
  });
}

/** Withdraws the page, then the copies `target` says were made for it. A component already
 *  withdrawn counts as done. */
export async function withdrawV2(
  transport: Transport,
  target: unknown,
  deadline: number,
  options?: UnshareOptions,
): Promise<void> {
  const { writeToken } = checkOptions(UNSHARE, options);
  if (writeToken !== undefined) {
    await remove(transport, targetId(target), { "x-dfo-write-token": writeToken }, deadline);
    return;
  }
  await withdrawOnce(
    transport,
    async () => {
      const { page, tag } = await editable(transport, target, deadline);
      return { id: page.id, tag };
    },
    deadline,
  );
  await withdrawCopies(transport, copiesOf(target), deadline);
}

/**
 * Withdraws each of `copies`, and takes each withdrawn id off the list.
 *
 * @throws {DfoError} A withdrawal failed, once every copy has been tried. It is the first failure
 *   a repeat cannot clear, else the first, and names every id left. A copy a concurrent call
 *   withdrew meanwhile is not a failure.
 */
async function withdrawCopies(
  transport: Transport,
  copies: string[],
  deadline: number,
): Promise<void> {
  const failures: { id: string; error: DfoError }[] = [];
  for (const id of [...copies]) {
    try {
      await withdrawOnce(
        transport,
        async () => ({ id, tag: await withdrawalTag(transport, id, deadline) }),
        deadline,
      );
    } catch (error) {
      if (!(error instanceof DfoError)) throw error;
      failures.push({ id, error });
      continue;
    }
    const at = copies.indexOf(id);
    if (at !== -1) copies.splice(at, 1);
  }
  const left = failures.filter(({ id }) => copies.includes(id));
  const failed = (left.find(({ error }) => !repeatable(error)) ?? left[0])?.error;
  if (failed === undefined) return;
  const ids = left.map(({ id }) => id);
  throw withHint(
    failed,
    ["The page is withdrawn.", leftBehind(transport, ids, []), ...nextUnshare(failed)].join(" "),
  );
}

/** The validator a withdrawal of `id` sends. The owner's read of a component DFO cannot draw
 *  answers a problem that carries it. */
async function withdrawalTag(transport: Transport, id: string, deadline: number): Promise<string> {
  try {
    return (await validated(transport, id, deadline)).tag;
  } catch (error) {
    const current = error instanceof DfoError ? error.problem?.["current"] : undefined;
    if (typeof current !== "string" || !ETAG.test(current)) throw error;
    return current;
  }
}

/** The sentences of `left`, the ids of `copies`, and who can withdraw what they name. Empty when a
 *  failed call left nothing. */
function leftBehind(
  transport: Transport,
  copies: readonly string[],
  left: readonly string[],
): string {
  const told = [...left];
  if (copies.length > 0)
    told.push(`Copies of the page's cards may still be published: ${copies.join(", ")}.`);
  if (told.length === 0) return "";
  const route = `${transport.baseUrl.href}/components`;
  return (
    `${told.join(" ")} GET ${route}?owner=me lists a component made with a key or guest token, and ` +
    `the same credential withdraws it, once no page shows it, with DELETE ${route}/<id> and its ` +
    "ETag in If-Match. Once a guest's components have moved to an account, that takes the " +
    "account's key. One made without either has no owner and cannot be withdrawn."
  );
}

/** Whether the same withdrawal can succeed when sent again. */
const repeatable = (error: DfoError): boolean => error.retryable || error.code === "edit_conflict";

/** What the caller does before `unshare` can withdraw the rest, if anything. */
function nextUnshare(error: DfoError): string[] {
  if (repeatable(error)) return ["Call unshare again with the same Share to withdraw the rest."];
  if (error.code === "subject_inactive")
    return [
      "This guest's components are moving to an account, or the account was deleted. Once the move " +
        "has finished, pass the same Share to unshare on a client that holds the account's key.",
    ];
  if (error.status === 401 || error.status === 403 || error.status === 404)
    return [
      "Pass the same Share to unshare on a client with a valid key or guest token of their owner. " +
        "A copy DFO does not find may be gone already.",
    ];
  return [];
}

async function withdrawOnce(
  transport: Transport,
  read: () => Promise<{ id: string; tag: string }>,
  deadline: number,
): Promise<void> {
  try {
    const { id, tag } = await read();
    await remove(transport, id, { "if-match": tag }, deadline);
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
      const specId = isRecord(item) ? datasetIdOf(item.source) : undefined;
      if (!isRecord(item) || specId === undefined) return [];
      const card = component(item);
      const drawn = isRecord(item.drawn_on) ? item.drawn_on : {};
      const revisions: unknown[] = Array.isArray(item.revisions) ? item.revisions : [];
      const entry = revisions.find((one) => isRecord(one) && one.revision === card.revision);
      const revision = isRecord(entry) ? entry : {};
      const version =
        drawn.version ??
        (isRecord(item.source) ? item.source.version : undefined) ??
        revision.version;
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
      dataset = datasetIdOf(body.source);
      if (dataset === undefined)
        return invalid("The saved component revision has no source dataset.");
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
  { deadline, signal }: V2Call,
): Promise<ShownFrame> {
  checkSlot(slot);
  const asked = asOf === undefined || asOf === null ? null : asOfMoment(asOf);
  const call = { deadline, signal };
  let { body: page } = await get(transport, targetId(target), { ...call, expand: true });
  // A live page can draw another frame later, whichever revision `asOf` reads.
  const live = asked !== null && isLive(page);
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
      ({ body: page } = await get(transport, page.id, { ...call, expand: true, revision }));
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
      ? (await get(transport, item.id, { ...call, revision: drawn.cardRevision })).body
      : item;
  return {
    shareId: page.id,
    slot: number,
    title: typeof drawing.title === "string" ? drawing.title : null,
    specId: datasetIdOf(drawing.source) ?? drawn.specId,
    contentVersion: drawn.contentVersion,
    on: asked?.day ?? today(),
    newerNow: live,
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
    { kind: "citation", source: { dataset, version } },
    deadline,
  );
  const specId = datasetIdOf(citation.source);
  const cited = isRecord(citation.source) ? citation.source.version : undefined;
  if (specId === undefined || typeof cited !== "string")
    return invalid("The citation reply names no dataset version.");
  const address = transport.originUrl(
    `${transport.baseUrl.href}/datasets/${encodeURIComponent(specId)}/versions/${encodeURIComponent(cited)}`,
  ).href;
  const facts = (await transport.request({ url: address, deadline })).body;
  if (!isRecord(facts) || facts.id !== cited)
    return invalid("The citation's facts named another version.");
  const url = typeof facts.cite_as === "string" ? facts.cite_as : address;
  const { text, sources } = citationOf({ citation: citationManifest(facts) });
  if (text !== "") return Object.freeze({ text, url, sources });
  // A version built before datasets had a title states its sentence alone.
  const stated = facts.title || facts.sentence;
  const name = typeof stated === "string" ? stated.replace(/\.$/, "") : dataset;
  const labels = sources.flatMap(({ label }) => label || []).join("; ");
  return Object.freeze({
    text: `${name} (${cited}). Development Finance Observatory. ${labels ? `${labels}. ` : ""}${url}`,
    url,
    sources,
  });
}
