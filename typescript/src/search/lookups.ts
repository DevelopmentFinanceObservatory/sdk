/**
 * Lookups: DFO's code registry and the StatVars it serves.
 *
 * `errorCode` returns a frozen object from `lookup-results.ts` whose `raw` holds the decoded
 * response body. The body must be an object with a string `code` and an array `mappings`, which
 * tell it from a problem document. A body that is not, and is a problem document, raises the class
 * `errorClassFor` gives its code, or `ContractError` (`contract_violation`) for a code the contract
 * does not map; any other body raises `contract_violation`. The client reads no more of it. An
 * options key a lookup does not take raises `InvalidRequestError` (`invalid_argument`) before any
 * request. `statVars` reads a Parquet table through `stat-vars.ts`.
 */

import { clientError, problemAt200, REFUSAL_CODE } from "../core/errors.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import { clientWarning, warnOnce } from "../core/warnings.ts";
import { isRecord } from "../core/json.ts";
import { describing } from "../core/trace.ts";
import type { Transport } from "../http/transport.ts";
import { Code } from "./lookup-results.ts";
import type { CodeRegistryEntry } from "./lookup-results.ts";
import {
  checkStatVarDeadline,
  checkStatVarFilters,
  selectStatVars,
  StatVarTableReader,
} from "./stat-vars.ts";
import type { StatVarOrigin, StatVars } from "./stat-vars.ts";

/** A lookup's cancellation and timeout. */
export type LookupOptions = {
  readonly signal?: AbortSignal;
  /** The longest the whole call takes, retries included, in milliseconds; `Infinity` for no
   *  bound. The client's `timeout` by default, else none; each attempt also stops at the
   *  client's `attemptTimeout`. */
  readonly timeout?: number;
};

export type StatVarsOptions = LookupOptions & {
  /** Keeps the StatVars served under this origin group. */
  readonly origin?: StatVarOrigin;
  /** Keeps the StatVars a Dataset of this source holds, a source dcid such as `source/OECD`. */
  readonly source?: string;
  /** Keeps the StatVars this Dataset holds, such as one of a StatVar's `datasets`. */
  readonly dataset?: string;
};

const ERROR_CODE_OPTIONS = declareOptions<LookupOptions>("client.lookup.errorCode", {
  signal: true,
  timeout: true,
});
const STAT_VARS_OPTIONS = declareOptions<StatVarsOptions>("client.lookup.statVars", {
  signal: true,
  timeout: true,
  origin: true,
  source: true,
  dataset: true,
});

/**
 * The registry entry a response body holds.
 *
 * @throws {ContractError} The body is not an object with a string `code` and an array `mappings`
 *   (`contract_violation`), with the pointer of the member at fault.
 * @throws {DfoError} The body is a problem document.
 */
function codeEntryOf(body: unknown, traceId: string | null): CodeRegistryEntry {
  const fault = entryFault(body);
  // The rest of the entry is the server's, which the type describes and the client does not check.
  if (fault === null) return body as CodeRegistryEntry;
  throw problemAt200(body, traceId) ?? clientError("contract_violation", { ...fault, traceId });
}

/** The first member of a registry entry the client reads that `body` lacks, or null. */
function entryFault(body: unknown): { detail: string; pointer: string } | null {
  if (!isRecord(body)) {
    return { detail: "The CodeRegistryEntry at / is not an object.", pointer: "" };
  }
  const upgrade =
    "which CodeRegistryEntry requires and this client acts on. Upgrade the client, or report the " +
    "trace id.";
  for (const [member, type, reads] of [
    ["code", "string", typeof body["code"] === "string"],
    ["mappings", "array", Array.isArray(body["mappings"])],
  ] as const) {
    const pointer = `/${member}`;
    const value = body[member];
    if (value === undefined || value === null) {
      return { detail: `The response has no ${member} at /, ${upgrade}`, pointer };
    }
    if (!reads) {
      return { detail: `The ${member} at ${pointer} is not a JSON ${type}, ${upgrade}`, pointer };
    }
  }
  return null;
}

/** A lookup's signal, and its deadline from its `timeout`, else the client's. */
const callOptions = (transport: Transport, { signal, timeout }: LookupOptions) => ({
  signal,
  deadline: transport.callDeadline(timeout),
});

/** The lookups: a code's registry entry, and the StatVars DFO serves. */
export class Lookup {
  readonly #transport: Transport;
  /** The newest StatVar table read, which a call that downloads the same bytes reuses. */
  readonly #statVarTables = new StatVarTableReader();

  /** @internal Lookups come from `client.lookup`. The client calls this constructor. */
  constructor(transport: Transport) {
    this.#transport = transport;
  }

  /** The lookups' calls, as `<Lookup: errorCode(code), statVars()>`. */
  toString(): string {
    return "<Lookup: errorCode(code), statVars()>";
  }

  /** Node's `console.log` and `util.inspect` show the lookups as `String(client.lookup)` does. */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return this.toString();
  }

  /**
   * The registry entry for one of DFO's own error or warning codes, such as `spec_not_found`:
   * what a refusal or warning code means. The registry sits at the API host's root, the page an
   * error's `docsUrl` names. It does not look up a publisher's codes.
   *
   * @throws {InvalidRequestError} The code is not lower-case snake case (`invalid_argument`).
   * @throws {NotFoundError} The registry holds no such code.
   */
  async errorCode(code: string, options: LookupOptions = {}): Promise<Code> {
    const call = checkOptions(ERROR_CODE_OPTIONS, options);
    if (!REFUSAL_CODE.test(code)) {
      throw clientError("invalid_argument", {
        detail: "A code is a lower-case letter followed by lower-case letters, digits or _.",
      });
    }
    const response = await this.#transport.request({
      url: `/codes/${encodeURIComponent(code)}`,
      ...callOptions(this.#transport, call),
    });
    return describing(
      response.traceId,
      () => new Code(codeEntryOf(response.body, response.traceId)),
    );
  }

  /**
   * The old name of `errorCode`, removed in 0.4.0. It reports a `DfoDeprecationWarning`
   * (`name_deprecated`) to the client's `onWarning`, once per process.
   *
   * @deprecated Use errorCode.
   */
  code(code: string, options: LookupOptions = {}): Promise<Code> {
    warnOnce(
      "name_deprecated:lookup.code",
      clientWarning(
        "name_deprecated",
        "lookup.code is deprecated and removed in 0.4.0; use lookup.errorCode.",
      ),
      (warning) => {
        this.#transport.warn(warning);
      },
    );
    return this.errorCode(code, options);
  }

  /**
   * Every StatVar DFO Search serves, about 208,000, with each one's name, origins, Datasets and
   * sources, narrowed by `origin`, `source` and `dataset`. The client downloads the whole list as
   * one Parquet file, and keeps the newest one it decoded by the sha256 of its bytes, so a
   * download of the same bytes is not decoded again. Concurrent calls share one download, which an
   * aborted or timed-out call leaves running for the others. The download is bounded by the
   * client's timeout, and a longer per-call `timeout` does not extend it. The filters run on that
   * list.
   *
   * An `origin` the deployment does not serve gives no items, `complete` false and the gap
   * `origin_not_served`. A `source` or `dataset` DFO holds with no StatVar gives an empty,
   * complete list. `complete` is also false when the server marks the table incomplete. A
   * filtered list carries the table's gaps, such as `labels_not_held`.
   *
   * @throws {InvalidRequestError} `origin` is not `dfo`, `data_commons` or `un`, or `source` or
   *   `dataset` is not a non-empty string (`invalid_argument`); no request is sent.
   * @throws {NotFoundError} DFO holds no such source or Dataset (`node_not_held`). The message
   *   names the nearest one held.
   * @throws {ContractError} `GET /v2/graph/node` answered no redirect to a signed download
   *   (`unexpected_response`), the bytes are not a Parquet table of the contract's shape, or a
   *   `source` or `dataset` filter meets a table that does not list the ones it holds
   *   (`contract_violation`).
   * @throws {DfoTimeoutError} The call's `timeout` passed (`deadline_exceeded`). Hashing,
   *   decoding and filtering the table run on the main thread, where no timer can stop them, so
   *   the call checks its deadline again once the table is decoded and once the filters have run.
   *   A bound on wall-clock time would need that work moved off the main thread.
   */
  async statVars(options: StatVarsOptions = {}): Promise<StatVars> {
    const call = checkOptions(STAT_VARS_OPTIONS, options);
    const filters = checkStatVarFilters(call);
    const wait = callOptions(this.#transport, call);
    const table = await this.#statVarTables.read(this.#transport, wait);
    const listed = selectStatVars(table, filters);
    checkStatVarDeadline(this.#transport, wait.deadline);
    return listed;
  }
}
