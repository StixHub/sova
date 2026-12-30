import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium, webkit } from "playwright";

const home = process.env.SOVA_E2E_HOME === "1";
const local = "http://127.0.0.1:8767",
  site = home ? "http://127.0.0.1:8768" : "https://portal.example.test";
const [lp, rp] = process.argv.slice(2);
const startURL = readFileSync(0, "utf8");
assert.equal(new URL(startURL).protocol, "file:");
const browser =
  process.env.NIT_E2E_BROWSER === "webkit"
    ? await webkit.launch({
        executablePath: existsSync(webkit.executablePath())
          ? webkit.executablePath()
          : join(
              process.env.PLAYWRIGHT_BROWSERS_PATH,
              "webkit-2370",
              "pw_run.sh",
            ),
      })
    : await chromium.launch({
        channel: "chrome",
        headless: true,
        args: [
          "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
          "--no-proxy-server",
        ],
      });
try {
  const context = await browser.newContext({
    locale: "ru-RU",
    timezoneId: "Europe/Moscow",
    viewport: { width: 1024, height: 810 },
  });
  const shots = await mkdtemp(join(tmpdir(), "sova-owner-"));
  console.log("Synthetic screenshots", shots);
  let sent = 0,
    raw = false,
    grants = 0;
  const sample = "Only in synthetic browser · 42";
  const errors = [];
  const outside = [];
  await context.route("**/*", async (r) => {
    const req = r.request(),
      url = new URL(req.url());
    if (url.href === startURL) return r.continue();
    if (url.origin !== local && url.origin !== site) {
      outside.push(url.hostname);
      return r.abort();
    }
    if (
      req.postData()?.includes(sample) ||
      url.href.includes(encodeURIComponent(sample))
    )
      raw = true;
    if (url.pathname === "/private/confirm") sent++;
    if (url.pathname === "/api/browser/login") grants++;
    const addr =
      "http://127.0.0.1:" +
      (url.origin === local ? lp : rp) +
      url.pathname +
      url.search;
    const headers = { ...(await req.allHeaders()) };
    if (url.origin === local && req.method() === "POST")
      assert.equal(headers.origin, local);
    const response = await r.fetch({
      url: addr,
      headers: { ...headers, host: url.host },
      maxRedirects: 0,
    });
    return r.fulfill({ response });
  });
  context.on("page", (p) => {
    p.setDefaultTimeout(7500);
    p.on("pageerror", (err) => errors.push(err.message));
    p.on("console", (m) => {
      if (m.type() === "error" && !m.text().includes("Failed to load resource"))
        console.error(m.text().slice(0, 200));
    });
  });
  const p = await context.newPage();
  const btn = (page, name) => page.getByRole("button", { name, exact: true });
  async function shot(page, name) {
    await page.evaluate(async () => {
      await document.fonts.ready;
      const finite = document
        .getAnimations()
        .filter((a) => Number.isFinite(a.effect?.getComputedTiming().endTime));
      await Promise.allSettled(finite.map((a) => a.finished));
    });
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await page.screenshot({
      path: join(shots, name + ".png"),
      caret: "initial",
    });
  }
  await p.goto(local + "/connect");
  await p
    .getByText("Откройте Сову на этом устройстве", { exact: true })
    .waitFor();
  await p.goto(startURL, { waitUntil: "commit" });
  await btn(p, "Показать QR-код").waitFor();
  await p.reload();
  await btn(p, "Показать QR-код").waitFor();
  assert.equal(p.url(), local + "/connect");
  const disclosure = await p.locator("#disclosure").innerText();
  assert.match(disclosure, home ? /на этом компьютере/i : /на вашем сервере/i);
  await shot(p, "welcome");
  await btn(p, "Показать QR-код").click();
  await p.getByRole("img", { name: "QR-код для входа в Telegram" }).waitFor();
  await shot(p, "scan");
  await btn(p, "Отменить").click();
  await p.setViewportSize({ width: 320, height: 620 });
  await p.emulateMedia({ colorScheme: "dark" });
  await btn(p, "Показать QR-код").click();
  await p.getByRole("img", { name: "QR-код для входа в Telegram" }).waitFor();
  await shot(p, "scan-dark");
  const field = p.getByLabel("Облачный пароль", { exact: true });
  await field.waitFor();
  if (home)
    assert.doesNotMatch(await p.locator("#verify").innerText(), /сервер/i);
  assert.equal(await field.getAttribute("type"), "password");
  await shot(p, "verify");
  await field.fill(sample);
  await field.press("Enter");
  await p.getByText(/Пароль не подошёл/).waitFor();
  assert.equal(await field.inputValue(), "");
  await field.fill(sample);
  await btn(p, "Подтвердить").click();
  await btn(p, "Выбрать чаты").waitFor();
  await shot(p, "linked");
  await p.reload();
  await btn(p, "Выбрать чаты").waitFor();
  assert.equal(await btn(p, "Показать QR-код").count(), 0);
  assert.ok(!raw);
  assert.ok(
    !(await p.evaluate(
      (v) =>
        [sessionStorage, localStorage].some((s) =>
          JSON.stringify(s).includes(v),
        ),
      sample,
    )),
  );
  const [portal] = await Promise.all([
    p.waitForEvent("popup"),
    btn(p, "Выбрать чаты").click(),
  ]);
  await portal.getByLabel("Поиск чатов", { exact: true }).waitFor();
  assert.equal(new URL(portal.url()).origin, site);
  if (home) {
    assert.deepEqual(await context.cookies(), []);
    await portal.reload();
    await portal.getByLabel("Поиск чатов", { exact: true }).waitFor();
    const outsider = await context.newPage();
    await outsider.goto(site + "/connect");
    await outsider.getByText("Вход в Сову", { exact: true }).waitFor();
    assert.equal(await outsider.getByLabel("Поиск чатов").count(), 0);
    await outsider.close();
  }
  await portal.getByLabel("Поиск чатов", { exact: true }).fill("@BlueTit");
  await portal.getByText("Проект Синица", { exact: true }).first().waitFor();
  const avatar = portal.locator(".catalog-line .avatar img").first();
  await avatar.waitFor({ state: "visible", timeout: 6000 });
  assert.ok(
    await avatar.evaluate(async (img) => {
      await img.decode();
      return (
        img.naturalWidth > 40 &&
        img.src.startsWith("data:image/jpeg;base64,") &&
        ![localStorage, sessionStorage].some((store) =>
          JSON.stringify(store).includes(img.src.slice(0, 32)),
        )
      );
    }),
  );
  await shot(portal, "catalog");
  assert.equal(portal.url().includes("#"), false);
  assert.equal(sent, 2);
  assert.equal(grants, 1);
  assert.ok(!raw);
  assert.deepEqual(outside, []);
  assert.deepEqual(errors, []);
  if (home) {
    await portal
      .getByRole("checkbox", { name: "Проект Синица", exact: true })
      .click();
    const [saved] = await Promise.all([
      portal.waitForResponse(
        (resp) => resp.url() === site + "/api/sources/batch",
      ),
      btn(portal, "Добавить 1").click(),
    ]);
    assert.equal(saved.status(), 200);
    await btn(portal, "Открыть настройки").waitFor();
    await portal.getByText("Проект Синица", { exact: true }).waitFor();
    await shot(portal, "added");
    await portal
      .getByRole("navigation")
      .getByRole("button", { name: "Поиск" })
      .click();
    await portal.getByLabel("Запрос", { exact: true }).fill("альбом");
    const [search] = await Promise.all([
      portal.waitForResponse(
        (response) => new URL(response.url()).pathname === "/api/search",
      ),
      btn(portal, "Найти").click(),
    ]);
    assert.equal(search.status(), 200);
    assert.equal((await search.json()).length, 1);
    await portal
      .locator(".citation")
      .filter({ hasText: /Согласовали альбом/ })
      .first()
      .click();
    await portal.getByText("Рядом в чате").first().waitFor();
    await portal
      .locator(".evidence-focus")
      .getByText(/Согласовали альбом/)
      .waitFor();
    await shot(portal, "indexed");
    await btn(portal, "Назад").first().click();
  } else {
    await btn(portal, "Назад").first().click();
    await portal
      .getByRole("heading", { name: "Источники", exact: true })
      .first()
      .waitFor();
    await shot(portal, "sources");
    await btn(portal, "Назад").first().click();
  }
  await btn(portal, "Настройки").first().click();
  const profile = portal.locator(".vk-profile img");
  await profile.waitFor({ state: "visible", timeout: 6000 });
  assert.ok(
    await profile.evaluate(async (img) => {
      await img.decode();
      return (
        img.naturalWidth > 40 &&
        img.src.startsWith("data:image/jpeg;base64,") &&
        ![localStorage, sessionStorage].some((store) =>
          JSON.stringify(store).includes(img.src.slice(0, 32)),
        )
      );
    }),
  );
  await shot(portal, "profile");
  await btn(portal, "Выйти из браузера").first().click();
  await portal.getByText("Вход в Сову", { exact: true }).waitFor();
  assert.equal(
    await portal.evaluate(async () => (await fetch("/api/state")).status),
    401,
  );
  console.log(
    "Browser owner flow passed including cancel, retry, catalog, and logout",
  );
} finally {
  await browser.close();
}
