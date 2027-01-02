/** Reads one environment variable. An empty value reads as unset. */
export type EnvReader = (name: string) => string | undefined;

type ProcessLike = { env?: Record<string, string | undefined> };

/** Reads as unset a variable the platform refuses to give, as Deno does without `--allow-env`. */
export const readProcessEnv: EnvReader = (name) => {
  try {
    const value = (globalThis as { process?: ProcessLike }).process?.env?.[name];
    return value === "" ? undefined : value;
  } catch {
    return undefined;
  }
};

export const envFrom =
  (variables: Readonly<Record<string, string>>): EnvReader =>
  (name) =>
    Object.hasOwn(variables, name) && variables[name] !== "" ? variables[name] : undefined;
