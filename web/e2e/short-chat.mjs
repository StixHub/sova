import assert from "node:assert/strict";

// Keep coordinates inside the Mini App, including when it runs in an iframe.
export async function waitForChat(app, width, height) {
  await app.waitForFunction(
    ([w, h]) => {
      const root = document.querySelector(".thread");
      if (!root) return false;
      const rect = root.closest("main").getBoundingClientRect();
      const toolbar = root
        .querySelector(".thread-toolbar")
        .getBoundingClientRect();
      const compact = toolbar.height <= 60;
      return (
        Math.abs(rect.width - w) <= 1 &&
        Math.abs(rect.height - h) <= 1 &&
        compact === h < 550
      );
    },
    [width, height],
  );
}

// No click, scroll or locator screenshot before measuring the new answer.
export async function checkShortChat(app, open, back, shot) {
  const log = app.getByRole("log");
  const measure = () =>
    log.evaluate(async (el) => {
      // Let navigation effects and finite entrance animations finish first.
      await Promise.all(
        el
          .closest("section")
          .getAnimations()
          .filter((a) => Number.isFinite(a.effect?.getComputedTiming().endTime))
          .map((a) => a.finished.catch(() => {})),
      );
      await new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      );
      const turn = el.querySelector("article:last-child");
      const rect = (selector) =>
        turn.querySelector(selector).getBoundingClientRect();
      const { top, bottom } = el.getBoundingClientRect();
      const bubble = turn.querySelector(".bubble");
      const b = bubble.getBoundingClientRect();
      const hit = document.elementFromPoint(b.left + b.width / 2, b.top + 16);
      return {
        top,
        bottom,
        scroll: el.scrollTop,
        questionHeight: rect(".outgoing").height,
        reply: b.top,
        visible: bubble.contains(hit),
        link: rect(".citation").bottom,
      };
    });
  const sent = await measure();
  await shot("long-sent");
  await log.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  const before = await measure();
  await shot("long-scrolled");
  await open();
  await back();
  await log.waitFor();
  const after = await measure();
  await shot("long-back");
  const detail = JSON.stringify({ sent, before, after });
  console.log("Short chat", detail);
  assert.ok(sent.questionHeight > sent.bottom - sent.top, detail);
  assert.ok(
    sent.visible &&
      sent.reply >= sent.top - 1 &&
      sent.reply + 24 <= sent.bottom,
    detail,
  );
  assert.ok(
    before.visible &&
      after.visible &&
      before.top <= 60 &&
      before.link <= before.bottom + 1,
    detail,
  );
  for (const key of ["top", "bottom", "scroll", "reply", "link"])
    assert.ok(Math.abs(before[key] - after[key]) <= 1, detail);
}
