import { afterEach, beforeAll, beforeEach, it, expect, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

vi.mock("@twa-dev/sdk", () => ({ default: {} }));
let App: typeof import("./App").default;
beforeAll(async () => {
  vi.stubEnv("MODE", "managed");
  vi.stubEnv("VITE_SOVA_BOT_USERNAME", "ExampleTestBot");
  App = (await import("./App")).default;
  return () => vi.unstubAllEnvs();
});
const owner = {
  connected: true,
  configured: true,
  available: true,
  access: "active",
  model: false,
  ai: false,
  username: "IgnoredBot",
};
const state = {
  mode: "personal",
  connected: true,
  study_archive: true,
  home_notifications: "ready",
  home_setup: {
    model: null,
    bot: { username: "ExampleTestBot" },
    timezone: "UTC",
  },
  settings: { retention_days: 30 },
  sources: [],
  folders: [],
  digests: [],
  grants: [],
  now: "2026-12-20T11:00:00Z",
};
const request = vi.fn(async (url: string, _init?: RequestInit) =>
  Response.json(
    url.startsWith("/cloud/") ? owner : url === "/api/state" ? state : [],
  ),
);
beforeEach(() => {
  vi.stubGlobal("scrollTo", vi.fn());
  vi.stubGlobal("fetch", request);
  history.replaceState(null, "", "/app");
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  request.mockReset();
});
it.each(["/", "/app", "/app/"])(
  "opens the managed site on %s using the existing browser cookie",
  async (path) => {
    history.replaceState(null, "", path + "?view=settings");
    render(<App />);
    await screen.findByRole("heading", { name: "Настройки", level: 1 });
    expect(request.mock.calls.slice(0, 2).map(([url]) => url)).toEqual([
      "/cloud/me",
      "/api/state",
    ]);
  },
);
it.each(["/", "/app"])(
  "exchanges the Mini App launch on %s and never falls back to a cookie or session on denial",
  async (path) => {
    history.replaceState(null, "", path + "#tgWebAppData=test");
    vi.stubGlobal("Telegram", {
      WebApp: { ready: vi.fn(), expand: vi.fn(), initData: "signed" },
    });
    request.mockResolvedValueOnce(new Response(null, { status: 403 }));
    render(<App />);
    await waitFor(() =>
      expect(request).toHaveBeenCalledWith(
        "/cloud/launch",
        expect.objectContaining({
          method: "POST",
          credentials: "same-origin",
          body: JSON.stringify({ init_data: "signed", embedded: false }),
        }),
      ),
    );
    expect((await screen.findByRole("link")).getAttribute("href")).toBe(
      "https://t.me/ExampleTestBot",
    );
    expect(request).toHaveBeenCalledTimes(1);
  },
);
it.each([
  [{ connected: false, configured: true }, /\/connect/],
  [{ connected: false, configured: false }, /Оператор ещё не настроил/],
  [{ connected: false, available: false }, /недоступна/],
  [{ access: "paused" }, /приостановлен/],
  [{ available: false }, /недоступна/],
] as const)("gates restricted owners %o", async (change, message) => {
  request.mockResolvedValueOnce(Response.json({ ...owner, ...change }));
  render(<App />);
  await screen.findByText(message);
  expect(request.mock.calls.map(([url]) => url)).toEqual(["/cloud/me"]);
});
it("offers the one-use bot connection when the landing opens without a session", async () => {
  history.replaceState(null, "", "/");
  request.mockResolvedValueOnce(new Response(null, { status: 401 }));
  render(<App />);
  const entry = await screen.findByRole("link", { name: "Открыть Telegram" });
  expect(entry.getAttribute("href")).toBe(
    "https://t.me/ExampleTestBot?start=connect",
  );
  expect(entry.getAttribute("rel")).toBe("noreferrer");
  expect(document.body.textContent).toContain("/connect");
  expect(request.mock.calls.map(([url]) => url)).toEqual(["/cloud/me"]);
});
it("ends expired sessions without attempting /api/session", async () => {
  request
    .mockResolvedValueOnce(Response.json(owner))
    .mockResolvedValueOnce(Response.json({}, { status: 401 }));
  render(<App />);
  await screen.findByText(/Войдите через Telegram/);
  expect(request.mock.calls.map(([url]) => url)).toEqual([
    "/cloud/me",
    "/api/state",
  ]);
});
it("keeps operator settings private even with an older server", async () => {
  history.replaceState(null, "", "/app?view=settings");
  request.mockResolvedValueOnce(Response.json(owner)).mockResolvedValueOnce(
    Response.json({
      ...state,
      home_setup: {
        ...state.home_setup,
        model: { daily: 20, questions: true, digests: true, background: "off" },
      },
      study_writer: {
        model: "operator-private-model",
        effort: "low",
        origin: "https://private-gateway.invalid",
      },
    }),
  );
  render(<App />);
  await screen.findByText("ИИ Совы");
  expect(document.body.textContent).not.toMatch(
    /Сервер модели|private-gateway|operator-private|Глубина рассуждения/,
  );
});
it.each([
  ["connect", "Источники"],
  ["digests", "Дайджесты"],
  ["history", "Выпуски"],
  ["settings", "Настройки"],
  ["privacy", "Приватность"],
  ["search", "Поиск"],
])("opens %s after checking the browser cookie", async (view, name) => {
  history.replaceState(null, "", "/app?view=" + view);
  render(<App />);
  await screen.findByRole("heading", { name, level: 1 });
  expect(request.mock.calls.slice(0, 2).map(([url]) => url)).toEqual([
    "/cloud/me",
    "/api/state",
  ]);
  expect(document.body.textContent).not.toMatch(
    /локальн|на этом компьютере|QR-код|Сова.html/i,
  );
  if (view === "settings") {
    fireEvent.click(screen.getByText("Выйти из Совы"));
    await screen.findByText("Вы вышли из Совы");
    expect(request).toHaveBeenCalledWith(
      "/cloud/logout",
      expect.objectContaining({
        method: "POST",
        body: "{}",
        credentials: "same-origin",
      }),
    );
  }
});
it("waits for launch and checks the new cookie only after explicit reconnection", async () => {
  history.replaceState(null, "", "/app#tgWebAppData=test");
  vi.stubGlobal("Telegram", {
    WebApp: {
      ready: vi.fn(),
      expand: vi.fn(),
      initData: "signed",
      isVersionAtLeast: () => false,
      onEvent: vi.fn(),
      offEvent: vi.fn(),
    },
  });
  let finish!: (value: Response) => void;
  request.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  render(<App />);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("status").textContent).toMatch(/Проверяем/);
  finish(Response.json({ ...owner, connected: false }));
  fireEvent.click(await screen.findByText("Проверить подключение"));
  await screen.findByText("Выбрать чаты");
  expect(request.mock.calls.map(([url]) => url)).toEqual([
    "/cloud/launch",
    "/cloud/me",
    "/api/state",
  ]);
});
it("rejects links, paths, invalid suffixes and oversized bot usernames", async () => {
  const { botUrl } = await import("./Managed");
  for (const value of [
    undefined,
    "@examplebot",
    "https://t.me/examplebot",
    "a?start=testbot",
    "example",
    "a".repeat(30) + "bot",
  ])
    expect(botUrl(value)).toBe("");
});
it("offers only desktop reconnection for a revoked account", async () => {
  history.replaceState(null, "", "/app?view=privacy");
  request.mockResolvedValueOnce(Response.json(owner)).mockResolvedValueOnce(
    Response.json({
      ...state,
      browser_session: true,
      connected: false,
      account_catalog: { status: "revoked", count: 0 },
    }),
  );
  render(<App />);
  await screen.findByText(/\/connect/);
  expect(document.body.textContent).not.toMatch(/QR|Сова.html|сканир/i);
  expect(screen.getByText(/История хранится на сервере Совы/)).toBeTruthy();
});
it.each([
  ["offline", "Восстанавливаем связь с Telegram"],
  ["limited", "Telegram попросил подождать"],
])(
  "does not ask a linked user to reconnect during %s",
  async (phase, message) => {
    request.mockResolvedValueOnce(
      Response.json({ ...owner, linked: true, connected: false, phase }),
    );
    render(<App />);
    await screen.findByText(message);
    expect(document.body.textContent).not.toContain("/connect");
    expect(
      screen.getByRole("button", { name: "Проверить подключение" }),
    ).toBeTruthy();
  },
);
