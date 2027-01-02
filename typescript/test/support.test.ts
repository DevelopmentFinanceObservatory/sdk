import assert from "node:assert/strict";
import { test } from "node:test";

import { idTokenHeaders } from "./support.ts";

// Only the live run sends the header, so this pins its shape and the empty case the `website`
// target relies on.
test("an empty ID token sends no header", () => {
  assert.deepEqual(idTokenHeaders(""), {});
  assert.deepEqual(idTokenHeaders("signed"), { "X-Serverless-Authorization": "Bearer signed" });
});
