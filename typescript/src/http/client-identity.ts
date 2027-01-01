/** The `X-DFO-Client` header every API request carries, by
 *  `contract/rules/client-identity.json`. A runtime that reports no version, such as Cloudflare
 *  Workers without the `nodejs_compat` flag, is `other`. Workers with it report Node. */

import { inBrowser } from "../config/keys.ts";
import { VERSION } from "../version.ts";

export const CLIENT_HEADER = "X-DFO-Client";

export type Runtime =
  | { readonly name: "Node" | "Deno" | "Bun"; readonly version: string }
  | { readonly name: "browser" | "other" };

/** Deno and Bun both report a Node version too, so they are asked first. */
export function currentRuntime(): Runtime {
  const scope = globalThis as {
    Deno?: { version?: { deno?: unknown } };
    process?: { versions?: { bun?: unknown; node?: unknown } };
  };
  const deno = scope.Deno?.version?.deno;
  if (typeof deno === "string") return { name: "Deno", version: deno };
  const versions = scope.process?.versions;
  if (typeof versions?.bun === "string") return { name: "Bun", version: versions.bun };
  if (typeof versions?.node === "string") return { name: "Node", version: versions.node };
  return { name: inBrowser() ? "browser" : "other" };
}

export function clientIdentity(version: string, runtime: Runtime): string {
  if (!("version" in runtime)) return `dfo-ts/${version} (${runtime.name})`;
  const [major, minor = "0"] = runtime.version.split(".");
  return `dfo-ts/${version} (${runtime.name} ${major}.${minor})`;
}

export const ownIdentity = (): string => clientIdentity(VERSION, currentRuntime());
