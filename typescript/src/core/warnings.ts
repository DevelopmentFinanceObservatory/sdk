import { CLIENT_WARNING_CODES } from "../generated/warning-codes.ts";
import { bracketed, printable } from "./text.ts";

/** The base of every warning the client emits. Its message drops the characters that steer a
 *  terminal or reorder text, since it can quote the server, and ends with its code in brackets,
 *  as in `The frame holds zero observations. [empty_result]`, unless the code is null or empty. */
export class DfoWarning extends Error {
  /** The server's warning or departure code, or null for a `SearchWarning` whose readings
   *  differ from the question in several ways. */
  readonly code: string | null;
  /** For a `DataWarning` or a `SearchWarning`, the trace id of the response that carried it,
   *  to quote when reporting it; else null. */
  readonly traceId: string | null;

  constructor(code: string | null, message: string, traceId: string | null = null) {
    super(bracketed(printable(message), code ? [code] : []));
    this.code = code;
    this.traceId = traceId;
  }
}

/** A call or route that goes away in a later release: a client name such as `lookup.code`
 *  (`name_deprecated`), or a route the server marks with `Deprecation` or `Sunset`
 *  (`route_deprecated`). */
export class DfoDeprecationWarning extends DfoWarning {}

/** A warning the server attached to a dataset's manifest, above `info` severity. */
export class DataWarning extends DfoWarning {
  declare readonly code: string;
  /** The server's severity for it. */
  readonly severity: string;

  constructor(code: string, message: string, severity: string, traceId: string | null = null) {
    super(code, message, traceId);
    this.severity = severity;
  }
}

/** An operation behind a dataset dropped series for missing data. Each fetch of a derived
 *  dataset that left series out issues one, and the dataset's `leftOut` lists them. A fetch with
 *  `strict: true` raises it. Its code is `series_left_out`. */
export class SeriesLeftOutWarning extends DfoWarning {}

/** How the readings an answer builds differ from the question: departures, computations Search
 *  did not run, and its `warn` and `degraded` warnings, including those Search gives a converted
 *  reading. */
export class SearchWarning extends DfoWarning {}
Object.defineProperty(SearchWarning.prototype, "name", {
  value: "SearchWarning",
  configurable: true,
});

const WARNING_CLASSES = { DfoWarning, DfoDeprecationWarning, DataWarning, SeriesLeftOutWarning };

for (const [name, warningClass] of Object.entries(WARNING_CLASSES)) {
  Object.defineProperty(warningClass.prototype, "name", { value: name, configurable: true });
}

/** A code the client sets on a warning it issues itself. */
export type ClientWarningCode = keyof typeof CLIENT_WARNING_CODES;

/** Builds a warning the client issues itself, of the class `contract/warning-codes.json` gives
 *  its code. A `DataWarning` carries a manifest warning's code and a `SearchWarning` the code of
 *  how a reading differs, both the server's, so neither is built here. */
export function clientWarning(code: ClientWarningCode, message: string): DfoWarning {
  return new WARNING_CLASSES[CLIENT_WARNING_CODES[code]](code, message);
}

/** Receives each warning the client emits. */
export type WarningHandler = (warning: DfoWarning) => void;

type ProcessLike = { emitWarning?: (warning: Error) => void };

/** Emits through `process.emitWarning` where the platform has it, else `console.warn`. */
export const emitWarning: WarningHandler = (warning) => {
  const process = (globalThis as { process?: ProcessLike }).process;
  if (typeof process?.emitWarning === "function") {
    process.emitWarning(warning);
  } else {
    console.warn(`${warning.name}: ${warning.message}`);
  }
};

/** The keys `warnOnce` has seen. At `WARNED_MAX` the set starts again, so a server that sends a
 *  new warning with every response cannot grow it without bound. A warning seen before the
 *  restart can show once more. */
const WARNED_MAX = 1024;
const shown = new Set<string>();

/** Emits a warning the first time its key is seen in this process. */
export function warnOnce(key: string, warning: DfoWarning, handler: WarningHandler): void {
  if (shown.has(key)) return;
  if (shown.size >= WARNED_MAX) shown.clear();
  shown.add(key);
  handler(warning);
}

/** The methods whose v1 route has no v2 form: a client built with the v2 option refuses them,
 *  and their notice says so. `lookup.resolve` and `lookup.node` need typed results the v2 graph
 *  routes do not serve. */
export const NO_V2_FORM: ReadonlySet<string> = new Set(["lookup.resolve", "lookup.node"]);

/** Names the replacement option for a deprecated v1 method without assuming a date, or says that
 *  the method has no v2 form. */
export function warnV1(method: string, api: "component" | "graph", handler: WarningHandler): void {
  const advice = NO_V2_FORM.has(method)
    ? "The SDK has no v2 form of this method yet."
    : `Use ${api}Api: "v2" when available.`;
  warnOnce(
    `name_deprecated:v1:${method}`,
    clientWarning("name_deprecated", `${method} uses a deprecated v1 route. ${advice}`),
    handler,
  );
}

/** @internal Forgets every warning `warnOnce` has emitted, as a fresh process starts. The
 *  contract replay calls it before each scenario. */
export function forgetEmittedWarnings(): void {
  shown.clear();
}
