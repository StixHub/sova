import { afterEach, beforeEach, it, expect, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import App from "./App";
const a = {
  id: "a",
  title: "Лекции",
  selection_version: "aa",
  selected: false,
  allowed: true,
  topics: [],
  kind: "group",
  min_since: "2026-12-15",
  status: "ready",
  topic_ids: [],
  indexed: 1,
  model_allowed: true,
  delivery_allowed: true,
};
const b = {
  ...a,
  id: "b",
  title: "Семинары",
  selection_version: "bb",
  min_since: null,
};
const folder = { id: "f", title: "ВШЭ", source_ids: ["a", "b"], version: "v1" };
const initial = {
  connected: true,
  mode: "demo",
  sources: [a, b],
  folders: [folder],
  settings: {},
  grants: [],
  digests: [],
  now: "2026-12-20T11:00:00Z",
};
let state: typeof initial;
let catalog:
  | ((typeof a | typeof b) & {
      username?: string;
      archived?: boolean;
      bot?: boolean;
    })[]
  | undefined;
let catalogs = 0;
const post = vi.fn();
beforeEach(() => {
  catalog = undefined;
  catalogs = 0;
  state = structuredClone(initial);
  vi.stubGlobal("scrollTo", vi.fn());
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    if (init.body) {
      const response = post(path, JSON.parse(String(init.body)));
      if (response) return response;
      if (path === "/api/preview" || path === "/api/ask")
        return Response.json({
          mode: "demo",
          text: "Срок сдачи",
          sources: [],
          conversation_id: "c",
          turn_id: "t",
        });
      return Response.json({ ok: true });
    }
    if (path === "/api/history" || path === "/api/conversations")
      return Response.json([]);
    if (path === "/api/catalog") {
      catalogs++;
      return Response.json(
        catalog ?? [a, b, { ...b, id: "c", title: "Закрыто", allowed: false }],
      );
    }
    return Response.json(state);
  });
});
afterEach(() => {
  cleanup();
  sessionStorage.clear();
  post.mockReset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});
const press = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));
const change = (name: string, value: string) =>
  fireEvent.change(screen.getByLabelText(name), { target: { value } });
const choose = async (name: string) =>
  fireEvent.click(await screen.findByRole("checkbox", { name }));
const poll = async () =>
  act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
it("opens only the release history shortcut after login and returns home", async () => {
  history.replaceState(null, "", "/?view=history");
  render(<App />);
  await screen.findByText("Выпусков пока нет");
  await press("Назад");
  await screen.findByText("Спросить");
});
it("distinguishes the bot chat from questions in the personal catalog", async () => {
  state.mode = "personal";
  render(<App />);
  await press("Добавить");
  await screen.findByText(/Telegram видит переписку с ботом/);
  expect(
    screen.getByText(/Вопросы из Mini App в чат с ботом не отправляются/),
  ).toBeTruthy();
});
function studySources() {
  state.mode = "personal";
  Object.assign(state, { study_archive: true });
  catalog = state.sources.map((s) => ({ ...s, selected: true }));
}
function accountSources() {
  studySources();
  Object.assign(state, { account_catalog: { count: 4213, status: "ready" } });
  catalog = [
    ...catalog!,
    ...Array.from({ length: 4200 }, (_, i) => ({
      ...b,
      id: "p" + i,
      title: (i < 90 ? "Семинар ФКН " : "Просто группа ") + i,
      selection_version: "v" + i,
    })),
    {
      ...a,
      id: "z",
      title: "Вышка · Отчёт №9",
      kind: "channel",
      username: "Hse_Notice",
      archived: true,
    },
    { ...b, id: "k", title: "Лена", kind: "private", username: "Lena_dev" },
    {
      ...a,
      id: "s",
      title: "Сова",
      kind: "private",
      bot: true,
      username: "SampleArchiveBot",
    },
  ];
}
it("indexes the whole Telegram catalog locally without rendering it all", async () => {
  accountSources();
  render(<App />);
  await press("Источники");
  await press("Добавить источник");
  await screen.findByLabelText("Поиск чатов");
  expect(document.querySelectorAll(".catalog-item").length).toBeLessThanOrEqual(
    60,
  );
  for (const q of ["отчет ВЫШ", "@hse_n", "hse_notice", "вышка", "dsirf"]) {
    change("Поиск чатов", q);
    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
    expect(screen.getByText("Вышка · Отчёт №9")).toBeTruthy();
  }
  await choose("Вышка · Отчёт №9");
  change("Поиск чатов", "семинар фкн");
  await press("Выбрать все");
  await press("Добавить 91");
  expect(post.mock.calls[0][1].selections).toHaveLength(91);
  expect(post.mock.calls[0][1].selections[0].dialog_id).toBe("z");
  expect(catalogs).toBe(1);
});
it("filters by Telegram chat type and archive without losing a selection", async () => {
  accountSources();
  render(<App />);
  await press("Источники");
  await press("Добавить источник");
  await press("Личные");
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  await choose("Лена");
  await press("Боты");
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  expect(screen.getByText("Сова")).toBeTruthy();
  await press("Архив");
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  await choose("Вышка · Отчёт №9");
  await press("Каналы");
  expect(
    screen.getByRole("checkbox", { name: "Вышка · Отчёт №9" }).ariaChecked,
  ).toBe("true");
  await press("Все");
  await press("Показать ещё");
  expect(document.querySelectorAll(".catalog-item").length).toBeGreaterThan(60);
  await press("Добавить 2");
  expect(
    post.mock.calls[0][1].selections.map(
      (s: { dialog_id: string }) => s.dialog_id,
    ),
  ).toEqual(["k", "z"]);
  expect(catalogs).toBe(1);
});
it("offers folders instead of an unusable batch form for a complete study archive", async () => {
  studySources();
  render(<App />);
  await press("Источники");
  await press("Добавить источник");
  await screen.findByText("Все чаты учебного архива уже в Сове");
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByText("Добавить чаты")).toBeNull();
  await press("Новая папка");
  expect(await screen.findByLabelText("Название папки")).toHaveProperty(
    "value",
    "",
  );
  expect(await screen.findByRole("checkbox", { name: a.title })).toHaveProperty(
    "disabled",
    false,
  );
  expect(post).not.toHaveBeenCalled();
});
it("offers existing chats for a study folder when nothing new can be connected", async () => {
  studySources();
  state.folders[0].source_ids = [a.id];
  render(<App />);
  await press("Источники");
  await press("ВШЭ");
  await press("Добавить");
  await press("Выбрать чаты для папки");
  expect(await screen.findByLabelText("Название папки")).toHaveProperty(
    "value",
    "ВШЭ",
  );
  expect(await screen.findByRole("checkbox", { name: a.title })).toHaveProperty(
    "ariaChecked",
    "true",
  );
  expect(await screen.findByRole("checkbox", { name: b.title })).toHaveProperty(
    "ariaChecked",
    "false",
  );
  await choose(b.title);
  expect(screen.getByRole("checkbox", { name: b.title })).toHaveProperty(
    "ariaChecked",
    "true",
  );
  expect(post).not.toHaveBeenCalled();
});
it("still allows a removed study chat to be selected again", async () => {
  studySources();
  state.sources = [a];
  catalog = [{ ...a, selected: true }, b];
  render(<App />);
  await press("Источники");
  await press("Добавить источник");
  await choose(b.title);
  expect(screen.getByRole("button", { name: "Добавить 1" })).toHaveProperty(
    "disabled",
    false,
  );
  expect(screen.queryByText("Все чаты учебного архива уже в Сове")).toBeNull();
});
it("limits overflow cues to hidden folders and keeps the selected edge clear", async () => {
  render(<App />);
  await press("Источники");
  const strip = screen.getByRole("group", { name: "Папки" });
  const active = screen.getByRole("button", { name: "Все чаты" });
  Object.defineProperties(strip, {
    scrollWidth: { value: 500 },
    clientWidth: { value: 300 },
  });
  vi.spyOn(strip, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, 0, 300, 44),
  );
  vi.spyOn(active, "getBoundingClientRect").mockImplementation(
    () => new DOMRect(-strip.scrollLeft, 0, 100, 44),
  );
  fireEvent.scroll(strip);
  expect(strip.hasAttribute("data-more-left")).toBe(false);
  expect(strip.hasAttribute("data-more-right")).toBe(true);
  strip.scrollLeft = 10;
  fireEvent.scroll(strip);
  expect(strip.hasAttribute("data-more-left")).toBe(false);
  strip.scrollLeft = 200;
  fireEvent.scroll(strip);
  expect(strip.hasAttribute("data-more-left")).toBe(true);
  expect(strip.hasAttribute("data-more-right")).toBe(false);
});
it("collects filtered chats, clamps dates, skips denied rows and creates a folder atomically", async () => {
  state.sources = [];
  state.folders = [];
  render(<App />);
  await press("Попробовать демо");
  await screen.findByRole("heading", { name: "Выбор чатов" });
  expect(
    (screen.getByRole("button", { name: "Добавить чаты" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  await choose(a.title);
  change("Поиск чатов", "Сем");
  await press("Выбрать все");
  change("Поиск чатов", "");
  await press("Новая папка");
  change("Название папки", "Учёба");
  await press("Добавить 2");
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith("/api/sources/batch", {
      folder_title: "Учёба",
      selections: [
        {
          dialog_id: "a",
          selection_version: "aa",
          since: "2026-12-15",
          topic_ids: [],
          label: "",
          context: "",
        },
        {
          dialog_id: "b",
          selection_version: "bb",
          since: "2026-11-20",
          topic_ids: [],
          label: "",
          context: "",
        },
      ],
    }),
  );
});
it("updates the folder against displayed revisions and filters the source list", async () => {
  state.folders[0].source_ids = ["a"];
  render(<App />);
  await press("Источники");
  await press("ВШЭ");
  expect(screen.queryByText(b.title)).toBeNull();
  await press("Изменить папку");
  change("Название папки", "Учёба");
  await choose(b.title);
  await press("Сохранить");
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith("/api/folders/f", {
      title: "Учёба",
      source_ids: ["a", "b"],
      version: "v1",
      selection_versions: { a: "aa", b: "bb" },
    }),
  );
});
it("does not submit a folder against a replaced source", async () => {
  render(<App />);
  await press("Источники");
  await press("ВШЭ");
  await press("Изменить папку");
  state.sources[0].selection_version = "replaced";
  await poll();
  expect(disabled("Сохранить")).toBe(true);
  await press("Убрать изменённые");
  expect(
    screen
      .getByRole("checkbox", { name: b.title })
      .getAttribute("aria-checked"),
  ).toBe("true");
  expect(post).not.toHaveBeenCalled();
});
it("freezes an editable digest subset and explains demo delivery", async () => {
  render(<App />);
  await press("Дайджесты");
  await press("Создать дайджест");
  await press("ВШЭ");
  await choose(b.title);
  state.folders[0].source_ids = ["b"];
  await poll();
  expect(screen.getByText(/Без отправки в Telegram/)).toBeTruthy();
  await press("Сохранить");
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/api/digests",
      expect.objectContaining({ delivery: "notice", source_ids: ["a"] }),
    ),
  );
});
it("removes a folder without removing its chats", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<App />);
  await press("Источники");
  await press("ВШЭ");
  await press("Изменить папку");
  await press("Удалить папку");
  expect(confirm).toHaveBeenCalledWith(
    expect.stringContaining("чаты сохранятся"),
  );
  expect(post.mock.calls).toEqual([
    ["/api/folders/f/delete", { version: "v1" }],
  ]);
});
it("creates a folder with only the selected source versions", async () => {
  render(<App />);
  await press("Источники");
  await press("Новая папка");
  change("Название папки", "Группа");
  await choose(b.title);
  await press("Сохранить");
  expect(post.mock.calls).toEqual([
    [
      "/api/folders",
      { title: "Группа", source_ids: ["b"], selection_versions: { b: "bb" } },
    ],
  ]);
});
it("preserves other selections while editing and refuses a stale batch folder", async () => {
  state.sources = [];
  state.folders[0].source_ids = [];
  render(<App />);
  await press("Попробовать демо");
  await choose(a.title);
  await press("Настроить Семинары");
  change("Контекст", "Сдача");
  await press("Применить");
  change("Папка", "id:f");
  state.folders[0].version = "v2";
  await poll();
  expect(
    (
      (await screen.findByRole("button", {
        name: "Добавить 2",
      })) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  change("Папка", "");
  change("Папка", "id:f");
  await press("Добавить 2");
  expect(post.mock.calls[0][1]).toMatchObject({
    folder_id: "f",
    folder_version: "v2",
    selections: [{ dialog_id: "a" }, { dialog_id: "b", context: "Сдача" }],
  });
});
it("keeps the submitted source scope visible when a picked folder changes", async () => {
  render(<App />);
  await press("Дайджесты");
  await press("Создать дайджест");
  await press("ВШЭ");
  state.folders[0].source_ids = ["b"];
  state.folders[0].version = "v2";
  await poll();
  expect(
    screen.getByRole("button", { name: "ВШЭ" }).getAttribute("aria-pressed"),
  ).toBe("false");
  expect(
    screen
      .getByRole("checkbox", { name: a.title })
      .getAttribute("aria-checked"),
  ).toBe("true");
});
it("only accepts the fixed history deep link", async () => {
  history.replaceState(null, "", "/?view=https://example.invalid/");
  render(<App />);
  await screen.findByText("Спросить");
  expect(screen.queryByRole("heading", { name: "Выпуски" })).toBeNull();
});
it("uses the English brand for English browser language and keeps Russian UI", async () => {
  vi.spyOn(navigator, "language", "get").mockReturnValue("en-GB");
  state.sources = [];
  render(<App />);
  await screen.findByText("Sova");
  expect(document.title).toEqual("Sova");
  await screen.findByText("Попробовать демо");
});
it("shows demo history without offering a real send", async () => {
  render(<App />);
  await press("Дайджесты");
  await press("Создать дайджест");
  expect(
    screen.queryByRole("switch", { name: "Присылать полный текст" }),
  ).toBeNull();
  expect(screen.getByText(/Без отправки в Telegram/)).toBeTruthy();
});
it("defaults to notice and shows the opted-in destination in both personal views", async () => {
  state.mode = "personal";
  render(<App />);
  await press("Дайджесты");
  await press("Создать дайджест");
  await press("ВШЭ");
  expect(screen.getByText(/только уведомление/)).toBeTruthy();
  fireEvent.click(
    screen.getByRole("switch", { name: "Присылать полный текст" }),
  );
  expect(screen.getByText(/Полный текст в личном чате с ботом/)).toBeTruthy();
  Object.assign(state, {
    digests: [
      {
        id: "d",
        title: "Утро",
        days: [2],
        time: "09:00",
        timezone: "UTC",
        enabled: true,
        source_ids: ["a", "b"],
        delivery: "text",
      },
    ],
  });
  await press("Сохранить");
  await screen.findByText("Утро");
  expect(screen.getByText(/Полный текст в личном чате с ботом/)).toBeTruthy();
});
it("requires a fresh choice if a digest source was replaced", async () => {
  render(<App />);
  await press("Дайджесты");
  await press("Создать дайджест");
  await press("ВШЭ");
  state.sources[0].selection_version = "other";
  await poll();
  expect(
    (screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  await press("ВШЭ");
  expect(
    (screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement)
      .disabled,
  ).toBe(false);
});
it("adds and removes filtered folder members without touching hidden or denied sources", async () => {
  state.sources.push(
    { ...b, id: "c", title: "Семинары 2", selection_version: "cc" },
    { ...b, id: "d", title: "Семинары 3", status: "blocked" },
  );
  render(<App />);
  await press("Источники");
  await press("ВШЭ");
  await press("Изменить папку");
  change("Поиск чатов", "Семинары");
  await press("Выбрать все");
  expect(
    screen
      .getByRole("checkbox", { name: "Семинары 2" })
      .getAttribute("aria-checked"),
  ).toBe("true");
  expect(
    screen
      .getByRole("checkbox", { name: "Семинары 3" })
      .getAttribute("aria-checked"),
  ).toBe("false");
  await press("Снять выбор");
  await press("Сохранить");
  expect(post.mock.calls[0][1]).toMatchObject({
    source_ids: ["a"],
    selection_versions: { a: "aa" },
  });
});
it("caps folder selection at 500 and keeps the home view compact", async () => {
  state.sources = Array.from({ length: 501 }, (_, n) => ({
    ...a,
    id: String(n),
    title: "Курс " + n,
  }));
  state.folders[0].source_ids = state.sources.slice(0, 499).map((s) => s.id);
  render(<App />);
  await screen.findByText("Курс 0");
  expect(screen.getAllByText(/^Курс /)).toHaveLength(5);
  await press("Источники");
  await press("ВШЭ");
  await press("Изменить папку");
  expect(
    (screen.getByRole("button", { name: "Выбрать все" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  change("Поиск чатов", "Курс 500");
  await press("Выбрать все");
  await press("Сохранить");
  expect(post.mock.calls[0][1].source_ids).toHaveLength(500);
  expect(post.mock.calls[0][1].source_ids).not.toContain("499");
});
it.each([
  ["en", "ru", "Sova"],
  ["ru", "en-US", "Сова"],
  ["fr", "de", "Сова"],
])(
  "resolves the brand for Telegram %s and browser %s",
  async (language, browser, expected) => {
    vi.spyOn(navigator, "language", "get").mockReturnValue(browser);
    vi.stubGlobal("Telegram", {
      WebApp: {
        initDataUnsafe: { user: { language_code: language } },
        isVersionAtLeast: () => false,
        onEvent: vi.fn(),
        offEvent: vi.fn(),
      },
    });
    render(<App />);
    expect(await screen.findByRole("heading", { name: expected })).toBeTruthy();
    expect(document.title).toBe(expected);
  },
);
async function openFolder(ids = ["a"]) {
  state.folders[0].source_ids = ids;
  render(<App />);
  await press("Источники");
  await press("ВШЭ");
}
it("keeps all chats unchanged and prevents unscoped shortcuts from empty folders", async () => {
  await openFolder([]);
  for (const name of ["Спросить", "Дайджест"])
    expect(
      (screen.getByRole("button", { name }) as HTMLButtonElement).disabled,
    ).toBe(true);
  await press("Добавить");
  expect(
    ((await screen.findByLabelText("Папка")) as HTMLSelectElement).value,
  ).toBe("id:f");
  await press("Назад");
  expect(
    screen.getByRole("button", { name: "ВШЭ" }).getAttribute("aria-pressed"),
  ).toBe("true");
  await press("Все чаты");
  expect(
    screen.getByRole("button", { name: "Добавить источник" }),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Дайджест" })).toBeNull();
});
it("pins the active folder version for quick add and blocks a deleted destination", async () => {
  state.sources = [{ ...a }];
  await openFolder();
  await press("Добавить");
  await choose(b.title);
  state.folders = [];
  await poll();
  expect(
    (screen.getByRole("button", { name: "Добавить 1" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  expect(post).not.toHaveBeenCalled();
});
it("starts a named editable digest with exactly the original folder members", async () => {
  await openFolder();
  await press("Дайджест");
  expect(screen.getByDisplayValue("ВШЭ · Утренняя сводка")).toBeTruthy();
  expect(screen.getByText(/В личном режиме бот/)).toBeTruthy();
  expect(
    screen
      .getByRole("checkbox", { name: b.title })
      .getAttribute("aria-checked"),
  ).toBe("false");
  state.folders[0].source_ids.push("b");
  state.folders[0].version = "v2";
  await poll();
  change("Название", "Дела");
  await press("Сохранить");
  expect(post.mock.calls[0][1]).toMatchObject({
    source_ids: ["a"],
    title: "Дела",
  });
});
it("gives dialog history the first Back and starts a fresh scoped question", async () => {
  await openFolder();
  await press("Спросить");
  await press("История");
  await screen.findByText("История диалогов");
  await press("Назад");
  expect(await screen.findByLabelText("Вопрос")).toBeTruthy();
  expect(document.querySelector("main > header")).toBeNull();
  change("Вопрос", "Когда?");
  await press("Спросить");
  await screen.findByText("Срок сдачи");
  expect(post.mock.calls[0][1]).toMatchObject({
    source_ids: ["a"],
    conversation_id: null,
  });
  await press("Назад");
  expect(
    screen.getByRole("button", { name: "ВШЭ" }).getAttribute("aria-pressed"),
  ).toBe("true");
});
it.each([true, false])(
  "scrolls only a fresh preview below the fold (%s)",
  async (below) => {
    const scroll = vi.fn();
    const original = HTMLElement.prototype.scrollIntoView;
    HTMLElement.prototype.scrollIntoView = scroll;
    try {
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
        new DOMRect(0, below ? window.innerHeight + 100 : 30, 200, 30),
      );
      await openFolder();
      await press("Дайджест");
      await press("Предпросмотр");
      await screen.findByRole("heading", { name: "Пример выпуска" });
      await poll();
      expect(scroll).toHaveBeenCalledTimes(below ? 1 : 0);
    } finally {
      HTMLElement.prototype.scrollIntoView = original;
    }
  },
);
it("Telegram Back closes history before leaving the folder dialog", async () => {
  let back = () => {};
  vi.stubGlobal("Telegram", {
    WebApp: {
      isVersionAtLeast: () => true,
      onEvent: vi.fn(),
      offEvent: vi.fn(),
      HapticFeedback: { selectionChanged: vi.fn() },
      BackButton: {
        show: vi.fn(),
        hide: vi.fn(),
        onClick: (fn: () => void) => {
          back = fn;
        },
        offClick: vi.fn(),
      },
    },
  });
  await openFolder();
  await press("Спросить");
  await press("История");
  await screen.findByText("История диалогов");
  act(() => back());
  expect(screen.getByLabelText("Вопрос")).toBeTruthy();
  act(() => back());
  expect(screen.getByText("Изменить папку")).toBeTruthy();
});
it("writes the exact folder and version from its shortcut", async () => {
  state.sources = [{ ...a }];
  await openFolder();
  await press("Добавить");
  await choose(b.title);
  await press("Добавить 1");
  expect(post.mock.calls[0][1]).toMatchObject({
    folder_id: "f",
    folder_version: "v1",
    selections: [{ dialog_id: "b" }],
  });
});
const disabled = (name: string) =>
  (screen.getByRole("button", { name }) as HTMLButtonElement).disabled;
it("pins exactly the selected versions on schedule create and preview", async () => {
  await openFolder();
  await press("Дайджест");
  await press("Предпросмотр");
  await screen.findByText("Срок сдачи");
  state.folders = [];
  await poll();
  await press("Сохранить");
  expect(
    post.mock.calls.map(([path, body]) => [path, body.selection_versions]),
  ).toEqual([
    ["/api/preview", { a: "aa" }],
    ["/api/digests", { a: "aa" }],
  ]);
});
it.each([false, true])(
  "sends selected revisions only for digest updates, delete=%s",
  async (remove) => {
    Object.assign(state, {
      digests: [
        {
          id: "d",
          title: "Утро",
          days: [2],
          time: "09:00",
          timezone: "UTC",
          enabled: true,
          source_ids: ["a", "b"],
          delivery: "notice",
          prompt: "",
        },
      ],
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<App />);
    await press("Дайджесты");
    fireEvent.click(await screen.findByText("Утро"));
    await choose(a.title);
    await press(remove ? "Удалить дайджест" : "Сохранить");
    expect(post.mock.calls[0]).toEqual(
      remove
        ? ["/api/digests/d/delete", {}]
        : [
            "/api/digests/d",
            expect.objectContaining({ selection_versions: { b: "bb" } }),
          ],
    );
  },
);
it.each(["Сохранить", "Предпросмотр"])(
  "refreshes stale revisions once and clears previous preview on %s conflict",
  async (action) => {
    await openFolder();
    await press("Дайджест");
    await press("Предпросмотр");
    await screen.findByText("Срок сдачи");
    state.sources[0].selection_version = "new";
    post.mockReturnValueOnce(
      Response.json({ detail: "Изменился чат" }, { status: 409 }),
    );
    await press(action);
    await screen.findByText(/Источники изменились/);
    expect(screen.queryByText("Срок сдачи")).toBeNull();
    expect(disabled("Сохранить")).toBe(true);
    expect(post.mock.calls).toHaveLength(2);
    expect(post.mock.calls[1][1].selection_versions).toEqual({ a: "aa" });
  },
);
it("keeps a folder draft on unrelated changes and pins later additions at selection time", async () => {
  await openFolder();
  await press("Изменить папку");
  change("Название папки", "Новая");
  state.sources[1].selection_version = "fresh";
  state.sources[1].status = "paused";
  await poll();
  expect(screen.getByDisplayValue("Новая")).toBeTruthy();
  await choose(b.title);
  await press("Сохранить");
  expect(post.mock.calls[0][1].selection_versions).toEqual({
    a: "aa",
    b: "fresh",
  });
});
it("keeps batch selections across an unrelated pause but detects newly added chats", async () => {
  state.sources = [{ ...a }];
  await openFolder();
  await press("Добавить");
  await choose(b.title);
  state.sources[0].status = "paused";
  state.sources[0].selection_version = "next";
  await poll();
  expect(disabled("Добавить 1")).toBe(false);
  state.sources.push(b);
  await poll();
  expect(disabled("Добавить 1")).toBe(true);
  expect(post).not.toHaveBeenCalled();
});
it("distinguishes removing filtered results from clearing the entire catalog selection", async () => {
  state.sources = [];
  render(<App />);
  await press("Попробовать демо");
  await press("Выбрать все");
  expect(screen.queryByText("Снять найденные")).toBeNull();
  change("Поиск чатов", "Сем");
  await press("Снять найденные");
  expect(disabled("Добавить 1")).toBe(false);
  await press("Снять все");
  expect(disabled("Добавить чаты")).toBe(true);
});
function largeScope() {
  state.sources.push(
    ...Array.from({ length: 6 }, (_, n) => ({
      ...b,
      id: "x" + n,
      title: "Курс " + n,
      selection_version: "v" + n,
      status: n === 1 ? "blocked" : "ready",
      model_allowed: n !== 2,
      delivery_allowed: n !== 3,
    })),
  );
}
it("bulk picks eligible search results only and preserves hidden digest sources", async () => {
  largeScope();
  state.mode = "personal";
  await openFolder();
  await press("Дайджест");
  fireEvent.click(
    screen.getByRole("switch", { name: "Присылать полный текст" }),
  );
  change("Поиск чатов", "Курс");
  await press("Выбрать все");
  change("Поиск чатов", "Курс 4");
  await press("Снять выбор");
  await press("Сохранить");
  expect(post.mock.calls[0][1].selection_versions).toEqual({
    a: "aa",
    x0: "v0",
    x5: "v5",
  });
});
it("never re-pins a replaced hidden member through bulk selection", async () => {
  largeScope();
  await openFolder();
  await press("Дайджест");
  change("Поиск чатов", "Курс");
  state.sources[0].selection_version = "new";
  await poll();
  await press("Выбрать все");
  expect(disabled("Сохранить")).toBe(true);
});
it("blocks a bulk schedule choice over 500 without truncating", async () => {
  state.sources.push(
    ...Array.from({ length: 500 }, (_, n) => ({
      ...b,
      id: "x" + n,
      title: "Курс " + n,
    })),
  );
  await openFolder();
  await press("Дайджест");
  change("Поиск чатов", "Курс");
  expect(disabled("Выбрать все")).toBe(true);
  await press("Сохранить");
  expect(post.mock.calls[0][1].source_ids).toEqual(["a"]);
});
it("continues guarding model recipient changes in bulk add", async () => {
  state.sources = [];
  render(<App />);
  await press("Попробовать демо");
  await choose(a.title);
  Object.assign(state, { model_config_version: "replaced" });
  await poll();
  expect(screen.queryByText("Добавить 1")).toBeNull();
  expect(screen.getByText("Открыть заново")).toBeTruthy();
});
it("keeps a modified folder draft but requires review of changed rights", async () => {
  await openFolder();
  await press("Изменить папку");
  await choose(b.title);
  state.sources[0].delivery_allowed = false;
  await poll();
  expect(disabled("Сохранить")).toBe(true);
  await press("Убрать изменённые");
  await press("Сохранить");
  expect(post.mock.calls[0][1].selection_versions).toEqual({ b: "bb" });
});
it("clears the last preview even when regeneration fails without a conflict", async () => {
  await openFolder();
  await press("Дайджест");
  await press("Предпросмотр");
  await screen.findByText("Срок сдачи");
  post.mockReturnValueOnce(
    Response.json({ detail: "Нет ответа" }, { status: 503 }),
  );
  await press("Предпросмотр");
  await screen.findByText("Нет ответа");
  expect(screen.queryByText("Срок сдачи")).toBeNull();
});
it("opens message search, release history and settings from the overview", async () => {
  render(<App />);
  await press("Найти сообщение");
  await screen.findByLabelText("Запрос");
  await press("Обзор");
  await press("Выпуски");
  await screen.findByText("Выпусков пока нет");
  await press("Назад");
  await press("Открыть настройки");
  await screen.findByRole("heading", { name: "Настройки" });
});
it("clears the catalog filter and returns focus without losing the selection", async () => {
  state.sources = [];
  render(<App />);
  await press("Попробовать демо");
  await choose(a.title);
  change("Поиск чатов", b.title);
  await press("Очистить поиск");
  expect(document.activeElement).toBe(screen.getByLabelText("Поиск чатов"));
  expect(
    screen
      .getByRole("checkbox", { name: a.title })
      .getAttribute("aria-checked"),
  ).toBe("true");
});

function unlinked() {
  studySources();
  Object.assign(state, {
    account_catalog: {
      count: 0,
      linked: false,
      status: "idle",
      revision: "r0",
    },
  });
}
function phone(platform: string) {
  const openTelegramLink = vi.fn();
  vi.stubGlobal("Telegram", {
    WebApp: {
      platform,
      openTelegramLink,
      isVersionAtLeast: () => false,
      onEvent: vi.fn(),
      offEvent: vi.fn(),
    },
  });
  return openTelegramLink;
}
it.each(["ios", "android"])(
  "guides %s through desktop pairing, then opens chat selection",
  async (platform) => {
    unlinked();
    const open = phone(platform);
    history.replaceState(null, "", "/?view=connect");
    render(<App />);
    await screen.findByText(/Откройте страницу подключения Совы в браузере/);
    expect(screen.queryByRole("img", { name: /QR-код/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Открыть бота" })).toBeNull();
    expect(post).not.toHaveBeenCalled();
    Object.assign(state, {
      account_catalog: {
        status: "pairing",
        linked: false,
        count: 0,
        revision: "r0",
      },
    });
    await poll();
    await screen.findByText(/Устройства → Подключить устройство/);
    expect(screen.queryByRole("button", { name: "Открыть бота" })).toBeNull();
    expect(open).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
    accountSources();
    await poll();
    await screen.findByLabelText("Поиск чатов");
    expect(post).not.toHaveBeenCalled();
  },
);
it("offers QR on the phone only if another device is available to scan", async () => {
  unlinked();
  phone("ios");
  post.mockImplementationOnce(() =>
    Response.json({ status: "qr", matrix: Array(33).fill("1".repeat(33)) }),
  );
  render(<App />);
  await press("Источники");
  expect(
    screen.queryByRole("button", { name: "Показать QR на этом экране" }),
  ).toBeNull();
  await press("Нет компьютера?");
  await screen.findByText(/одного телефона/i);
  expect(post).not.toHaveBeenCalled();
  await press("Показать QR на этом экране");
  await screen.findByRole("img", { name: /QR-код/ });
  await press("Отменить вход");
  await screen.findByText(/Откройте страницу подключения Совы в браузере/);
  expect(post.mock.calls.map((c) => c[0])).toEqual([
    "/api/account/begin",
    "/api/account/cancel",
  ]);
});
it("hides a QR immediately if the private tab leaves the foreground", async () => {
  unlinked();
  post.mockImplementation(() =>
    Response.json({ status: "qr", matrix: Array(33).fill("1".repeat(33)) }),
  );
  render(<App />);
  await press("Источники");
  await press("Подключить Telegram");
  await screen.findByRole("img", { name: /QR-код/ });
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByRole("img", { name: /QR-код/ })).toBeNull();
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  fireEvent(document, new Event("visibilitychange"));
  await screen.findByRole("img", { name: /QR-код/ });
  expect(post.mock.calls.map((c) => c[0])).toEqual([
    "/api/account/begin",
    "/api/account/check",
  ]);
});
it("opens the desktop connection screen from the bot without starting a session", async () => {
  unlinked();
  phone("tdesktop");
  history.replaceState(null, "", "/?view=connect");
  render(<App />);
  await screen.findByRole("button", { name: "Подключить Telegram" });
  expect(post).not.toHaveBeenCalled();
});
it("connects from Sources through a private QR, then opens the real picker", async () => {
  unlinked();
  const matrix = Array.from({ length: 33 }, () => "01".repeat(16) + "1");
  post.mockImplementation((p) =>
    p.startsWith("/api/account/")
      ? Response.json({ status: "qr", matrix })
      : undefined,
  );
  render(<App />);
  await press("Источники");
  expect(post).not.toHaveBeenCalled();
  await press("Подключить Telegram");
  await screen.findByRole("img", { name: "QR-код для входа в Telegram" });
  expect(post.mock.calls[0][0]).toBe("/api/account/begin");
  expect(post.mock.calls[0][1].tab).toMatch(/^[a-f0-9]{32}$/);
  expect(JSON.stringify(sessionStorage)).not.toContain(matrix[0]);
  Object.assign(state, {
    account_catalog: {
      count: 120,
      linked: true,
      status: "loading",
      revision: "r0",
    },
  });
  await poll();
  await screen.findByText(/Загружаем чаты/);
  expect(screen.queryByRole("img", { name: /QR-код/ })).toBeNull();
  accountSources();
  await poll();
  await screen.findByLabelText("Поиск чатов");
  change("Поиск чатов", "@Hse_notice");
  await choose("Вышка · Отчёт №9");
  await press("Добавить 1");
  expect(post.mock.calls.at(-1)?.[0]).toBe("/api/sources/batch");
});
it("cancel clears QR and never solicits a Telegram password", async () => {
  unlinked();
  post
    .mockImplementationOnce(() =>
      Response.json({ status: "qr", matrix: Array(33).fill("1".repeat(33)) }),
    )
    .mockImplementationOnce(() => Response.json({ status: "idle" }))
    .mockImplementationOnce(() => Response.json({ status: "two_factor" }));
  render(<App />);
  await press("Добавить");
  await press("Подключить Telegram");
  await screen.findByRole("img", { name: /QR-код/ });
  await press("Отменить вход");
  expect(screen.queryByRole("img", { name: /QR-код/ })).toBeNull();
  expect(post.mock.calls[1]).toEqual([
    "/api/account/cancel",
    post.mock.calls[0][1],
  ]);
  await press("Подключить Telegram");
  await screen.findByText(/двухэтапную проверку/);
  expect(document.querySelector('input[type="password"]')).toBeNull();
  await screen.findByText(/личном веб-клиенте Совы/);
  expect(screen.queryByText(/для Mac/)).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Подключить Telegram" }),
  ).toBeNull();
  expect(screen.queryByRole("img", { name: /QR-код/ })).toBeNull();
  expect(post).toHaveBeenCalledTimes(3);
});

it("follows an independent web login without creating another QR after two-factor", async () => {
  unlinked();
  post.mockImplementationOnce(() => Response.json({ status: "two_factor" }));
  render(<App />);
  await press("Источники");
  await screen.findByText(/облачный пароль/i);
  await press("Подключить Telegram");
  await screen.findByText(/двухэтапную проверку/);
  accountSources();
  await poll();
  await screen.findByLabelText("Поиск чатов");
  expect(post).toHaveBeenCalledTimes(1);
});

it("offers non-study starters when asking a question in a work folder", async () => {
  accountSources();
  Object.assign(state.sources[0], { live: true, archive: true });
  Object.assign(state.sources[1], { live: true, archive: true });
  render(<App />);
  await press("Спросить");
  await screen.findByText("Что нового?");
  expect(screen.queryByText("Что по учёбе?")).toBeNull();
});

it("batches on-screen avatars, keeps initials on missing photos and forgets photos on disconnect", async () => {
  accountSources();
  const account = {
    count: 2,
    status: "ready",
    linked: true,
    updated_at: "2026-12-23T12:00:00Z",
    revision: "a".repeat(64),
  };
  Object.assign(state, { account_catalog: account });
  const visible = new Map<Element, (show: boolean) => void>();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      callback: (rows: { target: Element; isIntersecting: boolean }[]) => void;
      constructor(
        cb: (rows: { target: Element; isIntersecting: boolean }[]) => void,
      ) {
        this.callback = cb;
      }
      observe(target: Element) {
        visible.set(target, (show) =>
          this.callback([{ target, isIntersecting: show }]),
        );
      }
      unobserve(target: Element) {
        visible.delete(target);
      }
      disconnect() {
        visible.clear();
      }
    },
  );
  const image = "/9j/2Q==";
  post.mockImplementation((path) =>
    path === "/api/avatars" ? Response.json({ a: image }) : undefined,
  );
  const { container } = render(<App />);
  await screen.findByText("Лекции");
  const tiles = Array.from(container.querySelectorAll(".avatar"));
  expect(tiles.length).toBe(2);
  expect(post).not.toHaveBeenCalledWith("/api/avatars", expect.anything());
  act(() => tiles.forEach((tile) => visible.get(tile)?.(true)));
  await waitFor(() =>
    expect(tiles[0].querySelector("img")?.src).toBe(
      "data:image/jpeg;base64," + image,
    ),
  );
  expect(tiles[1].querySelector("img")).toBeNull();
  expect(tiles[1].textContent).toBe("С");
  expect(post.mock.calls.filter(([path]) => path === "/api/avatars")).toEqual([
    [
      "/api/avatars",
      {
        small: true,
        revision: account.revision,
        updated_at: account.updated_at,
        source_ids: ["a", "b"],
      },
    ],
  ]);
  Object.assign(state, {
    account_catalog: { ...account, linked: false, status: "idle" },
  });
  await poll();
  await waitFor(() =>
    expect(container.querySelector(".avatar img")).toBeNull(),
  );
  expect(container.querySelector(".avatar")?.textContent).toBe("Л");
});

it("loads the owner's own photo only in settings and drops it when the session ends", async () => {
  accountSources();
  const account = {
    count: 2,
    status: "ready",
    linked: true,
    updated_at: "2026-12-23T12:00:00Z",
    revision: "a".repeat(64),
  };
  Object.assign(state, { account_catalog: account });
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(
        private callback: (
          rows: { target: Element; isIntersecting: boolean }[],
        ) => void,
      ) {}
      observe(target: Element) {
        if (target.closest(".vk-profile"))
          this.callback([{ target, isIntersecting: true }]);
      }
      unobserve() {}
      disconnect() {}
    },
  );
  const image = "/9j/2Q==";
  post.mockImplementation((path) =>
    path === "/api/avatars"
      ? Response.json({ "profile/self": image })
      : undefined,
  );
  const { container } = render(<App />);
  await screen.findByText("Лекции");
  expect(post).not.toHaveBeenCalledWith("/api/avatars", expect.anything());
  await press("Открыть настройки");
  const photo = () =>
    container.querySelector<HTMLImageElement>(".vk-profile img");
  await waitFor(() =>
    expect(photo()?.src).toBe("data:image/jpeg;base64," + image),
  );
  expect(post).toHaveBeenCalledWith("/api/avatars", {
    small: true,
    revision: account.revision,
    updated_at: account.updated_at,
    source_ids: ["profile/self"],
  });
  Object.assign(state, {
    account_catalog: { ...account, linked: false, status: "idle" },
  });
  await poll();
  await waitFor(() => expect(photo()).toBeNull());
  expect(container.querySelector(".vk-profile svg")).toBeTruthy();
});

it("explains the batch limit before selection and filters out existing chats", async () => {
  accountSources();
  render(<App />);
  await press("Добавить");
  await screen.findByText(/За раз можно добавить до 500/);
  expect(screen.getByText(/Уже добавлено · 2/)).toBeTruthy();
  await press("Только новые");
  expect(screen.queryByText("Лекции")).toBeNull();
  change("Поиск чатов", "семинар фкн");
  await press("Выбрать все");
  await press("Добавить 90");
  expect(post.mock.calls[0][1].selections).toHaveLength(90);
});

it("bounds the source list and still searches past its first page", async () => {
  state.sources = Array.from({ length: 400 }, (_, n) => ({
    ...a,
    id: String(n),
    title: "Проект " + n,
  }));
  render(<App />);
  await press("Источники");
  await screen.findByText("Проект 0");
  expect(screen.getAllByText(/^Проект /).length).toBeLessThan(60);
  await press("Показать ещё");
  expect(screen.getAllByText(/^Проект /).length).toBeGreaterThan(60);
  change("Поиск по источникам", "Проект 399");
  expect(screen.getByText("Проект 399")).toBeTruthy();
});
