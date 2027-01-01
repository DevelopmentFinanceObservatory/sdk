/**
 * An answer is what Search understood a question to ask, part by part.
 *
 * An answer holds readings. `fetch` fetches their datasets when the answer is complete, and raises
 * `IncompleteAnswerError` before any build when it has a gap. `choose` settles a part
 * that awaits a choice and returns a new answer, and `follow` reads a part from another of the
 * sources it lists. `toJSON` and `Answer.fromJSON` carry an answer
 * across a request, as between a web page and its server.
 * The `answer-v2` module reads one from Search's response and says what each call posts.
 */
import { answerJson, readAnswerJson } from "./answer-json.ts";
import type { AnswerJson } from "./answer-json.ts";
import { answerFromV2Body, chooseV2, followV2 } from "./answer-v2.ts";
import { answerText, declinedText, incompleteMessage, readingHints } from "./answer-text.ts";
import { gapNamed, isAnswered, onlyChoice, pick } from "./choices.ts";
import type { ChoiceKey, SourceKey } from "./choices.ts";
import type { Client } from "../client.ts";
import { clientError } from "../core/errors.ts";
import type { AnswerStatements, Dataset } from "../datasets/dataset.ts";
import { otherLayout } from "../datasets/fetch.ts";
import type { CallOptions, Narrowing } from "../datasets/fetch.ts";
import { CODE_GAP_KINDS } from "../generated/actions.ts";
import type { GAP_KINDS } from "../generated/actions.ts";
import { candidatesOf, queryOptions } from "../core/candidates.ts";
import type { Assumption, Notice, ParsedInput } from "../core/facts.ts";
import { partFacts } from "../core/parse.ts";
import type { Alternative, PartFacts, Refusal } from "../core/parse.ts";
import { definiteParts, isKnownPart, partText } from "../core/parts.ts";
import type { KnownPart, Part } from "../core/parts.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { changeOf, editedDatasets } from "../datasets/edits.ts";
import { fetchVersions } from "../datasets/v2.ts";
import type { Conversion } from "../datasets/convert.ts";
import { codeGap } from "./structured.ts";
import { describing } from "../core/trace.ts";
import type { Transport } from "../http/transport.ts";
import { emitWarning, SearchWarning } from "../core/warnings.ts";
import type { WarningHandler } from "../core/warnings.ts";
import type { Spec } from "../core/ref.ts";
import { canonicalJson, text } from "../core/json.ts";

export { SearchWarning } from "../core/warnings.ts";

/** The id of a dataset an answer names, which `client.fetch` takes: a spec id `spec_…`, or a
 *  derived spec's `ops_…`. */
export type DatasetId = `spec_${string}` | `ops_${string}`;

/** What a gap needs to settle it: the contract's gap kinds, or one the client derives. */
export type GapKind = (typeof GAP_KINDS)[number] | "unknown";

/** What Search answered with: readings, or a refusal of the question. */
export type AnswerKind = "resolution" | "declined";

/** An answer's status: the parts' shared status, `mixed` when they differ, or `declined`. */
export type AnswerStatus = KnownPart["status"] | "mixed" | "declined" | (string & {});

/**
 * One reading of a part that has several. `sentence` says what it reads, and `assumptions` lists
 * what Search assumed for it, which a choice posts back. Choose it with `answer.choose(index)`,
 * which returns Search's answer for the reading. A candidate in `Dataset.missing` or in
 * `IncompleteAnswerError.gaps` belongs to no answer; fetch its spec with
 * `client.fetch(candidate.spec)`.
 */
export type Candidate = {
  readonly kind: "candidate";
  readonly spec: Spec;
  /** Search's sentence for the reading. */
  readonly sentence: string | null;
  /** The sentence, or its heading in a gap a file saved from `/api/v1` holds; null when the
   *  reading has no sentence. */
  readonly label: string | null;
  /** The provenance the reading reads from, such as "OECD DAC1", in a gap a file saved from
   *  `/api/v1` holds; null otherwise. */
  readonly source: string | null;
  /** The unit, such as "Current US dollars", in a gap a file saved from `/api/v1` holds; null
   *  otherwise. */
  readonly unit: string | null;
  /** What Search assumed for this reading, from its part's `reading_assumptions`; empty when
   *  the part lists none. */
  readonly assumptions: readonly Assumption[];
  /** Why Search offers the reading, such as `nominated`; null when it gives no reason. */
  readonly reason: string | null;
  /** The warnings Search states on this reading alone, such as `observations_withdrawn` for one
   *  shown without its figures. */
  readonly warnings: readonly Notice[];
};

/** One way to settle a part that awaits a choice of place or source. */
export type Option = {
  readonly kind: "query";
  /** The choice as the user reads it, such as "Congo [DRC]". */
  readonly label: string;
  /** The question's words the choice settles, in a gap a file saved from `/api/v1` holds. Empty for
   *  any other option. */
  readonly mentions: readonly string[];
  /** The request `answer.choose` sends for the option, as the server gave it; in a gap a file saved
   *  from `/api/v1` holds, a `ParsedInput`, the parsed question with the choice pinned. Null when
   *  the server gave none. */
  readonly dataQuery: ParsedInput | Readonly<Record<string, unknown>> | null;
  /** For a choice of place, the index of the ambiguous wording this option settles, shared by that
   *  wording's options, in a gap a file saved from `/api/v1` holds. Null for any other option. */
  readonly entityChoice: number | null;
};

/** A part that stops an answer from building a complete dataset. */
export type Gap = {
  /** The part's position in the answer. */
  readonly partIndex: number;
  readonly part: Part;
  readonly kind: GapKind;
  /** What the user reads about it. */
  readonly message: string;
  /** The choices that settle it: a candidates part's readings, or a refusal's options. */
  readonly options: readonly (Candidate | Option)[];
};

/** What an answer's requests go through. The client builds it. */
export type AnswerContext = {
  readonly transport: Transport;
  readonly onWarning?: WarningHandler;
};

export type SearchOptions = {
  readonly signal?: AbortSignal;
  /** The longest the whole call takes, retries included, in milliseconds; each attempt reads
   *  until then. `Infinity` waits as long as Search takes. The client's `timeout` by default,
   *  else 60 seconds. */
  readonly timeout?: number;
};

/** A choice's options: the part it settles, and the Search request's signal and timeout. */
export type ChooseOptions = SearchOptions & {
  /** The part, by its index or its variable text. Needed only when several parts await a choice. */
  readonly part?: ChoiceKey;
};

/** A follow's options: the part whose source row it follows, and the Search request's signal and
 *  timeout. */
export type FollowOptions = SearchOptions & {
  /** The part, by its index or its variable text. Needed only when several parts list sources. */
  readonly part?: ChoiceKey;
};

/** A fetch's options, less the gaps the answer supplies. `window`, `entities` and `facets`
 *  narrow every reading, and `currency`, `priceBasis` and `baseYear` convert every reading, as
 *  `client.fetch` does for one spec. `strict` also throws the `SearchWarning` instead of
 *  issuing it. */
export type AnswerFetchOptions = CallOptions &
  Narrowing &
  Conversion & {
    /** Build the parts that have a reading when others do not; the dataset lists the gaps. */
    readonly partial?: boolean;
  };

/** The keys `client.search` takes. */
export const SEARCH_OPTIONS = declareOptions<SearchOptions>("client.search", {
  signal: true,
  timeout: true,
});

/** The keys `answer.choose` takes. */
const CHOOSE_OPTIONS = declareOptions<ChooseOptions>("answer.choose", {
  signal: true,
  timeout: true,
  part: true,
});

/** The keys `answer.follow` takes. */
const FOLLOW_OPTIONS = declareOptions<FollowOptions>("answer.follow", {
  signal: true,
  timeout: true,
  part: true,
});

/** The keys `answer.fetch` takes. */
const ANSWER_FETCH_OPTIONS = declareOptions<AnswerFetchOptions>("answer.fetch", {
  signal: true,
  timeout: true,
  strict: true,
  onProgress: true,
  layout: true,
  partyTotals: true,
  window: true,
  entities: true,
  facets: true,
  currency: true,
  priceBasis: true,
  baseYear: true,
  partial: true,
});

type AnswerInit = {
  kind: AnswerKind;
  status: AnswerStatus;
  sentence: string | null;
  parts?: readonly Part[];
  question: string | null;
  reason?: string | null;
  warnings?: readonly Notice[];
  timedOut?: boolean;
  traceId?: string | null;
  raw: Readonly<Record<string, unknown>>;
  context: AnswerContext;
  /** The series code each part's reading is checked against, null for a part checked against
   *  none, for a search by codes or an answer a choice or follow carried codes into. */
  codes?: readonly (string | null)[] | undefined;
  /** The refusal of a declined answer. */
  refusal?: Refusal | null;
};

/** The context each client's answers use, for `Answer.fromJSON`. */
const CONTEXTS = new WeakMap<Client, AnswerContext>();

/** Gives `Answer.fromJSON` the context a client's answers use. The client calls it. */
export function registerClient(client: Client, context: AnswerContext): void {
  CONTEXTS.set(client, context);
}

/** What Search understood a question to ask, as one reading per part. */
export class Answer {
  readonly kind: AnswerKind;
  /** The parts' shared status, `mixed` when they differ, or `declined`. It is Search's status, so a
   *  definite answer can still have a gap from a series code. `complete` says whether the answer
   *  has none. */
  readonly status: AnswerStatus;
  /** Search's sentence for the whole answer; null for a declined answer. */
  readonly sentence: string | null;
  /** One part per variable asked, in query order. A part types the members the client checks,
   *  its `status` and the reading or refusal it names, and every other member as `unknown`; read
   *  its assumptions, departures, operations and warnings from `facts`. */
  readonly parts: readonly Part[];
  /** The dataset ids of the parts with a reading, one per distinct dataset, in query order. Each
   *  is an id `client.fetch` takes. */
  readonly datasets: readonly DatasetId[];
  /** Whether every part has a reading `fetch` takes: each part is definite, and a part asked by
   *  a series code reads that code's series alone. */
  readonly complete: boolean;
  /** The parts that stop a complete dataset, in query order. A definite part asked by a series
   *  code whose reading is not that code's series alone is one, of kind `no_data`. */
  readonly gaps: readonly Gap[];
  /** The question asked, when the answer came from one. */
  readonly question: string | null;
  /** Why Search declined, for a declined answer. A reason a newer server sends still
   *  typechecks. */
  readonly reason: string | null;
  /** The refusal of a declined answer, with the requests to make next; null otherwise. */
  readonly refusal: Refusal | null;
  /** Search's warnings for the whole answer. */
  readonly warnings: readonly Notice[];
  /** Whether Search stopped at its time limit on any part: the part is `partial`, or its no-data
   *  reason is `timed_out`. */
  readonly timedOut: boolean;
  /** The Search response's trace id, to quote when reporting it. */
  readonly traceId: string | null;
  /** A frozen copy of the decoded response body, untouched. The parts, `facts`, `follow` and
   *  `toJSON` read this copy, so an edit to the value the answer was read from changes none of
   *  them. */
  readonly raw: Readonly<Record<string, unknown>>;
  readonly #context: AnswerContext;
  /** The series code each part's reading is checked against, in part order, null for a part
   *  checked against none; for an answer to a search by codes, or one a choice or follow carried
   *  codes into. Null for a question in words, whose parts are checked against none. The gaps check
   *  each reading against these, and `toJSON`, `choose`, `follow` and the text carry them on. */
  readonly #codes: readonly (string | null)[] | null;
  #facts: readonly PartFacts[] | undefined;

  /** @internal Answers come from `client.search`. This constructor is the client's. */
  constructor(init: AnswerInit) {
    this.kind = init.kind;
    this.status = init.status;
    this.sentence = init.sentence;
    this.parts = init.parts ?? [];
    this.question = init.question;
    this.reason = init.reason ?? null;
    this.refusal = init.refusal ?? null;
    this.warnings = init.warnings ?? [];
    this.timedOut = init.timedOut ?? false;
    this.traceId = init.traceId ?? null;
    this.raw = init.raw;
    this.#context = init.context;
    const codes = init.codes ?? null;
    this.#codes = codes;
    this.gaps = this.parts.flatMap((part, index) => {
      const gap = gapFor(index, part) ?? codeGap(index, part, codes?.[index] ?? null);
      return gap === null ? [] : [gap];
    });
    this.complete = this.kind === "resolution" && this.gaps.length === 0;
    const gapped = new Set(this.gaps.map((gap) => gap.partIndex));
    const answered = definiteParts(this.parts.filter((_, index) => !gapped.has(index)));
    // Search names each dataset `spec_…`.
    this.datasets = [...new Set(answered.map((part) => part.spec.spec_id as DatasetId))];
  }

  /**
   * What each part states beside its reading, one entry per part in the order of `parts`: its
   * `assumptions`, `departures`, requested `operations` and `warnings`, and a candidates part's
   * `readingAssumptions` by `spec_id`. A part whose member has the wrong type reads as absent
   * (`[]`, or undefined for `assumptions` when the part holds no list), and an item that lacks a
   * required member is dropped, as in the Python client's `Part` attributes.
   */
  get facts(): readonly PartFacts[] {
    this.#facts ??= Object.freeze(this.parts.map(partFacts));
    return this.#facts;
  }

  /**
   * Settles a part that awaits a choice and returns the answer with it settled, in one Search
   * request. The option is named by its index or its label. `part` names the part by its index or
   * its variable text, and is needed only when several parts await a choice: `answer.choose(0, {
   * part: "GDP" })`.
   *
   * A chosen candidate posts `{"base": <its dataset id>}` to `/v2/search/resolve`, which answers
   * with that dataset's part and no model call; the new answer is this one with that part in
   * place of the chosen one, and its sentence joins the parts' sentences. The part is checked
   * against no series code, and every other part keeps its code. A chosen option posts its ask,
   * a new question, and an answer of one part takes the chosen part's place the same way.
   *
   * @throws {InvalidRequestError} No part, or more than one, awaits a choice and `part` is not
   *   given; the part or option is unknown; or the part offers no options (`choice_invalid`); or
   *   `options` is not an object or holds a key outside `ChooseOptions` (`invalid_argument`). A
   *   part or label that names nothing is refused with the nearest match and the valid choices.
   * @throws {ContractError} The chosen option carries no ask, or Search describes the chosen
   *   dataset with no answer of one part, or answers an ask by series codes with another number
   *   of parts than codes (`contract_violation`). The error carries the answer's trace id.
   * @throws {DfoError} Search answered a problem, mapped by its `action`.
   */
  async choose(option: ChoiceKey, options: ChooseOptions = {}): Promise<Answer> {
    const { part, ...request } = checkOptions(CHOOSE_OPTIONS, options);
    const { gap, chosen } = describing(this.traceId, () => {
      const gap = part === undefined ? onlyChoice(this) : gapNamed(this, part);
      return { gap, chosen: pick(gap, option) };
    });
    return chooseV2(this, this.#carried(), gap, chosen, request);
  }

  /** What the answer's actions read beside it. */
  #carried(): { context: AnswerContext; codes: readonly (string | null)[] | null } {
    return { context: this.#context, codes: this.#codes };
  }

  /**
   * Reads a part from another of its sources, or follows any `Alternative` the answer offers,
   * with no model call. Each part lists the sources its answer can read from in
   * `answer.facts[i].sources`. The new answer reads that part from the row's source, and the
   * other parts keep their answers, each checked against the series code it was checked against
   * here.
   *
   * A row is named by its `key`, such as `"provenance/OECDDAC2A"`, its exact `label`, or its
   * index in the part's `sources`. An index holds only within this answer, since another answer
   * can list the rows in another order, so a script names the row by its key. `part` names the
   * part by its index or its variable text, and is needed only when several parts have a row to
   * follow: `answer.follow("provenance/OECDCreditorReportingSystem", { part: "gross ODA" })`. The
   * followed part is checked against no code, also when this one answered a search by codes,
   * since the followed source can publish the quantity under another code.
   *
   * `source` can also be an `Alternative` in a part's `answer.facts[i].alternatives` or its
   * refusal's, or in a declined answer's `answer.refusal.alternatives`. An alternative that names
   * a dataset and carries no edit posts `{"base": <dataset id>}` to `/v2/search/resolve`; one
   * that carries an `edit` posts the edit to `POST /v2/datasets` and then the stored dataset's id
   * the same way. The new answer is this one with that part in place of the followed one. An
   * alternative that carries only an `ask` posts it, and an answer of one part takes the followed
   * part's place the same way. Any other answer, and the answer to an alternative of a declined
   * answer's refusal, is Search's answer to a new question, whole.
   *
   * @throws {InvalidRequestError} `part` is not given and no part, or more than one, has a row to
   *   follow; a key is not an index or a string, or names no part or row, or several rows; the
   *   part lists no sources; or the alternative is not one this answer offers, is what its part
   *   reads already, is not available, or carries no dataset, edit or ask (`choice_invalid`); or
   *   `options` is not an object or holds a key outside `FollowOptions` (`invalid_argument`). No
   *   request is sent.
   * @throws {ContractError} Search describes a dataset with no answer of one part, answers an ask
   *   by series codes with another number of parts than codes, or `POST /v2/datasets` answers no
   *   `spec_` id (`contract_violation`).
   * @throws {DfoError} Search or `POST /v2/datasets` answered a problem, mapped by its `action`.
   */
  async follow(source: SourceKey | Alternative, options: FollowOptions = {}): Promise<Answer> {
    const { part, ...request } = checkOptions(FOLLOW_OPTIONS, options);
    return followV2(this, this.#carried(), source, part, request);
  }

  /**
   * Fetches the latest version of each of the answer's datasets, in the frame layout. Parts that
   * name one dataset share a member, and several members stack into one table with a `part`
   * column that holds the words of the parts each row answers.
   *
   * When the call narrows, converts or states `partyTotals`, each dataset is first edited through
   * `POST /v2/datasets`, and every edit is stored before any fetch, so a refused edit builds
   * nothing. `window`, `entities` and `facets` narrow every dataset as `client.fetch` narrows
   * one. `currency`, with `priceBasis` and `baseYear`, fetches every dataset in that unit. A
   * dropped party role leaves out its group totals unless `partyTotals` keeps them.
   *
   * ```ts
   * const table = await answer.fetch({ currency: "EUR", priceBasis: "constant", baseYear: 2022 });
   * ```
   *
   * @throws {InvalidRequestError} `options` holds a key outside `AnswerFetchOptions`, a layout
   *   other than `frame`, a narrowing or a conversion option that breaks its rule
   *   (`invalid_argument`), before any request.
   * @throws {DeclinedError} Search declined the question.
   * @throws {IncompleteAnswerError} A part has no reading and `partial` is false, or no part has
   *   one.
   * @throws {InvalidRequestError} The server refused an edit, such as a role a dataset does not
   *   take, or a conversion the rates do not cover (`rate_coverage_gap`), even with `partial`.
   * @throws {SearchWarning} `strict` is true and the reading differs from the question.
   * @throws {DataWarning} `strict` is true and a version carries a warning above `info`.
   */
  async fetch(options: AnswerFetchOptions = {}): Promise<Dataset> {
    const checked = checkOptions(ANSWER_FETCH_OPTIONS, options);
    const change = changeOf(checked);
    if (this.kind !== "resolution") {
      throw clientError("answer_declined", {
        detail: declinedText(this.reason),
        traceId: this.traceId,
      });
    }
    if (this.gaps.length > 0 && (checked.partial !== true || this.datasets.length === 0)) {
      throw clientError("answer_incomplete", {
        detail: incompleteMessage(this, this.#codes),
        traceId: this.traceId,
        answer: this,
        gaps: this.gaps,
      });
    }
    if (otherLayout(checked.layout)) {
      throw clientError("invalid_argument", {
        detail:
          `layout is "frame", not ${JSON.stringify(checked.layout)}. The table has a _label column ` +
          "of names beside each code column.",
        traceId: this.traceId,
      });
    }
    const hints = readingHints(this, { departures: true });
    if (hints.length > 0) {
      const warning = new SearchWarning(
        hints.length === 1 ? hints[0]!.code : null,
        `Search's reading differs from your question:\n  ${hints.map((h) => h.line).join("\n  ")}`,
        this.traceId,
      );
      if (checked.strict === true) throw warning;
      (this.#context.onWarning ?? emitWarning)(warning);
    }
    const { transport } = this.#context;
    const call = {
      deadline: transport.callDeadline(checked.timeout),
      signal: checked.signal,
      onProgress: checked.onProgress,
    };
    const datasets =
      change === null
        ? this.datasets
        : await editedDatasets(transport, this.datasets, change, call);
    const parts = this.#partsOf(datasets);
    return fetchVersions(
      transport,
      [...parts.keys()].map((dataset) => ({ dataset })),
      {
        ...call,
        strict: checked.strict,
        missing: this.gaps,
        question: this.question,
        statements: statementsOf(this),
        parts: [...parts.values()],
      },
    );
  }

  /**
   * The words of the parts each fetched dataset answers, in query order. `datasets` holds the
   * dataset fetched for each of `this.datasets`. Parts that share one, or whose datasets an edit
   * made one, share an entry, and a part without words adds none.
   */
  #partsOf(datasets: readonly DatasetId[]): Map<DatasetId, string[]> {
    const parts = new Map(datasets.map((dataset): [DatasetId, string[]] => [dataset, []]));
    for (const part of definiteParts(this.parts.filter((_, index) => isAnswered(this, index)))) {
      const words = partText(part);
      const dataset = datasets[this.datasets.indexOf(part.spec.spec_id as DatasetId)];
      if (words && dataset !== undefined) parts.get(dataset)?.push(words);
    }
    return parts;
  }

  /** The answer as a reader sees it: the sentence and the call that fetches it, or what is
   *  missing and the calls that settle it. */
  toString(): string {
    return answerText(this, this.#codes);
  }

  /** Node's `console.log` and `util.inspect` show the answer as `String(answer)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  /**
   * The answer in the answer format, `{format_version: 4, question, answer}`, which every DFO
   * client reads. `answer` is Search's response whole, as a copy, with the answer's trace id. An
   * answer to a search by codes, or one a choice or follow carried codes into, also holds
   * `codes`, one per part and null for a part checked against none, so the answer read back checks
   * each reading against the code asked for, as the live answer does. `JSON.stringify(answer)` and
   * `Response.json({ answer })` write it.
   */
  toJSON(): AnswerJson {
    return answerJson(this.question, this.raw, this.traceId, this.#codes);
  }

  /**
   * Reads an answer that `toJSON` wrote, in this or another DFO client, from its JSON text or
   * the parsed value. Its `choose`, `follow` and `fetch` go through `client`, and post the
   * requests the original answer's would. The body is checked as a fresh Search response is.
   *
   * The check proves the body is well formed, not that it came from Search. `choose`, `follow`
   * and `fetch` post what the answer holds: each part's dataset id, an option's `ask` and an
   * alternative's `edit`. So a forged body can send any ask to Search and any edit to
   * `POST /v2/datasets`, under the client's key. With a public-tier key that costs quota, which a
   * question route already exposes, so rate-limit both routes per visitor. With a key scoped
   * beyond the public tier, keep the answer on the server, stored under a random id that the
   * page sends back, or sign it before it leaves.
   *
   * @throws {FormatError} The value is not JSON in the answer format, holds an answer of
   *   `/api/v1`, which DFO does not serve, or its `codes` is not one non-blank string or null per
   *   part (`format_invalid`).
   * @throws {InvalidRequestError} `client` is not a `Client` (`invalid_argument`).
   * @throws {ContractError} The body lacks a member the client acts on, as a Search response
   *   would raise it (`contract_violation`).
   */
  static fromJSON(value: unknown, client: Client): Answer {
    const context = CONTEXTS.get(client);
    if (context === undefined) {
      throw clientError("invalid_argument", {
        detail:
          "Answer.fromJSON needs the client its requests go through: Answer.fromJSON(value, client).",
      });
    }
    const { question, body, traceId, codes } = readAnswerJson(value);
    return describing(traceId, () =>
      answerFromV2Body(body, context, question, traceId, codes ?? undefined),
    );
  }
}

/** What an answer states of the parts it fetches, in part order, equal items once. A member the
 *  answer leaves out of an operation is null, as a saved file reads it back. */
function statementsOf(answer: Answer): AnswerStatements {
  const facts = answer.facts.filter((_, index) => isAnswered(answer, index));
  return {
    departures: unique(facts.flatMap(({ departures }) => departures)),
    requestedOperations: unique(
      facts
        .flatMap(({ operations }) => operations)
        .map((each) => ({
          ...each,
          over: each.over ?? null,
          target_year: each.target_year ?? null,
        })),
    ),
    assumptions: unique(facts.flatMap(({ assumptions }) => assumptions ?? [])),
  };
}

/** The items, equal ones once, at the first one's place. */
const unique = <T>(items: readonly T[]): T[] => [
  ...new Map(items.map((item) => [canonicalJson(item), item])).values(),
];

/** The gap a part leaves, or null when it has a reading. */
function gapFor(partIndex: number, part: Part): Gap | null {
  const gap = (kind: GapKind, message: string, options: Gap["options"] = []): Gap => ({
    partIndex,
    part,
    kind,
    message,
    options,
  });
  if (!isKnownPart(part)) {
    return gap(
      "unknown",
      `Search answered this part with status ${JSON.stringify(part.status)}, which this client ` +
        "does not know; upgrade @developmentfinance/client.",
    );
  }
  switch (part.status) {
    case "definite":
      return null;
    case "candidates": {
      const candidates = candidatesOf(part);
      return gap("choice", `${candidates.length} readings`, candidates);
    }
    case "no_data": {
      const { reason } = part.no_data;
      const kind: GapKind = Object.hasOwn(CODE_GAP_KINDS, reason)
        ? CODE_GAP_KINDS[reason as keyof typeof CODE_GAP_KINDS]
        : "no_data";
      return gap(kind, text(part.no_data.message) || reason, queryOptions(part.no_data));
    }
    case "unsupported":
      return gap("unsupported", text(part.unsupported.detail) || part.unsupported.code);
  }
}
