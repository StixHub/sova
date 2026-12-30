// Compare the built, unmodified worker with Telethon on synthetic data only.
// This VM never starts an HTTP server or contacts Telegram. Its random input is
// the same fresh, in-memory sample consumed by the other library in this test.
import { readFileSync, readdirSync } from "node:fs";
import { basename, join } from "node:path";
import { runInNewContext } from "node:vm";
import assert from "node:assert/strict";
const dir = join(process.argv[2], "assets");
const script = readFileSync(
  join(
    dir,
    readdirSync(dir).find((x) => /^proof\.worker-.*\.js$/.test(x)),
  ),
  "utf8",
);
const { data, random, expected } = JSON.parse(readFileSync(0, "utf8"));
let response;
const self = {
  isSecureContext: true,
  location: new URL("http://127.0.0.1:8767/"),
  postMessage: (r) => (response = r),
};
runInNewContext(script, {
  self,
  URL,
  Request,
  Response,
  TextEncoder,
  TextDecoder,
  Buffer,
  console,
  crypto: {
    subtle: crypto.subtle,
    getRandomValues: (buf) => {
      assert.equal(buf.length, 256);
      buf.set(Buffer.from(random, "hex"));
      return buf;
    },
  },
  fetch: async (url) => {
    assert.match(url.pathname, /^\/assets\/mtcute[-a-zA-Z0-9_]+\.wasm$/);
    return new Response(readFileSync(join(dir, basename(url.pathname))), {
      headers: { "Content-Type": "application/wasm" },
    });
  },
});
await self.onmessage({ data });
assert.ok(
  response && response.A === expected.A && response.M1 === expected.M1,
  "The web and native client responses must agree",
);
for (const invalid of [
  { g: 1 },
  { p: "01".repeat(256) },
  { B: "00".repeat(256) },
  { salt1: "" },
]) {
  response = undefined;
  await self.onmessage({
    data: { ...data, challenge: { ...data.challenge, ...invalid } },
  });
  assert.equal(response, null);
}
console.log(
  "Telegram client library compatibility and invalid input checks passed",
);
