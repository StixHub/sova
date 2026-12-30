import { afterEach, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { Session } from "./ui";
import { Explore, Evidence, Result } from "./Explore";
import type { Folder, State } from "./api";

const at = "2026-12-19T15:00:00Z";
const message = {
  id: "42",
  source_id: "x",
  topic_id: null,
  source_title: "Группа",
  author: "Иван",
  text: "Запись",
  sent_at: at,
  link: "https://t.me/c/123/42",
};
const answer = {
  mode: "ai" as const,
  text: "Первый ответ [1]",
  partial: false,
  sources: [message],
  conversation_id: "a",
  turn_id: "t",
  created_at: at,
};
const history = {
  id: "a",
  title: "О сроках",
  updated_at: at,
  source_ids: ["x", "y"],
  turn_count: 1,
};
const thread = {
  ...history,
  turns: [{ id: "t", question: "Когда?", answer, created_at: at }],
};
const state = {
  mode: "personal",
  settings: {},
  sources: ["x", "y"].map((id) => ({
    id,
    title: id,
    topic_ids: [],
    selection_version: "v-" + id,
  })),
  folders: [
    { id: "f", title: "Учёба", source_ids: ["x", "y"], version: "1" },
    { id: "e", title: "Пустая", source_ids: [], version: "2" },
  ],
} as unknown as State;
const fetcher = vi.fn<typeof fetch>();
const go = vi.fn();
function mount(node = <Explore ask />, data = state) {
  vi.stubGlobal("fetch", fetcher);
  return render(
    <Session.Provider
      value={{
        state: data,
        go,
        run: (fn) => void fn(),
        busy: false,
        dirty: vi.fn(),
        save: vi.fn(),
      }}
    >
      {node}
    </Session.Provider>,
  );
}
afterEach(() => {
  cleanup();
  sessionStorage.clear();
  fetcher.mockReset();
  go.mockReset();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
const click = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));
function ask(question: string) {
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: question },
  });
  click("Спросить");
}
function body(i: number) {
  return JSON.parse(String(fetcher.mock.calls[i][1]?.body));
}
it("keeps all turns and references through a real wait, failure and idempotent retry", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(
      Response.json({ ...answer, text: "Позже", turn_id: "u", sources: [] }),
    );
  mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  expect(body(0)).toMatchObject({
    conversation_id: null,
    source_ids: [],
    request_id: expect.stringMatching(/^[\da-f-]{36}$/),
  });
  ask("А завтра?");
  expect(screen.getByText("А завтра?")).toBeTruthy();
  expect(screen.getByRole("status").textContent).toMatch(/ответ/i);
  expect(screen.getByText("Группа")).toBeTruthy();
  await act(async () =>
    finish(Response.json({ detail: "Сбой" }, { status: 503 })),
  );
  expect(screen.getByText("Сбой")).toBeTruthy();
  click("Повторить");
  await screen.findByText("Позже");
  expect(body(2)).toEqual(body(1));
  expect(body(0)).not.toHaveProperty("selection_versions");
  expect(body(0)).not.toHaveProperty("parent_turn_id");
  expect(body(1)).toMatchObject({ conversation_id: "a", parent_turn_id: "t" });
  expect(body(1).request_id).not.toBe(body(0).request_id);
  expect(screen.getByText("Когда?")).toBeTruthy();
  expect(screen.getByText(/Первый ответ/)).toBeTruthy();
  expect(JSON.stringify(sessionStorage)).not.toContain("Когда");
});
it("switches scopes without leaking late answers or widening an empty folder", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(
      Response.json({ ...answer, text: "Другой", conversation_id: "b" }),
    );
  mount();
  const select = screen.getByLabelText("Область поиска");
  expect(
    screen
      .queryByRole("option", { name: /Пустая/ })
      ?.hasAttribute("disabled") ?? true,
  ).toBe(true);
  fireEvent.change(select, { target: { value: "folder:f" } });
  ask("Оба?");
  expect(body(0).source_ids).toEqual(["x", "y"]);
  fireEvent.change(select, { target: { value: "source:y" } });
  ask("Один?");
  expect(body(1)).toMatchObject({ source_ids: ["y"], conversation_id: null });
  await screen.findByText("Другой");
  await act(async () => finish(Response.json(answer)));
  expect(screen.queryByText(/Первый ответ/)).toBeNull();
  expect(screen.queryByText("Оба?")).toBeNull();
});
it("resumes a selected conversation from the server and confirms delete and clear", async () => {
  const confirm = vi
    .spyOn(window, "confirm")
    .mockReturnValueOnce(true)
    .mockReturnValueOnce(false)
    .mockReturnValue(true);
  fetcher
    .mockResolvedValueOnce(Response.json([history]))
    .mockResolvedValueOnce(Response.json(thread))
    .mockResolvedValueOnce(Response.json(thread))
    .mockResolvedValueOnce(Response.json([history]))
    .mockResolvedValueOnce(Response.json({ ok: true }))
    .mockResolvedValueOnce(Response.json([history]))
    .mockResolvedValueOnce(Response.json({ ok: true }));
  const first = mount();
  click("История");
  fireEvent.click(await screen.findByText(history.title));
  await screen.findByText(/Первый ответ/);
  first.unmount();
  mount();
  await screen.findByText("Когда?");
  expect(fetcher.mock.calls[2][0]).toBe("/api/conversations/a");
  click("Новый диалог");
  expect(screen.queryByText("Когда?")).toBeNull();
  click("История");
  await screen.findByText(history.title);
  click("Удалить диалог «О сроках»");
  expect(fetcher).toHaveBeenCalledTimes(4);
  click("Удалить диалог «О сроках»");
  await screen.findByText("О сроках");
  expect(fetcher.mock.calls[4][0]).toBe("/api/conversations/a/delete");
  await screen.findByRole("button", { name: "Очистить историю" });
  click("Очистить историю");
  expect(confirm).toHaveBeenCalledTimes(4);
  expect(fetcher.mock.calls[6][0]).toBe("/api/conversations/clear");
  await screen.findByLabelText("Вопрос");
});
it.each(["digest", "search", "chat", "context"])(
  "opens %s Telegram references directly and keeps context",
  async (kind) => {
    const openTelegramLink = vi.fn();
    vi.stubGlobal("Telegram", { WebApp: { openTelegramLink } });
    if (kind === "search")
      fetcher
        .mockResolvedValueOnce(Response.json([]))
        .mockResolvedValueOnce(Response.json([message]));
    if (kind === "context")
      fetcher.mockResolvedValueOnce(Response.json({ message, context: [] }));
    mount(
      kind === "context" ? (
        <Evidence message={message} />
      ) : kind === "search" ? (
        <Explore ask={false} />
      ) : (
        <Result answer={answer} digest={kind === "digest"} />
      ),
    );
    if (kind === "search") click("Показать последние сообщения");
    fireEvent.click(
      await screen.findByText(
        kind === "context" ? "Открыть в Telegram" : "Запись",
      ),
    );
    expect(openTelegramLink).toHaveBeenCalledWith(message.link);
    if (kind !== "context") {
      click("Контекст");
      expect(go).toHaveBeenCalledWith("Сообщение", { message });
    }
  },
);
it("retains a safe HTTPS fallback and sends demo and invalid links to context", () => {
  const view = mount(<Result answer={answer} />);
  const a = screen.getByText("Запись").closest("a")!;
  expect(a.href).toBe(message.link);
  expect(a.rel).toContain("noreferrer");
  view.unmount();
  for (const [mode, link] of [
    ["demo", message.link],
    ["personal", "https://t.me@evil.org/42"],
    ["personal", null],
  ] as const) {
    const item = { ...message, link };
    const test = mount(<Result answer={{ ...answer, sources: [item] }} />, {
      ...state,
      mode,
    });
    fireEvent.click(screen.getByText("Запись"));
    expect(go).toHaveBeenLastCalledWith("Сообщение", { message: item });
    test.unmount();
  }
});
it("refreshes a conflicted follow-up without repeating or losing the question", async () => {
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockResolvedValueOnce(
      Response.json({ detail: "Обновите историю" }, { status: 409 }),
    )
    .mockResolvedValueOnce(Response.json(changedThread))
    .mockResolvedValueOnce(
      Response.json({ ...answer, text: "Позже", turn_id: "u" }),
    );
  mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  ask("Потом?");
  await screen.findByText("Со второго экрана");
  expect(screen.getByDisplayValue("Потом?")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toMatch(/Проверьте/);
  expect(fetcher).toHaveBeenCalledTimes(3);
  expect(fetcher.mock.calls[2][0]).toBe("/api/conversations/a");
  click("Спросить");
  await screen.findByText("Позже");
  expect(body(3)).toMatchObject({
    conversation_id: "a",
    parent_turn_id: "other",
    question: "Потом?",
  });
  expect(body(3).request_id).not.toBe(body(1).request_id);
});
it("forgets a missing conversation without falling through to an unscoped question", async () => {
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockResolvedValueOnce(
      Response.json({ detail: "Нет доступа" }, { status: 404 }),
    );
  const first = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  first.unmount();
  mount();
  await screen.findByText("Нет доступа");
  expect(sessionStorage.length).toBe(0);
  expect(screen.queryByLabelText("Вопрос")).toBeNull();
});
it("offers a new conversation after 50 turns with the same explicit scope", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  fetcher
    .mockResolvedValueOnce(Response.json([history]))
    .mockResolvedValueOnce(
      Response.json({
        ...thread,
        turns: Array.from({ length: 50 }, (_, i) => ({
          ...thread.turns[0],
          id: String(i),
        })),
      }),
    )
    .mockResolvedValueOnce(Response.json(answer));
  mount();
  click("История");
  fireEvent.click(await screen.findByText(history.title));
  fireEvent.click(await screen.findByText(/Уже 50/));
  ask("Новый вопрос");
  expect(body(2)).toMatchObject({
    conversation_id: null,
    source_ids: ["x", "y"],
  });
  await screen.findByText(/Первый ответ/);
});
it("does not restore a pending answer after confirmed clear", async () => {
  let finish!: (r: Response) => void;
  vi.spyOn(window, "confirm").mockReturnValue(true);
  fetcher
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(Response.json([]))
    .mockResolvedValueOnce(Response.json({ ok: true }));
  mount();
  ask("Когда?");
  click("История");
  fireEvent.click(await screen.findByText("Очистить историю"));
  await screen.findByLabelText("Вопрос");
  await act(async () => finish(Response.json(answer)));
  expect(screen.queryByText("Группа")).toBeNull();
  expect(sessionStorage.length).toBe(0);
});
it("keeps the previous folder membership distinct from a changed folder", async () => {
  fetcher.mockResolvedValueOnce(Response.json(answer));
  const view = mount();
  fireEvent.change(screen.getByLabelText("Область поиска"), {
    target: { value: "folder:f" },
  });
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  view.rerender(
    <Session.Provider
      value={{
        state: {
          ...state,
          folders: [{ ...state.folders[0], source_ids: ["x"], version: "3" }],
        },
        go,
        run: vi.fn(),
        busy: false,
        dirty: vi.fn(),
        save: vi.fn(),
      }}
    >
      <Explore ask />
    </Session.Provider>,
  );
  expect(
    (screen.getByLabelText("Область поиска") as HTMLSelectElement).value,
  ).not.toBe("folder:f");
  fireEvent.change(screen.getByLabelText("Область поиска"), {
    target: { value: "folder:f" },
  });
  expect(screen.queryByText("Когда?")).toBeNull();
});
it("discards a late detail after choosing a new conversation", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockResolvedValueOnce(Response.json([history]))
    .mockReturnValueOnce(new Promise((r) => (finish = r)));
  mount();
  click("История");
  fireEvent.click(await screen.findByText(history.title));
  click("Новый диалог");
  await act(async () => finish(Response.json(thread)));
  expect(screen.queryByText("Группа")).toBeNull();
  expect(sessionStorage.length).toBe(0);
});
it.each([
  ["c/123/42/92", "42", true],
  ["c/123/92", "42", true],
  ["example/92", null, true],
  ["c/123/43/92", "42", false],
  ["c/123/42/93", "42", false],
  ["c/123/42/92", null, false],
  ["c/0123/42/92", "42", false],
  ["example/42/92", "42", false],
] as const)(
  "checks topic and message for inline and card links %s with topic %s",
  (path, topic_id, valid) => {
    const openTelegramLink = vi.fn();
    vi.stubGlobal("Telegram", { WebApp: { openTelegramLink } });
    const item = {
      ...message,
      id: "92",
      topic_id,
      link: "https://t.me/" + path,
    };
    mount(<Result answer={{ ...answer, sources: [item] }} />);
    fireEvent.click(screen.getByText("[1]", { selector: ".reference-number" }));
    fireEvent.click(screen.getByText("Запись"));
    if (valid) {
      expect(openTelegramLink).toHaveBeenCalledTimes(2);
      expect(openTelegramLink).toHaveBeenCalledWith(item.link);
      expect(go).not.toHaveBeenCalled();
    } else {
      expect(screen.queryAllByRole("link")).toHaveLength(0);
      expect(openTelegramLink).not.toHaveBeenCalled();
      expect(go).toHaveBeenCalledTimes(2);
      expect(go).toHaveBeenCalledWith("Сообщение", { message: item });
    }
  },
);
it("routes mismatched Telegram message numbers to in-app context", () => {
  const item = { ...message, link: "https://t.me/c/123/56" };
  mount(<Result answer={{ ...answer, sources: [item] }} />);
  fireEvent.click(screen.getByText("Запись"));
  expect(go).toHaveBeenCalledWith("Сообщение", { message: item });
});
it("keeps the active thread if starting a new one is cancelled", async () => {
  vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  fetcher.mockResolvedValueOnce(Response.json(answer));
  mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  click("Новый диалог");
  expect(screen.getByText("Когда?")).toBeTruthy();
  click("Новый диалог");
  expect(screen.queryByText("Когда?")).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("starts a fresh folder thread even when another dialog was remembered, and preserves it under evidence", async () => {
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockResolvedValueOnce(
      Response.json({ ...answer, conversation_id: "folder-thread" }),
    )
    .mockResolvedValueOnce(
      Response.json({
        ...answer,
        conversation_id: "folder-thread",
        turn_id: "t2",
      }),
    );
  const overview = mount();
  ask("Общий");
  await screen.findByText(/Первый ответ/);
  overview.unmount();
  const folder = state.folders[0];
  const direct = <Explore ask initialFolder={folder} />;
  const first = mount(direct);
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(
    (screen.getByLabelText("Область поиска") as HTMLSelectElement).value,
  ).toBe("folder:f");
  ask("По папке");
  await screen.findByText(/Первый ответ/);
  expect(body(1)).toMatchObject({
    conversation_id: null,
    source_ids: ["x", "y"],
  });
  click("Контекст");
  expect(go).toHaveBeenCalledWith("Сообщение", { message });
  first.rerender(
    <Session.Provider
      value={{
        state,
        go,
        run: vi.fn(),
        busy: false,
        dirty: vi.fn(),
        save: vi.fn(),
      }}
    >
      <Explore ask initialFolder={{ ...folder }} />
    </Session.Provider>,
  );
  ask("Продолжить");
  await screen.findByText("Продолжить");
  expect(body(2)).toMatchObject({
    conversation_id: "folder-thread",
    source_ids: ["x", "y"],
  });
  first.unmount();
  mount(direct);
  expect(screen.queryByText("По папке")).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(3);
});
it.each([
  ["empty", state.folders[1]],
  ["unknown", { ...state.folders[0], id: "missing" }],
  ["old version", { ...state.folders[0], version: "0" }],
  ["changed members", { ...state.folders[0], source_ids: ["x"] }],
  ["duplicate members", { ...state.folders[0], source_ids: ["x", "x"] }],
] satisfies [string, Folder][])(
  "blocks a direct folder launch with %s",
  (_, folder) => {
    mount(<Explore ask initialFolder={folder} />);
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.queryByLabelText("Вопрос")).toBeNull();
    expect(fetcher).not.toHaveBeenCalled();
  },
);
it("puts history before its disclosures and uses unambiguous current scope names", async () => {
  fetcher.mockResolvedValueOnce(
    Response.json([
      history,
      { ...history, id: "b", title: "О чате", source_ids: ["x"] },
      { ...history, id: "c", title: "Общее", source_ids: [] },
    ]),
  );
  mount();
  click("История");
  const title = await screen.findByText(history.title);
  expect(
    title.compareDocumentPosition(screen.getByText(/На сервере/)) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(screen.getByText(/Папка «Учёба»/)).toBeTruthy();
  expect(screen.getByText(/Чат «x»/)).toBeTruthy();
  expect(screen.getByText(/Все чаты/)).toBeTruthy();
});
it("shows a count for ambiguous folders and restores the dialog with either back action", async () => {
  fetcher.mockImplementation(async () => Response.json([history]));
  mount(<Explore ask initialFolder={state.folders[0]} />, {
    ...state,
    folders: [
      ...state.folders,
      { ...state.folders[0], id: "dup", title: "Другая" },
    ],
  });
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: "Черновик" },
  });
  click("История");
  await screen.findByText(/Чатов: 2/);
  const back = () =>
    window.dispatchEvent(new Event("sova:dialog-back", { cancelable: true }));
  act(() => {
    expect(back()).toBe(false);
  });
  expect(screen.getByDisplayValue("Черновик")).toBeTruthy();
  expect(back()).toBe(true);
  click("История");
  await screen.findByText(/Чатов: 2/);
  click("К диалогу");
  expect(screen.getByDisplayValue("Черновик")).toBeTruthy();
});
it("requires a fresh choice if a direct folder changes while composing", async () => {
  const folder = state.folders[0];
  const direct = <Explore ask initialFolder={folder} />;
  const view = mount(direct);
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: "Черновик" },
  });
  view.rerender(
    <Session.Provider
      value={{
        state: {
          ...state,
          folders: [{ ...folder, version: "new", source_ids: ["x"] }],
        },
        go,
        run: vi.fn(),
        busy: false,
        dirty: vi.fn(),
        save: vi.fn(),
      }}
    >
      {direct}
    </Session.Provider>,
  );
  expect(screen.getByRole("alert").textContent).toMatch(/Папка/);
  expect(screen.queryByLabelText("Вопрос")).toBeNull();
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Область поиска"), {
    target: { value: "folder:f" },
  });
  fetcher.mockResolvedValueOnce(Response.json(answer));
  ask("Заново");
  await screen.findByText(/Первый ответ/);
  expect(body(0)).toMatchObject({ conversation_id: null, source_ids: ["x"] });
});

const changedThread = {
  ...thread,
  source_ids: [],
  turns: [
    ...thread.turns,
    {
      ...thread.turns[0],
      id: "other",
      question: "В другой группе?",
      answer: { ...answer, text: "Со второго экрана", sources: [] },
    },
  ],
};
function pollDialog(
  view: ReturnType<typeof mount>,
  version: string,
  data = state,
) {
  const next = { ...data, conversations_version: version };
  view.rerender(
    <Session.Provider
      value={{
        state: next,
        go,
        run: vi.fn(),
        busy: false,
        dirty: vi.fn(),
        save: vi.fn(),
      }}
    >
      <Explore ask />
    </Session.Provider>,
  );
}
it("pins the exact displayed source versions and UUID across a retry", async () => {
  fetcher
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce(Response.json(answer));
  mount();
  fireEvent.change(screen.getByLabelText("Область поиска"), {
    target: { value: "source:y" },
  });
  ask("Только Y");
  await screen.findByText("Повторить");
  expect(body(0).selection_versions).toEqual({ y: "v-y" });
  click("Повторить");
  await screen.findByText(/Первый ответ/);
  expect(body(1)).toEqual(body(0));
});
it("keeps a scoped first question on 409 and allows an explicit reselection", async () => {
  fetcher
    .mockResolvedValueOnce(
      Response.json({ detail: "Источник изменился" }, { status: 409 }),
    )
    .mockResolvedValueOnce(Response.json(answer));
  mount();
  fireEvent.change(screen.getByLabelText("Область поиска"), {
    target: { value: "folder:f" },
  });
  ask("По папке");
  await screen.findByRole("alert");
  expect(body(0).selection_versions).toEqual({ x: "v-x", y: "v-y" });
  expect(screen.getByDisplayValue("По папке")).toBeTruthy();
  expect(
    (screen.getByLabelText("Область поиска") as HTMLSelectElement).value,
  ).toBe("folder:f");
  fireEvent.change(screen.getByLabelText("Область поиска"), {
    target: { value: "source:x" },
  });
  click("Спросить");
  await screen.findByText(/Первый ответ/);
  expect(body(1)).toMatchObject({
    source_ids: ["x"],
    question: "По папке",
    selection_versions: { x: "v-x" },
  });
});
it("revalidates only changed revisions, preserving the draft for the new parent", async () => {
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockResolvedValueOnce(Response.json(changedThread))
    .mockResolvedValueOnce(
      Response.json({ ...answer, text: "Готово", turn_id: "last" }),
    );
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: "Поясни" },
  });
  pollDialog(view, "2");
  await screen.findByText("Со второго экрана");
  pollDialog(view, "2");
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(screen.getByDisplayValue("Поясни")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toMatch(/Проверьте/);
  click("Спросить");
  await screen.findByText("Готово");
  expect(body(2).parent_turn_id).toBe("other");
});
it("refreshes the archive and drops the underlying deleted dialog after a remote clear", async () => {
  fetcher.mockImplementation(async (url) =>
    url === "/api/ask"
      ? Response.json(answer)
      : url === "/api/conversations"
        ? Response.json(cleared ? [] : [history])
        : Response.json({ detail: "Удалено" }, { status: 404 }),
  );
  let cleared = false;
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  click("История");
  await screen.findByText(history.title);
  cleared = true;
  pollDialog(view, "new");
  await screen.findByText("Нет доступных диалогов");
  click("К диалогу");
  expect(screen.queryByText("Группа")).toBeNull();
  expect(sessionStorage.length).toBe(0);
});
it("discards a delayed continuation on remote deletion, including any late success", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(
      Response.json({ detail: "Удалено" }, { status: 404 }),
    );
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  ask("И ещё?");
  pollDialog(view, "new");
  await screen.findByRole("alert");
  await act(async () =>
    finish(
      Response.json({ ...answer, text: "Старый ответ", turn_id: "stale" }),
    ),
  );
  expect(screen.queryByText("Группа")).toBeNull();
  expect(screen.queryByText("Старый ответ")).toBeNull();
  expect(sessionStorage.length).toBe(0);
});
it("does not append a response twice if the new revision arrives before POST resolves", async () => {
  let finish!: (r: Response) => void;
  const reply = {
    ...answer,
    text: "Со второго экрана",
    turn_id: "other",
    sources: [],
  };
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockImplementation(async () => Response.json(changedThread));
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  ask("В другой группе?");
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: "Новый черновик" },
  });
  pollDialog(view, "new");
  await act(async () => finish(Response.json(reply)));
  await screen.findByText("Со второго экрана");
  expect(screen.getAllByText("В другой группе?")).toHaveLength(1);
  expect(screen.getByDisplayValue("Новый черновик")).toBeTruthy();
  expect(fetcher.mock.calls.filter(([url]) => url === "/api/ask")).toHaveLength(
    2,
  );
});
it("keeps demo duplicate citations actionable without repeating the answer", () => {
  mount(
    <Result
      answer={{
        ...answer,
        text: "Демо · «Запись» [1]\nСводка [2]",
        mode: "demo",
        sources: [message, { ...message, id: "2", text: "Другой текст" }],
      }}
    />,
    { ...state, mode: "demo" },
  );
  expect(screen.queryByText("Запись")).toBeNull();
  expect(screen.getByText("Другой текст")).toBeTruthy();
  fireEvent.click(screen.getAllByText("Иван")[0]);
  expect(go).toHaveBeenCalledWith("Сообщение", { message });
});
it("retains a second draft as well as a question rejected during generation", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(Response.json(changedThread));
  mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  ask("Первое уточнение");
  fireEvent.change(screen.getByLabelText("Вопрос"), {
    target: { value: "Второе уточнение" },
  });
  await act(async () =>
    finish(Response.json({ detail: "Изменено" }, { status: 409 })),
  );
  await screen.findByText("Со второго экрана");
  expect(screen.getByDisplayValue("Второе уточнение")).toBeTruthy();
  click("Другой черновик");
  expect(screen.getByDisplayValue("Первое уточнение")).toBeTruthy();
  expect(fetcher).toHaveBeenCalledTimes(3);
});
it("never restores a detail request overtaken by a newer deletion revision", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(Response.json({ detail: "Нет" }, { status: 404 }));
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  pollDialog(view, "2");
  pollDialog(view, "3");
  await screen.findByRole("alert");
  await act(async () => finish(Response.json(changedThread)));
  expect(screen.queryByText("Со второго экрана")).toBeNull();
  expect(screen.queryByText(/Первый ответ/)).toBeNull();
});
it("removes a plain duplicate demo line while keeping different excerpts", () => {
  mount(
    <Result
      answer={{
        ...answer,
        text: "Демо · Другая строка\nЗапись",
        mode: "demo",
        sources: [message],
      }}
    />,
    { ...state, mode: "demo" },
  );
  expect(screen.queryByText("Запись")).toBeNull();
  expect(screen.getByText("Иван")).toBeTruthy();
});
it("recovers from a failed revision read without losing a transport retry", async () => {
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockRejectedValueOnce(new Error())
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce(Response.json({ ...thread, source_ids: [] }))
    .mockResolvedValueOnce(
      Response.json({ ...answer, text: "Позже", turn_id: "u" }),
    );
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  ask("После?");
  await screen.findByText("Повторить");
  pollDialog(view, "2");
  await screen.findByText("Обновить диалог");
  expect(screen.queryByText("Группа")).toBeNull();
  click("Обновить диалог");
  await screen.findByText(/Первый ответ/);
  click("Повторить");
  await screen.findByText("Позже");
  expect(body(4)).toEqual(body(1));
});
it("validates a late first answer against a clear while the request was pending", async () => {
  let finish!: (r: Response) => void;
  fetcher
    .mockReturnValueOnce(new Promise((r) => (finish = r)))
    .mockResolvedValueOnce(Response.json({ detail: "Нет" }, { status: 404 }));
  const view = mount();
  ask("Когда?");
  pollDialog(view, "2");
  await act(async () => finish(Response.json(answer)));
  await screen.findByRole("alert");
  expect(screen.queryByText(/Первый ответ/)).toBeNull();
  expect(sessionStorage.length).toBe(0);
});
it("keeps source actions below the reply with a single real session timestamp", async () => {
  const openTelegramLink = vi.fn();
  vi.stubGlobal("Telegram", { WebApp: { openTelegramLink } });
  fetcher.mockResolvedValueOnce(Response.json(answer));
  const { container } = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  expect(screen.queryByText("Источники ответа")).toBeNull();
  expect(screen.queryByText("Запись")).toBeNull();
  const citation = container.querySelector("article .citation")!;
  expect(citation.textContent).toMatch(/Группа/);
  fireEvent.click(citation);
  expect(openTelegramLink).toHaveBeenCalledWith(message.link);
  click("Контекст");
  expect(go).toHaveBeenCalledWith("Сообщение", { message });
  expect(
    container.querySelectorAll(".thread-list time[datetime]"),
  ).toHaveLength(1);
  expect(container.querySelector("time")?.dateTime).toBe(at);
  expect(container.querySelector("article time")).toBeNull();
  expect(container.querySelector(".bubble .citation")).toBeNull();
  expect(screen.getByPlaceholderText("Сообщение")).toBeTruthy();
  expect(container.querySelector(".outgoing")?.textContent).toBe("Когда?");
});
it("routes the original numbered sources inside the chat to matching messages", async () => {
  const second = { ...message, id: "2", link: null, source_title: "Семинар" };
  fetcher.mockResolvedValueOnce(
    Response.json({ ...answer, text: "Срок [2]", sources: [message, second] }),
  );
  const { container } = mount();
  ask("Когда?");
  await screen.findByText(/Срок/);
  const links = container.querySelectorAll("article .citation");
  expect(links).toHaveLength(1);
  expect(links[0].textContent).toContain("[2]");
  fireEvent.click(links[0]);
  expect(go).toHaveBeenCalledWith("Сообщение", { message: second });
});
it("removes a redundant trailing chat index but preserves quoted text and multiple source links", () => {
  const direct = { ...answer, text: "Цитата [1] внутри [1]" };
  const view = mount(<Result chat answer={direct} />);
  expect(view.container.querySelectorAll(".reference-number")).toHaveLength(1);
  expect(view.container.querySelector(".citation")?.textContent).toContain(
    "[1]",
  );
  view.unmount();
  const two = {
    ...answer,
    text: "Один [1] и два [2]",
    sources: [message, { ...message, id: "2", link: null }],
  };
  const multi = mount(<Result chat answer={two} />);
  const refs = multi.container.querySelectorAll(".reference-number");
  expect(refs).toHaveLength(2);
  expect(refs[1].previousSibling?.textContent).toBe(" и два ");
  fireEvent.click(refs[1]);
  expect(go).toHaveBeenCalledWith("Сообщение", { message: two.sources[1] });
});
it("keeps search filters explicit and clears the query independently", async () => {
  fetcher
    .mockResolvedValueOnce(
      Response.json([{ id: "x", topics: [{ id: "t", title: "Проект" }] }]),
    )
    .mockResolvedValueOnce(Response.json([message]))
    .mockResolvedValueOnce(Response.json([]));
  mount(<Explore ask={false} />);
  click("Фильтры");
  fireEvent.change(screen.getByLabelText("Источник"), {
    target: { value: "x" },
  });
  fireEvent.change(await screen.findByLabelText("Тема"), {
    target: { value: "t" },
  });
  fireEvent.change(screen.getByLabelText("С даты (UTC)"), {
    target: { value: "2026-01-03" },
  });
  fireEvent.change(screen.getByLabelText("Запрос"), {
    target: { value: "дата" },
  });
  click("Найти");
  await screen.findByText("Запись");
  expect(fetcher.mock.calls[1][0]).toBe(
    "/api/search?q=%D0%B4%D0%B0%D1%82%D0%B0&source_id=x&topic_id=t&since=2026-01-03",
  );
  click("Очистить запрос");
  expect(document.activeElement).toBe(screen.getByLabelText("Запрос"));
  expect(screen.queryByText("Запись")).toBeNull();
  click("Сбросить фильтры");
  click("Показать последние сообщения");
  await screen.findByText("Ничего не найдено");
  expect(fetcher.mock.calls[2][0]).toBe("/api/search?q=");
});
it("highlights the selected message only once and keeps each nearby link distinct", async () => {
  const other = {
    ...message,
    text: "Соседнее",
    id: "45",
    link: "https://t.me/c/123/45",
  };
  fetcher.mockResolvedValueOnce(
    Response.json({ message, context: [message, other] }),
  );
  const view = mount(<Evidence message={message} />);
  await screen.findByText("Рядом в чате");
  expect(screen.getAllByText("Запись")).toHaveLength(1);
  expect(view.container.querySelectorAll(".bubble")).toHaveLength(1);
  expect(
    screen
      .getByRole("link", { name: "Открыть в Telegram" })
      .getAttribute("href"),
  ).toBe(message.link);
  expect(screen.getByText("Соседнее")).toBeTruthy();
  expect(
    view.container.querySelector('a[href="https://t.me/c/123/45"]'),
  ).toBeTruthy();
});

it("retains compact controls while the app shell switches to evidence and back", () => {
  const viewport = Object.assign(new EventTarget(), {
    height: 330,
    offsetTop: 0,
  });
  vi.stubGlobal("visualViewport", viewport);
  const { container } = mount(
    <main className="conversation">
      <section>
        <Explore ask />
      </section>
    </main>,
  );
  const main = container.querySelector("main")!;
  const thread = container.querySelector(".thread")!;
  main.className = "plain";
  main.className = "plain conversation";
  expect(thread.classList.contains("compact-chat")).toBe(true);
  viewport.height = 760;
  viewport.dispatchEvent(new Event("resize"));
  expect(thread.classList.contains("compact-chat")).toBe(false);
});

it.each([true, false])(
  "shows the answer after a tall question only when pinned (%s)",
  async (pinned) => {
    const viewport = Object.assign(new EventTarget(), {
      height: 330,
      offsetTop: 0,
    });
    vi.stubGlobal("visualViewport", viewport);
    let deliver!: (r: Response) => void;
    fetcher.mockReturnValueOnce(new Promise((r) => (deliver = r)));
    const { container } = mount(
      <main>
        <Explore ask />
      </main>,
    );
    const list = container.querySelector<HTMLElement>(".thread-list")!;
    Object.defineProperties(list, {
      clientHeight: { value: 170 },
      scrollHeight: { value: 860 },
    });
    vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(
      function (this: HTMLElement) {
        return this.matches(".bubble") ? 520 : 100;
      },
    );
    ask("Вопрос ".repeat(60));
    if (!pinned) {
      list.scrollTop = 212;
      fireEvent.scroll(list);
    }
    await act(async () => deliver(Response.json(answer)));
    const top = list.scrollTop;
    if (pinned) {
      expect(520 - top).toBeGreaterThan(20);
      expect(520 - top).toBeLessThan(95);
    } else expect(top).toBe(212);
    viewport.dispatchEvent(new Event("resize"));
    expect(list.scrollTop).toBe(top);
  },
);

it("shows same-chat search matches directly without duplicating an inline quote", () => {
  const results = {
    ...answer,
    mode: "search" as const,
    text: "Вот результаты обычного поиска.",
    sources: [
      message,
      { ...message, id: "2", text: "Вторая встреча" },
      { ...message, id: "3", text: "Перенос встречи" },
    ],
  };
  const { container, unmount } = mount(<Result chat answer={results} />);
  const rows = container.querySelectorAll(".citation");
  expect(rows[0].textContent).toContain(message.text);
  expect(rows[1].textContent).toContain("Вторая встреча");
  expect(rows[2].closest("details:not([open])")).toBeNull();
  unmount();
  const quoted = mount(
    <Result chat answer={{ ...results, text: "«Запись» [1]" }} />,
  );
  expect(
    quoted.container.querySelector(".citation")?.textContent,
  ).not.toContain(message.text);
});

async function delayedFollowUp() {
  let post!: (r: Response) => void;
  let detail!: (r: Response) => void;
  fetcher
    .mockResolvedValueOnce(Response.json(answer))
    .mockReturnValueOnce(new Promise((r) => (post = r)))
    .mockResolvedValueOnce(Response.json(changedThread))
    .mockReturnValueOnce(new Promise((r) => (detail = r)));
  const view = mount();
  ask("Когда?");
  await screen.findByText(/Первый ответ/);
  ask("В другой группе?");
  await act(async () => pollDialog(view, "during-post"));
  await act(async () =>
    post(Response.json({ ...answer, text: "Ответ POST", turn_id: "other" })),
  );
  expect(fetcher).toHaveBeenCalledTimes(4);
  return { view, detail };
}
it.each([true, false])(
  "retains the pending turn across successive revision reads and follows only when pinned (%s)",
  async (pinned) => {
    const { view, detail } = await delayedFollowUp();
    const list = screen.getByRole("log");
    expect(screen.getAllByText("В другой группе?")).toHaveLength(1);
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.queryByText("Ответ POST")).toBeNull();
    Object.defineProperties(list, {
      clientHeight: { value: 200 },
      scrollHeight: { value: 900 },
    });
    vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(
      function (this: HTMLElement) {
        return this.matches(".bubble") ? 615 : 120;
      },
    );
    list.scrollTop = pinned ? 700 : 105;
    fireEvent.scroll(list);
    let latest!: (r: Response) => void;
    fetcher.mockReturnValueOnce(new Promise((r) => (latest = r)));
    pollDialog(view, "during-detail");
    await act(async () => detail(Response.json(thread)));
    expect(screen.getAllByText("В другой группе?")).toHaveLength(1);
    expect(screen.getByRole("status")).toBeTruthy();
    expect(list.scrollTop).toBe(pinned ? 700 : 105);
    await act(async () => latest(Response.json(changedThread)));
    expect(screen.getAllByText("В другой группе?")).toHaveLength(1);
    expect(screen.getAllByText("Со второго экрана")).toHaveLength(1);
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(list.scrollTop).toBe(pinned ? 555 : 105);
  },
);
it("recovers a failed post-commit read by refreshing without resending the turn", async () => {
  const { detail } = await delayedFollowUp();
  await act(async () =>
    detail(Response.json({ detail: "Ошибка" }, { status: 500 })),
  );
  fetcher.mockResolvedValueOnce(Response.json(changedThread));
  click("Обновить диалог");
  await screen.findByText("Со второго экрана");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.getAllByText("В другой группе?")).toHaveLength(1);
  expect(fetcher.mock.calls.filter(([url]) => url === "/api/ask")).toHaveLength(
    2,
  );
  expect((screen.getByLabelText("Вопрос") as HTMLTextAreaElement).value).toBe(
    "",
  );
});
it("does not restore a confirmed question or its answer after deletion supersedes the read", async () => {
  const { view, detail } = await delayedFollowUp();
  fetcher.mockResolvedValueOnce(
    Response.json({ detail: "Удалено" }, { status: 404 }),
  );
  pollDialog(view, "deleted");
  await screen.findByRole("alert");
  await act(async () => detail(Response.json(changedThread)));
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.queryByText("Со второго экрана")).toBeNull();
  expect(screen.queryByText("В другой группе?")).toBeNull();
  expect((screen.getByLabelText("Вопрос") as HTMLTextAreaElement).value).toBe(
    "",
  );
  expect(sessionStorage.length).toBe(0);
});

it("offers real study questions scoped to a chosen folder without sending on open", async () => {
  const folder = { ...state.folders[0], source_ids: ["x"] };
  const data = { ...state, study_archive: true, folders: [folder] };
  fetcher.mockResolvedValueOnce(Response.json(answer));
  mount(<Explore ask initialFolder={folder} />, data);
  for (const name of [
    "Что по учёбе?",
    "Что у меня завтра?",
    "Какие ближайшие сроки?",
    "Какие есть файлы?",
  ]) {
    expect(screen.getByRole("button", { name })).toBeTruthy();
  }
  expect(fetcher).not.toHaveBeenCalled();
  click("Что у меня завтра?");
  expect(body(0)).toMatchObject({
    question: "Что у меня завтра?",
    source_ids: ["x"],
    selection_versions: { x: "v-x" },
  });
  await screen.findByText(/Первый ответ/);
  expect(screen.queryByRole("button", { name: "Что по учёбе?" })).toBeNull();
});
it("does not offer study-only examples in an unrelated installation", () => {
  mount();
  expect(
    screen.queryByRole("button", { name: "Что у меня завтра?" }),
  ).toBeNull();
});

it.each(["chat", "digest", "history"] as const)(
  "renders Markdown and inline cited phrases in a %s without duplicate source rows",
  (kind) => {
    const openTelegramLink = vi.fn();
    vi.stubGlobal("Telegram", { WebApp: { openTelegramLink } });
    const other = { ...message, id: "43", source_title: "Студия", link: null };
    const formatted = {
      ...answer,
      engine: kind === "history" ? undefined : "private",
      mode: "archive" as const,
      text:
        (kind !== "chat" ? "Обзор · 09:00\n\n" : "") +
        "## На этой неделе\n\nПроверь **[отчёт][1]** и [дату встречи][2].\n\n" +
        "| Что | Когда |\n| --- | --- |\n| Защита | *В среду* |\n\n" +
        "- Понять задачу\n- ~~Пропустить~~\n\n> Подсказка\n\n" +
        "Запусти `make`.\n\n```python\nprint(data[1])\n```",
      sources: [message, other],
    };
    const { container } = mount(
      <Result
        chat={kind === "chat"}
        digest={kind !== "chat"}
        answer={formatted}
      />,
    );
    const body = container.querySelector(".bubble")!;
    expect(body.querySelector("h2")?.textContent).toBe("На этой неделе");
    const link = body.querySelector("strong a")!;
    expect(link.textContent).toBe("отчёт");
    expect(link.getAttribute("href")).toBe(message.link);
    fireEvent.click(link);
    expect(openTelegramLink).toHaveBeenCalledWith(message.link);
    fireEvent.click(screen.getByText("дату встречи"));
    expect(go).toHaveBeenCalledWith("Сообщение", { message: other });
    expect(body.querySelector("table td em")?.textContent).toBe("В среду");
    expect(body.querySelectorAll("li")).toHaveLength(2);
    expect(body.querySelector("del")?.textContent).toBe("Пропустить");
    expect(body.querySelector("blockquote")?.textContent).toContain(
      "Подсказка",
    );
    expect(body.querySelector("pre code")?.textContent).toContain(
      "print(data[1])",
    );
    expect(body.querySelectorAll("pre a,pre button, code a")).toHaveLength(0);
    expect(body.querySelectorAll(".reference-number")).toHaveLength(0);
    expect(body.textContent).not.toContain("**");
    if (kind === "chat")
      expect(
        container.querySelector(".thread-sources:not(details)"),
      ).toBeNull();
  },
);
it("never loads Markdown images or turns an invented target into a Telegram source", () => {
  const { container } = mount(
    <Result
      chat
      answer={{
        ...answer,
        engine: "private",
        text: "[документ](javascript:alert(1)) [подмена](https://t.me/c/88/42) ![шпион](https://tracking.invalid/pixel) <img src=x onerror=alert(1)>\n\n**Вот ответ.** [1]",
      }}
    />,
  );
  expect(
    container.querySelectorAll("img,script,iframe,object,video,svg[onload]"),
  ).toHaveLength(0);
  const links = container.querySelectorAll<HTMLAnchorElement>(".bubble a");
  expect([...links].map((a) => a.href)).toEqual([message.link]);
  expect(container.querySelector(".bubble strong")?.textContent).toBe(
    "Вот ответ.",
  );
});

it("wraps a local reference within a sentence and opens it from the keyboard", async () => {
  const local = { ...message, link: null };
  mount(
    <Result
      chat
      answer={{
        ...answer,
        mode: "archive",
        engine: "private",
        text: "Смотри [новые правила сдачи практики и разъяснения кафедры][1] в сообщении.",
        sources: [local],
      }}
    />,
  );
  const link = await screen.findByRole("button", {
    name: "новые правила сдачи практики и разъяснения кафедры",
  });
  fireEvent.keyDown(link, { key: " " });
  expect(go).toHaveBeenCalledWith("Сообщение", { message: local });
});

it("copies the code block as plain text with indentation and literal brackets", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  const before = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  try {
    mount(
      <Result
        chat
        answer={{
          ...answer,
          mode: "archive",
          engine: "private",
          text: "Смотри [объявление][1].\n\n```python\nif active:\n    print(data[1])\n```",
        }}
      />,
    );
    const copy = await screen.findByRole("button", { name: "Скопировать код" });
    fireEvent.click(copy);
    await screen.findByText("Скопировано");
    expect(writeText).toHaveBeenCalledWith("if active:\n    print(data[1])");
  } finally {
    if (before) Object.defineProperty(navigator, "clipboard", before);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});

function openStream() {
  let feed!: ReadableStreamDefaultController<Uint8Array>;
  const res = new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        feed = controller;
      },
    }),
    { headers: { "Content-Type": "application/x-ndjson; charset=utf-8" } },
  );
  fetcher.mockResolvedValueOnce(res);
  mount(<Explore ask />, {
    ...state,
    study_archive: true,
    study_writer: {
      model: "example",
      effort: "low",
      origin: "https://chat.example",
    },
  });
  ask("Срок?");
  return {
    emit(data: unknown) {
      const bytes = new TextEncoder().encode(JSON.stringify(data) + "\n");
      for (const byte of bytes) feed.enqueue(new Uint8Array([byte]));
    },
    end() {
      feed.close();
    },
  };
}

it("streams actual Markdown drafts while waiting for the committed turn, including split UTF-8", async () => {
  const feed = openStream();
  expect(screen.getByText("Готовлю ответ")).toBeTruthy();
  expect(fetcher.mock.calls[0][1]?.headers).toHaveProperty(
    "Accept",
    "application/x-ndjson",
  );
  feed.emit({ type: "draft", text: "Сдаём **завтра**" });
  expect((await screen.findByText("завтра")).tagName).toBe("STRONG");
  expect(screen.queryByText("Готовлю ответ")).toBeNull();
  expect(screen.getAllByRole("article")).toHaveLength(1);
  expect(JSON.stringify(sessionStorage)).not.toContain("завтра");
  feed.emit({ type: "draft", text: "Добавили час" });
  await screen.findByText(/Добавили час/);
  feed.emit({ type: "final", answer });
  feed.end();
  await screen.findByText(/Первый ответ/);
  expect(screen.queryByText(/Добавили час/)).toBeNull();
  expect(screen.getAllByRole("article")).toHaveLength(1);
  ask("Еще?");
  expect(body(1).parent_turn_id).toBe(answer.turn_id);
});

it("removes a broken draft, retries the original id and accepts a nonstreaming server", async () => {
  const feed = openStream();
  feed.emit({ type: "draft", text: "Черновой текст" });
  await screen.findByText("Черновой текст");
  feed.end();
  await screen.findByRole("alert");
  expect(screen.queryByText("Черновой текст")).toBeNull();
  fetcher.mockResolvedValueOnce(Response.json(answer));
  click("Повторить");
  await screen.findByText(/Первый ответ/);
  expect(body(1)).toEqual(body(0));
});
it("restores input without a stale preview on streamed conflict", async () => {
  const feed = openStream();
  feed.emit({ type: "draft", text: "Черновой текст" });
  await screen.findByText("Черновой текст");
  feed.emit({ type: "error", status: 409 });
  feed.end();
  await screen.findByText(/Проверьте диалог/);
  expect(screen.queryByText("Черновой текст")).toBeNull();
  expect((screen.getByLabelText("Вопрос") as HTMLTextAreaElement).value).toBe(
    "Срок?",
  );
});
