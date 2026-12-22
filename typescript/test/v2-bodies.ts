/**
 * Reply builders shaped by the strict `/v2` contract, for test doubles to serve.
 *
 * A problem takes its status and action from the document's `x-problem-registry`, so a double
 * cannot pair a code with a status or action the service never sends.
 */
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

import { strictContract } from "./served.ts";

const TYPE_BASE = "https://docs.developmentfinance.org/codes/";

/** The codes whose row in the contract's actions forbids a retry, whatever the problem's own
 *  `action`, `retryable` or status says. */
export const NEVER_RETRIED: readonly string[] = (
  JSON.parse(readFileSync(new URL("../../contract/actions.json", import.meta.url), "utf8")) as {
    codes: { code: string; action: string }[];
  }
).codes
  .filter(({ action }) => action === "wait_for_reset")
  .map(({ code }) => code);

type Row = { status: number; action: string };

const registry = (): Record<string, Row | undefined> =>
  strictContract().document["x-problem-registry"] as Record<string, Row | undefined>;

/**
 * A problem for `code`, with its registered status and action, and `retry_after` when the action
 * is `retry`. A code outside the registry, which a client reads as any other, needs `status` and
 * `action` in `members`. `members` add to or replace the rest.
 */
export function problemBody(
  code: string,
  members: Record<string, unknown> = {},
): Record<string, unknown> {
  const row = registry()[code];
  const status = members["status"] ?? row?.status;
  const action = members["action"] ?? row?.action;
  if (status === undefined || action === undefined) {
    throw new Error(`${code} is not in x-problem-registry; give its status and action`);
  }
  return {
    type: `${TYPE_BASE}${code}`,
    title: code.replaceAll("_", " "),
    status,
    code,
    action,
    detail: `Refused with ${code}.`,
    trace_id: "trace-1",
    ...(action === "retry" ? { retry_after: 1 } : {}),
    ...members,
  };
}

/** `problemBody(code, members)` as an `application/problem+json` reply, with `Retry-After`
 *  beside a `retry_after`. */
export function v2Problem(
  code: string,
  members: Record<string, unknown> = {},
  headers: Record<string, string> = {},
): Response {
  const body = problemBody(code, members);
  const retry = body["retry_after"] as number | undefined;
  return new Response(JSON.stringify(body), {
    status: Number(body["status"]),
    headers: {
      "content-type": "application/problem+json",
      ...(retry === undefined ? {} : { "retry-after": String(retry) }),
      ...headers,
    },
  });
}

/** A strong component ETag, the quoted hex digest the contract declares, distinct for each
 *  `parts`. */
export const etag = (...parts: unknown[]): string =>
  `"${createHash("sha256").update(parts.map(String).join("\0")).digest("hex").slice(0, 32)}"`;

/** The shorter strong ETag that a problem on a component's read carries. */
export const problemEtag = (...parts: unknown[]): string => `${etag(...parts).slice(0, 17)}"`;

type Shown = Record<string, unknown>;

/** `body` with the members every component carries where it leaves them out: its revisions,
 *  `published`, `listed` and `created_at`, and the `href` of its source's dataset. Each expanded
 *  item of a page is filled in the same way. */
export function componentBody(body: Shown): Shown {
  const created = "2026-01-01T00:00:00Z";
  const filled: Shown = {
    revisions: Array.from({ length: Number(body["revision"]) }, (_, index) => ({
      revision: index + 1,
      created_at: created,
    })),
    published: true,
    listed: false,
    created_at: created,
    ...body,
  };
  const source = filled["source"] as { dataset?: unknown } | undefined;
  if (typeof source?.dataset === "object") {
    const href = `/v2/datasets/${(source.dataset as { id: string }).id}`;
    filled["source"] = { ...source, dataset: { href, ...source.dataset } };
  }
  if (Array.isArray(filled["items"])) {
    filled["items"] = filled["items"].map((item: unknown) =>
      typeof item === "object" && item !== null ? componentBody(item as Shown) : item,
    );
  }
  return filled;
}

/** `componentBody(body)` as a reply with its ETag, `tag` or one for its revision. */
export const componentReply = (
  body: Shown,
  {
    status = 200,
    tag = etag(body["id"], body["revision"]),
  }: { status?: number; tag?: string } = {},
): Response => Response.json(componentBody(body), { status, headers: { etag: tag } });

/** Route 8 facts for `version` of `dataset` with the required members, one temporary version of
 *  four rows. `members` add to or replace them. */
export const versionFacts = (
  dataset: string,
  version: string,
  members: Record<string, unknown> = {},
): Record<string, unknown> => ({
  id: version,
  dataset: { id: dataset, href: `/v2/datasets/${dataset}` },
  built_at: "2026-12-12T11:30:00Z",
  rows_sha256: "0".repeat(64),
  coverage: { places: 1, from: 2020, to: 2023, series: 1, rows: 4 },
  series: [],
  series_total: 1,
  files: {},
  facts_format: 1,
  cite_as: `https://developmentfinance.org/v/${version}`,
  retention: "temporary",
  expires_at: "2027-01-11T11:30:00Z",
  ...members,
});
