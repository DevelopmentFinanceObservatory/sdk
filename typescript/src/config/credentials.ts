import { trimEnd } from "../core/text.ts";
import type { EnvReader } from "./env.ts";

export type Platform = "linux" | "macos" | "windows";

export function credentialsPath({
  platform,
  home,
  env,
}: {
  platform: Platform;
  home: string;
  env: EnvReader;
}): string {
  const explicit = env("DFO_CREDENTIALS_FILE");
  if (explicit !== undefined) return explicit;
  if (platform === "windows") {
    const appData = env("APPDATA") ?? `${home}\\AppData\\Roaming`;
    return `${appData}\\dfo\\credentials.toml`;
  }
  const config = env("XDG_CONFIG_HOME") ?? `${home}/.config`;
  return `${config}/dfo/credentials.toml`;
}

/** The TOML a credentials file may hold, as the error for a file that breaks it says. */
export const ACCEPTED_FORMAT =
  'The file holds [profile] headers, name = "value" entries in double quotes, blank lines and ' +
  "lines that start with #. Other TOML, such as a trailing comment, a single-quoted value, a " +
  "nested or dotted table or a byte order mark, is refused.";

export type CredentialsFileErrorReason =
  "outside_table" | "duplicate_table" | "duplicate_key" | "invalid_line";

export type CredentialsProfiles = Record<string, Record<string, string>>;

export type ParsedCredentialsFile =
  | { ok: true; profiles: CredentialsProfiles }
  | { ok: false; line: number; reason: CredentialsFileErrorReason };

const TABLE = /^\[([A-Za-z0-9_-]+)\]$/;
// eslint-disable-next-line no-control-regex -- the rule refuses control characters in a value
const ENTRY = /^([A-Za-z0-9_-]+)[ \t]*=[ \t]*"([^"\\\u0000-\u001f\u007f]*)"$/;

const refuse = (line: number, reason: CredentialsFileErrorReason): ParsedCredentialsFile => ({
  ok: false,
  line,
  reason,
});

export function parseCredentialsFile(text: string): ParsedCredentialsFile {
  const profiles: CredentialsProfiles = Object.create(null) as CredentialsProfiles;
  let open: Record<string, string> | undefined;
  for (const [index, raw] of text.split("\n").entries()) {
    const bare = trimEnd(raw, " \t");
    const line = (bare.endsWith("\r") ? trimEnd(bare.slice(0, -1), " \t") : bare).replace(
      /^[ \t]+/,
      "",
    );
    if (line === "" || line.startsWith("#")) continue;
    const table = TABLE.exec(line);
    if (table !== null) {
      const name = table[1]!;
      if (Object.hasOwn(profiles, name)) return refuse(index + 1, "duplicate_table");
      open = Object.create(null) as Record<string, string>;
      profiles[name] = open;
      continue;
    }
    const entry = ENTRY.exec(line);
    if (entry === null) return refuse(index + 1, "invalid_line");
    if (open === undefined) return refuse(index + 1, "outside_table");
    const name = entry[1]!;
    if (Object.hasOwn(open, name)) return refuse(index + 1, "duplicate_key");
    open[name] = entry[2]!;
  }
  return { ok: true, profiles };
}

/** Reads the credentials file's text, or null when no file exists at the credentials path. It
 *  reads synchronously, since a client resolves its key when it is built. */
export type CredentialsFileReader = (env: EnvReader) => string | null;

let platformReader: CredentialsFileReader = () => null;

export const platformCredentialsFile: CredentialsFileReader = (env) => platformReader(env);

export function installCredentialsFileReader(reader: CredentialsFileReader): void {
  platformReader = reader;
}
