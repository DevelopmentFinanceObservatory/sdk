/**
 * What cards and shares are: the values `client.cards`, `client.share` and `client.history`
 * return, and how the client reads a share's name, slot and moment.
 *
 * A `Card` is one chart, table, headline number or source note DFO stores and draws from one
 * dataset version. A `Share` publishes cards under one `/s/<code>` link, one card per numbered
 * slot: a live share follows new data and takes new cards under the same URLs, and a snapshot
 * keeps the versions its cards drew when it was made. A `Served` is one version a share's slot
 * served, as `client.history` lists it. `client.fetch(share)` reads the version a slot shows,
 * which a `ShownFrame` names.
 */

import { dayText } from "./dataset.ts";
import { clientError } from "../core/errors.ts";
import { memberVersion } from "../core/ref.ts";
import type { DatasetRef } from "../core/ref.ts";
import { inline, quoted, trimTrailingSlashes } from "../core/text.ts";

/** What a card draws: a line chart, a bar chart, a table, a headline number, or the source and
 *  citation of its data. */
export type CardKind = "line" | "bar" | "table" | "stat" | "source";

/** The URL of a share's page or embed, such as `https://developmentfinance.org/s/k3Qx8vTa`, as
 *  the share calls take it. A `Share`'s `url` and `embedUrl` are ones; a URL held in a plain
 *  `string` takes `as ShareUrl`, and the calls refuse text that names no share. */
export type ShareUrl = `${string}/s/${string}` | `${string}/embed/${string}`;

/** The code a share's URL names its page by. */
export const SHARE_ID = /^[A-Za-z0-9]{8}$/;
/** The share pages whose last path segment is the share's code or id. */
const SHARE_PAGES = new Set(["s", "embed"]);
/** The longest title a card's text form shows before it cuts it. */
const TITLE_SHOWN_MAX = 60;

/** A card's fields, as the client reads them from a create reply. */
type CardFields = {
  readonly id: string;
  readonly revision: number;
  readonly kind: CardKind;
  readonly ref: DatasetRef;
  readonly title: string | null;
};

/** A card DFO stores and draws from one dataset version. */
export class Card {
  /** The card's id, `comp_<...>`. */
  readonly id: string;
  /** The card revision this value names, 1 for a new card. */
  readonly revision: number;
  /** What the card draws. */
  readonly kind: CardKind;
  /** The exact version the card draws, which `client.fetch(card.ref)` reads back. */
  readonly ref: DatasetRef;
  /** The title the card shows, DFO's own when none was given; null for a source card, which
   *  shows no title. */
  readonly title: string | null;
  /** @internal A card comes from a `client.cards` call. */
  constructor(fields: CardFields) {
    this.id = fields.id;
    this.revision = fields.revision;
    this.kind = fields.kind;
    this.ref = fields.ref;
    this.title = fields.title;
    Object.freeze(this);
  }

  /** The card as `Card(line comp_…, "title", draws spec_… at cv_…)`. */
  toString(): string {
    const [member] = this.ref.members;
    const [specId, contentVersion] = member === undefined ? ["?", "?"] : memberVersion(member);
    const title = this.title ? `, "${clipped(this.title)}"` : "";
    return inline(`Card(${this.kind} ${this.id}${title}, draws ${specId} at ${contentVersion})`);
  }

  /** Node's `console.log` and `util.inspect` show the card as `String(card)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }
}

/** A share's fields, as the client reads them from a reply. */
type ShareFields = {
  readonly id: string;
  readonly url: ShareUrl;
  readonly embedUrl: ShareUrl;
  readonly dataUrls: readonly string[];
  readonly revision: number;
  readonly latest: boolean;
};

/** Cards published under one link, each in a numbered slot. */
export class Share {
  /** The page's id, `comp_<...>`. */
  readonly id: string;
  /** The share's page, `/s/<code>`, which names it by its eight-character code. */
  readonly url: ShareUrl;
  /** The share's embeddable page, `/embed/<code>`. */
  readonly embedUrl: ShareUrl;
  /** Public CSV URLs, in slot order. A live URL follows its slot through replacement. It answers
   *  not found when the slot is empty and stops serving when the page is withdrawn. A snapshot URL
   *  names the saved drawing. A slot that shows a note has no URL here, nor has a snapshot's slot
   *  whose card is unavailable, so an index in this list can differ from the slot's number. The
   *  `slot` value in each URL is the slot's number, and `client.fetch(share, { slot: n })` reads
   *  slot n. */
  readonly dataUrls: readonly string[];
  /** The share revision this value names, 1 for a new share. */
  readonly revision: number;
  /** True for a live share, which follows new data and takes new cards; false for a snapshot,
   *  which keeps the versions its cards drew when it was made. */
  readonly latest: boolean;

  /** @internal A share comes from `client.share` or `client.snapshot`. */
  constructor(fields: ShareFields) {
    this.id = fields.id;
    this.url = fields.url;
    this.embedUrl = fields.embedUrl;
    this.dataUrls = Object.freeze([...fields.dataUrls]);
    this.revision = fields.revision;
    this.latest = fields.latest;
    Object.freeze(this);
  }

  /** The share as `Share(live https://…/s/k3Qx8vTa, 1 slot, revision 2)`. */
  toString(): string {
    const mode = this.latest ? "live" : "snapshot";
    const slots = this.dataUrls.length;
    return inline(
      `Share(${mode} ${clipped(this.url)}, ${slots} slot${slots === 1 ? "" : "s"}, ` +
        `revision ${this.revision})`,
    );
  }

  /** Node's `console.log` and `util.inspect` show the share as `String(share)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }
}

/** A served frame's fields, as the client reads them from a history reply. */
export type ServedFields = {
  readonly slot: number;
  readonly cardId: string | null;
  readonly cardRevision: number | null;
  readonly specId: string | null;
  readonly contentVersion: string | null;
  readonly firstServed: Date;
  readonly fetchable: boolean;
};

/** One frame a share's slot served, as `client.history` lists it, or the moment a replace left a
 *  slot without a card. An empty entry has `cardId`, `cardRevision`, `specId` and
 *  `contentVersion` all null; a later replace that fills the slot adds an entry after it. */
export class Served {
  /** The slot that served it, from 1. */
  readonly slot: number;
  /** The card the slot showed, or null when it showed no card. */
  readonly cardId: string | null;
  /** The card revision the slot showed, or null. */
  readonly cardRevision: number | null;
  /** The frame's spec id, `spec_<hex>` or `ops_<hex>`, or null. */
  readonly specId: string | null;
  /** The frame's version, `cv_<hex>` or `ocv_<hex>`, or null. */
  readonly contentVersion: string | null;
  /** When a read first served the frame, or when the replace emptied the slot. */
  readonly firstServed: Date;
  /** Whether the frame can still be fetched. */
  readonly fetchable: boolean;

  /** @internal Served frames come from `client.history`. */
  constructor(fields: ServedFields) {
    this.slot = fields.slot;
    this.cardId = fields.cardId;
    this.cardRevision = fields.cardRevision;
    this.specId = fields.specId;
    this.contentVersion = fields.contentVersion;
    this.firstServed = fields.firstServed;
    this.fetchable = fields.fetchable;
    Object.freeze(this);
  }

  /** The frame as `Served(slot 1 comp_… from 24 Sep 2026: spec_… at cv_… · fetchable)`, or
   *  `Served(slot 2 showed no card from 24 Sep 2026)`. */
  toString(): string {
    if (this.cardId === null) {
      return inline(`Served(slot ${this.slot} showed no card from ${day(this.firstServed)})`);
    }
    const keep = this.fetchable ? "fetchable" : "no longer fetchable";
    return inline(
      `Served(slot ${this.slot} ${this.cardId} from ${day(this.firstServed)}: ` +
        `${this.specId} at ${this.contentVersion} · ${keep})`,
    );
  }

  /** Node's `console.log` and `util.inspect` show it as `String(served)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** A date as `24 Sep 2026`, in UTC, in the same words on every runtime. */
const day = (date: Date): string =>
  `${date.getUTCDate()} ${MONTHS[date.getUTCMonth()]!} ${date.getUTCFullYear()}`;

const clipped = (text: string): string =>
  text.length <= TITLE_SHOWN_MAX ? text : `${text.slice(0, TITLE_SHOWN_MAX - 1).trimEnd()}…`;

function isShareId(value: string): boolean {
  return SHARE_ID.test(value) || /^comp_[0-9A-HJKMNP-TV-Z]{26}$/.test(value);
}

/**
 * The id of the share `target` names: a `Share`, or the URL of its page or embed, such as
 * `https://developmentfinance.org/s/k3Qx8vTa`, on any host, with a trailing slash or a query
 * allowed; null when it is neither.
 */
export function shareIdIn(target: unknown): string | null {
  if (target instanceof Share) return target.id;
  if (typeof target !== "string") return null;
  const path = pathOf(target);
  const segments = trimTrailingSlashes(path).split("/");
  const [page, id] = segments.slice(-2);
  return segments.length >= 2 && SHARE_PAGES.has(page ?? "") && isShareId(id ?? "") ? id! : null;
}

/** The path of `url`, read against a placeholder base so a bare path reads too, or "" when it
 *  is no URL. `new URL` in place of the static `URL.parse`, which Node 22.0 and browsers before
 *  2024 lack. */
function pathOf(url: string): string {
  try {
    return new URL(url, "http://share.invalid/").pathname;
  } catch {
    return "";
  }
}

/**
 * The id of the share `target` names, as `shareIdIn` reads it.
 *
 * @throws {InvalidRequestError} `target` names no share (`invalid_argument`).
 */
export function shareIdOf(target: unknown): string {
  const id = shareIdIn(target);
  if (id !== null) return id;
  throw clientError("invalid_argument", {
    detail:
      "A share is named by the Share a share call returned, or its URL, such as " +
      `"https://developmentfinance.org/s/k3Qx8vTa", not ${quoted(target)}; ` +
      "client.share(cards, { latest: true }) makes one.",
  });
}

/** The frame one slot of a share shows, and the card that shows it. */
export type ShownFrame = {
  readonly shareId: string;
  /** The slot, from 1. */
  readonly slot: number;
  /** The title the slot's card shows, or null. */
  readonly title: string | null;
  /** The frame's spec id, `spec_<hex>` or `ops_<hex>`. */
  readonly specId: string;
  /** The frame's version, `cv_<hex>` or `ocv_<hex>`. */
  readonly contentVersion: string;
  /** The day the fetch asked about, or the day it read what the slot shows now, at UTC
   *  midnight. */
  readonly on: Date;
  /** Whether the slot can show another frame now: true for an `asOf` read of a live share,
   *  false when the read was of what the slot shows now or of a snapshot, which keeps its
   *  frames. */
  readonly newerNow: boolean;
};

/** The frame as a dataset's text form names it, as
 *  `share k3Qx8vTa, slot 2 "Malaria grants", on 3 October 2026`. */
export function shownLine({ shareId, slot, title, on }: ShownFrame): string {
  const titled = title ? ` "${clipped(title)}"` : "";
  return `share ${shareId}, slot ${slot}${titled}, on ${dayText(on)}`;
}

/** The text forms `asOf` takes, the same in both clients: a day, or an RFC 3339 date-time with
 *  its offset, `T` and `Z` in either case. */
const AS_OF_DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const AS_OF_MOMENT =
  /^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(?:([Zz])|([+-])(\d{2}):(\d{2}))$/;
/** From a day's UTC midnight to its last millisecond, where a day read as a moment ends. */
const DAY_END_MS = 86_400_000 - 1;

/** The UTC midnight of a written date, or undefined when the date does not exist. */
function writtenDay(year: number, month: number, date: number): Date | undefined {
  // setUTCFullYear, since Date.UTC reads the years 0 to 99 as 1900 to 1999. Year 0 is refused,
  // as Python's date refuses it.
  const day = new Date(0);
  day.setUTCFullYear(year, month - 1, date);
  return year >= 1 && day.getUTCFullYear() === year && day.getUTCMonth() === month - 1
    ? day
    : undefined;
}

/** The UTC midnight of the day `date` falls on in UTC. */
const utcDay = (date: Date): Date =>
  new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));

/** The UTC midnight of the day a fetch reads what a slot shows now. */
export const today = (): Date => utcDay(new Date());

/** A day, read as its last millisecond in UTC, or an RFC 3339 date-time, to the millisecond,
 *  with the day it writes; undefined for other text or a day or time that does not exist. */
function readWrittenMoment(text: string): { moment: Date; day: Date } | undefined {
  const onlyDay = AS_OF_DAY.exec(text);
  const found = onlyDay ?? AS_OF_MOMENT.exec(text);
  if (found === null) return undefined;
  const [, year, month, date, hour, minute, second, fraction, utc, sign, hours, minutes] = found;
  const day = writtenDay(Number(year), Number(month), Number(date));
  if (day === undefined) return undefined;
  if (onlyDay !== null) return { moment: new Date(day.getTime() + DAY_END_MS), day };
  const [h, m, s, offsetH, offsetM] = [hour, minute, second, hours, minutes].map(Number);
  if (!(h! <= 23 && m! <= 59 && s! <= 59)) return undefined;
  if (utc === undefined && !(offsetH! <= 23 && offsetM! <= 59)) return undefined;
  const offset = utc === undefined ? (sign === "-" ? -1 : 1) * (offsetH! * 60 + offsetM!) : 0;
  const milliseconds = Number((fraction ?? "").padEnd(3, "0").slice(0, 3));
  const moment = day.getTime() + ((h! * 60 + m!) * 60 + s!) * 1000 + milliseconds;
  return { moment: new Date(moment - offset * 60_000), day };
}

/**
 * The moment `asOf` names, and its day at UTC midnight.
 *
 * A day, `YYYY-MM-DD`, reads as the last millisecond of that day in UTC, so it names what the
 * share showed on that day. An RFC 3339 date-time with its offset, such as
 * `2026-10-28T10:00:00Z`, reads as that instant, and its day is the date it writes. A `Date` is
 * the instant it holds, on its UTC day. Any other text is refused, as the Python client refuses
 * it.
 *
 * @throws {InvalidRequestError} `asOf` is none of those (`invalid_argument`).
 */
export function asOfMoment(asOf: unknown): { moment: Date; day: Date } {
  if (asOf instanceof Date && !Number.isNaN(asOf.getTime())) {
    return { moment: asOf, day: utcDay(asOf) };
  }
  if (typeof asOf === "string") {
    const read = readWrittenMoment(asOf);
    if (read !== undefined) return read;
  }
  throw clientError("invalid_argument", {
    detail:
      'asOf is a Date, a date such as "2026-10-28" or an RFC 3339 date-time such as ' +
      '"2026-10-28T10:00:00Z", not ' +
      `${asOf instanceof Date ? "an invalid Date" : quoted(asOf)}.`,
  });
}

/**
 * Refuses a `slot` that is neither undefined, null nor a slot number from 1.
 *
 * @throws {InvalidRequestError} It is not (`invalid_argument`).
 */
export function checkSlot(slot: unknown): asserts slot is number | null | undefined {
  if (slot === undefined || slot === null || (Number.isInteger(slot) && Number(slot) >= 1)) {
    return;
  }
  throw clientError("invalid_argument", {
    detail:
      "slot is numbered from 1, as a share's data URLs are, so slot: 1 is the first card, not " +
      `${quoted(slot)}.`,
  });
}

/**
 * The slot a share fetch reads: `slot`, or the only one of a share of one.
 *
 * @throws {InvalidRequestError} The share has several slots and `slot` is not given, or `slot`
 *   is past its last (`invalid_argument`).
 */
export function chosenSlot(slot: number | undefined, count: number, shareId: string): number {
  if (slot === undefined && count === 1) return 1;
  if (slot !== undefined && slot <= count) return slot;
  let held = `Share ${shareId} has ${count} slot${count === 1 ? "" : "s"}`;
  if (slot !== undefined) held += ` and no slot ${slot}`;
  const picks = count === 1 ? "slot: 1" : `slot: 1 to slot: ${count}`;
  throw clientError("invalid_argument", {
    detail: `${held}; slots are numbered from 1 as its data URLs are, so pick one with ${picks}.`,
  });
}
