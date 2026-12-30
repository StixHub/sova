import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
import { chromium, webkit } from "playwright";

const [mode, origin, portal] = process.argv.slice(2);
const link = readFileSync(0, "utf8");
const wk = process.env.NIT_E2E_BROWSER === "webkit";
const browser = wk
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
      ...(process.env.SOVA_TEST_BUNDLED_CHROMIUM === "1"
        ? {}
        : { channel: "chrome" }),
      args: ["--no-proxy-server"],
    });
try {
  const path = await mkdtemp(join(tmpdir(), "sova-wizard-"));
  console.log(mode, wk ? "WebKit" : "Chrome", path);
  const enable = mode === "enable" || mode === "model";
  const withBot = mode === "enable" || mode === "bot";
  const containers = process.env.SOVA_INSTALL_TEST === "1";
  const localModel =
    containers && mode === "model" && process.env.SOVA_TEST_MODEL;
  const modelName = localModel || "demo-model";
  const c = await browser.newContext({
    locale: "ru-RU",
    timezoneId: "Europe/Moscow",
    viewport: enable
      ? { width: 390, height: 844 }
      : { width: 320, height: 660 },
    colorScheme: enable ? "light" : "dark",
  });
  const errors = [];
  await c.route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (![origin, portal].includes(url.origin) && url.href !== link) {
      errors.push(url.origin);
      return route.abort();
    }
    return route.continue();
  });
  const page = await c.newPage();
  page.setDefaultTimeout(localModel ? 55000 : containers ? 24000 : 7500);
  page.on("pageerror", (error) => errors.push(error.message));
  const take = async (name) => {
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
      name,
    );
    await page.screenshot({
      path: join(path, name + ".png"),
      fullPage: true,
      animations: "disabled",
    });
  };
  let firstEntry = true;
  async function openInvitation() {
    // The volume-based launcher copies a fresh file for each new entry.
    const setup = process.env.SOVA_TEST_SETUP_CONTAINER;
    if (!firstEntry && setup) {
      assert.match(setup, /^[a-f0-9]{64}$/);
      execFileSync("docker", [
        "cp",
        setup + ":/launch/Sova.html",
        fileURLToPath(link),
      ]);
    }
    firstEntry = false;
    await page.goto(link);
  }
  const button = (name) => page.getByRole("button", { name, exact: true });
  const stepsAt = async (label) => {
    const rects = await page.evaluate(() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect();
      const steps = box("#setup-steps");
      const form = box(".card");
      return {
        label: document.querySelector("#setup-steps [aria-current=step]")
          ?.textContent,
        top: steps.top,
        gap: steps.top - box("header").bottom,
        inset: box("#setup-steps span").top - steps.top,
        above: form.top - steps.bottom,
        below: box("footer").top - form.bottom,
      };
    });
    const details = JSON.stringify(rects);
    assert.equal(rects.label, label, details);
    assert.ok(rects.gap >= 0 && rects.gap + rects.inset <= 18, details);
    assert.ok(
      rects.above >= 16 && Math.abs(rects.above - rects.below) <= 3,
      details,
    );
    return rects.top;
  };
  const recovery = !containers && mode === "skip";
  if (recovery)
    await page.route("**/private/setup", (route) => route.abort(), {
      times: 1,
    });
  await openInvitation();
  if (recovery) {
    await page.click("#again");
    await page
      .locator("#app-id, #again")
      .filter({ visible: true })
      .first()
      .waitFor();
    assert.ok(await page.isVisible("#app-id"), "retry must reload setup");
  }
  await page.locator("#app-id").waitFor();
  const sourceLink = page.getByRole("link", { name: "Исходный код" });
  assert.ok(await sourceLink.isVisible());
  const sourceUrl = await sourceLink.getAttribute("href");
  assert.match(sourceUrl, /^https:\/\//);
  assert.equal(await sourceLink.getAttribute("rel"), "noopener noreferrer");
  const top = await stepsAt("Telegram");
  await take("app");
  const viewport = page.viewportSize();
  await page.setViewportSize({ width: 1440, height: 900 });
  await stepsAt("Telegram");
  await take("app-desktop");
  await page.setViewportSize(viewport);
  await page.fill("#app-id", "0");
  await page.fill("#app-hash", "x");
  await page.click("#save-app");
  await page.locator("#setup-error").waitFor();
  if (recovery) {
    assert.equal(await page.getAttribute("#app-id", "aria-invalid"), "true");
    assert.ok(
      await page.isVisible(
        '#application a[href="https://my.telegram.org/apps"]',
      ),
    );
    await page.fill("#app-id", "12345");
    await page.fill("#app-hash", "a".repeat(33));
    await page.click("#save-app");
    assert.equal(await page.getAttribute("#app-hash", "aria-invalid"), "true");
    await page.fill("#app-hash", "a".repeat(32));
    await page.route(
      "**/private/poll",
      (route) => route.fulfill({ json: { status: "failed" } }),
      { times: 1 },
    );
    await page.click("#save-app");
    await page.locator("#fix-app").waitFor();
    assert.match(await page.innerText("#lead"), /API ID/);
    await page.click("#fix-app");
    assert.equal(await page.inputValue("#app-hash"), "");
    // Hold the response after the server has already opened a login pipe.
    let release, opened;
    const pending = new Promise((resolve) => (release = resolve));
    const started = new Promise((resolve) => (opened = resolve));
    await page.route(
      "**/private/begin",
      async (route) => {
        const response = await route.fetch();
        opened();
        await pending;
        await route.fulfill({ response });
      },
      { times: 1 },
    );
    await page.click("#use-app");
    await started;
    await page.click("#cancel");
    await page.click("#start");
    release();
    await page.locator("#qr").waitFor();
    await page.click("#cancel");
    await page.click("#change-app");
  }
  await page.fill("#app-id", "12345");
  await page.fill("#app-hash", "f".repeat(32));
  await page.click("#save-app");
  await page.locator("#qr").waitFor();
  await page.getByText("Алексей · @sample").waitFor();
  assert.equal(await stepsAt("Telegram"), top);
  await take("profile");
  if (recovery) {
    await page.route(
      "**/private/accept",
      (route) => route.fulfill({ status: 409, json: { status: "denied" } }),
      { times: 1 },
    );
    await page.click("#accept-profile");
    await page.locator("#again").waitFor();
    assert.match(await page.innerText("#lead"), /истекло/);
    await page.click("#again");
    await page.locator("#accept-profile").waitFor();
  }
  await page.click("#accept-profile");
  await page.locator("#model").waitFor();
  assert.equal(await page.inputValue("#background"), "off");
  for (const id of ["#questions", "#digests"]) {
    assert.equal(await page.isVisible(id), true);
    assert.equal(await page.isChecked(id), false);
  }
  assert.match(await page.innerText("#sharing"), /ИИ выключен/);
  assert.match(await page.innerText("#save-model"), /сохранить/);
  assert.equal(await stepsAt("Модель"), top);
  await take("model");
  if (recovery) {
    await page.click("#openai");
    await page.fill("#model-name", modelName);
    await page.click("#save-model");
    await page.locator("#setup-error").waitFor();
    assert.equal(
      await page.evaluate(() => document.activeElement.id),
      "model-key",
    );
    await page.click("#local");
    await page.fill("#daily", "5");
    await page.click("#model-options summary");
    await page.selectOption("#background", "new");
    await page.click("#model-options summary");
    await page.click("#save-model");
    await page.locator("#background-daily").waitFor();
    assert.equal(
      await page.evaluate(() => document.activeElement.id),
      "background-daily",
    );
    await page.click("#model-options summary");
    await page.evaluate(() => window.scrollTo(0, 0));
  }
  await page.setViewportSize({ width: 320, height: 410 });
  await page.click("#model-options summary");
  await page.locator("#save-model").scrollIntoViewIfNeeded();
  await page.waitForFunction(() => window.scrollY > 100);
  await page.waitForFunction(
    () =>
      document.querySelector("#setup-steps").getBoundingClientRect().top === 0,
  );
  assert.ok(
    await page.evaluate(() => {
      const button = document
        .querySelector("#save-model")
        .getBoundingClientRect();
      return (
        button.top >
          document.querySelector("#setup-steps").getBoundingClientRect()
            .bottom && button.bottom <= innerHeight
      );
    }),
  );
  await page.click("#model-options summary");
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.setViewportSize(viewport);
  if (enable) {
    if (localModel) {
      await page.click("#local");
      await page.fill(
        "#api-url",
        "http://host.docker.internal:" + process.env.SOVA_TEST_PORT + "/v1",
      );
    } else {
      await page.fill("#api-url", "https://provider.invalid/v1");
      await page.fill("#model-key", "fake-model-key");
    }
    await page.fill("#model-name", modelName);
    assert.equal(await page.isChecked("#questions"), false);
    assert.equal(await page.isChecked("#digests"), false);
    await page.check("#questions");
    assert.equal(await page.isChecked("#digests"), false);
    assert.match(await page.innerText("#sharing"), /фрагменты/);
    await page.check("#digests");
    if (containers) {
      await page.click("#model-options summary");
      assert.equal(await page.isVisible("#review-volume"), false);
      await page.selectOption("#background", "all");
      assert.equal(await page.isVisible("#review-volume"), true);
      if (!localModel) await page.selectOption("#effort", "low");
    }
    await page.click("#save-model");
  } else await button("Пропустить").click();
  await page.locator("#bot").waitFor();
  assert.equal(await stepsAt("Бот"), top);
  if (recovery) {
    await page.reload();
    await page.locator("#bot").waitFor();
    await page.fill("#bot-token", "bad");
    await page.click("#save-bot");
    await page.locator("#setup-error").waitFor();
    assert.match(await page.innerText("#setup-error"), /BotFather/);
    assert.equal(
      await page.evaluate(() => document.activeElement.id),
      "bot-token",
    );
  }
  await take("bot");
  if (withBot) {
    await page.fill("#bot-token", "7654321:" + "t".repeat(36));
    await page.click("#save-bot");
  } else await button("Пропустить").click();
  await page.locator("#summary").waitFor();
  assert.equal(await page.isVisible("#setup-steps"), false);
  await take("ready");
  if (withBot)
    assert.equal(await page.locator("#open-bot").textContent(), "@ExampleBot");
  else assert.equal(await page.locator("#open-bot").isVisible(), false);
  await page.click("#enter");
  await page.getByLabel("Поиск чатов").waitFor();
  assert.equal(page.url(), portal + "/connect");
  assert.equal(c.pages().length, 1);
  assert.equal(await page.evaluate(() => localStorage.length), 0);
  await take("catalog");
  await page.getByRole("checkbox").first().click();
  await button("Добавить 1").click();
  await button("Спросить").waitFor();
  await page.reload();
  await button("Спросить").waitFor();
  if (containers) {
    await page.getByText("Поиск готов", { exact: true }).waitFor();
    assert.equal(
      await page.locator(".overview-metric strong").innerText(),
      "1",
    );
    if (enable) {
      await page
        .getByText(/Разбор завершён/)
        .first()
        .waitFor();
      await button("Спросить").click();
      await page
        .getByLabel("Вопрос", { exact: true })
        .fill("Что сдаём по практике?");
      const started = Date.now();
      const result = page.waitForResponse(portal + "/api/ask");
      await button("Спросить").click();
      const response = await result;
      assert.equal(response.status(), 200);
      const events = (await response.text())
        .trim()
        .split("\n")
        .map((line) => JSON.parse(line));
      if (localModel)
        console.log({
          elapsed_ms: Date.now() - started,
          drafts: events.filter((item) => item.type === "draft").length,
          status: events.at(-1)?.type,
          text: events.at(-1)?.answer?.text,
        });
      assert.ok(
        events.some((e) => e.type === "draft"),
        "missing stream draft",
      );
      assert.equal(events.at(-1).answer.sources[0].id, "7");
      assert.equal(events.at(-1).answer.engine, modelName);
      assert.equal(await page.getByText(modelName).count(), 0);
      await page
        .locator(localModel ? ".bubble" : ".bubble strong")
        .filter({ hasText: localModel ? /отч[её]т/i : "Завтра" })
        .waitFor();
      await take("answer");
      await button("Назад").click();
      await button("Спросить").waitFor();
    }
  }
  await take("overview");
  if (containers && mode === "model") {
    // The local scheduler must finish the release even with no open app and
    // no bot. Read only the receipt status in this throwaway synthetic DB.
    const { writeFile } = await import("node:fs/promises");
    const { setTimeout: delay } = await import("node:timers/promises");
    await page.getByText("Настроить дайджест", { exact: true }).click();
    await page.locator(".digest-sources").getByRole("checkbox").first().click();
    await page.getByText("Только в Сове", { exact: true }).waitFor();
    for (const day of await page.locator(".vk-week button").all())
      if ((await day.getAttribute("aria-pressed")) === "false")
        await day.click();
    const zone = await page.getByLabel("Часовой пояс").inputValue();
    const when = new Intl.DateTimeFormat("ru-RU", {
      timeZone: zone,
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(Date.now() + 6000);
    await page.locator('input[type="time"]').fill(when);
    const saved = page.waitForResponse(portal + "/api/digests");
    await button("Сохранить").click();
    const answer = await saved;
    assert.ok(answer.ok());
    assert.equal(answer.request().postDataJSON().delivery, "local");
    await page.goto("about:blank");
    const ack = process.env.SOVA_TEST_SIGNAL;
    await writeFile(ack + ".closed", "");
    for (let i = 0; i < 200 && !existsSync(ack + ".ready"); i++)
      await delay(250);
    assert.ok(
      existsSync(ack + ".ready"),
      "No offline release observed before reopening",
    );
    await openInvitation();
    await button("Выпуски").click();
    await page.locator("summary").filter({ hasText: "В Сове" }).click();
    // The source card also contains "отчёт" and can mount before Markdown.
    // Check the release itself and actually follow the cited message.
    const body = page.locator("details[open] .digest .answer-text");
    await body
      .filter({ hasText: localModel ? /отч[её]т/i : /сдаём отчёт/ })
      .waitFor();
    const citation = body
      .locator(".reference-number, .reference-phrase")
      .first();
    await citation.waitFor();
    await take("release");
    await citation.click();
    await page.getByText("Сообщение № 7", { exact: true }).waitFor();
    assert.equal(
      await page.locator(".evidence-focus .evidence-body").innerText(),
      "Завтра сдаём отчёт по практике.",
    );
    await button("Назад").click();
    await body.waitFor();
    await button("Назад").click();
  }
  await button("Открыть настройки").click();
  await page.getByText("Модель и бот", { exact: true }).waitFor();
  await take("settings");
  await page.getByText("Модель и бот", { exact: true }).click();
  await page.locator("#change-model").waitFor();
  await page.click("#change-model");
  await page.locator("#model").waitFor();
  assert.equal(await page.isChecked("#questions"), enable);
  assert.equal(await page.isChecked("#digests"), enable);
  assert.equal(
    await page.inputValue("#background"),
    enable && containers ? "all" : "off",
  );
  if (enable) {
    assert.equal(await page.inputValue("#model-key"), "");
    assert.equal(await page.inputValue("#model-name"), modelName);
  }
  await page.click("#cancel-model");
  await page.click("#enter");
  await button("Спросить").waitFor();
  await openInvitation();
  await button("Спросить").waitFor();
  assert.equal(page.url(), portal + "/connect");
  await button("Открыть настройки").click();
  await sourceLink.waitFor();
  assert.equal(await sourceLink.getAttribute("href"), sourceUrl);
  assert.ok(await page.getByRole("link", { name: "GNU AGPLv3" }).isVisible());
  await page.getByText("Выйти из браузера", { exact: true }).click();
  await page
    .getByText("Откройте Сову на этом устройстве", { exact: true })
    .waitFor();
  assert.match(await page.innerText("#lead"), /командой open.*Sova\.html/);
  assert.equal(
    await page.evaluate(() => sessionStorage.getItem("sova-device")),
    null,
  );
  await page.goto(portal + "/connect");
  await page.getByText("Вход в Сову", { exact: true }).waitFor();
  await openInvitation();
  await button("Спросить").waitFor();
  await button("Открыть настройки").click();
  await page.getByText("Приватность", { exact: true }).click();
  page.once("dialog", async (dialog) => {
    assert.match(dialog.message(), /ключи/i);
    await dialog.accept();
  });
  await button("Очистить архив Совы").click();
  await page.getByText("Архив Совы очищен", { exact: true }).waitFor();
  await take("cleared");
  assert.equal(
    await page.evaluate(() => sessionStorage.getItem("sova-home")),
    null,
  );
  await page.goto(portal + "/connect");
  await page.getByText("Вход в Сову", { exact: true }).waitFor();
  assert.deepEqual(errors, []);
  console.log(mode, "passed");
} finally {
  await browser.close();
}
