/**
 * The facts the client reads from a Search part beyond its strict members: what Search assumed,
 * how the reading departs from the question, the computations it left undone, and the part's
 * warnings. Answer, Candidate, hints, fetch and Dataset all read them here, so one rule
 * applies to each field. A holder of the wrong type reads as absent, and an item that lacks a
 * required member or holds one of the wrong type is dropped. A read item holds its schema's
 * members alone, an optional member of another type left out, and the resubmit echo posts these
 * read forms. The strict check (`strict.ts`) owns the strict members and raises `ContractError`
 * at their pointer.
 */
import { frozenJson, isRecord, list, objects, present, strings, text } from "./json.ts";
import type { Frozen } from "./json.ts";
import type {
  Assumption,
  DatasetResubmitInput,
  Departure,
  ParsedInput,
  ParsedPart,
  RequestedOperation,
  Warning,
  WarningModel,
} from "../wire.ts";

/**
 * One source a part's answer can read from, as Search lists it in the part's `sources`. Follow an
 * offered row with `answer.follow`, which posts its `request` to Search and returns the answer
 * from that source. The current row and a greyed row carry no request.
 */
/** What a source row stands for: the row back to the part's first answer (`default`), a dataset
 *  that publishes the same quantity (`equivalent`), or another publisher of the answer's own series
 *  (`same_series`); another string from a newer server. */
export type SourceKind = "default" | "equivalent" | "same_series" | (string & {});

/** Whether a source row can answer the question: `offered` or `greyed`; another string from a
 *  newer server. */
export type SourceStatus = "offered" | "greyed" | (string & {});

/** Why a greyed source row cannot answer the question; another string from a newer server. */
export type SourceReason =
  | "source_excluded"
  | "role_not_published"
  | "no_counterpart"
  | "not_declared"
  | "measure_not_published"
  | "facet_not_available"
  | "no_data"
  | "mint_failed"
  | (string & {});

export type PartSource = {
  /** The source's ref, unique within the part's rows, such as `provenance/OECDDAC2A`; `default`
   *  for the row back to the part's first answer. */
  readonly key: string;
  /** The source's name, such as "OECD DAC2a". */
  readonly label: string;
  /** `default`, `equivalent` (a dataset that publishes the same quantity, whose series can
   *  differ) or `same_series` (another publisher of the answer's own series). */
  readonly kind: SourceKind;
  /** `offered` when the row is current or can be followed, `greyed` when the source cannot answer
   *  the question. */
  readonly status: SourceStatus;
  /** Whether the part's answer reads from this source. */
  readonly current: boolean;
  /** Why a greyed row cannot answer, such as `role_not_published`; null on an offered row. */
  readonly reason: SourceReason | null;
  /** The measure an answer from this source shows, such as "gross disbursements"; null on a
   *  greyed row. */
  readonly measureLabel: string | null;
  /** Whether that measure differs from the part's first answer's. */
  readonly measureDiffers: boolean;
  /** Codes for how the source's figures differ from the first answer's beyond the measure, such
   *  as `concept_narrower`. */
  readonly caveats: readonly string[];
  /** The Search input `answer.follow` posts, a frozen copy of the one the server sent, readonly
   *  to its leaves; null on the current row and on a greyed row. */
  readonly request: Frozen<DatasetResubmitInput> | null;
};

/** What one part states beside its reading, as `Answer.facts` and `partFacts` give it. */
export type PartFacts = {
  /** The part's `assumptions`, or undefined when it holds no list; `[]` states none. */
  readonly assumptions: readonly Assumption[] | undefined;
  /** A candidates part's `reading_assumptions`, by `spec_id`; a reading with no list is absent. */
  readonly readingAssumptions: ReadonlyMap<string, readonly Assumption[]>;
  readonly departures: readonly Departure[];
  readonly operations: readonly RequestedOperation[];
  readonly warnings: readonly Warning[];
  /** The sources the part's answer can read from, one per item of its `sources` in order, so a
   *  row's index is its index in the response; empty when Search lists none. */
  readonly sources: readonly PartSource[];
};

/** A part's facts, read afresh on each call. `answer.facts[i]` is `partFacts(answer.parts[i])`. */
export function partFacts(part: Readonly<Record<string, unknown>>): PartFacts {
  const byReading = part["reading_assumptions"];
  const readings = new Map<string, readonly Assumption[]>();
  if (isRecord(byReading)) {
    for (const [specId, listed] of Object.entries(byReading)) {
      const assumptions = assumptionsOf(listed);
      if (assumptions !== undefined) readings.set(specId, assumptions);
    }
  }
  return Object.freeze({
    assumptions: assumptionsOf(part["assumptions"]),
    readingAssumptions: readings,
    departures: itemsOf(part["departures"], departureOf),
    operations: operationsOf(part["operations"]),
    warnings: warningsOf(part["warnings"]),
    sources: sourcesOf(part["sources"]),
  });
}

/** A part's source rows, one per item of the list. An item that is not an object reads as a row
 *  with no members, and a member of another JSON type as absent: `key`, `label`, `kind` and
 *  `status` as "", and a `request` that is not an object as null. */
export function sourcesOf(value: unknown): readonly PartSource[] {
  return Object.freeze(
    list(value).map((item): PartSource => {
      const row = isRecord(item) ? item : {};
      const request = row["request"];
      return Object.freeze({
        key: text(row["key"]) ?? "",
        label: text(row["label"]) ?? "",
        kind: text(row["kind"]) ?? "",
        status: text(row["status"]) ?? "",
        current: row["current"] === true,
        reason: text(row["reason"]),
        measureLabel: text(row["measure_label"]),
        measureDiffers: row["measure_differs"] === true,
        caveats: Object.freeze(strings(row["caveats"])),
        // Posted back verbatim, so a caller's edit to the part cannot change it; Search checks it.
        request: isRecord(request) ? frozenJson(request as DatasetResubmitInput) : null,
      });
    }),
  );
}

/** The items of a JSON array that `readItem` reads, frozen; empty when the value is no array. */
function itemsOf<T>(
  value: unknown,
  readItem: (item: Record<string, unknown>) => T | null,
): readonly T[] {
  return Object.freeze(
    objects(value).flatMap((item) => {
      const found = readItem(item);
      return found === null ? [] : [found];
    }),
  );
}

const optionalString = (value: unknown): string | null | undefined =>
  typeof value === "string" || value === null ? value : undefined;

/** A list of assumptions, or undefined when the value is not a list. Each item holds `refs`, `[]`
 *  when the wire item holds no list, as the Python client's `Assumption` does. */
function assumptionsOf(value: unknown): readonly Assumption[] | undefined {
  return Array.isArray(value)
    ? itemsOf(value, (item) => {
        const read = assumptionReadOf(item);
        return read === null ? null : { ...read, refs: read.refs ?? [] };
      })
    : undefined;
}

/** A list of assumptions in their read forms, as a resubmit echoes them, or undefined when the
 *  value is not a list. A read form holds `refs` only when the wire item holds a list. */
export function assumptionsReadOf(value: unknown): readonly Assumption[] | undefined {
  return Array.isArray(value) ? itemsOf(value, assumptionReadOf) : undefined;
}

function assumptionReadOf(item: Record<string, unknown>): Assumption | null {
  const { kind, binding_ref: bindingRef, text: said, refs } = item;
  if (typeof kind !== "string" || typeof bindingRef !== "string" || typeof said !== "string") {
    return null;
  }
  return {
    kind,
    binding_ref: bindingRef,
    text: said,
    ...(Array.isArray(refs) ? { refs: strings(refs) } : {}),
  };
}

function departureOf(item: Record<string, unknown>): Departure | null {
  const { code, text: said } = item;
  if (typeof code !== "string" || typeof said !== "string") return null;
  return {
    code,
    text: said,
    ...present({
      binding_ref: optionalString(item["binding_ref"]),
      asked: optionalString(item["asked"]),
      shown: optionalString(item["shown"]),
    }),
  };
}

/** A list of operations, each in its read form; empty when the value is not a list. */
export function operationsOf(value: unknown): readonly RequestedOperation[] {
  return itemsOf(value, operationOf);
}

function operationOf(item: Record<string, unknown>): RequestedOperation | null {
  const { verb, phrase } = item;
  if (typeof verb !== "string" || typeof phrase !== "string") return null;
  const year = item["target_year"];
  return {
    verb,
    phrase,
    ...present({
      over: optionalString(item["over"]),
      target_year:
        (typeof year === "number" && Number.isInteger(year)) || year === null ? year : undefined,
    }),
  };
}

type Notice = { code: string; severity: string; message: string; spec_id?: string | null };
type NoticeText = "code" | "severity" | "message";

/** A warning's notice, or null when it lacks a member in `required`. The members a rule reads are
 *  required. Any other reads as `""` when it is absent or not a string, as the Python client
 *  reads it. `spec_id` is kept when it is a string or null. */
function noticeOf(item: Record<string, unknown>, required: readonly NoticeText[]): Notice | null {
  if (required.some((name) => typeof item[name] !== "string")) return null;
  const read = (name: NoticeText): string => text(item[name]) ?? "";
  return {
    code: read("code"),
    severity: read("severity"),
    message: read("message"),
    ...present({ spec_id: optionalString(item["spec_id"]) }),
  };
}

type Param = NonNullable<Warning["params"]>[string];

const isParam = (value: unknown): value is Param =>
  typeof value === "number" ||
  typeof value === "string" ||
  (Array.isArray(value) && value.every((item) => typeof item === "string"));

function paramsOf(value: Record<string, unknown>): Record<string, Param> {
  const params: Record<string, Param> = {};
  for (const [name, param] of Object.entries(value)) if (isParam(param)) params[name] = param;
  return params;
}

/** Search's warnings in a JSON array: an answer's `diagnostics.warnings` or a part's. A warning
 *  needs the `severity` and `message` the `SearchWarning` condition reads. */
export function warningsOf(value: unknown): readonly Warning[] {
  return itemsOf(value, (item) => {
    const notice = noticeOf(item, ["severity", "message"]);
    if (notice === null) return null;
    const params = item["params"];
    return {
      ...notice,
      ...present({
        params: params === null ? null : isRecord(params) ? paramsOf(params) : undefined,
      }),
    };
  });
}

/** The datasets surface's warnings in a manifest's JSON array. A warning needs the `severity`
 *  the `DataWarning` condition reads. */
export function manifestWarningsOf(value: unknown): readonly WarningModel[] {
  return itemsOf(value, (item) => {
    const notice = noticeOf(item, ["severity"]);
    if (notice === null) return null;
    const count = item["contributing_member_count"];
    return {
      ...notice,
      ...present({
        contributing_member_count: typeof count === "number" || count === null ? count : undefined,
        stat_var_ref: optionalString(item["stat_var_ref"]),
        stat_var_label: optionalString(item["stat_var_label"]),
      }),
    };
  });
}

/** A parsed part Search sent to post back, such as a part's `restatement`, or null when the value
 *  is not an object with string `variable_text`. Its other members pass to Search unchanged. */
export function parsedPartOf(value: unknown): ParsedPart | null {
  if (!isRecord(value)) return null;
  const variableText = text(value["variable_text"]);
  return variableText === null ? null : { ...value, variable_text: variableText };
}

/** A parsed input Search sent to post back, such as an option's `data_query`, or null when the
 *  value is not an object whose `kind` is `parsed` and whose `parts` are an array of parsed parts. */
export function parsedInputOf(value: unknown): ParsedInput | null {
  if (!isRecord(value) || value["kind"] !== "parsed" || !Array.isArray(value["parts"])) return null;
  const parts: ParsedPart[] = [];
  for (const item of value["parts"]) {
    const part = parsedPartOf(item);
    if (part === null) return null;
    parts.push(part);
  }
  return { ...value, kind: "parsed", parts };
}
