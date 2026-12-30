/**
 * Shares: cards published under one link that follows new data or stays fixed.
 *
 * Each function checks a call's options and hands it to `components.ts`, which sends the requests.
 * The account key authorises a change. One deadline, the client's `timeout`, bounds the whole call.
 */

import { shareV2 } from "./components.ts";
import type { Share, ShareUrl } from "./publication.ts";
import { checkOptions, declareOptions } from "../core/options.ts";
import type { Transport } from "../http/transport.ts";

export type ShareOptions = {
  /** True for a share that follows new data and takes new cards, false for a snapshot that
   *  keeps today's versions. */
  latest: boolean;
  /** The live share whose cards these replace under its URLs: the `Share` a share call
   *  returned, or the URL of its page or embed. */
  replace?: Share | ShareUrl;
};

/** The options of `client.shownFrame`. */
export type ShownFrameOptions = {
  /** The slot, numbered from 1. A share of one slot needs none. */
  slot?: number;
  /** A `Date`, a day such as `"2026-10-28"`, or an RFC 3339 date-time. */
  asOf?: string | Date;
};

const SHARE = declareOptions<ShareOptions>("client.share", {
  latest: true,
  replace: true,
});
export const SHOWN_FRAME = declareOptions<ShownFrameOptions>("client.shownFrame", {
  slot: true,
  asOf: true,
});

/**
 * Publishes `cards` as a new share, or gives the live share `replace` names these cards under its
 * URLs, as `shareV2` does.
 */
export async function share(
  transport: Transport,
  cards: unknown,
  options: ShareOptions,
): Promise<Share> {
  const { latest, replace } = checkOptions(SHARE, options);
  return shareV2(transport, cards, latest, replace, transport.callDeadline());
}
