// Pass the managed build directory. All requests are intercepted in an isolated context.
import assert from "node:assert/strict";
import { join } from "node:path";
import { chromium } from "playwright";
const root = process.argv[2];
const browser = await chromium.launch({
  executablePath: process.env.SOVA_TEST_CHROMIUM,
});
try {
  const page = await browser.newPage({
    viewport: { width: 320, height: 660 },
    serviceWorkers: "block",
  });
  page.setDefaultTimeout(5000);
  const origin = "https://test.invalid";
  const grant = "a".repeat(43),
    waiting = "b".repeat(43),
    reader = "c".repeat(43);
  const errors = [],
    actions = [];
  let checks = 0,
    exits = 0,
    connected = false,
    linked = false,
    configured = true,
    claims = 0,
    starts = 0,
    active = false,
    tab = "",
    mode = "idle";
  page.on("pageerror", () => errors.push("page error"));
  await page.route("**/*", async (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      path = url.pathname;
    const reply = (json, status = 200) => route.fulfill({ json, status });
    try {
      assert.equal(url.origin, origin);
      if (path === "/connect")
        return route.fulfill({ path: join(root, "index.html") });
      if (path.startsWith("/link-ui/assets/"))
        return route.fulfill({ path: join(root, path.slice(9)) });
      if (path.endsWith("sova.jpg")) return route.fulfill({ status: 204 });
      if (path === "/app") return route.fulfill({ body: "app" });
      actions.push(path);
      assert.equal(req.method(), path === "/cloud/me" ? "GET" : "POST");
      const body = req.postDataJSON();
      if (path === "/cloud/pair") {
        assert.equal(new URL(page.url()).hash, "");
        assert.deepEqual(body, { grant });
        return reply({ code: "0123", waiting });
      }
      if (path === "/cloud/pair/check") {
        assert.deepEqual(body, { waiting });
        if (++checks === 1) return route.abort();
        if (checks === 2) return reply({ approved: false });
        active = true;
        return route.fulfill({
          json: { approved: true },
          headers: {
            "set-cookie": "test=ok; HttpOnly; Secure; SameSite=Strict; Path=/",
          },
        });
      }
      if (active) assert.equal(await req.headerValue("cookie"), "test=ok");
      if (path === "/cloud/me")
        return active
          ? reply({
              connected,
              configured,
              linked,
              access: "active",
              available: true,
            })
          : reply({}, 401);
      if (path === "/cloud/reader") {
        assert.deepEqual(body, {});
        return reply({ grant: reader });
      }
      if (path === "/cloud/logout") {
        assert.deepEqual(body, {});
        if (++exits === 1) return route.abort();
        active = false;
        return reply({});
      }
      const key = req.headers()["x-sova-tab"];
      assert.match(key, /^[a-f0-9]{64}$/);
      if (path === "/private/claim") {
        assert.deepEqual(body, { grant: reader });
        claims++;
        tab = key;
        return reply({ active: true });
      }
      if (key !== tab) return reply({}, 401);
      if (path === "/private/check") return reply({ active: true });
      if (path === "/private/status" || path === "/private/begin") {
        if (path.endsWith("begin")) {
          starts++;
          mode = starts === 1 ? "qr" : "connected";
        } else mode = "idle";
        return reply({ flow: "d".repeat(32) });
      }
      if (path === "/private/poll")
        return reply({ status: mode, matrix: ["1"], remaining: 10000 });
      if (path === "/private/logout" || path === "/private/cancel")
        return reply({});
      throw Error();
    } catch {
      errors.push(path);
      return route.abort();
    }
  });
  const visible = (id) => page.locator("#" + id).waitFor();
  await page.goto(origin + "/connect#bad");
  await page.getByText(/Отправьте боту/).waitFor();
  assert.equal(actions.length, 0);
  const bot = page.locator("#managed-bot");
  if (await bot.isVisible())
    assert.match(
      await bot.getAttribute("href"),
      /^https:\/\/t\.me\/[a-z][a-z0-9_]{1,28}bot$/i,
    );
  await page.goto(origin + "/connect?session");
  await page.getByText(/Отправьте боту/).waitFor();
  assert.deepEqual(actions, ["/cloud/me"]);
  await page.goto(origin + "/connect?new#" + grant);
  await page.getByText("0123", { exact: true }).waitFor();
  await page.click("#again");
  await visible("start");
  assert.equal(starts, 0);
  assert.equal(claims, 1);
  assert.equal(actions.filter((p) => p === "/cloud/pair").length, 1);
  assert.equal(await page.evaluate(() => localStorage.length), 0);
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  await page.click("#start");
  await visible("qr");
  tab = "";
  await page.click("#cancel");
  await page.click("#start");
  await page.click("#again");
  await visible("start");
  assert.equal(claims, 2);
  await page.click("#start");
  await page.click("#select");
  await page.waitForURL(origin + "/app?view=connect");
  await page.setViewportSize({ width: 1280, height: 800 });
  connected = false;
  linked = true;
  await page.goto(origin + "/connect?offline");
  await page.getByText("Восстанавливаем связь с Telegram").waitFor();
  assert.equal(claims, 2);
  linked = false;
  configured = false;
  await page.goto(origin + "/connect?unconfigured");
  await page.getByText(/Оператор ещё не настроил/).waitFor();
  assert.equal(claims, 2);
  configured = true;
  connected = true;
  await page.goto(origin + "/connect");
  await visible("select");
  assert.equal(claims, 2);
  await page.click("#leave");
  await page.click("#again");
  await page.getByText("Вы вышли из Совы").waitFor();
  await page.clock.install();
  await page.goto(origin + "/connect?expire#" + grant);
  await visible("digits");
  await page.clock.fastForward(181000);
  await page.getByText("Время подтверждения истекло").waitFor();
  assert.equal(await page.locator("#digits").textContent(), "");
  assert.equal(active, false);
  assert.deepEqual(errors, []);
  console.log("Managed login passed");
} finally {
  await browser.close();
}
