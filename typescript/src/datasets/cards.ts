/**
 * Cards: charts, tables, headline numbers and source notes DFO stores and draws.
 *
 * Each call stores one component through `components.ts` and returns its `Card`. A card draws the
 * dataset version a Dataset holds or a `DatasetRef` names, every series of it unless `select`
 * binds columns to values. Data DFO computed for an analysis is refused before any request.
 *
 * A window is `{start, end}`, each side a year as text or a latest year as
 * `{anchor: "latest", offset}`, which DFO settles each time the card is drawn. A stat card shows
 * the value of one year, so it sends `year` as both ends of its window; with `compareTo` its
 * window runs from `compareTo` to `year`, and its `change` names those two years as its basis.
 */

import { citeVersion, createCardV2, storedVersion } from "./components.ts";
import type { ComponentCitation } from "./components.ts";
import { Dataset } from "./dataset.ts";
import type { Card, CardKind } from "./publication.ts";
import { clientError } from "../core/errors.ts";
import type { InvalidRequestError } from "../core/errors.ts";
import { isRecord } from "../core/json.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { periodObject } from "../core/periods.ts";
import type { Year } from "../core/periods.ts";
import { quoted } from "../core/text.ts";
import { DatasetRef } from "../core/ref.ts";
import type { Transport } from "../http/transport.ts";

/** The column every frame names its variable in. */
const STAT_VAR = "stat_var";

/** Frame columns and values a component draws. */
export type CardSelection = Readonly<Record<string, string | readonly string[]>>;

/** A line, bar or table card's options. */
export type CardOptions = {
  /** The first and last years drawn, such as `[latestYear(-9), latestYear()]`, which DFO
   *  settles each time the card is drawn; none draws every year. */
  window?: readonly [start: Year, end: Year];
  /** The card's title; none lets DFO title it. */
  title?: string;
  /** Restricts the drawing to named frame coordinates. */
  select?: CardSelection;
};

/** How a stat card works out its change since `compareTo`: `percent`, the difference as a
 *  percentage of the earlier year's value, where 25 is a 25% rise; or `difference`, the shown
 *  value minus the earlier, in the data's unit. */
export type StatChange = "percent" | "difference";

/** A stat card's options. */
export type StatOptions = {
  /** The year shown, such as `latestYear()`; none shows the newest year the series holds. */
  year?: Year;
  /** The year the change counts from, such as `latestYear(-1)`; none shows no change. */
  compareTo?: Year;
  /** `difference` by default, the shown value minus the earlier, in the data's unit; `percent`
   *  is that difference as a percentage of the earlier value, where 25 is a 25% rise. */
  change?: StatChange;
  /** The card's title; none lets DFO title it. */
  title?: string;
  /** Restricts the drawing to named frame coordinates. */
  select?: CardSelection;
};

const CARD_OPTIONS = declareOptions<CardOptions>("cards", {
  window: true,
  title: true,
  select: true,
});
const STAT_OPTIONS = declareOptions<StatOptions>("cards.stat", {
  year: true,
  compareTo: true,
  change: true,
  title: true,
  select: true,
});

/** A stat card's `change` words, in the card schema's derivations: `difference` is its
 *  default, which the intent leaves out. */
const STAT_DERIVATIONS: Readonly<Record<StatChange, string | null>> = {
  difference: null,
  percent: "percent_change",
};

/**
 * Stores a card of `kind` drawing `data`, with the intent's other members.
 *
 * @throws {InvalidRequestError} `data` is not a Dataset or ref of one version with rows
 *   (`invalid_argument`), and no request is sent; or DFO refused the intent.
 * @throws {QuotaExceededError} The daily card allowance is spent (`allowance_exhausted`);
 *   `retryAfterMs` says when it resets.
 */
async function createCard(
  transport: Transport,
  kind: CardKind,
  data: unknown,
  intent: Readonly<Record<string, unknown>>,
): Promise<Card> {
  return createCardV2(transport, kind, oneVersion(data), intent, transport.callDeadline());
}

function selected(select: CardSelection | undefined): Record<string, unknown> {
  if (select === undefined) return {};
  if (
    !isRecord(select) ||
    Object.entries(select).some(
      ([column, values]) =>
        !column ||
        (Array.isArray(values)
          ? values.length === 0 ||
            values.some((value: unknown) => typeof value !== "string" || !value)
          : typeof values !== "string" || !values),
    )
  )
    throw clientError("invalid_argument", {
      detail: "select maps frame columns to non-empty values.",
    });
  if (Object.keys(select).length === 0) return {};
  const named = select[STAT_VAR];
  if (named === undefined) return { select };
  const refs = typeof named === "string" ? variableRef(named) : named.map(variableRef);
  return { select: { ...select, [STAT_VAR]: refs } };
}

/** `variable` as a card's `select` names it, `dcid:` first. The rows of a fetch name it without
 *  the prefix. */
const variableRef = (variable: string): string => `dcid:${variable.replace(/^dcid:/, "")}`;

/** The ref of the one version `data` holds. */
function oneVersion(data: unknown): DatasetRef {
  if (data instanceof Dataset) {
    if (data.rowCount === 0) throw invalid("The Dataset holds no rows, so a card draws nothing.");
    data = data.ref;
  }
  if (!(data instanceof DatasetRef)) {
    throw invalid(
      `A card draws a Dataset or a DatasetRef of one version, not ${described(data)}; fetch it ` +
        "first with client.fetch(...).",
    );
  }
  if (data.members.length !== 1) {
    throw invalid(
      `A card draws one reading, and this one holds ${data.members.length}; fetch one with ` +
        "client.fetch(new DatasetRef([data.ref.members[0]])).",
    );
  }
  return data;
}

/** What a value that is neither a Dataset nor a ref is, for a refusal. */
function described(value: unknown): string {
  if (isRecord(value) && typeof value["spec_id"] === "string") return "a spec";
  if (value === null) return "null";
  if (Array.isArray(value)) return "an array";
  return `a ${typeof value}`;
}

/**
 * A card's `[firstYear, lastYear]` as its intent's window.
 *
 * @throws {InvalidRequestError} `window` is not a pair of years (`invalid_argument`).
 */
function cardWindow(window: unknown): Record<string, unknown> {
  if (!Array.isArray(window) || window.length !== 2) {
    throw invalid(
      `window is [firstYear, lastYear], such as [latestYear(-9), latestYear()], not ${quoted(window)}.`,
    );
  }
  const [start, end] = window as unknown[];
  return { start: periodObject(start, "window"), end: periodObject(end, "window") };
}

function titled(title: unknown): Record<string, unknown> {
  if (title === undefined) return {};
  if (typeof title !== "string" || title.trim() === "") {
    throw invalid("title is non-empty text.");
  }
  return { title };
}

const windowed = (window: unknown): Record<string, unknown> =>
  window === undefined ? {} : { window: cardWindow(window) };

/**
 * A stat card's title, window and change.
 *
 * @throws {InvalidRequestError} `compareTo` is given without `year`, `change` is not a `StatChange`
 *   or is `percent` without `compareTo`, or a year is malformed (`invalid_argument`).
 */
export function statIntent(options: StatOptions): Record<string, unknown> {
  const { year, compareTo, change = "difference", title } = options;
  if (!Object.hasOwn(STAT_DERIVATIONS, change)) {
    throw invalid(`change is "difference" or "percent", not ${JSON.stringify(change)}.`);
  }
  const intent = titled(title);
  if (compareTo === undefined) {
    if (change !== "difference") {
      throw invalid("change needs compareTo, the year the change counts from.");
    }
    if (year !== undefined) {
      const shown = periodObject(year, "year");
      intent["window"] = { start: shown, end: shown };
    }
    return intent;
  }
  if (year === undefined) {
    throw invalid(
      "compareTo needs year, the year the change counts to, such as " +
        "{ year: latestYear(), compareTo: latestYear(-1) }.",
    );
  }
  const start = periodObject(compareTo, "compareTo");
  const end = periodObject(year, "year");
  const derivation = STAT_DERIVATIONS[change];
  const basis = { basis: [start, end], ...(derivation === null ? {} : { derivation }) };
  return { ...intent, window: { start, end }, change: basis };
}

const invalid = (detail: string): InvalidRequestError =>
  clientError("invalid_argument", { detail });

/**
 * Cards DFO stores and draws, each from one Dataset or ref. A card draws every series of the
 * version it is given unless `select` names some. A card on its own stays in DFO's 30-day tier;
 * the first share that includes it pins its version.
 */
export class Cards {
  readonly #transport: Transport;

  /** @internal A client builds its own, as `client.cards`. */
  constructor(transport: Transport) {
    this.#transport = transport;
  }

  /** The calls it offers, as `<Cards: line, bar, table, stat, source>`. */
  toString(): string {
    return "<Cards: line, bar, table, stat, source>";
  }

  /** Node's `console.log` and `util.inspect` show it as `String(client.cards)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  #windowed(kind: CardKind, data: Dataset | DatasetRef, options?: CardOptions): Promise<Card> {
    const { window, title, select } = checkOptions(CARD_OPTIONS, options);
    return createCard(this.#transport, kind, data, {
      ...windowed(window),
      ...titled(title),
      ...selected(select),
    });
  }

  /**
   * A line chart with one line per series, over time.
   *
   * @throws {InvalidRequestError} `data` holds several versions or no rows, is not a Dataset or
   *   a ref, or an option is malformed (`invalid_argument`), and no request is sent; or DFO
   *   refused the card, such as one whose series vary along two roles.
   * @throws {QuotaExceededError} The daily card allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  async line(data: Dataset | DatasetRef, options: CardOptions = {}): Promise<Card> {
    return this.#windowed("line", data, options);
  }

  /** A bar chart that compares the series' members or the years. Takes `line`'s options. */
  async bar(data: Dataset | DatasetRef, options: CardOptions = {}): Promise<Card> {
    return this.#windowed("bar", data, options);
  }

  /** A table of every series over the years. Takes `line`'s options. */
  async table(data: Dataset | DatasetRef, options: CardOptions = {}): Promise<Card> {
    return this.#windowed("table", data, options);
  }

  /**
   * One headline value of a single series, with its change since another year, as
   * `client.cards.stat(data, { year: latestYear(), compareTo: latestYear(-1) })`.
   *
   * @throws {InvalidRequestError} `compareTo` is given without `year`, or `change: "percent"`
   *   without `compareTo` (`invalid_argument`), and no request is sent; or DFO refused the
   *   card, such as one whose years hold no value.
   * @throws {QuotaExceededError} The daily card allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  async stat(data: Dataset | DatasetRef, options: StatOptions = {}): Promise<Card> {
    const call = checkOptions(STAT_OPTIONS, options);
    const intent = { ...statIntent(call), ...selected(call.select) };
    return createCard(this.#transport, "stat", data, intent);
  }

  /** Keeps one exact version with an unpublished source. */
  async keep(data: Dataset | DatasetRef): Promise<Card> {
    const deadline = this.#transport.callDeadline();
    return createCardV2(this.#transport, "source", oneVersion(data), {}, deadline, false);
  }

  /** Cites one exact version permanently and returns its citation and URL. */
  async cite(data: Dataset | DatasetRef): Promise<ComponentCitation> {
    const [dataset, version] = storedVersion(oneVersion(data));
    return citeVersion(this.#transport, dataset, version, this.#transport.callDeadline());
  }

  /**
   * The source, licence, dates and citation of a version's data.
   *
   * @throws {InvalidRequestError} `data` holds several versions or no rows, or is not a Dataset
   *   or a ref (`invalid_argument`), and no request is sent.
   * @throws {QuotaExceededError} The daily card allowance is spent (`allowance_exhausted`);
   *   `retryAfterMs` says when it resets.
   */
  async source(data: Dataset | DatasetRef): Promise<Card> {
    return createCard(this.#transport, "source", data, {});
  }
}
