import { checkMarkdown } from "./markdown.mjs";
import { checkShortChat, waitForChat } from "./short-chat.mjs";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium, request, webkit } from "playwright";

const origin = process.argv[2];
assert.match(origin ?? "", /^http:\/\/127\.0\.0\.1:\d+$/);
const shots = await mkdtemp(join(tmpdir(), "nit-screens-"));
console.log("Screenshots", shots);
async function launch() {
  if (process.env.NIT_E2E_BROWSER !== "webkit")
    return chromium.launch({ channel: "chrome", headless: true });
  const expected = webkit.executablePath();
  const fallback = join(
    process.env.PLAYWRIGHT_BROWSERS_PATH,
    "webkit-2370",
    "pw_run.sh",
  );
  const executablePath = existsSync(expected) ? expected : fallback;
  if (!existsSync(executablePath))
    throw new Error("No local Playwright WebKit found");
  console.log("WebKit executable", executablePath);
  return webkit.launch({ executablePath, headless: true });
}
const browser = await launch();
console.log(browser.browserType().name(), browser.version());
try {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    colorScheme: "light",
    locale: "ru-RU",
    timezoneId: "Europe/Moscow",
    isMobile: true,
    hasTouch: true,
    reducedMotion: "reduce",
    serviceWorkers: "block",
  });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const errors = [];
  const layoutFailures = [];
  const additions = [];
  page.on("request", (r) => {
    const path = new URL(r.url()).pathname;
    if (["/api/sources", "/api/sources/batch"].includes(path))
      additions.push([path, r.postDataJSON()]);
  });
  // A revalidation GET can find that the other session just removed this thread.
  let clearedDetail;
  let loginCount = 0,
    challenge = false,
    confirmation;
  await page.context().route("**/*", (route) => {
    if (new URL(route.request().url()).origin === origin)
      return route.continue();
    errors.push("External request");
    return route.abort();
  });
  await page.context().routeWebSocket("**/*", (ws) => {
    errors.push("Unexpected WebSocket");
    return ws.close();
  });
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("requestfailed", (r) => errors.push([r.url(), r.failure()]));
  page.on("response", (r) => {
    const path = new URL(r.url()).pathname;
    if (path === "/api/session") loginCount++;
    if (
      r.url() === clearedDetail &&
      r.request().method() === "GET" &&
      r.status() === 404
    )
      return;
    if (
      r.status() === 401 &&
      path === "/api/state" &&
      !challenge &&
      !loginCount
    )
      challenge = true;
    else if (!r.ok()) errors.push([path, r.status()]);
  });
  page.on("console", (msg) => {
    if (msg.type() !== "error") return;
    if (
      clearedDetail &&
      msg.location().url === clearedDetail &&
      msg.text().includes("404")
    )
      return;
    if (
      msg.location().url === origin + "/api/state" &&
      msg.text().includes("401")
    )
      return;
    errors.push(msg.text());
  });
  page.on("dialog", async (d) => {
    if (d.type() !== "confirm" || !confirmation?.pattern.test(d.message())) {
      errors.push(d.message());
      await d.dismiss();
      return;
    }
    const { accept } = confirmation;
    confirmation = undefined;
    if (accept) await d.accept();
    else await d.dismiss();
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const click = (name) => button(name).tap();
  const text = (value) => page.getByText(value, { exact: true });
  const field = (name) => page.getByLabel(name, { exact: true });
  const checkbox = (name) => page.getByRole("checkbox", { name, exact: true });
  const choose = (name) => checkbox(name).tap();
  const response = (path) => page.waitForResponse(origin + "/api/" + path);
  async function action(path, fn, checkBody) {
    const [r] = await Promise.all([response(path), fn()]);
    assert.equal(r.status(), 200, path);
    if (checkBody) checkBody(r.request().postDataJSON());
    assert.deepEqual(errors, []);
    return r.json();
  }
  async function confirm(name, pattern, accept = true) {
    confirmation = { pattern, accept };
    await click(name);
    assert.equal(confirmation, undefined, name);
  }
  async function checkOverview() {
    const { left, right, buttons } = await page
      .locator("main section")
      .evaluate((section) => {
        const { left, right } = section.getBoundingClientRect();
        const buttons = Array.from(
          section.querySelectorAll(".actions button"),
          (button) => {
            const { left, right, top, width } = button.getBoundingClientRect();
            return { left, right, top, width };
          },
        );
        return { left, right, buttons };
      });
    assert.equal(page.viewportSize().width, 320);
    assert.equal(buttons.length, 3);
    const gaps = buttons.slice(1).map((b, i) => b.left - buttons[i].right);
    const geometry = JSON.stringify({ left, right, buttons, gaps });
    // Allow one CSS pixel for fractional flex sizing in either engine.
    for (const b of buttons) {
      assert.ok(b.width >= 80, geometry);
      assert.ok(Math.abs(b.width - buttons[0].width) <= 1, geometry);
      assert.ok(Math.abs(b.top - buttons[0].top) <= 1, geometry);
    }
    assert.ok(Math.abs(buttons[0].left - left) <= 1, geometry);
    assert.ok(Math.abs(buttons[2].right - right) <= 1, geometry);
    assert.ok(
      gaps.every((g) => g >= 4 && g <= 16),
      geometry,
    );
    assert.ok(Math.abs(gaps[0] - gaps[1]) <= 1, geometry);

    // Force scrolling even when both sources otherwise fit above the fixed bar.
    const viewport = page.viewportSize();
    await page.setViewportSize({ width: 320, height: 480 });
    const sources = page.locator("main section .group button.row");
    assert.equal(await sources.count(), 2);
    const bounds = await sources.last().evaluate((source) => {
      window.scrollTo({
        top: document.documentElement.scrollHeight,
        behavior: "instant",
      });
      const { top, bottom } = source.getBoundingClientRect();
      return {
        top,
        bottom,
        scrollY,
        nav: document.querySelector("nav").getBoundingClientRect().top,
      };
    });
    assert.ok(
      bounds.scrollY > 0 && bounds.top >= 0 && bounds.bottom <= bounds.nav,
      JSON.stringify(bounds),
    );
    await sources.last().tap({ trial: true });
    await page.setViewportSize(viewport);
    await page.evaluate(() => window.scrollTo(0, 0));
    console.log("OK overview", geometry, bounds);
  }

  async function snapshot(name) {
    await page.screenshot({ path: join(shots, name + ".png"), fullPage: true });
    assert.deepEqual(errors, []);
    const defects = await page.evaluate(() => {
      const issues = [];
      if (document.documentElement.scrollWidth > innerWidth)
        issues.push("horizontal overflow");
      for (const el of document.querySelectorAll(
        "button,input,textarea,select,summary,a",
      )) {
        const { width, height, left, right } = el.getBoundingClientRect();
        if (!el.getClientRects().length) continue;
        // Inline citations wrap with the prose. The padded touch area must
        // not create a visible button-sized gap between words.
        const marker = el.matches(".bubble .reference-number");
        const inline = el.matches(".bubble .reference-phrase");
        const area = marker ? getComputedStyle(el, "::after") : null;
        const hitWidth = area ? Math.max(width, parseFloat(area.width)) : width;
        const hitHeight = area
          ? Math.max(height, parseFloat(area.height))
          : height;
        if (
          left < -1 ||
          right > innerWidth + 1 ||
          !width ||
          !height ||
          (marker &&
            (!area?.content ||
              area.content === "none" ||
              width > 40 ||
              height > 23)) ||
          (!inline && !(hitWidth >= 24 && hitHeight >= 24))
        )
          issues.push([el.outerHTML.slice(0, 100), left, right, width, height]);
      }
      return issues;
    });
    if (defects.length) {
      layoutFailures.push({ name, defects });
      console.error("Layout failure", name, defects);
    } else console.log("OK", name);
  }

  try {
    const [login, initial, documentResponse] = await Promise.all([
      response("session"),
      page.waitForResponse((r) => r.url() === origin + "/api/state" && r.ok()),
      page.goto(origin),
    ]);
    console.log(
      "Document CSP",
      (await documentResponse.headerValue("content-security-policy")) ??
        "no header",
    );
    assert.ok(challenge);
    assert.equal((await login.json()).mode, "demo");
    assert.deepEqual(login.request().postDataJSON(), { init_data: "" });
    assert.deepEqual((await initial.json()).sources, []);
    assert.ok(
      (await page.context().cookies()).some(
        (c) => c.name === "demo_session" && c.httpOnly,
      ),
    );
    assert.ok(await page.evaluate(() => isSecureContext));
    await text("Сова").waitFor();
    await snapshot("welcome");
    const catalog = await action("catalog", () => click("Попробовать демо"));
    await text("Выбор чатов").waitFor();
    assert.ok(await button("Добавить чаты").isDisabled());
    const practice = "Производственная практика",
      office = "Деканат · Прикладная информатика";
    const filter = field("Поиск чатов");
    await filter.fill("практика");
    await choose(practice);
    assert.ok(await checkbox(practice).isChecked());
    await click("Настроить " + practice);
    assert.ok(await checkbox("Все темы").isChecked());
    await choose("Все темы");
    assert.ok(await button("Применить").isDisabled());
    await choose("Сроки и отчёты");
    const draft = "ОченьДлинныйКонтекст".repeat(8);
    await page.getByRole("textbox", { name: "Контекст" }).fill(draft);
    const background = () =>
      page.evaluate(
        () => getComputedStyle(document.documentElement).backgroundColor,
      );
    const light = await background();
    await page.setViewportSize({ width: 320, height: 660 });
    await page.emulateMedia({ colorScheme: "dark" });
    await response("state");
    assert.notEqual(await background(), light);
    assert.equal(
      await page.getByRole("textbox", { name: "Контекст" }).inputValue(),
      draft,
    );
    await confirm("Назад", /без сохранения/, false);
    await snapshot("draft-dark");
    await click("Применить");
    await filter.fill("деканат");
    assert.equal(await checkbox(practice).count(), 0);
    await choose(office);
    await field("Папка").selectOption({ label: "Новая папка" });
    await field("Название папки").fill("ВШЭ");
    await snapshot("batch");
    const savedState = page.waitForResponse(
      async (r) =>
        r.url() === origin + "/api/state" &&
        (await r.json()).sources.length === 2,
    );
    assert.deepEqual(await action("sources/batch", () => click("Добавить 2")), {
      ok: true,
    });
    const ids = ["office", "practice"];
    const { now } = await initial.json();
    const since = new Date(Date.parse(now) - 30 * 86400000)
      .toISOString()
      .slice(0, 10);
    const expected = ["practice", "office"].map((dialog_id) => {
      const row = catalog.find((d) => d.id === dialog_id);
      assert.ok(row.selection_version);
      return {
        dialog_id,
        selection_version: row.selection_version,
        since: row.min_since > since ? row.min_since : since,
        context: dialog_id === "practice" ? draft : "",
        label: "",
        topic_ids: dialog_id === "practice" ? ["reports"] : [],
      };
    });
    assert.deepEqual(additions, [
      ["/api/sources/batch", { folder_title: "ВШЭ", selections: expected }],
    ]);
    const saved = await (await savedState).json();
    assert.equal(typeof saved.conversations_version, "string");
    assert.ok(saved.conversations_version);
    const versions = (scope) =>
      Object.fromEntries(
        scope.map((id) => {
          const source = saved.sources.find((s) => s.id === id);
          assert.ok(source.selection_version);
          return [id, source.selection_version];
        }),
      );
    const checkScope = (scope) => (data) => {
      assert.deepEqual([...data.source_ids].sort(), scope);
      assert.deepEqual(data.selection_versions, versions(scope));
    };
    assert.equal(saved.folders.length, 1);
    const [folder] = saved.folders;
    assert.equal(folder.title, "ВШЭ");
    assert.ok(folder.version);
    assert.deepEqual([...folder.source_ids].sort(), ids);
    const source = saved.sources.find((s) => s.id === "practice");
    assert.equal(source.context, draft);
    assert.deepEqual(source.topic_ids, ["reports"]);
    await text(practice).tap();
    await page.getByText(/Данные могут быть неполными/).waitFor();
    await snapshot("progress");
    await text("Готово").waitFor({ timeout: 20000 });
    for (const label of ["Загружено", "В поиске", "Для сводки"]) {
      const bar = page.getByRole("progressbar", { name: label });
      assert.equal(await bar.getAttribute("value"), "4");
    }
    await click("Назад");
    await click("Добавить");
    await checkbox(office).waitFor();
    assert.ok(await checkbox(office).isChecked());
    assert.ok(await checkbox(office).isDisabled());
    await click("Назад");
    await page.getByText(/Все источники готовы/).waitFor({ timeout: 20000 });
    await snapshot("ready");
    await checkOverview();
    await click("Спросить");
    const question = field("Вопрос");
    await field("Область поиска").selectOption({ label: "ВШЭ · 2" });
    async function checkComposer() {
      // Read all three controls in the same frame during mobile viewport changes.
      const { box, plus, send } = await question.evaluate((el) => {
        const bounds = (node) => node.getBoundingClientRect().toJSON();
        return {
          box: bounds(el),
          plus: bounds(document.querySelector('[aria-label="Новый диалог"]')),
          send: bounds(document.querySelector('[aria-label="Спросить"]')),
        };
      });
      const bottom = page.viewportSize().height - box.y - box.height;
      assert.ok(bottom >= -1 && bottom <= 50, JSON.stringify(box));
      assert.ok(
        plus.x + plus.width <= box.x + 1 && box.x + box.width <= send.x + 1,
        JSON.stringify({ plus, box, send }),
      );
      for (const control of [plus, send]) {
        assert.ok(
          Math.abs(control.y + control.height - box.y - box.height) <= 2,
          JSON.stringify({ box, control }),
        );
      }
    }
    // A reduced viewport models the space remaining above a software keyboard.
    async function resizeChat(width, height) {
      await page.setViewportSize({ width, height });
      await waitForChat(page, width, height);
      await checkComposer();
    }
    async function checkScroll(width) {
      await resizeChat(width, 410);
      const log = page.getByRole("log");
      const geometry = await log.evaluate((el) => {
        const rect = (node) => node.getBoundingClientRect();
        const bounds = rect(el);
        const boxes = Array.from(
          el.querySelectorAll(".outgoing,.bubble"),
          (node) => {
            const { left, right, top, bottom } = rect(node);
            const tail = getComputedStyle(node, "::after");
            return {
              left,
              right,
              top,
              bottom: bottom + Math.max(0, -parseFloat(tail.bottom) || 0),
            };
          },
        );
        const hit = (node) => {
          const b = rect(node);
          return node.contains(
            document.elementFromPoint(
              (b.left + b.right) / 2,
              (b.top + b.bottom) / 2,
            ),
          );
        };
        el.scrollTop = 0;
        const top = hit(el.querySelector(".outgoing"));
        el.scrollTop = el.scrollHeight;
        const bottom = hit(Array.from(el.querySelectorAll(".citation")).at(-1));
        return {
          top,
          bottom,
          boxes,
          scroll: el.scrollTop,
          overflow: el.scrollWidth - el.clientWidth,
          header:
            rect(document.querySelector(".thread-toolbar")).bottom - bounds.top,
          footer:
            bounds.bottom - rect(document.querySelector(".thread-compose")).top,
        };
      });
      const detail = JSON.stringify(geometry);
      assert.ok(geometry.scroll > 0 && geometry.top && geometry.bottom, detail);
      assert.ok(
        geometry.overflow <= 0 && geometry.header <= 1 && geometry.footer <= 1,
        detail,
      );
      assert.equal(geometry.boxes.length, 6);
      for (const [i, b] of geometry.boxes.entries()) {
        assert.ok(
          b.left >= 0 &&
            b.right <= width &&
            (i === 0 || b.top >= geometry.boxes[i - 1].bottom - 1),
          detail,
        );
      }
      await snapshot("chat-short-" + width);
    }
    assert.equal(await question.getAttribute("placeholder"), "Сообщение");
    await checkComposer();
    await question.focus();
    await page.keyboard.insertText(
      "Как изменился срок сдачи отчёта по практике для П-21",
    );
    await response("state");
    await page.keyboard.insertText(" и П-22?");
    assert.equal(
      await question.inputValue(),
      "Как изменился срок сдачи отчёта по практике для П-21 и П-22?",
    );
    const first = await question.inputValue();
    const follow = "А срок у П-22?";
    const outgoing = page.locator("article .outgoing");
    const replies = page.locator("article .bubble");
    const askUrl = origin + "/api/ask";
    const requests = [];
    // Hold only delivery to the browser. The real server still stores the turn.
    async function holdReply() {
      const gate = Promise.withResolvers();
      await page.route(
        askUrl,
        async (route) => {
          const result = await route.fetch({ maxRedirects: 0 });
          await gate.promise;
          await route.fulfill({ response: result });
        },
        { times: 1 },
      );
      return gate.resolve;
    }
    const releaseFirst = await holdReply();
    async function send(prompt, previous, submit, scope = ids) {
      const [request] = await Promise.all([
        page.waitForRequest(askUrl),
        submit(),
      ]);
      const data = request.postDataJSON();
      assert.equal(data.question, prompt);
      assert.equal(data.conversation_id, previous?.conversation_id ?? null);
      assert.equal(data.parent_turn_id ?? null, previous?.turn_id ?? null);
      checkScope(scope)(data);
      assert.match(
        data.request_id,
        /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i,
      );
      assert.ok(!requests.includes(data.request_id));
      requests.push(data.request_id);
    }
    const answer = await action("ask", async () => {
      try {
        await send(first, null, () => page.keyboard.press("Enter"));
        const pendingReply = page
          .getByRole("status")
          .filter({ hasText: "Готовлю ответ" });
        await pendingReply.waitFor();
        assert.equal(await pendingReply.locator("i:visible").count(), 3);
        assert.deepEqual(await outgoing.allTextContents(), [first]);
        assert.equal(await replies.count(), 0);
        assert.equal(await question.inputValue(), "");
        await checkComposer();
        await snapshot("pending");
        await resizeChat(320, 410);
        const dots = await pendingReply.boundingBox();
        assert.ok(
          dots.y >= 0 &&
            dots.y + dots.height <= (await question.boundingBox()).y,
        );
        await snapshot("pending-short");
        await resizeChat(320, 660);
      } finally {
        releaseFirst();
      }
    });
    assert.ok(answer.conversation_id && answer.turn_id);
    assert.ok(Number.isFinite(Date.parse(answer.created_at)));
    assert.equal(answer.mode, "demo");
    assert.equal(answer.partial, false);
    const bubble = page.locator(".bubble:visible");
    await bubble.waitFor();
    assert.match(await bubble.innerText(), /П-21.*23 декабря 18:00 МСК/);
    assert.match(await bubble.innerText(), /П-22.*без изменений.*20 декабря/);
    assert.equal(
      await page
        .getByRole("log")
        .locator("time")
        .first()
        .getAttribute("datetime"),
      answer.created_at,
    );
    await snapshot("answer");
    async function openEvidence(target, message) {
      const evidence = await action(
        "messages/" + message.source_id + "/" + message.id,
        () => target.tap(),
      );
      assert.equal(evidence.message.id, message.id);
      assert.equal(evidence.message.source_id, message.source_id);
      assert.equal(evidence.message.text, message.text);
      assert.ok(evidence.context.every((m) => m.topic_id === message.topic_id));
      await text("Рядом в чате").waitFor();
      const panel = page.locator(".evidence");
      assert.equal(
        await panel.getByRole("heading").first().innerText(),
        message.source_title,
      );
      assert.equal(
        await panel.locator(".evidence-focus .evidence-body").innerText(),
        message.text,
      );
    }
    await question.fill(follow);
    const second = await action("ask", () =>
      send(follow, answer, () => click("Спросить")),
    );
    assert.equal(second.conversation_id, answer.conversation_id);
    assert.ok(second.turn_id && second.turn_id !== answer.turn_id);
    async function checkThread() {
      await replies.nth(1).waitFor();
      assert.deepEqual(await outgoing.allTextContents(), [first, follow]);
      assert.equal(await replies.count(), 2);
      assert.ok(await outgoing.first().isVisible());
      assert.ok(await replies.first().isVisible());
      assert.match(await replies.first().innerText(), /П-21.*23 декабря/);
      assert.match(await replies.nth(1).innerText(), /П-22.*20 декабря/);
      await checkComposer();
    }
    await checkThread();
    await snapshot("follow-up");
    const citation = answer.sources.find((m) => m.text.includes("23 декабря"));
    assert.equal(citation.topic_id, "reports");
    const turns = page.getByRole("log").locator("article");
    const citations = turns.first().locator(".citation");
    assert.deepEqual(
      await citations.locator(".thread-index").allTextContents(),
      ["[1]", "[2]"],
    );
    assert.deepEqual(
      await citations.locator(".thread-source-title").allTextContents(),
      [practice, practice],
    );
    await openEvidence(
      citations.filter({
        hasText: "[" + (answer.sources.indexOf(citation) + 1) + "]",
      }),
      citation,
    );
    await snapshot("evidence");
    await click("Назад");
    await checkThread();
    const single = turns.nth(1);
    assert.equal(second.sources.length, 1);
    assert.equal(
      await single.locator(".reference-number, .thread-index").count(),
      0,
    );
    await openEvidence(single.locator(".citation"), second.sources[0]);
    await click("Назад");
    await checkThread();
    const reloaded = await action("state", () => page.reload());
    assert.deepEqual(reloaded.folders, [folder]);
    assert.ok(reloaded.conversations_version);
    assert.notEqual(
      reloaded.conversations_version,
      saved.conversations_version,
    );
    const path = "conversations/" + answer.conversation_id;
    const history = await action(path, () => click("Спросить"));
    assert.deepEqual(
      history.turns.map((t) => t.id),
      [answer.turn_id, second.turn_id],
    );
    assert.equal(history.turns[0].created_at, answer.created_at);
    await checkThread();
    // Keep the two-chat dialog active while launching a narrower folder.
    await click("Назад");
    await click("Источники");
    const subset = "Приём";
    await click("Новая папка");
    await field("Название папки").fill(subset);
    await choose(office);
    await action("folders", () => click("Сохранить"));
    await click(subset);
    async function checkFolder() {
      await button("Изменить папку").waitFor();
      assert.equal(await button(subset).getAttribute("aria-pressed"), "true");
      assert.ok(await text(office).isVisible());
      assert.equal(await text(practice).count(), 0);
    }
    await checkFolder();
    await snapshot("folder");
    await click("Добавить");
    assert.equal(
      await field("Папка").locator("option:checked").innerText(),
      subset,
    );
    await click("Назад");
    await checkFolder();
    await click("Дайджест");
    assert.equal(await button(subset).getAttribute("aria-pressed"), "true");
    assert.ok(await checkbox(office).isChecked());
    assert.ok(!(await checkbox(practice).isChecked()));
    await snapshot("folder-schedule");
    await click("Назад");
    await checkFolder();
    await click("Спросить");
    await text("Что найти в чатах?").waitFor();
    assert.equal(
      await field("Область поиска").locator("option:checked").innerText(),
      subset + " · 1",
    );
    assert.equal(await outgoing.count(), 0);
    const fresh = "До скольки приём в пятницу?";
    await question.fill(fresh);
    const other = await action("ask", () =>
      send(fresh, null, () => click("Спросить"), ["office"]),
    );
    assert.ok(
      other.conversation_id && other.conversation_id !== answer.conversation_id,
    );
    await replies.first().waitFor();
    assert.deepEqual(await outgoing.allTextContents(), [fresh]);
    await snapshot("folder-answer");
    await action("conversations", () => click("История"));
    await text("История диалогов").waitFor();
    await click("Назад");
    await replies.first().waitFor();
    assert.deepEqual(await outgoing.allTextContents(), [fresh]);
    await click("Назад");
    await checkFolder();
    await click("Обзор");
    await action("conversations/" + other.conversation_id, () =>
      click("Спросить"),
    );
    await replies.first().waitFor();
    await confirm("Новый диалог", /Начать новый диалог/);
    await text("Что найти в чатах?").waitFor();
    assert.equal(await outgoing.count(), 0);
    const list = await action("conversations", () => click("История"));
    assert.deepEqual(
      list.map((t) => [t.id, t.turn_count]),
      [
        [other.conversation_id, 1],
        [answer.conversation_id, 2],
      ],
    );
    await text(list[1].title).waitFor();
    await snapshot("archive");
    await action(path, () => text(list[1].title).tap());
    await checkThread();
    await action("conversations", () => click("История"));
    const [remaining] = await Promise.all([
      response("conversations"),
      action(path + "/delete", () =>
        confirm("Удалить диалог «" + list[1].title + "»", /Удалить диалог/),
      ),
    ]);
    assert.deepEqual(await remaining.json(), [list[0]]);
    await text(list[0].title).waitFor();
    assert.equal(await text(list[1].title).count(), 0);
    await action("conversations/clear", () =>
      confirm("Очистить историю", /Удалить все диалоги/),
    );
    await text("Что найти в чатах?").waitFor();
    assert.deepEqual(await action("conversations", () => click("История")), []);
    await text("Нет доступных диалогов").waitFor();
    await click("К диалогу");
    await text("Что найти в чатах?").waitFor();

    // Independent cookies, same installation. Keep the first screen open across
    // both writes and wait for its normal foreground poll, never a page reload.
    const peer = await request.newContext({
      baseURL: origin + "/api/",
      extraHTTPHeaders: { Origin: origin },
      maxRedirects: 0,
      failOnStatusCode: true,
      timeout: 9000,
    });
    try {
      const session = await peer.post("session", { data: { init_data: "" } });
      assert.equal((await session.json()).mode, "demo");
      async function poll() {
        const { conversations_version } = await (
          await peer.get("state")
        ).json();
        assert.ok(conversations_version);
        // A timer poll started before the other session's write may finish first.
        await Promise.all([
          page.waitForResponse(
            async (r) =>
              r.url() === origin + "/api/state" &&
              r.ok() &&
              (await r.json()).conversations_version === conversations_version,
          ),
          page.evaluate(() =>
            document.dispatchEvent(new Event("visibilitychange")),
          ),
        ]);
        return conversations_version;
      }
      async function ask(prompt, previous = null) {
        await question.fill(prompt);
        return action("ask", () =>
          send(prompt, previous, () => click("Спросить")),
        );
      }
      await field("Область поиска").selectOption({ label: "ВШЭ · 2" });
      const emptyBefore = await poll();
      const start = await ask(first);
      await replies.first().waitFor();
      const last = await ask(follow, start);
      await checkThread();
      const before = await poll();
      const draftQuestion = "А во сколько?";
      await question.fill(draftQuestion);
      const remote = "Срок П-21?";
      const { conversation_id } = last;
      const appended = await (
        await peer.post("ask", {
          data: {
            question: remote,
            conversation_id,
            parent_turn_id: last.turn_id,
            request_id: randomUUID(),
            source_ids: ids,
            selection_versions: versions(ids),
          },
        })
      ).json();
      assert.equal(appended.conversation_id, conversation_id);
      assert.ok(appended.turn_id);
      const changed = await poll();
      assert.notEqual(changed, before);
      await replies.nth(2).waitFor();
      await page
        .getByRole("alert")
        .filter({ hasText: /Диалог изменился/ })
        .waitFor();
      assert.deepEqual(await outgoing.allTextContents(), [
        first,
        follow,
        remote,
      ]);
      assert.match(await replies.nth(2).innerText(), /П-21.*23 декабря/);
      assert.equal(await question.inputValue(), draftQuestion);
      await snapshot("remote-turn");
      await question.focus();
      await checkScroll(320);
      await page.emulateMedia({ colorScheme: "light" });
      await checkScroll(390);
      await resizeChat(390, 844);
      await snapshot("chat-light");
      await page.emulateMedia({ colorScheme: "dark" });
      await resizeChat(320, 660);
      assert.equal(await question.inputValue(), draftQuestion);
      const fourth = await action("ask", () =>
        send(draftQuestion, appended, () => click("Спросить")),
      );
      await replies.nth(3).waitFor();
      assert.deepEqual(await outgoing.allTextContents(), [
        first,
        follow,
        remote,
        draftQuestion,
      ]);
      assert.match(await replies.nth(3).innerText(), /П-21.*18:00/);
      assert.doesNotMatch(await replies.nth(3).innerText(), /П-22/);
      await snapshot("remote-follow-up");

      const format = await ask("А в каком формате?", fourth);
      await replies.nth(4).waitFor();
      assert.match(format.text, /один PDF.*\[1\]/);
      assert.equal(await turns.nth(4).locator(".reference-number").count(), 0);
      assert.equal(await turns.nth(4).locator(".citation").count(), 1);
      await openEvidence(turns.nth(4).locator(".citation"), format.sources[0]);
      await click("Назад");
      const overview = await ask("Краткий обзор", format);
      await replies.nth(5).waitFor();
      const anchors = turns.nth(5).locator(".reference-number");
      assert.ok(overview.sources.length >= 2);
      assert.deepEqual(
        await anchors.allTextContents(),
        overview.sources.map((_, i) => "[" + (i + 1) + "]"),
      );
      await snapshot("chat-inline");
      await openEvidence(anchors.nth(1), overview.sources[1]);
      await click("Назад");
      await replies.nth(5).waitFor();
      await resizeChat(320, 330);
      const longQuestion =
        "Подскажи, пожалуйста, когда заканчивается срок сдачи отчёта по практике для П-21? Я видел несколько разных объявлений кафедры и теперь не понимаю, какое из них актуально. Проверь последние уточнения в переписке и укажи точное время, чтобы я успел отправить документы до закрытия приёма.";
      const longAnswer = await ask(longQuestion, overview);
      await replies.nth(6).waitFor();
      assert.match(await replies.nth(6).innerText(), /П-21.*23 декабря/);
      await checkShortChat(
        page,
        () =>
          openEvidence(
            turns.nth(6).locator(".citation"),
            longAnswer.sources[0],
          ),
        () => click("Назад"),
        snapshot,
      );
      // Reading just above the bottom must survive the pending-to-answer swap.
      const log = page.getByRole("log");
      const nextQuestion = "А срок у П-22?";
      await question.fill(nextQuestion);
      const deliver = await holdReply();
      let reading;
      await action("ask", async () => {
        try {
          await send(nextQuestion, longAnswer, () => click("Спросить"));
          await log
            .getByRole("status")
            .filter({ hasText: "Готовлю ответ" })
            .waitFor();
          reading = await log.evaluate(async (el) => {
            el.scrollTop = el.scrollHeight - el.clientHeight - 55;
            await new Promise((resolve) =>
              requestAnimationFrame(() => requestAnimationFrame(resolve)),
            );
            return el.scrollTop;
          });
          assert.ok(reading > 0);
          await snapshot("reading-pending");
        } finally {
          deliver();
        }
      });
      await replies.nth(7).waitFor();
      assert.match(await replies.nth(7).innerText(), /П-22.*20 декабря/);
      await snapshot("reading-complete");
      const position = await log.evaluate((el) => el.scrollTop);
      assert.ok(
        Math.abs(position - reading) <= 1,
        JSON.stringify({ reading, position }),
      );
      await resizeChat(320, 660);
      const beforeClear = await poll();
      clearedDetail = origin + "/api/conversations/" + conversation_id;
      await peer.post("conversations/clear", { data: {} });
      assert.deepEqual(await (await peer.get("conversations")).json(), []);
      const afterClear = await poll();
      assert.notEqual(afterClear, beforeClear);
      assert.notEqual(afterClear, changed);
      assert.notEqual(afterClear, emptyBefore);
      assert.notEqual(afterClear, saved.conversations_version);
      await outgoing.first().waitFor({ state: "detached" });
      await page
        .getByRole("alert")
        .filter({ hasText: /Диалог удалён/ })
        .waitFor();
      await question.waitFor();
      assert.equal(await replies.count(), 0);
      assert.equal(await outgoing.count(), 0);
      await snapshot("remote-clear");
      assert.deepEqual(
        await action("conversations", () => click("История")),
        [],
      );
      await text("Нет доступных диалогов").waitFor();
      await click("К диалогу");
      assert.equal(await poll(), afterClear);
      assert.equal(await outgoing.count(), 0);
      assert.equal(await replies.count(), 0);
      clearedDetail = undefined;
      // The list looks identical on both reads, but a deletion must still be observable.
      const transient = await (
        await peer.post("ask", {
          data: {
            question: remote,
            conversation_id: null,
            request_id: randomUUID(),
            source_ids: ids,
            selection_versions: versions(ids),
          },
        })
      ).json();
      assert.ok(transient.conversation_id);
      await peer.post(
        "conversations/" + transient.conversation_id + "/delete",
        { data: {} },
      );
      assert.deepEqual(await (await peer.get("conversations")).json(), []);
      const marker = await poll();
      assert.notEqual(marker, afterClear);
      const refreshed = await action("state", () => page.reload());
      assert.equal(refreshed.conversations_version, marker);
      await click("Спросить");
      await text("Что найти в чатах?").waitFor();
      assert.equal(await outgoing.count(), 0);
      assert.equal(await replies.count(), 0);
    } finally {
      await peer.dispose();
    }
    await click("Назад");
    await text("Настроить дайджест").tap();
    await click("ВШЭ");
    assert.ok(await checkbox(practice).isChecked());
    assert.ok(await checkbox(office).isChecked());
    await page
      .getByText(/Выпуск в Mini App.*Без отправки в Telegram/)
      .waitFor();
    await snapshot("schedule");
    const digest = await action(
      "digests",
      () => click("Сохранить"),
      checkScope(ids),
    );
    assert.deepEqual([...digest.source_ids].sort(), ids);
    await text(digest.title).tap();
    const title = "Практика".repeat(9);
    await choose(office);
    await field("Название").fill(title);
    await field("Время").fill("11:30");
    await page.emulateMedia({ colorScheme: "light" });
    await response("state");
    assert.equal(await background(), light);
    assert.equal(await field("Название").inputValue(), title);
    const preview = await action(
      "preview",
      () => click("Предпросмотр"),
      checkScope(["practice"]),
    );
    assert.ok(
      preview.sources.length &&
        preview.sources.every((m) => m.source_id === "practice"),
    );
    await bubble.waitFor();
    await snapshot("preview");
    const reader = page.getByRole("region", { name: "Предпросмотр дайджеста" });
    const inline = reader.locator(".reference-number");
    assert.deepEqual(
      // Keep each marker attached to its paragraph even when the UI uses NBSP.
      (await reader.locator(".digest > div").allTextContents()).map((line) =>
        line.replaceAll("\u00a0", " "),
      ),
      preview.text.split("\n\n").slice(1),
    );
    const markers = preview.sources.map((_, i) => "[" + (i + 1) + "]");
    assert.ok(markers.length >= 2);
    assert.deepEqual(await inline.allTextContents(), markers);
    assert.deepEqual(
      await reader.locator(".citation .byline b").allTextContents(),
      markers,
    );
    await openEvidence(inline.nth(1), preview.sources[1]);
    await snapshot("preview-evidence");
    await click("Назад");
    await reader.waitFor();
    assert.equal(await field("Название").inputValue(), title);
    await openEvidence(
      reader.locator(".citation").filter({ hasText: "[1]" }),
      preview.sources[0],
    );
    await click("Назад");
    await reader.waitFor();
    const edited = await action(
      "digests/" + digest.id,
      () => click("Сохранить"),
      checkScope(["practice"]),
    );
    assert.deepEqual(edited.source_ids, ["practice"]);
    assert.equal(edited.time, "11:30");
    assert.equal(edited.title, title);
    await text(title).waitFor();
    await snapshot("long-title");
    await page.setViewportSize({ width: 390, height: 844 });
    await click("Источники");
    await text(practice).tap();
    await action("sources/practice/pause", () =>
      confirm("Приостановить", /Остановить загрузку/),
    );
    await text("На паузе").waitFor();
    await action("sources/practice/resume", () => text("Возобновить").tap());
    await text("Готово").waitFor({ timeout: 20000 });
    await click("Назад");
    await click("Настройки");
    const sourceLink = page.getByRole("link", { name: "Исходный код" });
    await sourceLink.waitFor();
    assert.equal(
      await sourceLink.getAttribute("href"),
      "https://github.com/StixHub/sova",
    );
    await page.getByText("О Сове и лицензии", { exact: true }).click();
    assert.equal(
      await page.getByRole("link", { name: "GNU AGPLv3" }).getAttribute("href"),
      "https://www.gnu.org/licenses/agpl-3.0.txt",
    );
    await page.getByRole("button", { name: /^Доступ MCP/ }).tap();
    await field("Клиент").fill("Hermes");
    await choose("Сроки и отчёты");
    const grant = await action("grants", () =>
      confirm("Выдать доступ", /Разрешить клиенту/),
    );
    assert.deepEqual(grant.scopes, [
      { source_id: "practice", topic_ids: ["reports"] },
    ]);
    await page.getByRole("button", { name: /^Доступ MCP/ }).tap();
    await text("Hermes").waitFor();
    await snapshot("grant");
    await action("grants/" + grant.id + "/revoke", () =>
      confirm("Отозвать доступ", /Отозвать доступ клиента Hermes/),
    );
    await click("Источники");
    await text(practice).tap();
    await confirm("Удалить источник", /Удалить источник/, false);
    const pending = await (await response("state")).json();
    assert.equal(pending.sources.length, 2);
    await action("sources/practice/delete", () =>
      confirm("Удалить источник", /Удалить источник/),
    );
    await text(office).waitFor();
    const final = await action("state", () => page.reload());
    assert.deepEqual(
      final.sources.map((s) => s.id),
      ["office"],
    );
    assert.deepEqual(final.grants, []);
    const primary = (state) => state.folders.find((f) => f.id === folder.id);
    assert.notEqual(primary(final).version, primary(pending).version);
    assert.deepEqual(primary(final).source_ids, ["office"]);
    assert.deepEqual(final.folders.find((f) => f.title === subset).source_ids, [
      "office",
    ]);
    assert.equal(loginCount, 1);
    await text(office).waitFor();
    await snapshot("removed");
    await page
      .getByRole("navigation")
      .getByRole("button", { name: "Поиск" })
      .tap();
    await field("Запрос").fill("П-21");
    const [search] = await Promise.all([
      page.waitForResponse((r) => new URL(r.url()).pathname === "/api/search"),
      field("Запрос").press("Enter"),
    ]);
    assert.deepEqual(await search.json(), []);
    await text("Ничего не найдено").waitFor();
    await snapshot("search-after-removal");
    await page.goto(origin + "/?view=history");
    await text("Выпуски").waitFor();
    await text("Выпусков пока нет").waitFor();
    assert.equal(loginCount, 1);
    await snapshot("history");
    await checkMarkdown(page.context(), origin, other.sources[0], shots);
  } catch (e) {
    console.error(errors);
    await page.screenshot({ path: join(shots, "failure.png"), fullPage: true });
    throw e;
  }
  assert.deepEqual(layoutFailures, [], "Layout checks");
} finally {
  await browser.close();
}
