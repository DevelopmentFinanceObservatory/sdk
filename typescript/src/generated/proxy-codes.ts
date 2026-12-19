// Generated from contract/proxy-codes.json and contract/actions.json by `pnpm generate`. Do not edit by hand.

export const PROXY_CODE_STATUSES = {
  invalid_api_key: 401,
  rate_limited: 429,
  route_removed: 410,
  transient_unavailable: 502,
} as const;

export const PROXY_CODE_CLASSES = { route_removed: "ContractError" } as const;
