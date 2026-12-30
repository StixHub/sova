// The entire request graph is served from fixtures, including both worker assets.
import { strict as assert } from "node:assert";
import { execFileSync } from "node:child_process";
import { join, resolve } from "node:path";
import { chromium, webkit } from "playwright";
const base = resolve(process.argv[2]);
const origin = process.env.VITE_SOVA_CONNECT_ORIGIN || "https://sova.test";
const sample = "Только локальная проверка · 42";
const example = JSON.parse(
  execFileSync(
    process.env.SOVA_PYTHON || ".venv/bin/python",
    [
      "-c",
      `
import json,sys
sys.path.insert(0,"tests")
from test_desktop import example
from telethon.password import check_prime_and_good
event=example()
event["challenge"]["p"]=next(bytes(v).hex() for v in check_prime_and_good.__code__.co_consts if isinstance(v,(tuple,bytes)) and len(v)==256)
event["challenge"]["B"]="31"*256
event["attempt"]="a"*32
print(json.dumps(event))
`,
    ],
    { encoding: "utf8" },
  ),
);
const usingWebKit = process.env.NIT_E2E_BROWSER === "webkit";
const browser = await (usingWebKit ? webkit : chromium).launch({
  executablePath: process.env.SOVA_BROWSER || undefined,
});
const csp =
  "default-src 'none'; worker-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'";
try {
  for (const [addr, success] of [
    [origin, true],
    ["https://unrelated.invalid", false],
  ]) {
    const page = await browser.newPage({ serviceWorkers: "block" });
    page.setDefaultTimeout(7500);
    let status = "idle",
      confirmed = false;
    const faults = [];
    page.on("pageerror", () => faults.push("page error"));
    await page.route("**/*", async (r) => {
      const req = r.request(),
        url = new URL(req.url()),
        path = url.pathname;
      if (url.origin !== addr || req.postData()?.includes(sample)) {
        faults.push("unexpected request");
        return r.abort();
      }
      const file =
        path === "/connect"
          ? "index.html"
          : path.startsWith("/link-ui/assets/")
            ? path.slice(9)
            : null;
      if (file)
        return r.fulfill({
          path: join(base, file),
          headers: { "content-security-policy": csp },
        });
      const reply = (json) => r.fulfill({ json });
      if (path === "/sova.jpg") return r.fulfill({ status: 204 });
      if (path === "/cloud/me")
        return reply({
          access: "active",
          available: true,
          configured: true,
          connected: false,
        });
      if (path === "/cloud/reader") return reply({ grant: "A".repeat(43) });
      if (path === "/private/claim") return reply({ active: true });
      if (path === "/private/begin" || path === "/private/status") {
        status = path.endsWith("begin") ? "verify" : "idle";
        return reply({ flow: "d".repeat(32) });
      }
      if (path === "/private/poll")
        return reply(status === "verify" ? example : { status });
      if (path === "/private/confirm") {
        const data = req.postDataJSON();
        confirmed =
          /^[a-f0-9]{512}$/.test(data.A) &&
          /^[a-f0-9]{64}$/.test(data.M1) &&
          Object.keys(data).sort().join() === "A,M1,attempt,flow";
        status = "connected";
        return reply({ status: "verifying" });
      }
      if (path === "/private/cancel") return reply({});
      faults.push(path);
      return r.abort();
    });
    await page.goto(addr + "/connect");
    await page.locator("#start").click();
    await page.locator("#value").fill(sample);
    await page.locator("#confirm").click();
    await page.locator("#linked:visible, #again:visible").first().waitFor();
    assert.equal(
      confirmed,
      success,
      "Managed 2FA verification callback at " + addr,
    );
    assert.equal(await page.locator("#linked").isVisible(), success);
    assert.deepEqual(faults, []);
    assert.equal(await page.locator("#value").inputValue(), "");
    await page.close();
  }
  console.log(
    "Managed two-step login and origin restriction passed",
    usingWebKit ? "WebKit" : "Chromium",
  );
} finally {
  await browser.close();
}
