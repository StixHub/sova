import { afterEach, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { Digests, Schedule, History } from "./Digests";
import { Explore } from "./Explore";
import { Settings } from "./Settings";
import { Session } from "./ui";
import type { State, Digest } from "./api";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const digest: Digest = {
  id: "morning",
  title: "Занятия",
  source_ids: ["a"],
  enabled: true,
  time: "09:00",
  timezone: "Europe/Moscow",
  days: [1, 2, 3, 4, 5],
  delivery: "notice",
  prompt: "",
};
function mount(child: React.ReactNode, changes: Partial<State> = {}) {
  const go = vi.fn();
  const state = {
    now: "2026-12-20T11:00:00Z",
    connected: true,
    mode: "personal",
    grants: [],
    settings: { model_enabled: true, retention_days: 30, daily_budget_usd: 1 },
    sources: [
      {
        id: "a",
        title: "Группа",
        status: "ready",
        selection_version: "v1",
        model_allowed: true,
        delivery_allowed: false,
      },
    ],
    folders: [],
    digests: [],
    ...changes,
  } as State;
  const tree = () => (
    <Session.Provider
      value={{
        state,
        go,
        dirty: vi.fn(),
        save: vi.fn(),
        busy: false,
        run: (work) => void work(),
      }}
    >
      {child}
    </Session.Provider>
  );
  const view = render(tree());
  return {
    go,
    update(changes: Partial<State>) {
      Object.assign(state, changes);
      view.rerender(tree());
    },
  };
}
function show(child: React.ReactNode, changes: Partial<State> = {}) {
  return mount(child, changes).go;
}
it("opens the earliest eligible schedule once, in its own timezone", () => {
  const go = show(<Digests />, {
    digests: [
      {
        ...digest,
        id: "denied",
        title: "Новости",
        time: "08:00",
        delivery: "text",
      },
      digest,
    ],
  });
  const next = screen.getByRole("button", { name: /Ближайший выпуск/ });
  expect(next.querySelector("time")?.dateTime).toBe("2026-12-21T06:00:00.000Z");
  expect(next.textContent).toContain("09:00");
  expect(screen.getAllByText("Занятия")).toHaveLength(1);
  fireEvent.click(next);
  expect(go).toHaveBeenCalledWith("Расписание", { key: "morning" });
});
it("explains the bot button and why text delivery is unavailable", () => {
  show(<Schedule />);
  expect(screen.getByText(/уведомление с кнопкой/)).toBeTruthy();
  fireEvent.click(screen.getByRole("checkbox", { name: "Группа" }));
  expect(screen.getByText(/Разрешите доставку текста/)).toBeTruthy();
});
it("offers the privacy controls without placing a reset next to save", () => {
  const go = show(<Settings />, { mode: "demo" });
  fireEvent.click(screen.getByText("Приватность"));
  expect(go).toHaveBeenCalledWith("Приватность");
  expect(screen.queryByText("Сбросить демо")).toBeNull();
});
it("does not promise a release when the daily budget is zero", () => {
  show(<Digests />, {
    digests: [digest],
    settings: {
      model_name: "demo",
      model_enabled: true,
      semantic_enabled: false,
      daily_budget_usd: 0,
      retention_days: 90,
    },
  });
  expect(screen.queryByText(/Ближайший выпуск/)).toBeNull();
  expect(screen.getByText(/Дневной лимит равен нулю/)).toBeTruthy();
});
it("keeps the demo delivery boundary clear for allowed chats", () => {
  show(<Schedule />, { mode: "demo" });
  expect(
    screen
      .getByRole("checkbox", { name: "Группа" })
      .getAttribute("aria-describedby"),
  ).toBeTruthy();
  expect(screen.queryByText(/Только уведомления/)).toBeNull();
});

function release(text: string, id = "r") {
  return {
    id,
    digest_id: digest.id,
    title: digest.title,
    created_at: "2026-12-20T09:00:00Z",
    status: "pending",
    answer: { mode: "ai", partial: false, text, sources: [] },
  };
}
function reader(mode: State["mode"] = "personal") {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const source = {
    id: "a",
    status: "reviewing",
    indexed: 3,
    reviewed: 1,
  } as State["sources"][number];
  const initial = {
    ...release("Данные неполные."),
    status: mode === "demo" ? "demo" : "pending",
  };
  fetch.mockResolvedValueOnce(Response.json([initial]));
  const { update } = mount(<History />, {
    mode,
    sources: [source],
    digests: [digest],
    releases_version: "one",
  });
  return { fetch, update, source };
}
it("refreshes only relevant demo progress and keeps the open release mounted", async () => {
  const { fetch, update, source } = reader("demo");
  const row = (await screen.findByText("Данные неполные.")).closest("details")!;
  row.open = true;
  update({
    now: "2026-12-20T12:00:00Z",
    digests: [structuredClone(digest)],
    sources: [source, { ...source, id: "other", status: "ready" }],
  });
  expect(fetch).toHaveBeenCalledTimes(1);
  fetch.mockResolvedValueOnce(Response.json([release("Ещё одна запись")]));
  update({ sources: [{ ...source, reviewed: 2 }] });
  expect(fetch).toHaveBeenCalledTimes(2);
  await screen.findByText("Ещё одна запись");
  fetch.mockResolvedValueOnce(Response.json([release("Все данные")]));
  update({ sources: [{ ...source, reviewed: 2, status: "ready" }] });
  expect(row.isConnected).toBe(true);
  expect((await screen.findByText("Все данные")).closest("details")).toBe(row);
  expect(row.open).toBe(true);
  expect(screen.queryByText("Данные неполные.")).toBeNull();
});
it("refreshes creation, delivery, metadata and removal without polling history on clock ticks", async () => {
  const { fetch, update, source } = reader();
  const row = (await screen.findByText(/В очереди/)).closest("details")!;
  row.open = true;
  update({
    sources: [{ ...source, status: "ready" }],
    now: "2026-12-20T12:00:00Z",
    conversations_version: "new",
  });
  expect(fetch).toHaveBeenCalledTimes(1);
  fetch.mockResolvedValueOnce(
    Response.json([
      release("Свежий", "new"),
      { ...release("Первая сводка"), status: "sent" },
    ]),
  );
  update({ releases_version: "two" });
  expect(fetch).toHaveBeenCalledTimes(2);
  expect((await screen.findByText(/Отправлено/)).closest("details")).toBe(row);
  expect(row.open).toBe(true);
  expect(screen.getByText("Свежий")).toBeTruthy();
  fetch.mockResolvedValueOnce(
    Response.json([{ ...release("Первая сводка"), title: "Новое название" }]),
  );
  update({ digests: [{ ...digest, title: "Новое название" }] });
  await screen.findByText("Новое название");
  expect(screen.queryByText("Свежий")).toBeNull();
  fetch.mockResolvedValueOnce(Response.json([]));
  update({ digests: [] });
  expect(fetch).toHaveBeenCalledTimes(4);
  expect(screen.queryByText("Первая сводка")).toBeNull();
  await screen.findByText("Выпусков пока нет");
});
it("discards failed and superseded refreshes, then retries the current version", async () => {
  const { fetch, update } = reader();
  await screen.findByText("Данные неполные.");
  let resolve!: (value: Response) => void;
  fetch.mockReturnValueOnce(
    new Promise<Response>((done) => {
      resolve = done;
    }),
  );
  update({ releases_version: "two" });
  expect(fetch).toHaveBeenCalledTimes(2);
  fetch.mockResolvedValueOnce(
    Response.json({ detail: "Ошибка обновления" }, { status: 503 }),
  );
  update({ releases_version: "three" });
  const retry = await screen.findByRole("button", { name: /Повторить/ });
  expect(screen.queryByText("Данные неполные.")).toBeNull();
  fetch.mockResolvedValueOnce(Response.json([]));
  fireEvent.click(retry);
  await screen.findByText("Выпусков пока нет");
  await act(async () => resolve(Response.json([release("Удалённый выпуск")])));
  expect(screen.queryByText("Удалённый выпуск")).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(4);
});

function chat(id: string, version = "original") {
  return {
    id,
    title: "Чат " + id,
    selection_version: "selected",
    evidence_version: version,
    status: "ready",
    topic_ids: [] as string[],
    model_allowed: true,
  } as State["sources"][number];
}
const message = (source_id: string, text: string) => ({
  source_id,
  id: "42",
  source_title: "Чат " + source_id,
  text,
  sent_at: "2026-12-20T11:00:00Z",
  author: "Автор",
});
const click = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));
const change = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
it("removes only search hits from a changed chat without repeating the search", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json([]))
    .mockResolvedValueOnce(
      Response.json([
        message("a", "Первый результат"),
        message("b", "Другой результат"),
      ]),
    );
  vi.stubGlobal("fetch", fetch);
  const { update } = mount(<Explore ask={false} />, {
    sources: [chat("a"), chat("b")],
  });
  change("Запрос", "результат");
  click("Найти");
  await screen.findByText("Первый результат");
  update({ sources: [chat("a", "new"), chat("b")] });
  expect(screen.queryByText("Первый результат")).toBeNull();
  expect(screen.getByText("Другой результат")).toBeTruthy();
  expect(screen.getByDisplayValue("результат")).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(2);
});
it.each(["search", "preview"])(
  "pins %s evidence before the request and leaves the draft available for a manual retry",
  async (kind) => {
    const search = kind === "search";
    const fetch = vi.fn();
    if (search) fetch.mockResolvedValueOnce(Response.json([]));
    let finish!: (response: Response) => void;
    fetch.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
    );
    vi.stubGlobal("fetch", fetch);
    const { update } = mount(search ? <Explore ask={false} /> : <Schedule />, {
      sources: [chat("a"), chat("b")],
    });
    if (search) {
      click("Фильтры");
      change("Источник", "a");
      change("Запрос", "Практика");
    } else {
      fireEvent.click(screen.getByRole("checkbox", { name: "Чат a" }));
      change("Название", "Практика");
    }
    const action = search ? "Найти" : "Предпросмотр";
    const response = (text: string) =>
      Response.json(
        search ? [message("a", text)] : { mode: "ai", text, sources: [] },
      );
    click(action);
    update({ sources: [chat("a", "edited"), chat("b")] });
    await act(async () => finish(response("Старый текст")));
    expect(screen.queryByText("Старый текст")).toBeNull();
    expect(screen.getByDisplayValue("Практика")).toBeTruthy();
    if (search) expect(screen.getByDisplayValue("Чат a")).toBeTruthy();
    else
      expect(
        screen
          .getByRole("checkbox", { name: "Чат a" })
          .getAttribute("aria-checked"),
      ).toBe("true");
    fetch.mockResolvedValueOnce(response("Свежий текст"));
    click(action);
    await screen.findByText("Свежий текст");
    update({
      sources: [{ ...chat("a", "edited"), indexed: 99 }, chat("b", "changed")],
    });
    expect(screen.getByText("Свежий текст")).toBeTruthy();
    update({ sources: [chat("a", "removed"), chat("b", "changed")] });
    expect(screen.queryByText("Свежий текст")).toBeNull();
    expect(screen.getByRole("status").textContent).toMatch(/изменились/);
    expect(fetch).toHaveBeenCalledTimes(search ? 3 : 2);
  },
);
it.each(["search", "preview"])(
  "ignores an in-flight %s when its draft is edited",
  async (kind) => {
    const search = kind === "search";
    const fetch = vi.fn();
    if (search) fetch.mockResolvedValueOnce(Response.json([]));
    let finish!: (response: Response) => void;
    fetch.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        finish = resolve;
      }),
    );
    vi.stubGlobal("fetch", fetch);
    mount(search ? <Explore ask={false} /> : <Schedule />, {
      sources: [chat("a")],
    });
    if (!search)
      fireEvent.click(screen.getByRole("checkbox", { name: "Чат a" }));
    click(search ? "Найти" : "Предпросмотр");
    change(search ? "Запрос" : "Название", "Черновик");
    await act(async () =>
      finish(
        Response.json(
          search
            ? [message("a", "Прежний текст")]
            : { mode: "ai", text: "Прежний текст", sources: [] },
        ),
      ),
    );
    expect(screen.queryByText("Прежний текст")).toBeNull();
  },
);

const archive: Partial<State> = {
  study_archive: true,
  settings: {
    model_enabled: false,
    model_name: "",
    semantic_enabled: false,
    retention_days: 365,
    daily_budget_usd: 0,
  },
  sources: [
    {
      id: "a",
      title: "Группа",
      status: "ready",
      selection_version: "v1",
      archive: true,
      model_allowed: false,
      delivery_allowed: true,
      min_since: "2026-09-01",
      label: "",
      context: "",
      since: "2026-09-01",
      reviewed: 0,
      semantic_indexed: null,
      total: 20,
      paused_at: null,
      retention_since: null,
      last_sync: "2026-12-20T10:58:00Z",
      error: null,
      topic_ids: [],
      loaded: 20,
      indexed: 20,
      semantic_total: null,
      review_total: null,
    },
  ],
  digests: [{ ...digest, delivery: "text" }],
};
it("keeps local study schedules active with both model and budget off", () => {
  show(<Digests />, archive);
  expect(screen.getByText(/Ближайший выпуск/)).toBeTruthy();
  expect(screen.queryByText(/Анализ моделью выключен/)).toBeNull();
  expect(screen.queryByText(/Дневной лимит равен нулю/)).toBeNull();
});
it("offers an editable local scope without granting model permission", () => {
  show(<Schedule digestId="morning" />, archive);
  expect(screen.getByLabelText("Темы выпуска")).toBeTruthy();
  expect(screen.queryByText(/Анализ запрещён/)).toBeNull();
  expect(
    (screen.getByRole("button", { name: /Предпросмотр/ }) as HTMLButtonElement)
      .disabled,
  ).toBe(false);
});
it("explains local study processing and omits unavailable provider settings", () => {
  show(<Settings />, archive);
  expect(screen.getByText("Учебный архив")).toBeTruthy();
  expect(screen.queryByText("Лимит в день, $")).toBeNull();
  expect(screen.queryByText("Анализ моделью")).toBeNull();
  expect(screen.getByLabelText("Хранение, дней")).toBeTruthy();
});

it("reports the common sync time, never the latest isolated chat or a partial sync", async () => {
  const { Overview } = await import("./Sources");
  const source = archive.sources![0];
  const sources = [
    source,
    { ...source, id: "b", title: "Проект", last_sync: "2026-12-20T10:52:00Z" },
  ];
  const panel = mount(<Overview />, { ...archive, sources });
  const time = () => document.querySelector(".readiness time");
  expect(time()?.getAttribute("datetime")).toBe(sources[1].last_sync);
  expect(time()?.textContent).toContain("Сверка");
  panel.update({
    sources: [source, { ...sources[1], last_sync: null, status: "loading" }],
  });
  expect(time()).toBeNull();
  panel.update({ sources: [source, { ...sources[1], status: "paused" }] });
  expect(time()).toBeNull();
  panel.update({
    sources: [
      { ...source, last_sync: "2026-12-18T10:40:00Z", status: "stale" },
    ],
  });
  expect(time()?.textContent).toContain("18 дек");
});

it("opens a real study summary for the upcoming schedule without changing it", async () => {
  const { Overview } = await import("./Sources");
  const open = show(<Overview />, archive);
  fireEvent.click(screen.getByRole("button", { name: "Сводка" }));
  expect(open).toHaveBeenCalledWith(
    "Сводка",
    expect.objectContaining({ key: "morning" }),
  );
  expect(screen.queryByRole("button", { name: "Добавить" })).toBeNull();
});

it("offers the same shortcut before the first scheduled delivery", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json([])),
  );
  const go = show(<History />, archive);
  await screen.findByText("Выпусков пока нет");
  expect(screen.getByText(/Ближайший выпуск/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Посмотреть сводку" }));
  expect(go).toHaveBeenCalledWith(
    "Сводка",
    expect.objectContaining({ key: "morning" }),
  );
});

it("keeps the normal selection flow when the archive has no eligible schedule", async () => {
  const { Overview } = await import("./Sources");
  show(<Overview />, { ...archive, digests: [] });
  expect(screen.getByRole("button", { name: "Добавить" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Сводка" })).toBeNull();
});

it("requests a current archive preview once and hides it on schedule or evidence changes", async () => {
  const { StudyBrief } = await import("./Digests");
  const fetcher = vi.fn(async (_url: string, _init: RequestInit) =>
    Response.json({
      mode: "archive",
      text: "Список событий на неделю",
      sources: [],
      partial: false,
    }),
  );
  vi.stubGlobal("fetch", fetcher);
  const panel = mount(<StudyBrief digestId="morning" />, archive);
  await screen.findByText(/Список событий/);
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(["/api/preview"]);
  const body = JSON.parse(String(fetcher.mock.calls[0][1].body));
  expect(body.selection_versions).toEqual({ a: "v1" });
  expect(body.id).toBeUndefined();
  panel.update({ now: "2026-12-20T11:01:00Z" });
  expect(screen.getByText(/Список событий/)).toBeTruthy();
  panel.update({
    sources: [{ ...archive.sources![0], evidence_version: "next" }],
  });
  expect(screen.queryByText(/Список событий/)).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Обновить сводку" }));
  await screen.findByText(/Список событий/);
  expect(fetcher).toHaveBeenCalledTimes(2);
  panel.update({ digests: [{ ...digest, prompt: "финансы" }] });
  expect(screen.queryByText(/Список событий/)).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it("discards late summaries and never generates for an ordinary, paused or removed chat", async () => {
  const { StudyBrief } = await import("./Digests");
  let done!: (r: Response) => void;
  const deferred = new Promise<Response>((resolve) => {
    done = resolve;
  });
  const fetcher = vi.fn(() => deferred);
  vi.stubGlobal("fetch", fetcher);
  const panel = mount(<StudyBrief digestId="morning" />, archive);
  expect(fetcher).toHaveBeenCalledTimes(1);
  panel.update({ sources: [{ ...archive.sources![0], status: "paused" }] });
  await act(async () =>
    done(
      Response.json({
        mode: "archive",
        text: "Устаревший текст",
        sources: [],
        partial: false,
      }),
    ),
  );
  expect(screen.queryByText(/Устаревший текст/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Обновить сводку" })).toBeNull();
  cleanup();
  show(<StudyBrief digestId="morning" />, { ...archive, study_archive: false });
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("explains local Telegram excerpts for new schedules without calling them a study archive", () => {
  const source = {
    ...chat("a"),
    archive: true,
    live: true,
    model_allowed: false,
  };
  show(<Schedule />, { sources: [source], study_archive: true });
  fireEvent.click(screen.getByRole("checkbox", { name: "Чат a" }));
  expect(screen.getByText(/Telegram · Без ИИ/)).toBeTruthy();
  expect(screen.queryByText(/Учебный архив/)).toBeNull();
  expect(screen.getByText(/фрагменты сообщений/)).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Предпросмотр" }),
  ).not.toHaveProperty("disabled", true);
});

it("only promises home delivery after the bot and owner are ready", () => {
  const panel = mount(<Digests />, { ...archive, home_notifications: "off" });
  expect(screen.getAllByText(/Бот не подключён/).length).toBeGreaterThan(0);
  expect(screen.queryByText(/Ближайший выпуск/)).toBeNull();
  expect(screen.queryByText(/Мини-приложение|Mini App/)).toBeNull();
  panel.update({ home_notifications: "start" });
  expect(screen.getByText(/Отправьте боту/)).toBeTruthy();
  panel.update({ home_notifications: "ready" });
  expect(screen.getByText(/Ближайший выпуск/)).toBeTruthy();
  expect(screen.getByText(/на этом компьютере/)).toBeTruthy();
  expect(screen.queryByText(/Mini App/)).toBeNull();
});

it("home installed mode stays independent of study data and external providers", async () => {
  const { Privacy } = await import("./Settings");
  const home = { ...archive, home_notifications: "off" as const };
  show(<Settings />, home);
  expect(screen.getByText("Локальная Сова")).toBeTruthy();
  expect(screen.queryByText(/Учебный архив|готовые разборы/)).toBeNull();
  cleanup();
  show(<Privacy />, home);
  expect(screen.getByText("Личный архив")).toBeTruthy();
  expect(screen.queryByText(/Учебный архив/)).toBeNull();
  expect(screen.queryByText(/оператора сервера/)).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Отключить аккаунт" }),
  ).toBeNull();
});

it("shows the model in settings only and explains scoped message access", () => {
  const state = {
    ...archive,
    study_writer: {
      model: "gpt-6.3-astra",
      origin: "https://llm.example.org",
      effort: "low",
    },
  };
  show(<Settings />, state);
  expect(screen.getByText("gpt-6.3-astra")).toBeTruthy();
  expect(screen.getByText("Низкая")).toBeTruthy();
  expect(screen.getByText("https://llm.example.org")).toBeTruthy();
  expect(screen.getByText(/ищет во всей загруженной истории/)).toBeTruthy();
  expect(screen.queryByText(/Новых запросов к модели нет/)).toBeNull();
  expect(screen.queryByText("Анализ моделью")).toBeNull();
  cleanup();
  show(<Schedule digestId="morning" />, state);
  expect(screen.queryByText(/gpt-6\.3-astra/i)).toBeNull();
  expect(screen.queryByText(/без дополнительных запросов/)).toBeNull();
});

it("explains an opted-in self-hosted model without promising that processing stays local", async () => {
  const { Privacy } = await import("./Settings");
  const home = {
    ...archive,
    home_notifications: "ready" as const,
    sources: archive.sources!.map((s) => ({ ...s, live: true })),
    study_writer: {
      model: "example-chat",
      origin: "https://example.test",
      effort: "medium",
    },
  };
  show(<Settings />, home);
  expect(screen.getByText("example-chat")).toBeTruthy();
  expect(screen.getByText("Средняя")).toBeTruthy();
  expect(screen.getByText(/в фоне/i)).toBeTruthy();
  expect(screen.queryByText(/без внешних моделей/i)).toBeNull();
  cleanup();
  show(<Privacy />, home);
  expect(screen.getByText(/модель получает/i)).toBeTruthy();
  expect(screen.queryByText("example-chat")).toBeNull();
  cleanup();
  show(<Schedule digestId="morning" />, home);
  expect(screen.getByText(/Telegram · С ИИ/)).toBeTruthy();
  expect(screen.queryByText(/без ИИ|example-chat/i)).toBeNull();
});

const standalone = {
  ...archive,
  home_notifications: "off",
  home_setup: {
    revision: "home1",
    timezone: "Asia/Tokyo",
    bot: null,
    model: {
      questions: true,
      digests: false,
      background: "new",
      daily: 100,
      background_daily: 35,
    },
  },
  home_usage: {
    status: "ready",
    review_status: "background_limit",
    worker: true,
    review_retry_at: "2026-12-21T00:00:00Z",
    used: 47,
    limit: 100,
    background_used: 35,
    background_limit: 35,
    tokens: 123,
    missing_usage: 4,
    unconfirmed: 1,
    resets_at: "2026-12-21T00:00:00Z",
  },
  study_writer: {
    model: "private-model",
    origin: "https://example.test",
    effort: "none",
  },
  sources: archive.sources!.map((s) => ({
    ...s,
    live: true,
    background: {
      total: 9,
      complete: 6,
      queued: 3,
      retrying: 1,
      in_flight: 0,
      retry_at: "2026-12-20T13:00:00Z",
    },
  })),
} satisfies Partial<State>;
it("shows loaded history separately from a paused or retrying review", async () => {
  const { Overview } = await import("./Sources");
  const { update } = mount(<Overview />, standalone);
  expect(screen.getByText("Поиск готов")).toBeTruthy();
  expect(screen.queryByText("Все источники готовы")).toBeNull();
  expect(screen.getByText(/Разобрано 6 из 9/)).toBeTruthy();
  expect(screen.getByText(/В очереди 3/)).toBeTruthy();
  expect(screen.getByText(/Лимит фоновых запросов/)).toBeTruthy();
  expect(screen.queryByText(/private-model/)).toBeNull();
  update({ home_usage: { ...standalone.home_usage, worker: false } });
  expect(screen.getByText(/Обработчик не отвечает/)).toBeTruthy();
  update({
    home_usage: { ...standalone.home_usage, review_status: "ready" },
    sources: standalone.sources.map((s) => ({
      ...s,
      background: { ...s.background, complete: 9, queued: 0, retrying: 0 },
    })),
  });
  expect(screen.getByText(/Разбор завершён/)).toBeTruthy();
  expect(screen.queryByText(/В очереди 3/)).toBeNull();
});
it("reports enabled uses and individual usage limits without guessing missing tokens", async () => {
  const { Privacy } = await import("./Settings");
  const { update } = mount(<Settings />, standalone);
  expect(screen.getByText("47 из 100")).toBeTruthy();
  expect(screen.getByText(/Разобрано 6 из 9/)).toBeTruthy();
  expect(screen.getByText("35 из 35")).toBeTruthy();
  expect(screen.getByText(/123 токен/)).toBeTruthy();
  expect(screen.getByText(/без данных.*4/)).toBeTruthy();
  expect(screen.getByText(/Только новые сообщения/)).toBeTruthy();
  expect(screen.getByText("private-model")).toBeTruthy();
  update({
    home_usage: {
      ...standalone.home_usage,
      status: "provider_config",
      review_status: "provider_config",
    },
  });
  expect(screen.getByText(/Проверьте адрес API и модель/)).toBeTruthy();
  update({
    home_usage: { status: "offline", review_status: "offline", worker: true },
  });
  expect(screen.getByText(/Нет связи с моделью/)).toBeTruthy();
  expect(screen.queryByText("47 из 100")).toBeNull();
  cleanup();
  show(<Privacy />, standalone);
  expect(screen.getByText(/Только новые сообщения/)).toBeTruthy();
  expect(screen.queryByText(/private-model/)).toBeNull();
  expect(screen.queryByText(/фрагменты для ответов и дайджестов/)).toBeNull();
});

it("offers standalone local editions without a bot and never implies Telegram delivery", () => {
  const home = {
    ...standalone,
    digests: [{ ...digest, delivery: "local" as const }],
  };
  show(<Digests />, home);
  expect(screen.getByText(/Ближайший выпуск/)).toBeTruthy();
  expect(screen.getByText(/Только в истории Совы/)).toBeTruthy();
  expect(
    screen.queryByText(/Для выпусков по расписанию подключите бота/),
  ).toBeNull();
  cleanup();
  show(<Schedule />, home);
  expect(screen.getByText("Только в Сове")).toBeTruthy();
  expect(
    screen.queryByRole("checkbox", { name: "Присылать полный текст" }),
  ).toBeNull();
  expect(screen.getByLabelText("Часовой пояс")).toHaveProperty(
    "value",
    "Asia/Tokyo",
  );
  expect(screen.getByText(/Telegram · Без ИИ/)).toBeTruthy();
});
it("lets a standalone owner opt into delivery and distinguishes an unavailable scheduler", () => {
  const home = {
    ...standalone,
    home_setup: {
      ...standalone.home_setup,
      bot: { username: "PrivateTestBot" },
    },
    home_notifications: "start" as const,
  };
  show(<Schedule />, home);
  expect(screen.getByText(/Отправьте боту/)).toBeTruthy();
  fireEvent.click(screen.getByText("Отправлять в Telegram"));
  expect(screen.getByText("Только в Сове")).toBeTruthy();
  expect(screen.queryByText("Присылать полный текст")).toBeNull();
  cleanup();
  show(<Digests />, { ...home, home_scheduler: { active: false, waiting: 1 } });
  expect(screen.getByText(/Планировщик не отвечает/)).toBeTruthy();
  expect(screen.queryByText(/Ближайший выпуск/)).toBeNull();
});

it("points a disconnected Mini App owner to the private wizard and avoids local-only promises", async () => {
  const { Privacy } = await import("./Settings");
  const home = {
    ...standalone,
    browser_session: false,
    account_catalog: { count: 0, status: "revoked" as const, linked: false },
    home_notifications: "ready" as const,
    home_setup: { ...standalone.home_setup, bot: { username: "TestBot" } },
  };
  show(<Privacy />, home);
  expect(screen.getByText(/Сова\.html/)).toBeTruthy();
  expect(screen.queryByText("Подключить Telegram")).toBeNull();
  expect(screen.queryByText(/на этом компьютере/)).toBeNull();
  cleanup();
  show(<Digests />, { ...home, digests: [digest] });
  expect(screen.getByText(/в истории Совы/)).toBeTruthy();
  expect(screen.queryByText(/на этом компьютере/)).toBeNull();
});

it("labels a quiet schedule check separately from a published or delivered release", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(
        Response.json([
          { ...release("Проверили выбранные чаты."), status: "checked" },
        ]),
      ),
  );
  show(<History />, { ...standalone, digests: [digest] });
  const stamp = await screen.findByText(/Без новых пунктов/);
  expect(stamp.closest("summary")).toBeTruthy();
  expect(stamp.textContent).not.toMatch(/Отправлено|В очереди/);
});
