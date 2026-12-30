import { checkShortChat, waitForChat } from "./short-chat.mjs";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium, webkit } from "playwright";

const origin = process.argv[2];
assert.match(origin ?? "", /^https:\/\/127\.0\.0\.1:\d+$/);
const shell = "https://web.telegram.org/";
const shots = await mkdtemp(join(tmpdir(), "nit-personal-"));
console.log("Screenshots", shots);
function launch(mode) {
  const fields = new URLSearchParams({
    auth_date: String(Math.floor(Date.now() / 1000)),
    query_id: mode,
    user: JSON.stringify({ id: 42, first_name: "Ира" }),
  });
  const body = [...fields].map(([k, v]) => k + "=" + v).join("\n");
  const key = createHmac("sha256", "WebAppData")
    .update("fixture-only")
    .digest();
  fields.set("hash", createHmac("sha256", key).update(body).digest("hex"));
  return (
    origin +
    "/#" +
    new URLSearchParams({
      tgWebAppVersion: "8.0",
      tgWebAppPlatform: mode === "frame" ? "web" : "android",
      tgWebAppData: fields.toString(),
      tgWebAppThemeParams: JSON.stringify({
        bg_color: "#ffffff",
        text_color: "#000000",
      }),
    })
  );
}
const browser =
  process.env.NIT_E2E_BROWSER === "webkit"
    ? await webkit.launch({
        headless: true,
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
// Intercept only this page's next local request. The caller fetches the real
// response and chooses when it can reach the Mini App.
async function hold(page, url, trigger) {
  const waiting = Promise.withResolvers();
  await page.route(url, (route) => waiting.resolve(route), { times: 1 });
  await Promise.all([page.waitForRequest(url), trigger()]);
  return waiting.promise;
}

async function raceRefresh(page, app, first, prompt, shot) {
  const stateUrl = origin + "/api/state";
  const detailUrl = origin + "/api/conversations/" + first.conversation_id;
  const refresh = () =>
    app.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const [initial] = await Promise.all([
    page.waitForResponse(stateUrl),
    refresh(),
  ]);
  const before = (await initial.json()).conversations_version;
  assert.ok(before);
  const log = app.getByRole("log");
  await app.getByLabel("Вопрос", { exact: true }).fill(prompt);
  const submit = await hold(page, origin + "/api/ask", () =>
    app.getByRole("button", { name: "Спросить", exact: true }).click(),
  );
  assert.equal(submit.request().postDataJSON().parent_turn_id, first.turn_id);
  // Register both observers before the write, so even a timer poll sees the same sequence.
  const changed = page.waitForResponse(
    async (r) =>
      r.url() === stateUrl && (await r.json()).conversations_version !== before,
  );
  const firstRead = page.waitForResponse(
    async (r) => r.url() === detailUrl && (await r.json()).turns.length === 2,
  );
  const result = await submit.fetch({ maxRedirects: 0 });
  assert.equal(result.status(), 200);
  const committed = await result.json();
  assert.equal(committed.conversation_id, first.conversation_id);
  const [updated, detail] = await Promise.all([changed, firstRead, refresh()]);
  assert.ok((await updated.json()).conversations_version);
  assert.equal((await detail.json()).turns[1].id, committed.turn_id);
  await log.getByRole("status").filter({ hasText: "Готовлю ответ" }).waitFor();
  await shot("pending");
  const reconcile = await hold(page, detailUrl, () =>
    submit.fulfill({ response: result }),
  );
  // Give layout and scroll events a chance to run while the confirming read is outstanding.
  const data = await reconcile.fetch({ maxRedirects: 0 });
  await app.evaluate(
    () =>
      new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      ),
  );
  await shot("rechecking");
  const kept = {
    questions: await log.locator("article .outgoing").allTextContents(),
    pending: await log
      .getByRole("status")
      .filter({ hasText: "Готовлю ответ" })
      .isVisible(),
    replies: await log.locator("article .bubble").count(),
  };
  assert.equal((await data.json()).turns[1].id, committed.turn_id);
  await reconcile.fulfill({ response: data });
  await log.locator("article .bubble").nth(1).waitFor();
  await log.getByRole("status").waitFor({ state: "detached" });
  const questions = await log.locator("article .outgoing").allTextContents();
  assert.deepEqual(questions, ["Занятие в четверг?", prompt]);
  assert.equal(await log.locator("article .bubble").count(), 2);
  assert.match(
    await log.locator("article .bubble").last().innerText(),
    /результаты обычного поиска/,
  );
  return kept;
}

async function check(mode) {
  const frame = mode === "frame";
  const page = await browser.newPage({
    ignoreHTTPSErrors: true,
    serviceWorkers: "block",
    viewport: { width: 390, height: 844 },
  });
  page.setDefaultTimeout(5000);
  if (frame)
    await page
      .context()
      .grantPermissions(["local-network-access"], { origin: shell });
  const errors = [],
    calls = [];
  let stage = "launch",
    cookieFlags = "absent",
    policy = "";
  await page.context().route("**/*", (route) => {
    const url = route.request().url();
    if (frame && url === shell && route.request().isNavigationRequest())
      return route.fulfill({
        contentType: "text/html",
        body: '<iframe name="mini" width="360" height="760"></iframe>',
      });
    if (new URL(url).origin === origin) return route.continue();
    errors.push("external request");
    return route.abort();
  });
  await page.context().routeWebSocket("**/*", (ws) => {
    errors.push("websocket");
    return ws.close();
  });
  page.on("pageerror", () => errors.push("page exception"));
  page.on("requestfailed", (r) =>
    errors.push(r.failure().errorText + " " + new URL(r.url()).pathname),
  );
  page.on("console", (msg) => {
    if (
      msg.type() === "error" &&
      !(
        /\/api\/(state|session)$/.test(msg.location().url) &&
        /401|403/.test(msg.text())
      )
    )
      errors.push("console error");
  });
  page.on("response", (r) => {
    const url = new URL(r.url());
    if (url.origin !== origin) return;
    if (url.pathname === "/")
      policy = r.headers()["content-security-policy"] ?? "";
    if (url.pathname.startsWith("/api/")) {
      calls.push(url.pathname.slice(5) + " " + r.status());
      console.log(mode, calls.at(-1));
    } else if (!r.ok()) errors.push("asset " + r.status());
  });
  const shot = () =>
    page.screenshot({
      animations: "disabled",
      path: join(shots, mode + "-" + stage + ".png"),
    });
  try {
    if (frame) await page.goto(shell);
    const session = page.waitForResponse(origin + "/api/session");
    const start = frame
      ? page.evaluate((url) => {
          document.querySelector("iframe").src = url;
        }, launch(mode))
      : page.goto(mode === "missing" ? origin : launch(mode));
    const [login] = await Promise.all([session, start]);
    const app = frame ? page.frame({ name: "mini" }) : page.mainFrame();
    const text = (name) => app.getByText(name, { exact: true });
    const button = (name) => app.getByRole("button", { name, exact: true });
    assert.match(policy, /script-src 'self'/);
    assert.ok(policy.includes("frame-ancestors https://web.telegram.org"));
    assert.ok(await app.evaluate(() => isSecureContext));
    if (mode === "missing") {
      stage = "denied";
      await app.getByRole("alert").waitFor();
      assert.deepEqual(calls, ["state 401", "session 403"]);
      assert.equal((await page.context().cookies()).length, 0);
      assert.equal(await text("Ира").count(), 0);
      await shot();
    } else {
      stage = "session";
      const header = await login.headerValue("set-cookie");
      cookieFlags = header?.split(";").slice(1).join(";") ?? "absent";
      assert.equal(login.status(), 200);
      assert.equal((await login.json()).mode, "personal");
      assert.ok(await app.evaluate(() => !!window.Telegram.WebApp.initData));
      if (process.env.TEST_STREAM === "1") {
        if (process.env.TEST_SITE === "1") {
          const state = await app.evaluate(async () =>
            (await fetch("/api/state")).json(),
          );
          assert.equal(state.home_setup.bot.username, "ExampleBot");
          assert.equal(state.home_usage.status, "ready");
          assert.equal(state.browser_session, false);
          assert.equal(new URL(app.url()).pathname, "/");
        }
        stage = "first-words";
        if (!calls.includes("avatars 200"))
          await page.waitForResponse(origin + "/api/avatars");
        await button("Спросить").click();
        await app
          .getByLabel("Вопрос", { exact: true })
          .fill("Когда сдаём отчёт по практике?");
        await button("Спросить").click();
        const article = app.getByRole("article");
        await article.locator(".thread-stream strong").waitFor();
        assert.match(await article.innerText(), /Завтра сдаём отчёт по/);
        assert.equal(await article.locator(".reference-phrase").count(), 0);
        await shot();
        stage = "committed";
        await writeFile("received", "1");
        await article.locator(".reference-phrase").waitFor();
        assert.equal(
          await article.locator(".reference-phrase").getAttribute("href"),
          "https://t.me/c/123/7",
        );
        assert.match(
          await article.innerText(),
          /Завтра сдаём отчёт по практике\./,
        );
        assert.equal(await article.count(), 1);
        assert.equal(await article.locator(".thread-stream").count(), 0);
        assert.equal(calls.filter((s) => s === "ask 200").length, 1);
        await shot();
        assert.deepEqual(errors, []);
        console.log("OK streaming", browser.browserType().name());
        return;
      }
      if (process.env.TEST_STUDY === "1") {
        stage = "archive";
        await button("Спросить").waitFor();
        await text("Все источники готовы").waitFor();
        assert.equal(await text("Выпуски на паузе").count(), 0);
        await shot();
        await button("Спросить").click();
        stage = "question";
        await button("Что по учёбе?").click();
        await app
          .getByRole("log")
          .getByText(/Срок ВКР/)
          .first()
          .waitFor();
        await app.getByLabel("Вопрос", { exact: true }).fill("А кто написал?");
        await button("Спросить").click();
        const log = app.getByRole("log");
        const replies = log.locator("article .bubble");
        await replies.nth(1).waitFor();
        await log.getByRole("status").waitFor({ state: "detached" });
        assert.match(await replies.nth(1).innerText(), /Автор/);
        assert.equal(await replies.count(), 2);
        assert.equal(await app.locator(".outgoing").count(), 2);
        await shot();
        await button("Назад").click();
        await button("Дайджесты").click();
        stage = "schedule";
        await app
          .getByText(/Ближайший выпуск/)
          .first()
          .click();
        await app.getByLabel("Темы выпуска").waitFor();
        await button("Предпросмотр").click();
        const preview = app.getByLabel("Предпросмотр дайджеста");
        await preview
          .getByText(/Срок ВКР/)
          .first()
          .waitFor();
        await preview.locator(".reference-number").first().waitFor();
        await preview.evaluate((el) =>
          el.scrollIntoView({ block: "start", behavior: "instant" }),
        );
        await shot();
        assert.equal(calls.filter((s) => s === "ask 200").length, 2);
        assert.equal(calls.filter((s) => s === "preview 200").length, 1);
        stage = "connect";
        const connect = new URL(launch(mode));
        connect.searchParams.set("view", "connect");
        await app.goto(connect.href);
        await button(
          frame ? "Подключить Telegram" : "Нет компьютера?",
        ).waitFor();
        assert.ok(!calls.some((s) => s.startsWith("account/")));
        assert.equal(calls.filter((s) => s === "session 200").length, 1);
        assert.equal(await app.getByRole("img", { name: /QR-код/ }).count(), 0);
        await shot();
        assert.deepEqual(errors, []);
        console.log("OK study", mode);
        return;
      }
      await button("Выбрать чаты").waitFor();
      assert.deepEqual(calls.slice(0, 3), [
        "state 401",
        "session 200",
        "state 200",
      ]);
      assert.ok(
        (await page.context().cookies()).some(
          (c) => c.name.startsWith("__Host-") && c.secure && c.httpOnly,
        ),
      );
      stage = "catalog";
      await button("Выбрать чаты").click();
      await text("Учебный кружок").waitFor();
      const emit = (eventType, eventData = {}) =>
        frame
          ? page.evaluate(
              ({ origin, eventType, eventData }) =>
                document
                  .querySelector("iframe")
                  .contentWindow.postMessage(
                    JSON.stringify({ eventType, eventData }),
                    origin,
                  ),
              { origin, eventType, eventData },
            )
          : app.evaluate(
              ([type, data]) =>
                window.Telegram.WebView.receiveEvent(type, data),
              [eventType, eventData],
            );
      await app.locator('html[data-theme="light"]').waitFor();
      await emit("theme_changed", {
        theme_params: { bg_color: "#161616", text_color: "#ffffff" },
      });
      await app.locator('html[data-theme="dark"]').waitFor();
      await shot();
      stage = "back";
      await emit("back_button_pressed");
      await button("Приватность и настройки").click();
      await text("Ира").waitFor();
      await text("Аккаунт подключён").waitFor();
      stage = "settings";
      const days = app.getByLabel("Хранение, дней");
      const next = String(Number(await days.inputValue()) + 1);
      await days.fill(next);
      await shot();
      const [saved] = await Promise.all([
        page.waitForResponse(origin + "/api/settings"),
        button("Сохранить").click(),
      ]);
      assert.equal(saved.status(), 200);
      await button("Выбрать чаты").waitFor();
      stage = "reload";
      const [reloaded] = await Promise.all([
        page.waitForResponse(origin + "/api/state"),
        app.evaluate(() => location.reload()),
      ]);
      assert.equal(reloaded.status(), 200);
      assert.equal(
        (await reloaded.json()).settings.retention_days,
        Number(next),
      );
      await button("Приватность и настройки").click();
      assert.equal(await days.inputValue(), next);
      if (frame) {
        stage = "message";
        await button("Обзор").click();
        await button("Выбрать чаты").click();
        await app.getByRole("checkbox", { name: "Учебный кружок" }).click();
        const [batch] = await Promise.all([
          page.waitForResponse(origin + "/api/sources/batch"),
          button("Добавить 1").click(),
        ]);
        assert.equal(batch.status(), 200);
        await app
          .getByRole("navigation")
          .getByRole("button", { name: "Поиск" })
          .click();
        await button("Показать последние сообщения").click();
        const citation = app.getByRole("link", { name: /Занятие в четверг/ });
        assert.equal(
          await citation.getAttribute("href"),
          "https://t.me/c/123/92",
        );
        await shot();
        // Capture the real SDK's postMessage at the synthetic Telegram Web host.
        await page.evaluate((origin) => {
          window.links = [];
          window.addEventListener("message", (e) => {
            if (
              e.origin !== origin ||
              e.source !== document.querySelector("iframe").contentWindow
            )
              return;
            const event = JSON.parse(e.data);
            if (event.eventType === "web_app_open_tg_link")
              window.links.push(event.eventData);
          });
        }, origin);
        await citation.click();
        await page.waitForFunction(() => window.links.length);
        assert.deepEqual(await page.evaluate(() => window.links), [
          { path_full: "/c/123/92" },
        ]);
        assert.equal(page.context().pages().length, 1);
        await button("Контекст").click();
        await text("Рядом в чате").waitFor();
        assert.equal(
          await app
            .getByRole("link", { name: "Открыть в Telegram" })
            .getAttribute("href"),
          "https://t.me/c/123/92",
        );
        stage = "thread";
        await emit("back_button_pressed");
        await button("Обзор").click();
        await button("Спросить").click();
        await page.locator("iframe").evaluate((el) => {
          el.width = "320";
          el.height = "330";
        });
        await waitForChat(app, 320, 330);
        const ask = async (prompt, index) => {
          await app.getByLabel("Вопрос", { exact: true }).fill(prompt);
          const [response] = await Promise.all([
            page.waitForResponse(origin + "/api/ask"),
            button("Спросить").click(),
          ]);
          assert.equal(response.status(), 200);
          const answer = await response.json();
          assert.equal(answer.mode, "search");
          assert.equal(answer.sources[0].id, "92");
          const reply = app
            .getByRole("log")
            .locator("article .bubble")
            .nth(index);
          await reply.waitFor();
          assert.match(await reply.innerText(), /результаты обычного поиска/);
          return answer;
        };
        await ask("Когда занятие?", 0);
        stage = "long-question";
        const prompt =
          "Занятие в четверг точно состоится? Я собираюсь приехать из другого города и хочу заранее купить обратный билет. Напомни, пожалуйста, что писали в учебном кружке про расписание на эту неделю и есть ли в переписке сообщения об отмене или переносе нашей встречи.";
        await ask(prompt, 1);
        const chatShot = async (name) => {
          stage = name;
          const clip = await page.locator("iframe").evaluate((el) => {
            const { left, top } = el.getBoundingClientRect();
            return {
              x: left + el.clientLeft,
              y: top + el.clientTop,
              width: el.clientWidth,
              height: el.clientHeight,
            };
          });
          await page.screenshot({
            clip,
            animations: "disabled",
            path: join(shots, mode + "-" + stage + ".png"),
          });
        };
        const verifyReturn = (prefix = "") =>
          checkShortChat(
            app,
            async () => {
              await app
                .getByRole("log")
                .getByRole("button", { name: "Контекст" })
                .last()
                .click();
              await text("Рядом в чате").waitFor();
              await text("Сообщение № 92").waitFor();
            },
            () => emit("back_button_pressed"),
            (name) => chatShot(prefix + name),
          );
        await verifyReturn();
        stage = "refresh";
        await app
          .getByLabel("Область поиска")
          .selectOption({ label: "Учебный кружок" });
        await text("Что найти в чатах?").waitFor();
        const first = await ask("Занятие в четверг?", 0);
        const kept = await raceRefresh(page, app, first, prompt, (name) =>
          chatShot("refresh-" + name),
        );
        await verifyReturn("refresh-");
        assert.deepEqual(kept, {
          questions: ["Занятие в четверг?", prompt],
          pending: true,
          replies: 1,
        });
        stage = "delivery";
        await emit("back_button_pressed");
        await page.locator("iframe").evaluate((el) => {
          el.width = "360";
          el.height = "760";
        });
        await button("Дайджесты").click();
        await text("Создать дайджест").click();
        await app
          .getByText(/В боте — только уведомление.*Полный текст в Mini App/)
          .waitFor();
        await shot();
      }
      assert.equal(calls.filter((s) => s.startsWith("session")).length, 1);
      assert.ok(calls.slice(2).every((s) => s.endsWith(" 200")));
    }
    assert.deepEqual(errors, []);
    console.log("OK", mode);
  } catch (e) {
    // Playwright diagnostics can include the launch fragment. Keep only safe metadata.
    console.error("FAIL", mode, stage, e.name, cookieFlags, errors);
    await shot();
    process.exitCode = 1;
  } finally {
    await page.close();
  }
}
try {
  for (const mode of process.env.TEST_SITE === "1" &&
  browser.browserType().name() === "chromium"
    ? ["missing", "top", "frame"]
    : process.env.TEST_STREAM === "1"
      ? ["top"]
      : ["missing", "top", "frame"])
    await check(mode);
} finally {
  await browser.close();
}
