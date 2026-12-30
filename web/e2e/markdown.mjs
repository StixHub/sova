import { strict as assert } from "node:assert";
import { join } from "node:path";

// A deterministic rich reply in a fresh tab. Keep the demo conversation and
// permissions from the main journey intact, including a real context target.
export async function checkMarkdown(context, origin, source, shots) {
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const prompt = "Когда сдать отчёт и как его оформить?";
  const text = [
    "**Отчёт ждут до 23 декабря.** Пришли его в PDF. Кафедра обновила [инструкцию по оформлению итогового отчёта][1].",
    "| Этап | Срок |\n| --- | --- |\n| Проверка | 20 декабря |\n| Сдача | **23 декабря** |",
    "Перед отправкой",
    "- Проверь подпись.\n- Назови файл по образцу.",
    "```python\nfilename = f'Отчёт_{group[1]}_{surname}.pdf'\n```",
  ].join("\n\n");
  const answer = {
    created_at: new Date().toISOString(),
    mode: "archive",
    engine: "test-only-internal-name",
    partial: false,
    text,
    sources: [source],
  };
  const id = "deadbeefdeadbeefdeadbeefdeadbeef";
  try {
    await page.route(origin + "/api/ask", (route) =>
      route.fulfill({
        json: {
          ...answer,
          conversation_id: id,
          turn_id: "cafebabecafebabecafebabecafebabe",
        },
      }),
    );
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto(origin + "/");
    await button("Спросить").tap();
    await page.getByLabel("Вопрос", { exact: true }).fill(prompt);
    await button("Спросить").tap();
    const reply = page.locator("article .answer-text");
    await reply.locator("pre code").waitFor();
    assert.equal(await reply.locator("table tr").count(), 3);
    assert.equal(await reply.locator("strong").count(), 2);
    assert.equal(await reply.locator("li").count(), 2);
    assert.equal(
      await reply.locator("code a, code .reference-number").count(),
      0,
    );
    assert.equal(await page.getByText("test-only-internal-name").count(), 0);
    for (const [width, height, colorScheme] of [
      [390, 844, "light"],
      [320, 660, "dark"],
    ]) {
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme });
      await page.getByRole("log").evaluate((el) => {
        el.scrollTop = 0;
      });
      await page.waitForFunction((w) => innerWidth === w, width);
      const measurements = await reply.evaluate((el) => {
        const bubble = el.closest(".bubble"),
          link = el.querySelector(".reference-phrase"),
          code = el.querySelector("pre");
        return {
          gaps: Array.from(el.children)
            .slice(1)
            .map((node) =>
              Math.round(
                node.getBoundingClientRect().top -
                  node.previousElementSibling.getBoundingClientRect().bottom,
              ),
            ),
          width: innerWidth,
          document: document.documentElement.scrollWidth,
          bubble: bubble.clientWidth,
          occupied: bubble.scrollWidth,
          lines: link.getClientRects().length,
          overflow: getComputedStyle(code).overflowX,
          code: code.scrollWidth > code.clientWidth,
          linkHeight: link.getClientRects()[0].height,
          lineHeight: parseFloat(
            getComputedStyle(link.parentElement).lineHeight,
          ),
        };
      });
      const note = JSON.stringify(measurements);
      assert.ok(
        measurements.document <= width + 1 &&
          measurements.occupied <= measurements.bubble + 1,
        note,
      );
      assert.ok(
        measurements.lines >= 2 &&
          measurements.linkHeight <= measurements.lineHeight + 1,
        note,
      );
      assert.ok(
        measurements.gaps.every((gap) => gap >= 5),
        note,
      );
      assert.ok(measurements.code && measurements.overflow === "auto", note);
      await page.screenshot({
        path: join(shots, "markdown-" + width + ".png"),
      });
    }
    await reply.locator(".reference-phrase").tap();
    await page.locator(".evidence-focus").first().waitFor();
    await button("Назад").first().tap();
    await reply.locator("pre code").waitFor();
    assert.equal(await page.locator(".outgoing").textContent(), prompt);
    console.log("OK rich-answer");
  } finally {
    await page.close();
  }
  // A slow first download must not leave the reader at the first turn
  // once the tables and code in a saved conversation have been laid out.
  const history = await context.newPage();
  history.setDefaultTimeout(7500);
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  try {
    await history.setViewportSize({ width: 320, height: 410 });
    await history.route("**/assets/AnswerMarkdown-*.js", async (route) => {
      await gate;
      await route.continue();
    });
    await history.route(origin + "/api/conversations/" + id, (route) =>
      route.fulfill({
        json: {
          id,
          source_ids: [source.source_id],
          title: prompt,
          updated_at: answer.created_at,
          turn_count: 3,
          turns: [1, 2, 3].map((n) => ({
            id: String(n).padStart(32, "0"),
            question: prompt + " " + n,
            answer,
            created_at: answer.created_at,
          })),
        },
      }),
    );
    await history.addInitScript(
      (id) => sessionStorage.setItem("vetka.activeConversation", id),
      id,
    );
    await history.goto(origin + "/", { waitUntil: "domcontentloaded" });
    await history.getByRole("button", { name: "Спросить", exact: true }).tap();
    const last = history.locator("article").last();
    await last.getByText(prompt + " 3", { exact: true }).waitFor();
    release();
    await last.locator("pre code").waitFor();
    const dims = await last.locator(".bubble").evaluate(async (el) => {
      // Wait for the browser to lay out the newly resolved chunks and
      // deliver resize callbacks. No scrolling or clicks before measuring.
      await new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      );
      const list = el.closest('[role="log"]').getBoundingClientRect();
      return {
        top: el.getBoundingClientRect().top,
        start: list.top,
        end: list.bottom,
      };
    });
    assert.ok(
      dims.top >= dims.start && dims.top < dims.end - 40,
      JSON.stringify(dims),
    );
    console.log("OK rich-history", JSON.stringify(dims));
  } finally {
    release();
    await history.close();
  }
}
