import { afterEach, beforeEach, it, expect, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import App from "./App";
import { date, telegramLink, providerOrigin, type Digest } from "./api";
import { nextDigest } from "./Digests";
const dialog = {
  selected: false,
  selection_version: "sel-1",
  min_since: null,
  id: "a",
  title: "Группа",
  allowed: true,
  topics: [
    { id: "1", title: "Практика" },
    { id: "2", title: "Экзамен" },
  ],
};
const state = {
  settings_version: "s1",
  mode: "demo",
  connected: true,
  sources: [],
  folders: [],
  digests: [],
  settings: {},
  grants: [],
  now: "2026-12-20T11:00:00Z",
};
const requests = vi.fn(async (url: string, _init?: RequestInit) =>
  url === "/api/state"
    ? Response.json(state)
    : url === "/api/catalog"
      ? Response.json([dialog])
      : Response.json({ detail: "Не удалось сохранить" }, { status: 400 }),
);
beforeEach(() => {
  vi.stubGlobal("fetch", requests);
  vi.stubGlobal("scrollTo", vi.fn());
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
});
afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  requests.mockReset();
});
const click = async (name: string) =>
  fireEvent.click(await screen.findByText(name));
it("preserves explicit topics and label on poll and failed save", async () => {
  let poll = () => {};
  vi.spyOn(window, "setInterval").mockImplementation((fn, ms) => {
    if (ms === 4000) poll = fn as () => void;
    return 1;
  });
  render(<App />);
  await click("Попробовать демо");
  fireEvent.click(await screen.findByLabelText("Настроить Группа"));
  expect(
    (screen.getByText("Применить").closest("button") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  await click("Практика");
  await click("Экзамен");
  fireEvent.change(screen.getByLabelText("Название"), {
    target: { value: "Моя группа" },
  });
  await act(async () => poll());
  expect(
    requests.mock.calls.filter(([url]) => url === "/api/state"),
  ).toHaveLength(2);
  await click("Применить");
  await click("Добавить 1");
  await screen.findByText("Не удалось сохранить");
  fireEvent.click(await screen.findByLabelText("Настроить Группа"));
  expect(screen.getByDisplayValue("Моя группа")).toBeTruthy();
  expect(
    JSON.parse(
      String(
        requests.mock.calls.find(([url]) => url === "/api/sources/batch")?.[1]
          ?.body,
      ),
    ).selections[0],
  ).toMatchObject({
    dialog_id: "a",
    topic_ids: ["1", "2"],
    label: "Моя группа",
  });
  expect(requests.mock.calls.some(([url]) => url === "/api/session")).toBe(
    false,
  );
});
it("requires explicit all topics and confirms abandoning edits", async () => {
  render(<App />);
  await click("Попробовать демо");
  fireEvent.click(await screen.findByLabelText("Настроить Группа"));
  await click("Все темы");
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  fireEvent.click(screen.getByLabelText("Назад"));
  expect(confirm).toHaveBeenCalled();
  await click("Применить");
  await click("Добавить 1");
  await screen.findByText("Не удалось сохранить");
  expect(
    JSON.parse(String(requests.mock.calls.at(-1)?.[1]?.body)).selections[0]
      .topic_ids,
  ).toEqual([]);
});
it("restricts evidence links", () => {
  for (const url of [
    "javascript:alert(1)",
    "https://t.me.evil.org/c/1/2",
    "https://t.me@evil.org",
    "https://t.me/+invite",
    "https://t.me/share/url",
  ])
    expect(telegramLink(url)).toBeFalsy();
  expect(telegramLink("https://t.me/c/123/4")).toBeTruthy();
});
it("opens an isolated demo session once and fails closed if denied", async () => {
  requests
    .mockResolvedValueOnce(
      Response.json({ detail: "Войдите" }, { status: 401 }),
    )
    .mockResolvedValueOnce(
      Response.json({ detail: "Нет доступа" }, { status: 403 }),
    );
  render(<App />);
  await screen.findByText("Нет доступа");
  expect(requests.mock.calls.map(([url]) => url)).toEqual([
    "/api/state",
    "/api/session",
  ]);
  expect(requests.mock.calls[1][1]?.body).toBe('{"init_data":""}');
  expect(screen.queryByText("Попробовать демо")).toBeNull();
});
it("loads chat names without AbortSignal.any and ignores punctuation in avatars", async () => {
  vi.spyOn(AbortSignal, "any").mockImplementation(() => {
    throw new Error("unsupported");
  });
  requests
    .mockResolvedValueOnce(Response.json(state))
    .mockResolvedValueOnce(
      Response.json([{ ...dialog, title: "Деканат · Прикладная информатика" }]),
    );
  render(<App />);
  await click("Попробовать демо");
  await screen.findByText("ДП");
});
it("keeps schedule edits while inspecting evidence and drops a revoked preview", async () => {
  const source = {
    selection_version: "v1",
    id: "a",
    title: "Группа",
    topic_ids: [],
    status: "ready",
    indexed: 2,
    model_allowed: true,
    delivery_allowed: true,
  };
  const current = { ...state, sources: [source] };
  const message = {
    id: "1",
    source_id: "a",
    source_title: "Пример",
    author: "Тест",
    text: "Исходный текст",
    sent_at: state.now,
  };
  requests
    .mockResolvedValueOnce(Response.json(current))
    .mockResolvedValueOnce(
      Response.json({ text: "Сводка", mode: "demo", sources: [message] }),
    )
    .mockResolvedValueOnce(Response.json({ message, context: [] }))
    .mockResolvedValueOnce(
      Response.json({ ...state, sources: [{ ...source, status: "blocked" }] }),
    );
  render(<App />);
  await click("Дайджесты");
  await click("Создать дайджест");
  await click("Группа");
  await click("Предпросмотр");
  await click("Исходный текст");
  await screen.findByText("Рядом в чате");
  fireEvent.click(screen.getByLabelText("Назад"));
  await screen.findByText("Сводка");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(screen.queryByText("Сводка")).toBeNull();
  expect(screen.getByDisplayValue("Утренняя сводка")).toBeTruthy();
});
const selected = {
  selection_version: "sel-1",
  id: "a",
  title: "Группа",
  topic_ids: [],
  status: "loading",
  since: "2026-11-19",
  loaded: 3,
  indexed: 2,
  reviewed: 1,
};
it("shows full outgoing question once and clears composer for follow-up", async () => {
  requests
    .mockResolvedValueOnce(Response.json({ ...state, sources: [selected] }))
    .mockResolvedValueOnce(
      Response.json({
        mode: "demo",
        conversation_id: "c1",
        turn_id: "t1",
        text: "Демо · Срок уточнили",
        sources: [],
      }),
    );
  render(<App />);
  await click("Спросить");
  const text = "Как поменялись сроки сдачи отчёта в двух группах?";
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: text },
  });
  fireEvent.click(screen.getByLabelText("Спросить"));
  await screen.findByText("Срок уточнили");
  expect(screen.getByText(text)).toBeTruthy();
  expect((screen.getByLabelText("Вопрос") as HTMLInputElement).value).toBe("");
});
it.each([null, 6])(
  "shows progress only for known totals (%s)",
  async (total) => {
    requests.mockResolvedValueOnce(
      Response.json({ ...state, sources: [{ ...selected, total }] }),
    );
    render(<App />);
    await click("Группа");
    await screen.findByText(/19 ноября 2026/);
    expect(screen.queryAllByRole("progressbar")).toHaveLength(total ? 3 : 0);
  },
);

it("rechecks consent when the provider changes under the same name", async () => {
  const current = {
    ...state,
    mode: "personal",
    sources: [selected],
    model_config_version: "v1",
    model_origin: "https://one.example",
    embedding_model: "vector-1",
    settings: {
      model_name: "model",
      model_enabled: false,
      semantic_enabled: false,
      retention_days: 90,
      daily_budget_usd: 1,
    },
  };
  requests
    .mockResolvedValueOnce(Response.json(current))
    .mockResolvedValueOnce(
      Response.json({ ...current, model_origin: "https://two.example" }),
    );
  render(<App />);
  await click("Настройки");
  expect(screen.getByText("https://one.example")).toBeTruthy();
  expect(screen.getByText("vector-1")).toBeTruthy();
  expect(screen.getByText(/всю разрешённую историю/)).toBeTruthy();
  await click("Анализ моделью");
  await click("Поиск по смыслу");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await click("Открыть заново");
  await screen.findByText("https://two.example");
  for (const el of screen.getAllByRole("switch"))
    expect(el.getAttribute("aria-checked")).toBe("false");
});
it("hides green readiness until semantic work completes and respects paused sources", async () => {
  const s = {
    ...selected,
    status: "ready",
    indexed: 3,
    reviewed: 3,
    total: 3,
    semantic_total: 3,
    semantic_indexed: 1,
  };
  requests
    .mockResolvedValueOnce(Response.json({ ...state, sources: [s] }))
    .mockResolvedValueOnce(Response.json([dialog]))
    .mockResolvedValueOnce(
      Response.json({ ...state, sources: [{ ...s, status: "paused" }] }),
    );
  render(<App />);
  await click("Группа");
  expect(screen.queryByText("Готово")).toBeNull();
  expect(
    screen
      .getByRole("progressbar", { name: "Поиск по смыслу" })
      .getAttribute("value"),
  ).toBe("1");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(
    screen.queryByRole("progressbar", { name: "Поиск по смыслу" }),
  ).toBeNull();
  expect(screen.getByText("На паузе")).toBeTruthy();
});
it("uses original evidence positions for numbered digest citations", async () => {
  const sources = ["Контекст", "Цитата"].map((text, i) => ({
    text,
    author: "Автор",
    source_title: "Чат",
    sent_at: state.now,
    id: String(i),
    source_id: "a",
  }));
  requests
    .mockResolvedValueOnce(Response.json({ ...state, sources: [selected] }))
    .mockResolvedValueOnce(
      Response.json([
        {
          id: "d",
          title: "Демо · пример без отправки · Сводка",
          created_at: state.now,
          status: "demo",
          answer: {
            mode: "demo",
            text: "15 декабря · Москва\n\nНовость [2]",
            sources,
          },
        },
      ]),
    );
  render(<App />);
  await click("Дайджесты");
  await click("История выпусков");
  await click("Сводка");
  expect(screen.getByText(/Без отправки/)).toBeTruthy();
  expect(screen.queryByText("Ответ")).toBeNull();
  expect(screen.getByText("Цитата").closest("button")?.textContent).toContain(
    "[2]",
  );
  expect(screen.queryByText("Контекст")).toBeNull();
});
it("labels only Moscow digest times МСК when the zone is requested", () => {
  const instant = "2026-12-21T06:00:00Z";
  expect(date(instant, "Europe/Moscow", true)).toBe("21 дек., 09:00 МСК");
  expect(date(instant, "Europe/Moscow")).toBe("21 дек., 09:00");
  expect(date(instant, "Asia/Tokyo", true)).toMatch(/15:00 .+/);
  expect(date(instant, "Europe/Istanbul", true)).not.toContain("МСК");
});
it("skips missing wall time and chooses first occurrence of repeated time", () => {
  const d = {
    enabled: true,
    title: "Тест",
    days: [7],
    time: "02:30",
    timezone: "Europe/Berlin",
  } as Digest;
  expect(nextDigest([d], "2026-03-23T12:00Z")?.at).toBe(
    "2026-04-05T00:30:00.000Z",
  );
  expect(nextDigest([d], "2026-10-24T12:00Z")?.at).toBe(
    "2026-10-25T00:30:00.000Z",
  );
  expect(
    nextDigest([{ ...d, timezone: "Missing/City" }], "2026-10-24T12:00Z"),
  ).toBeUndefined();
});

it("never displays credentials, paths or query strings as a recipient", () => {
  expect(providerOrigin("https://test:demo@example.test:9999/path")).toBeNull();
  expect(providerOrigin("https://example.test:9999/path?flag=1")).toBe(
    "https://example.test:9999",
  );
  expect(providerOrigin("file:///example")).toBeNull();
});
it("posts exactly the displayed recipient version and does not retry after conflict", async () => {
  const current = {
    ...state,
    mode: "personal",
    sources: [selected],
    model_config_version: "v1",
    model_origin: "https://first.example",
    embedding_model: "vector",
    settings: {
      model_name: "model",
      model_enabled: false,
      semantic_enabled: false,
      retention_days: 90,
      daily_budget_usd: 1,
    },
  };
  requests
    .mockResolvedValueOnce(Response.json(current))
    .mockResolvedValueOnce(
      Response.json({ detail: "Поставщик изменился" }, { status: 409 }),
    )
    .mockResolvedValueOnce(
      Response.json({
        ...current,
        model_config_version: "v2",
        model_origin: "https://next.example",
      }),
    );
  render(<App />);
  await click("Настройки");
  await click("Анализ моделью");
  await click("Сохранить");
  await screen.findByRole("alert");
  expect(screen.getByRole("alert").textContent).toContain(
    "Поставщик изменился",
  );
  await click("Открыть заново");
  await screen.findByText("https://next.example");
  expect(requests.mock.calls.map(([url]) => url)).toEqual([
    "/api/state",
    "/api/settings",
    "/api/state",
  ]);
  expect(JSON.parse(String(requests.mock.calls[1][1]?.body))).toEqual({
    ...current.settings,
    settings_version: "s1",
    model_enabled: true,
    model_config_version: "v1",
  });
  expect(
    screen
      .getByRole("switch", { name: "Анализ моделью" })
      .getAttribute("aria-checked"),
  ).toBe("false");
});
it("shows suspended grants for revocation without offering new grants", async () => {
  requests.mockResolvedValueOnce(
    Response.json({
      ...state,
      sources: [{ ...selected, status: "paused" }],
      grants: [
        {
          id: "g",
          label: "Локальный",
          scopes: [{ source_id: "a", topic_ids: ["1"] }],
        },
      ],
    }),
  );
  render(<App />);
  await click("Настройки");
  await click("Доступ MCP");
  await screen.findByText(/Практика · На паузе/);
  expect(screen.getByText("Отозвать доступ")).toBeTruthy();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

it("invalidates unsaved consent even for a new generation of the same host", async () => {
  const current = {
    ...state,
    mode: "personal",
    sources: [selected],
    model_config_version: "v1",
    model_origin: "https://same.example",
    embedding_model: "vector",
    settings: {
      model_enabled: false,
      semantic_enabled: false,
      model_name: "test",
      retention_days: 90,
      daily_budget_usd: 1,
    },
  };
  requests
    .mockResolvedValueOnce(Response.json(current))
    .mockResolvedValueOnce(
      Response.json({ ...current, model_config_version: "v2" }),
    );
  render(<App />);
  await click("Настройки");
  await click("Анализ моделью");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await click("Открыть заново");
  expect(
    screen
      .getByRole("switch", { name: "Анализ моделью" })
      .getAttribute("aria-checked"),
  ).toBe("false");
});
const allowed = {
  total: 3,
  ...selected,
  status: "ready",
  model_allowed: true,
  delivery_allowed: true,
};
const disabled = (name: string) =>
  (screen.getByText(name).closest("button") as HTMLButtonElement).disabled;
const scheduled = {
  ...state,
  mode: "personal",
  settings: { model_enabled: true, daily_budget_usd: 1 },
  sources: [allowed],
  digests: [
    {
      id: "d",
      title: "Утро",
      source_ids: ["a"],
      days: [1],
      time: "09:00",
      timezone: "Europe/Moscow",
      prompt: "",
      enabled: true,
      delivery: "notice",
    },
  ],
};
it.each([
  [{ connected: false }, "Аккаунт отключён"],
  [
    { settings: { ...scheduled.settings, model_enabled: false } },
    "Анализ моделью выключен",
  ],
  [
    { settings: { ...scheduled.settings, daily_budget_usd: 0 } },
    "Дневной лимит равен нулю",
  ],
] as const)(
  "opens existing schedules without promising a release for %s",
  async (changes, reason) => {
    requests.mockResolvedValueOnce(Response.json({ ...scheduled, ...changes }));
    render(<App />);
    await screen.findByText("Сообщений в поиске");
    expect(screen.queryByText(/09:00/)).toBeNull();
    await click("Выпуски на паузе");
    await screen.findByText(reason + ". Выпуски приостановлены.");
    await click("Утро");
    expect(screen.getByDisplayValue("Утро")).toBeTruthy();
  },
);
it.each([scheduled, { ...scheduled, mode: "demo", settings: {} }])(
  "keeps the next release in an available $mode overview",
  async (snapshot) => {
    requests.mockResolvedValueOnce(Response.json(snapshot));
    render(<App />);
    await click("21 дек., 09:00 МСК");
    expect(
      await screen.findByRole("heading", { name: "Дайджесты" }),
    ).toBeTruthy();
  },
);
it("allows removing a forbidden source or pausing its old notice schedule", async () => {
  requests.mockResolvedValueOnce(
    Response.json({
      ...state,
      sources: [
        { ...allowed, model_allowed: false },
        { ...allowed, id: "b", title: "Второй" },
      ],
      digests: [
        {
          id: "d",
          title: "Старый",
          source_ids: ["a", "b"],
          days: [1],
          time: "09:00",
          timezone: "UTC",
          prompt: "",
          enabled: true,
          delivery: "notice",
        },
      ],
    }),
  );
  render(<App />);
  await click("Дайджесты");
  await click("Старый");
  expect(disabled("Сохранить")).toBe(true);
  expect(disabled("Предпросмотр")).toBe(true);
  await click("Выпускать по расписанию");
  expect(disabled("Сохранить")).toBe(false);
  expect(disabled("Предпросмотр")).toBe(true);
  await click("Выпускать по расписанию");
  await click("Группа");
  expect(disabled("Группа")).toBe(true);
  expect(disabled("Сохранить")).toBe(false);
});
it("distinguishes paused sources from denied delivery and allows switching back to notices", async () => {
  requests.mockResolvedValueOnce(
    Response.json({
      ...state,
      mode: "personal",
      sources: [{ ...allowed, status: "paused", delivery_allowed: false }],
    }),
  );
  render(<App />);
  await click("Дайджесты");
  await click("Создать дайджест");
  await click("Присылать полный текст");
  await click("Группа");
  expect(disabled("Сохранить")).toBe(true);
  await click("Выпускать по расписанию");
  expect(disabled("Сохранить")).toBe(true);
  await click("Присылать полный текст");
  expect(disabled("Сохранить")).toBe(false);
  expect(disabled("Предпросмотр")).toBe(true);
  expect(screen.getByText(/На паузе/)).toBeTruthy();
});
it.each([
  [
    "practice",
    "reports",
    "Как изменился срок сдачи отчёта по практике для П-21 и П-22?",
  ],
  ["practice", "documents", "Подойдёт электронная подпись?"],
  ["office", "", "До скольки приём в пятницу?"],
  ["library", "", "Когда работает библиотека по субботам?"],
  ["lab", "data", "Какие единицы измерения в третьем столбце?"],
  ["lab", "seminar", "Что разбираем в четверг?"],
  ["project", "demo", "Когда репетиция защиты?"],
  ["project", "design", "Какой вариант карты берём?"],
  ["course", "exam", "Сколько задач нужно для допуска к зачёту?"],
  ["course", "work", "Что можно использовать в шестой задаче?"],
])("suggests a scoped question for %s / %s", async (id, topic, question) => {
  requests.mockResolvedValueOnce(
    Response.json({
      ...state,
      sources: [{ ...allowed, id, topic_ids: topic ? [topic] : [] }],
    }),
  );
  render(<App />);
  await click("Спросить");
  await click(question);
  expect(
    JSON.parse(
      String(
        requests.mock.calls.find(([path]) => path === "/api/ask")?.[1]?.body,
      ),
    ).source_ids,
  ).toEqual([id]);
  await screen.findByText("Не удалось сохранить");
});
it.each([
  ["personal", true],
  ["demo", false],
])(
  "offers no synthetic example for %s without eligible demo data",
  async (mode, model_allowed) => {
    requests.mockResolvedValueOnce(
      Response.json({
        ...state,
        mode,
        sources: [{ ...allowed, id: "practice", model_allowed }],
      }),
    );
    render(<App />);
    await click("Спросить");
    expect(screen.queryByText("Попробуйте спросить")).toBeNull();
  },
);

async function poll() {
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
}
const citation = {
  source_id: "a",
  id: "m",
  source_title: "Архив",
  author: "Автор",
  text: "Цитата из выпуска",
  sent_at: state.now,
};
const answer = { mode: "demo", text: "Итоги [1]", sources: [citation] };
const receipt = {
  id: "r",
  digest_id: "d",
  title: "Вчера",
  created_at: state.now,
  status: "sent",
  answer,
};
const reader = {
  ...scheduled,
  releases_version: "r1",
  conversations_version: "c1",
  sources: [
    { ...allowed, evidence_version: "a1" },
    { ...allowed, id: "b", evidence_version: "b1" },
  ],
};
const queryState = { ...reader, sources: [reader.sources[0]] };
function delayedResponse() {
  let finish!: (response: Response) => void;
  const response = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  return { response, finish };
}
async function openQuery(search: boolean) {
  requests.mockResolvedValueOnce(Response.json(queryState));
  if (search) requests.mockResolvedValueOnce(Response.json([dialog]));
  render(<App />);
  if (search)
    fireEvent.click(await screen.findByRole("button", { name: "Поиск" }));
  else {
    await click("Дайджесты");
    await click("Создать дайджест");
    await click("Группа");
  }
  fireEvent.change(
    await screen.findByLabelText(search ? "Запрос" : "Название"),
    {
      target: { value: "Черновик" },
    },
  );
  return screen.getByRole("button", {
    name: search ? "Найти" : "Предпросмотр",
  });
}
it.each([
  ["search", "before"],
  ["search", "during"],
  ["preview", "before"],
  ["preview", "during"],
])(
  "accepts a poll for %s (started %s the query) before stale evidence can render",
  async (kind, order) => {
    const search = kind === "search";
    const submit = await openQuery(search);
    const refresh = delayedResponse();
    const result = delayedResponse();
    const beginPoll = async () => {
      requests.mockReturnValueOnce(refresh.response);
      await poll();
    };
    if (order === "before") await beginPoll();
    requests.mockReturnValueOnce(result.response);
    fireEvent.click(submit);
    fireEvent.click(submit);
    if (order === "during") await beginPoll();
    await poll();
    await act(async () =>
      refresh.finish(
        Response.json({
          ...reader,
          sources: [{ ...reader.sources[0], evidence_version: "edited" }],
        }),
      ),
    );
    const text = "Старая цитата";
    await act(async () =>
      result.finish(
        Response.json(search ? [{ ...citation, text }] : { ...answer, text }),
      ),
    );
    expect(screen.queryByText(text)).toBeNull();
    expect(screen.getByRole("status").textContent).toMatch(/изменились/);
    expect(screen.getByDisplayValue("Черновик")).toBeTruthy();
    if (!search)
      expect(
        screen
          .getByRole("checkbox", { name: "Группа" })
          .getAttribute("aria-checked"),
      ).toBe("true");
    expect(
      requests.mock.calls.filter(([url]) => url === "/api/state"),
    ).toHaveLength(2);
    expect(
      requests.mock.calls.filter(([url]) =>
        url.startsWith(search ? "/api/search?" : "/api/preview"),
      ),
    ).toHaveLength(1);
  },
);
it("fences an outstanding poll during preview conflict recovery and allows the next poll", async () => {
  const submit = await openQuery(false);
  const old = delayedResponse();
  const recovery = delayedResponse();
  requests.mockReturnValueOnce(old.response);
  await poll();
  requests
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockReturnValueOnce(recovery.response);
  fireEvent.click(submit);
  await screen.findByText(/Источник изменился\. Проверьте выбор/);
  await poll();
  const fresh = {
    ...reader,
    sources: [{ ...reader.sources[0], selection_version: "changed" }],
  };
  await act(async () => recovery.finish(Response.json(fresh)));
  expect(disabled("Предпросмотр")).toBe(true);
  requests.mockResolvedValueOnce(Response.json(fresh));
  await poll();
  expect(
    requests.mock.calls.filter(([url]) => url === "/api/state"),
  ).toHaveLength(4);
  await act(async () => old.finish(Response.json(queryState)));
  expect(disabled("Предпросмотр")).toBe(true);
  expect(screen.getByDisplayValue("Черновик")).toBeTruthy();
  expect(
    requests.mock.calls.filter(([url]) => url === "/api/preview"),
  ).toHaveLength(1);
});
it("cannot restore an expired session from a late preview conflict", async () => {
  const submit = await openQuery(false);
  const preview = delayedResponse();
  requests
    .mockReturnValueOnce(preview.response)
    .mockResolvedValueOnce(
      Response.json({ detail: "Вход истёк" }, { status: 401 }),
    );
  fireEvent.click(submit);
  await poll();
  await screen.findByText("Вход истёк");
  await act(async () => preview.finish(Response.json({}, { status: 409 })));
  expect(screen.getByText("Вход истёк")).toBeTruthy();
  expect(
    requests.mock.calls.filter(([url]) => url === "/api/state"),
  ).toHaveLength(2);
});
it("serializes schedule writes and ignores polls predating their commit", async () => {
  await openQuery(false);
  const previous = delayedResponse();
  const write = delayedResponse();
  requests.mockReturnValueOnce(previous.response);
  await poll();
  requests.mockReturnValueOnce(write.response).mockResolvedValueOnce(
    Response.json({
      ...queryState,
      digests: [{ ...scheduled.digests[0], title: "Сохранённый выпуск" }],
    }),
  );
  const save = screen.getByRole("button", { name: "Сохранить" });
  fireEvent.click(save);
  fireEvent.click(save);
  await poll();
  expect(
    requests.mock.calls.filter(([url]) => url === "/api/state"),
  ).toHaveLength(2);
  await act(async () => write.finish(Response.json({ ok: true })));
  await screen.findByText("Сохранённый выпуск");
  await act(async () => previous.finish(Response.json(queryState)));
  expect(screen.getByText("Сохранённый выпуск")).toBeTruthy();
  expect(
    requests.mock.calls.filter(([url]) => url === "/api/digests"),
  ).toHaveLength(1);
});
const evidence = (text: string) =>
  Response.json({
    message: { ...citation, text },
    context: [],
  });
async function openReceipt(status = "sent") {
  requests
    .mockResolvedValueOnce(Response.json(reader))
    .mockResolvedValueOnce(Response.json([{ ...receipt, status }]));
  render(<App />);
  await click("Выпуски");
  const row = (await screen.findByText("Вчера")).closest("details")!;
  row.open = true;
  vi.stubGlobal("scrollY", 345);
  return row;
}
it("refreshes only the cited source revision, discarding late context and retaining reader position", async () => {
  const row = await openReceipt();
  requests.mockResolvedValueOnce(evidence("Первый контекст"));
  await click(citation.text);
  await screen.findByText("Первый контекст");
  requests.mockResolvedValueOnce(
    Response.json({
      ...reader,
      conversations_version: "c2",
      sources: [
        { ...reader.sources[0], loaded: 55, indexed: 44 },
        { ...reader.sources[1], evidence_version: "b2" },
      ],
    }),
  );
  await poll();
  expect(screen.getByText("Первый контекст")).toBeTruthy();
  expect(
    requests.mock.calls.filter(([url]) => url.startsWith("/api/messages/")),
  ).toHaveLength(1);
  const revision = (version: string) =>
    Response.json({
      ...reader,
      sources: [
        { ...reader.sources[0], evidence_version: version },
        reader.sources[1],
      ],
    });
  let late!: (value: Response) => void;
  requests.mockResolvedValueOnce(revision("a2")).mockImplementationOnce(
    () =>
      new Promise<Response>((resolve) => {
        late = resolve;
      }),
  );
  await poll();
  expect(screen.queryByText("Первый контекст")).toBeNull();
  requests
    .mockResolvedValueOnce(revision("a3"))
    .mockResolvedValueOnce(evidence("Новый контекст"));
  await poll();
  await screen.findByText("Новый контекст");
  await act(async () => late(evidence("Запоздалый контекст")));
  expect(screen.queryByText("Запоздалый контекст")).toBeNull();
  fireEvent.click(screen.getByLabelText("Назад"));
  expect(row.open && row.isConnected).toBe(true);
  expect(window.scrollTo).toHaveBeenLastCalledWith(0, 345);
});
it.each(["rescheduled", "renamed", "unrelated", "delivered"])(
  "keeps the original release context when %s",
  async (change) => {
    const row = await openReceipt(change === "delivered" ? "pending" : "sent");
    requests.mockResolvedValueOnce(evidence("Контекст выпуска"));
    await click(citation.text);
    const context = await screen.findByText("Контекст выпуска");
    const schedule = reader.digests[0];
    const update =
      change === "rescheduled"
        ? { digests: [{ ...schedule, time: "11:00" }] }
        : change === "renamed"
          ? { digests: [{ ...schedule, title: "Вечер" }] }
          : { releases_version: "r2" };
    const refreshed =
      change === "unrelated"
        ? [{ ...receipt, id: "other" }, receipt]
        : [
            {
              ...receipt,
              title: change === "renamed" ? "Вечер" : receipt.title,
              status: "sent",
            },
          ];
    requests
      .mockResolvedValueOnce(Response.json({ ...reader, ...update }))
      .mockResolvedValueOnce(Response.json(refreshed));
    await poll();
    expect(screen.getByText("Контекст выпуска")).toBe(context);
    expect(
      requests.mock.calls.filter(([url]) => url.startsWith("/api/messages/")),
    ).toHaveLength(1);
    fireEvent.click(screen.getByLabelText("Назад"));
    expect(row.open && row.isConnected).toBe(true);
    expect(window.scrollTo).toHaveBeenLastCalledWith(0, 345);
  },
);
it.each([
  ["withdrawn", []],
  ["failed", []],
  ["different release", [{ ...receipt, id: "other" }]],
  [
    "lost citation",
    [
      {
        ...receipt,
        answer: { ...answer, sources: [{ ...citation, source_id: "b" }] },
      },
    ],
  ],
  [
    "no longer referenced",
    [
      {
        ...receipt,
        answer: {
          ...answer,
          text: "Теперь [2]",
          sources: [citation, { ...citation, id: "another" }],
        },
      },
    ],
  ],
  [
    "only a code subscript remains",
    [
      {
        ...receipt,
        answer: {
          ...answer,
          mode: "archive",
          text: "Теперь [новый источник][2].\n\n~~~python\nprint(items[1])\n~~~",
          sources: [citation, { ...citation, id: "another" }],
        },
      },
    ],
  ],
  ["deleted schedule", [receipt]],
] as const)(
  "closes the supplying release context when %s",
  async (change, replacement) => {
    await openReceipt();
    requests.mockResolvedValueOnce(evidence("Закрытый контекст"));
    await click(citation.text);
    await screen.findByText("Закрытый контекст");
    requests
      .mockResolvedValueOnce(
        Response.json({
          ...reader,
          releases_version: "r2",
          digests: change === "deleted schedule" ? [] : reader.digests,
        }),
      )
      .mockResolvedValueOnce(
        change === "failed"
          ? Response.json({}, { status: 500 })
          : Response.json(replacement),
      );
    await poll();
    expect(screen.queryByText("Закрытый контекст")).toBeNull();
    expect(screen.getByRole("heading", { name: "Выпуски" })).toBeTruthy();
  },
);
const turn = { id: "t", question: "Вопрос о сроках", answer };
const anotherTurn = { ...turn, id: "other" };
it.each([
  ["same turn", [turn], true],
  ["another turn", [turn, anotherTurn], true],
  ["missing turn", [anotherTurn], false],
  [
    "missing citation",
    [{ ...turn, answer: { ...answer, sources: [] } }],
    false,
  ],
  ["failed read", [], false],
] as const)(
  "reconciles an open question citation on the first poll after send with %s",
  async (change, turns, retained) => {
    requests
      .mockResolvedValueOnce(Response.json(reader))
      .mockResolvedValueOnce(
        Response.json({ ...answer, conversation_id: "c", turn_id: "t" }),
      );
    render(<App />);
    await click("Спросить");
    const field = screen.getByLabelText("Вопрос");
    fireEvent.change(field, { target: { value: turn.question } });
    fireEvent.click(screen.getByLabelText("Спросить"));
    await screen.findByText("Архив");
    fireEvent.change(field, { target: { value: "Черновик" } });
    requests.mockResolvedValueOnce(evidence("Контекст ответа"));
    await click("Архив");
    const context = await screen.findByText("Контекст ответа");
    requests
      .mockResolvedValueOnce(
        Response.json({ ...reader, conversations_version: "c2" }),
      )
      .mockResolvedValueOnce(
        change === "failed read"
          ? Response.json({}, { status: 500 })
          : Response.json({ id: "c", source_ids: [], turns }),
      );
    await poll();
    if (retained) {
      expect(screen.getByText("Контекст ответа")).toBe(context);
      fireEvent.click(screen.getByRole("button", { name: "Назад" }));
      expect(screen.getByDisplayValue("Черновик")).toBe(field);
    }
    expect(screen.queryByText("Контекст ответа")).toBeNull();
    expect(
      requests.mock.calls.filter(([url]) => url.startsWith("/api/messages/")),
    ).toHaveLength(1);
  },
);
it("closes pending context when the active conversation is cleared without losing the draft", async () => {
  requests
    .mockResolvedValueOnce(Response.json(reader))
    .mockResolvedValueOnce(
      Response.json({ ...answer, conversation_id: "c", turn_id: "t" }),
    );
  render(<App />);
  await click("Спросить");
  const field = screen.getByLabelText("Вопрос");
  fireEvent.change(field, { target: { value: "Вопрос о сроках" } });
  fireEvent.click(screen.getByLabelText("Спросить"));
  await screen.findByText("Архив");
  fireEvent.change(field, { target: { value: "Черновик" } });
  let late!: (value: Response) => void;
  requests.mockImplementationOnce(
    () =>
      new Promise<Response>((resolve) => {
        late = resolve;
      }),
  );
  await click("Архив");
  await screen.findByRole("heading", { name: "Сообщение" });
  requests
    .mockResolvedValueOnce(
      Response.json({ ...reader, conversations_version: "c2" }),
    )
    .mockResolvedValueOnce(Response.json({}, { status: 404 }));
  await poll();
  await act(async () => late(evidence("Скрытый контекст")));
  expect(screen.queryByText("Скрытый контекст")).toBeNull();
  expect(screen.getByDisplayValue("Черновик")).toBe(field);
  expect(screen.queryByRole("heading", { name: "Сообщение" })).toBeNull();
});
const settingsState = {
  ...state,
  sources: [allowed],
  settings: {
    retention_days: 90,
    daily_budget_usd: 1,
    model_enabled: true,
    semantic_enabled: true,
    model_name: "Демо",
  },
};
it("blocks stale retention writes without losing a draft to unrelated progress", async () => {
  requests
    .mockResolvedValueOnce(Response.json(settingsState))
    .mockResolvedValueOnce(
      Response.json({
        ...settingsState,
        sources: [{ ...allowed, indexed: 5 }],
      }),
    )
    .mockResolvedValueOnce(
      Response.json({
        ...settingsState,
        settings_version: "s2",
        settings: { ...settingsState.settings, retention_days: 7 },
      }),
    );
  render(<App />);
  await click("Настройки");
  fireEvent.change(screen.getByLabelText("Хранение, дней"), {
    target: { value: "30" },
  });
  await poll();
  expect(screen.getByDisplayValue("30")).toBeTruthy();
  await poll();
  expect(screen.queryByText("Сохранить")).toBeNull();
  await click("Открыть заново");
  expect(screen.getByDisplayValue("7")).toBeTruthy();
});
it("does not revive a deleted selection after polling", async () => {
  const active = { ...allowed, selection_version: "sel-1", min_since: null };
  requests
    .mockResolvedValueOnce(Response.json({ ...state, sources: [active] }))
    .mockResolvedValueOnce(Response.json([{ ...dialog, selected: true }]))
    .mockResolvedValueOnce(Response.json(state));
  render(<App />);
  await click("Группа");
  await click("Изменить источник");
  fireEvent.change(screen.getByLabelText("Название"), {
    target: { value: "Другое" },
  });
  await poll();
  expect(screen.queryByText("Сохранить")).toBeNull();
  await click("Открыть заново");
  expect(await screen.findByText("Выбор чатов")).toBeTruthy();
});
it("uses the catalog minimum and editor revision and stops on a source conflict", async () => {
  requests
    .mockResolvedValueOnce(Response.json(state))
    .mockResolvedValueOnce(
      Response.json([{ ...dialog, min_since: "2026-12-13" }]),
    )
    .mockResolvedValueOnce(
      Response.json({ detail: "Изменился источник" }, { status: 409 }),
    )
    .mockResolvedValueOnce(Response.json(state));
  render(<App />);
  await click("Попробовать демо");
  fireEvent.click(await screen.findByLabelText("Настроить Группа"));
  await click("Все темы");
  const date = screen.getByLabelText(/Начиная с/) as HTMLInputElement;
  expect(date.min).toEqual("2026-12-13");
  expect(date.value).toEqual(date.min);
  await click("Применить");
  await click("Добавить 1");
  await screen.findByText("Открыть заново");
  expect(
    JSON.parse(String(requests.mock.calls[2][1]?.body)).selections[0],
  ).toMatchObject({
    selection_version: "sel-1",
    since: "2026-12-13",
  });
  expect(screen.queryByText("Применить")).toBeNull();
});
it.each([true, false])(
  "ends personal erase separately from session expiry, success=%s",
  async (ok) => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    requests
      .mockResolvedValueOnce(
        Response.json({ ...settingsState, mode: "personal" }),
      )
      .mockResolvedValueOnce(
        ok
          ? Response.json({ ok: true })
          : Response.json({ detail: "Ошибка удаления" }, { status: 500 }),
      );
    render(<App />);
    await click("Настройки");
    await click("Приватность");
    await click("Удалить все данные");
    await screen.findByText(ok ? "Данные удалены" : "Ошибка удаления");
    expect(requests.mock.calls.map(([url]) => url)).toEqual([
      "/api/state",
      "/api/erase",
    ]);
    if (ok) {
      await poll();
      expect(requests.mock.calls.length).toBe(2);
      expect(screen.queryByText("Повторить")).toBeNull();
    }
  },
);
it("resets demo through the reseeding route", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  requests
    .mockResolvedValueOnce(Response.json(settingsState))
    .mockResolvedValueOnce(Response.json({ ok: true }));
  render(<App />);
  await click("Настройки");
  await click("Приватность");
  await click("Сбросить демо");
  await click("Попробовать демо");
  expect(await screen.findByText("Группа")).toBeTruthy();
  expect(requests.mock.calls[1][0]).toBe("/api/demo/reset");
});
it.each(["source", "grant"])(
  "blocks topic 501 in %s without silently switching to the whole chat",
  async (flow) => {
    const topics = Array.from({ length: 600 }, (_, i) => ({
      id: String(i),
      title: "Тема " + i,
    }));
    const active = {
      ...allowed,
      selection_version: "sel-1",
      min_since: null,
      topic_ids: flow === "source" ? topics.slice(0, 500).map((t) => t.id) : [],
    };
    requests
      .mockResolvedValueOnce(Response.json({ ...state, sources: [active] }))
      .mockResolvedValueOnce(
        Response.json([{ ...dialog, topics, selected: true }]),
      );
    render(<App />);
    if (flow === "source") {
      await click("Группа");
      await click("Изменить источник");
    } else {
      await click("Настройки");
      await click("Доступ MCP");
      await screen.findByText("Тема 0");
      const buttons = screen.getAllByText(/^Тема [0-9]+$/);
      await act(async () => {
        for (const t of buttons.slice(0, 500)) t.click();
      });
    }
    expect(disabled("Тема 500")).toBe(true);
    expect(disabled("Тема 499")).toBe(false);
    await click("Тема 499");
    expect(disabled("Тема 500")).toBe(false);
  },
  12000,
);

it.each([
  [true, "synthetic", true],
  [false, "synthetic", false],
  [true, "", false],
] as const)(
  "sets embedded for iframe=%s with signed launch=%s only",
  async (iframe, initData, expected) => {
    if (iframe)
      vi.spyOn(window, "self", "get").mockReturnValue(
        {} as Window & typeof globalThis,
      );
    vi.stubGlobal("Telegram", {
      WebApp: {
        initData,
        isVersionAtLeast: () => false,
        onEvent: vi.fn(),
        offEvent: vi.fn(),
        colorScheme: "light",
        viewportStableHeight: 740,
      },
    });
    const challenge = () =>
      Response.json({ detail: "Войдите" }, { status: 401 });
    requests
      .mockResolvedValueOnce(challenge())
      .mockResolvedValueOnce(
        Response.json({ mode: initData ? "personal" : "demo" }),
      )
      .mockResolvedValueOnce(challenge());
    render(<App />);
    const alert = await screen.findByRole("alert");
    expect(JSON.parse(String(requests.mock.calls[1][1]?.body))).toEqual({
      init_data: initData,
      ...(expected ? { embedded: true } : {}),
    });
    if (initData) expect(alert.textContent).toMatch(/приложении Telegram/);
    expect(requests.mock.calls.length).toBe(3);
  },
);

it.each([false, true])(
  "refuses a stale catalog when selected=%s",
  async (selected) => {
    const item = { ...allowed, selection_version: "old", min_since: null };
    requests
      .mockResolvedValueOnce(Response.json({ ...state, sources: [item] }))
      .mockResolvedValueOnce(
        Response.json([{ ...dialog, selected, selection_version: "new" }]),
      );
    render(<App />);
    await click("Добавить");
    await click("Группа");
    expect(screen.queryByText("Сохранить")).toBeNull();
    await click("Открыть заново");
    await screen.findByText("Группа");
    expect(requests.mock.calls.map(([url]) => url)).toEqual([
      "/api/state",
      "/api/catalog",
      "/api/state",
      "/api/catalog",
    ]);
  },
);
it("does not offer an example from not-yet-loaded demo history", async () => {
  requests.mockResolvedValueOnce(
    Response.json({
      ...state,
      sources: [{ ...allowed, status: "loading", id: "practice" }],
    }),
  );
  render(<App />);
  await click("Спросить");
  expect(screen.queryByText("Попробуйте спросить")).toBeNull();
});

it("blocks accidental replacement when the catalog now shows a previously absent selection", async () => {
  requests
    .mockResolvedValueOnce(Response.json(state))
    .mockResolvedValueOnce(Response.json([{ ...dialog, selected: true }]));
  render(<App />);
  await click("Попробовать демо");
  await click("Группа");
  expect(screen.queryByText("Сохранить")).toBeNull();
  expect(screen.getByText("Открыть заново")).toBeTruthy();
});

const originalSource = { ...allowed, selection_version: "original" };
const replacement = {
  ...originalSource,
  selection_version: "replacement",
  title: "Новый чат",
};
const sourceState = (source: typeof originalSource) =>
  Response.json({ ...state, sources: [source] });
const catalogResponse = () =>
  Response.json([{ ...dialog, selected: true, selection_version: "original" }]);
it.each([
  ["delete", "Удалить источник"],
  ["pause", "Приостановить"],
  ["resume", "Возобновить"],
])(
  "binds %s to the displayed revision, refreshes on conflict and never replays",
  async (action, title) => {
    requests
      .mockResolvedValueOnce(
        sourceState({
          ...originalSource,
          status: action === "resume" ? "paused" : "ready",
        }),
      )
      .mockResolvedValueOnce(catalogResponse())
      .mockResolvedValueOnce(
        sourceState({
          ...originalSource,
          status: action === "resume" ? "paused" : "ready",
          indexed: 5,
        }),
      )
      .mockResolvedValueOnce(
        Response.json({ detail: "Источник изменился" }, { status: 409 }),
      )
      .mockResolvedValueOnce(sourceState(replacement))
      .mockResolvedValueOnce(sourceState(replacement));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<App />);
    await click("Группа");
    await poll();
    await click(title);
    await screen.findByText("Источник изменился");
    expect(screen.queryByText("Удалить источник")).toBeNull();
    await click("Открыть заново");
    await screen.findByText("Новый чат");
    const posts = requests.mock.calls.filter(
      ([, init]) => init?.method === "POST",
    );
    expect(posts).toHaveLength(1);
    expect(posts[0][0]).toBe("/api/sources/a/" + action);
    expect(JSON.parse(String(posts[0][1]?.body))).toEqual({
      selection_version: "original",
    });
  },
);
it("requires a fresh selection if polling detects a replacement even with identical metadata", async () => {
  requests
    .mockResolvedValueOnce(sourceState(originalSource))
    .mockResolvedValueOnce(catalogResponse())
    .mockResolvedValueOnce(
      sourceState({ ...originalSource, selection_version: "new" }),
    );
  render(<App />);
  await click("Группа");
  await poll();
  expect(screen.queryByText("Удалить источник")).toBeNull();
  expect(screen.queryByText("Приостановить")).toBeNull();
  expect(screen.getByText("Открыть заново")).toBeTruthy();
});
it("uses the freshly displayed paused revision for an explicit resume", async () => {
  requests
    .mockResolvedValueOnce(sourceState(originalSource))
    .mockResolvedValueOnce(catalogResponse())
    .mockResolvedValueOnce(Response.json({ ok: true }))
    .mockResolvedValueOnce(
      sourceState({
        ...originalSource,
        status: "paused",
        selection_version: "paused",
      }),
    );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<App />);
  await click("Группа");
  await click("Приостановить");
  await click("Возобновить");
  await screen.findByText("Не удалось сохранить");
  expect(
    requests.mock.calls
      .filter(([, init]) => init?.method === "POST")
      .map(([, init]) => JSON.parse(String(init?.body)).selection_version),
  ).toEqual(["original", "paused"]);
});

it("keeps the original deletion revision when a poll begins during confirmation", async () => {
  requests
    .mockResolvedValueOnce(sourceState(originalSource))
    .mockResolvedValueOnce(catalogResponse())
    .mockResolvedValueOnce(sourceState(replacement))
    .mockResolvedValueOnce(
      Response.json({ detail: "Подтверждение устарело" }, { status: 409 }),
    )
    .mockResolvedValueOnce(sourceState(replacement));
  vi.spyOn(window, "confirm").mockImplementation(() => {
    document.dispatchEvent(new Event("visibilitychange"));
    return true;
  });
  render(<App />);
  await click("Группа");
  await click("Удалить источник");
  await screen.findByText("Подтверждение устарело");
  expect(requests.mock.calls.map(([url]) => url)).toEqual([
    "/api/state",
    "/api/catalog",
    "/api/state",
    "/api/sources/a/delete",
    "/api/state",
  ]);
  expect(JSON.parse(String(requests.mock.calls[3][1]?.body))).toEqual({
    selection_version: "original",
  });
  expect(screen.queryByText("Удалить источник")).toBeNull();
});

it("distinguishes signing into Sova from access to Telegram chats", async () => {
  requests.mockResolvedValueOnce(
    Response.json({
      ...state,
      mode: "personal",
      connected: false,
      settings: { retention_days: 90 },
    }),
  );
  render(<App />);
  expect(
    await screen.findByText("Вы вошли в Сову. Чаты ещё не подключены."),
  ).toBeTruthy();
  await click("Как подключить чаты");
  expect(
    screen.getByText(/Вход в Сову не открывает доступ к переписке/),
  ).toBeTruthy();
  expect(screen.getByText(/Никому не передавайте коды и пароль/)).toBeTruthy();
  expect(requests.mock.calls.map(([url]) => url)).toEqual(["/api/state"]);
});

it("keeps the catalog one tap away for a connected owner with no sources", async () => {
  requests.mockResolvedValueOnce(Response.json({ ...state, mode: "personal" }));
  render(<App />);
  await click("Выбрать чаты");
  expect(await screen.findByLabelText("Настроить Группа")).toBeTruthy();
  expect(screen.queryByText("Как подключить чаты")).toBeNull();
});

it("keeps a visible stale-state warning until a successful local refresh", async () => {
  const data = {
    ...state,
    mode: "personal",
    home_setup: { revision: "v1", model: null, bot: null, timezone: "UTC" },
    home_notifications: "off",
    study_archive: true,
  };
  requests.mockImplementation(async () => Response.json(data));
  render(<App />);
  expect(await screen.findByText("Выбрать чаты")).toBeTruthy();
  requests.mockRejectedValueOnce(new TypeError("disconnected"));
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(await screen.findByText(/Данные могут устареть/)).toBeTruthy();
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(screen.queryByText(/Данные могут устареть/)).toBeNull();
  expect(screen.queryByText(/Сервер недоступен/)).toBeNull();
});

it("refreshes local provider usage immediately on opening settings without waiting for a poll", async () => {
  const data = {
    ...state,
    mode: "personal",
    sources: [selected],
    home_setup: {
      revision: "v1",
      model: { questions: true, digests: true, background: "off", daily: 300 },
      bot: null,
      timezone: "UTC",
    },
    home_notifications: "off",
    study_archive: true,
    study_writer: {
      origin: "https://example.test",
      model: "model",
      effort: "none",
    },
    home_usage: {
      status: "ready",
      review_status: "off",
      worker: true,
      used: 1,
      limit: 300,
      tokens: 25,
    },
  };
  vi.spyOn(window, "setInterval").mockReturnValue(1);
  requests
    .mockResolvedValueOnce(Response.json(data))
    .mockResolvedValueOnce(
      Response.json({ ...data, home_usage: { ...data.home_usage, used: 3 } }),
    );
  render(<App />);
  await click("Настройки");
  expect(await screen.findByText("3 из 300")).toBeTruthy();
  expect(requests.mock.calls.map(([url]) => url)).toEqual([
    "/api/state",
    "/api/state",
  ]);
});
