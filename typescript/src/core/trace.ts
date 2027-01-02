/** The trace id an error carries, which a user quotes to find the fault in the server's logs. An
 *  error about a response has that response's id. An error about the caller's input, or about a
 *  storage-host fetch, has null. */
import { DfoError, settleTraceId } from "./errors.ts";
import { isRecord } from "./json.ts";

const TRACE_HEADER = "x-dfo-trace-id";

/** A trace id's shape: one HTTP token (RFC 9110), so it has no space, control or quote. */
const TRACE_ID = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;

/** `key` is the key the request sent. An id that contains it reads as null, so no error shows
 *  the key. */
export const traceIdFrom = (value: unknown, key?: string): string | null =>
  typeof value === "string" && TRACE_ID.test(value) && !(key !== undefined && value.includes(key))
    ? value
    : null;

const RESPONSE_CODES: ReadonlySet<string | null> = new Set([
  "unexpected_response",
  "contract_violation",
]);

export function traceIdOf(headers: Headers, body?: unknown, key?: string): string | null {
  return (
    traceIdFrom(isRecord(body) ? body["trace_id"] : undefined, key) ??
    traceIdFrom(headers.get(TRACE_HEADER), key)
  );
}

export function describing<T>(traceId: string | null, read: () => T): T {
  try {
    return read();
  } catch (error) {
    if (error instanceof DfoError && RESPONSE_CODES.has(error.code) && error.traceId === null) {
      settleTraceId(error, traceId);
    }
    throw error;
  }
}
