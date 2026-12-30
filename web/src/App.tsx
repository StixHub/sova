import { BotLink, Managed, managed } from "./Managed";
import { useAvatars } from "./avatars";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  House,
  MessagesSquare,
  Search,
  Newspaper,
  Settings,
  ChevronLeft,
  LoaderCircle,
} from "lucide-react";
import {
  api,
  citationNumbers,
  ApiError,
  appBrand,
  tg,
  errorText,
  scope,
  type Answer,
  type Message,
  type State,
} from "./api";
import { FolderEditor } from "./Folders";
import { Session, type Route, type Tab, type Page } from "./ui";
import { Overview, Catalog, Editor, Progress, Sources } from "./Sources";
import { Explore, Evidence } from "./Explore";
import { Digests, Schedule, History, StudyBrief } from "./Digests";
import { Mark } from "./Ribbon";
import { Settings as Preferences, Privacy, Access } from "./Settings";
export { tg } from "./api";
const tabs = {
  Обзор: House,
  Источники: MessagesSquare,
  Поиск: Search,
  Дайджесты: Newspaper,
  Настройки: Settings,
};
const home: Route = { page: "Обзор" };
function Screen({ route }: { route: Route }) {
  switch (route.page) {
    case "Обзор":
      return <Overview />;
    case "Источники":
      return <Sources folderId={route.key} />;
    case "Папка":
      return <FolderEditor folderId={route.key} />;
    case "Выбор чата":
      return <Catalog initialFolder={route.folder} />;
    case "Настройка источника":
      return <Editor dialog={route.dialog!} />;
    case "Синхронизация":
      return <Progress key={route.selectionVersion} sourceId={route.key!} />;
    case "Вопрос":
    case "Поиск":
      return (
        <Explore ask={route.page === "Вопрос"} initialFolder={route.folder} />
      );
    case "Сообщение":
      return <Evidence message={route.message!} />;
    case "Дайджесты":
      return <Digests />;
    case "Расписание":
      return <Schedule digestId={route.key} initialFolder={route.folder} />;
    case "Выпуски":
      return <History />;
    case "Сводка":
      return <StudyBrief digestId={route.key!} />;
    case "Настройки":
      return <Preferences />;
    case "Доступ MCP":
      return <Access />;
    case "Приватность":
      return <Privacy />;
  }
}
// Result shows all sources only when the answer has no valid numbered references.
function cites(answer: Answer, message: Message) {
  const matches = (source: Message) =>
    source.source_id === message.source_id && source.id === message.id;
  const references = citationNumbers(answer);
  return answer.sources.some(
    (m, i) => (!references.size || references.has(i + 1)) && matches(m),
  );
}

export default function App() {
  return managed ? (
    <Managed>
      <Owner />
    </Managed>
  ) : (
    <Owner />
  );
}
function Owner() {
  const brand = appBrand();
  useEffect(() => {
    document.title = brand;
  }, [brand]);
  const [state, setState] = useState<State>();
  const [offline, setOffline] = useState(false);
  const avatars = useAvatars(state);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [erased, setErased] = useState(false);
  const [conflict, setConflict] = useState("");
  const [busy, setBusy] = useState(false);
  const [stack, setStack] = useState<Route[]>(() => {
    if (location.pathname === "/connect")
      return [home, { page: "Источники" }, { page: "Выбор чата" }];
    const view = new URLSearchParams(location.search).get("view");
    if (managed) {
      switch (view) {
        case "settings":
          return [{ page: "Настройки" }];
        case "privacy":
          return [{ page: "Настройки" }, { page: "Приватность" }];
        case "search":
          return [{ page: "Поиск" }];
        case "digests":
          return [{ page: "Дайджесты" }];
        case "history":
          return [{ page: "Дайджесты" }, { page: "Выпуски" }];
        case "connect":
          return [{ page: "Источники" }];
      }
    }
    if (view === "history") return [home, { page: "Выпуски" }];
    if (view === "connect") return [home, { page: "Источники" }];
    return [home];
  });
  const dirty = useRef(false),
    lock = useRef<"query" | "exclusive" | null>(null),
    generation = useRef(0),
    last = useRef<State | undefined>(undefined);
  const launchSent = useRef(false);
  const route = stack.at(-1)!;
  const nested = stack.length > 1;
  const currentRoute = useRef(route);
  const evidenceOrigin = useRef<{
    route: Route;
    scroll: number;
    ownerId?: string;
  } | null>(null);
  useEffect(() => {
    currentRoute.current = route;
  }, [route]);
  function navigate(next: Route[]) {
    dirty.current = false;
    setError("");
    setConflict("");
    setStack(next);
    if (tg()?.isVersionAtLeast("6.1")) tg()?.HapticFeedback.selectionChanged();
  }
  function canLeave() {
    return (
      !lock.current &&
      (!dirty.current || window.confirm("Выйти без сохранения изменений?"))
    );
  }
  function go(page: Page, data?: Omit<Route, "page">) {
    if (page === route.page) {
      if (page === "Источники" && data && canLeave())
        navigate([{ page, key: data.key }]);
      return;
    }
    if (data?.folder) {
      const folder = data.folder;
      const latest = last.current;
      const current = latest?.folders.find((f) => f.id === folder.id);
      if (
        !state ||
        !latest ||
        current?.version !== folder.version ||
        (page !== "Выбор чата" && !folder.source_ids.length) ||
        scope(latest) !== scope(state)
      ) {
        setError("Состав папки или доступ изменился. Проверьте выбор.");
        return;
      }
    }
    if (page === "Настройка источника" && data?.dialog) {
      if (!canLeave()) return;
      const d = data.dialog;
      const existing = last.current?.sources.find((s) => s.id === d.id);
      navigate([...stack, { page, ...data }]);
      // A newer catalog must never authorize resubmitting an older selection.
      if (
        d.selected !== !!existing ||
        (existing && existing.selection_version !== d.selection_version)
      ) {
        setConflict("Выбор или разрешения изменились. Выберите чат заново.");
      }
      return;
    }
    if (page === "Сообщение" && !lock.current) {
      evidenceOrigin.current = { route, scroll: window.scrollY };
      setError("");
      setStack([...stack, { page, ...data }]);
      return;
    }
    if (canLeave())
      navigate(page in tabs ? [{ page }] : [...stack, { page, ...data }]);
  }
  function back() {
    if (
      route.page === "Вопрос" &&
      !window.dispatchEvent(new Event("sova:dialog-back", { cancelable: true }))
    )
      return;
    if (route.page === "Сообщение") {
      setStack(stack.slice(0, -1));
      return;
    }
    if (nested && canLeave()) navigate(stack.slice(0, -1));
  }
  useEffect(() => {
    const web = tg();
    if (!web?.isVersionAtLeast("6.1")) return;
    const button = web.BackButton;
    if (nested) button.show();
    else button.hide();
    button.onClick(back);
    return () => {
      button.offClick(back);
    };
  });
  useEffect(() => {
    const web = tg();
    if (!web) return;
    function update() {
      const root = document.documentElement;
      root.dataset.theme = web!.colorScheme;
      root.style.setProperty("--viewport", web!.viewportStableHeight + "px");
    }
    update();
    web.onEvent("themeChanged", update);
    web.onEvent("viewportChanged", update);
    return () => {
      web.offEvent("themeChanged", update);
      web.offEvent("viewportChanged", update);
    };
  }, []);
  useLayoutEffect(() => {
    const origin = evidenceOrigin.current;
    window.scrollTo(0, origin?.route === route ? origin.scroll : 0);
    if (route.page !== "Сообщение") evidenceOrigin.current = null;
  }, [route.page]);
  function accept(next: State) {
    setOffline(false);
    const previous = last.current;
    if (
      !previous &&
      next.home_setup &&
      next.sources.length &&
      location.pathname === "/connect"
    )
      setStack([home]);
    if (previous) {
      const active = currentRoute.current;
      if (
        active.page === "Настройки" &&
        (previous.settings_version !== next.settings_version ||
          previous.model_config_version !== next.model_config_version ||
          previous.model_origin !== next.model_origin ||
          previous.embedding_model !== next.embedding_model ||
          previous.settings.model_name !== next.settings.model_name)
      ) {
        dirty.current = false;
        setConflict(
          "Настройки изменились. Откройте их заново и проверьте получателя, лимит и срок хранения.",
        );
      }
      if (active.page === "Папка" || active.page === "Выбор чата") {
        const version = (s: State) =>
          s.folders?.find((f) => f.id === active.key)?.version;
        if (
          scope(previous, []) !== scope(next, []) ||
          (active.key && version(previous) !== version(next))
        ) {
          dirty.current = false;
          setConflict(
            "Список чатов или права изменились. Проверьте выбор заново.",
          );
        }
      }
      if (active.page === "Настройка источника") {
        const find = (s: State) =>
          s.sources.find((x) => x.id === active.dialog?.id);
        const before = find(previous),
          after = find(next);
        if (
          !!before !== !!after ||
          before?.selection_version !== after?.selection_version ||
          before?.min_since !== after?.min_since ||
          !next.connected
        ) {
          dirty.current = false;
          setConflict("Выбор или разрешения изменились. Выберите чат заново.");
        }
      }
    }
    if (previous && scope(previous) !== scope(next)) {
      setStack((current) => {
        const kept = current.filter(
          (r) =>
            !["Сообщение", "Выпуски", "Вопрос", "Поиск", "Сводка"].includes(
              r.page,
            ),
        );
        return kept.length ? kept : [home];
      });
    }
    if (!previous) void import("./AnswerMarkdown").catch(() => {});
    last.current = next;
    setState(next);
  }
  function fail(e: unknown, checkingSession = false) {
    if (
      e instanceof ApiError &&
      (e.status === 401 || (checkingSession && e.status === 403))
    ) {
      generation.current++;
      setState(undefined);
      last.current = undefined;
      setStack([home]);
      dirty.current = false;
    }
    setError(errorText(e));
  }
  useEffect(() => {
    let active = true;
    let pending: number | undefined;
    let followUp: number | undefined;
    async function refresh(first = false) {
      const token = generation.current;
      if (
        !active ||
        lock.current === "exclusive" ||
        pending === token ||
        (!first && (document.hidden || !last.current))
      )
        return;
      pending = token;
      try {
        let data: State;
        try {
          data = await api<State>("/state");
        } catch (e) {
          if (
            managed ||
            !first ||
            !(e instanceof ApiError) ||
            e.status !== 401 ||
            !active
          )
            throw e;
          const init_data = tg()?.initData ?? "";
          if (init_data && launchSent.current) throw e;
          launchSent.current = true;
          await api("/session", {
            init_data,
            ...(init_data && window.self !== window.top
              ? { embedded: true }
              : {}),
          });
          try {
            data = await api<State>("/state");
          } catch (afterLogin) {
            if (
              init_data &&
              afterLogin instanceof ApiError &&
              afterLogin.status === 401
            ) {
              throw new ApiError(
                401,
                "Не удалось сохранить вход. Откройте чат с ботом в приложении Telegram на телефоне или компьютере и запустите приложение заново.",
              );
            }
            throw afterLogin;
          }
        }
        if (active && token === generation.current) accept(data);
      } catch (e) {
        if (active && token === generation.current) {
          if (
            last.current?.home_setup &&
            !(e instanceof ApiError && [401, 403].includes(e.status))
          )
            setOffline(true);
          else fail(e, true);
        }
      } finally {
        if (pending === token) pending = undefined;
        if (active && followUp === token && generation.current === token) {
          followUp = undefined;
          void refresh();
        }
      }
    }
    void refresh(true);
    const poll = () => refresh();
    const requestFresh = () => {
      if (pending === generation.current) followUp = pending;
      else void refresh();
    };
    const timer = window.setInterval(poll, 4000);
    document.addEventListener("visibilitychange", poll);
    window.addEventListener("sova:refresh", requestFresh);
    window.addEventListener("online", poll);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", poll);
      window.removeEventListener("sova:refresh", requestFresh);
      window.removeEventListener("online", poll);
    };
  }, [retry]);
  const metered = Boolean(state?.home_setup?.model);
  useEffect(() => {
    // When the user checks usage right after an answer the periodic snapshot
    // can still predate the charge. Reuse the same revision-aware read path.
    if (route.page === "Настройки" && metered)
      window.dispatchEvent(new Event("sova:refresh"));
  }, [route.page, metered]);
  async function run(
    fn: () => Promise<void>,
    mode: "exclusive" | "query" = "exclusive",
  ) {
    if (lock.current) return;
    // Serialize foreground actions, but let state polls invalidate evidence
    // while a search or preview is pending. Only writes supersede old polls.
    lock.current = mode;
    if (mode === "exclusive") generation.current++;
    const token = generation.current;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      if (token !== generation.current) return;
      if (
        route.page === "Расписание" &&
        e instanceof ApiError &&
        e.status === 409
      ) {
        // Fence a concurrent poll before fetching authoritative selections.
        lock.current = "exclusive";
        generation.current++;
        setError(
          "Источник изменился. Проверьте выбор чатов и повторите действие.",
        );
        try {
          accept(await api<State>("/state"));
        } catch (refreshError) {
          fail(refreshError, true);
        }
      } else fail(e);
    } finally {
      lock.current = null;
      setBusy(false);
    }
  }
  function save(
    path: string,
    data: object,
    destination?: Page,
    confirmText?: string,
  ) {
    if (confirmText && !window.confirm(confirmText)) return;
    void run(async () => {
      let conflict: ApiError | undefined;
      try {
        await api(path, data);
      } catch (e) {
        if (
          (path !== "/settings" &&
            path !== "/sources" &&
            !path.startsWith("/sources/") &&
            !path.startsWith("/folders")) ||
          !(e instanceof ApiError) ||
          e.status !== 409
        )
          throw e;
        conflict = e;
      }
      try {
        if (path === "/erase" && state?.mode === "personal") {
          last.current = undefined;
          setState(undefined);
          setStack([home]);
          dirty.current = false;
          setErased(true);
          return;
        }
        const latest = await api<State>("/state");
        accept(latest);
        if (conflict) {
          dirty.current = false;
          setConflict(conflict.message);
          return;
        }
        if (
          route.page === "Синхронизация" &&
          !destination &&
          path.startsWith("/sources/")
        ) {
          // A successful pause or resume rotates the revision and the catalog.
          const updated = latest.sources.find((s) => s.id === route.key);
          navigate([
            ...stack.slice(0, -1),
            { ...route, selectionVersion: updated?.selection_version },
          ]);
        } else navigate(destination ? [{ page: destination }] : stack.slice());
      } catch (e) {
        setState(undefined);
        last.current = undefined;
        setStack([home]);
        throw e;
      }
    });
  }
  if (erased)
    return (
      <main className="center">
        <h1>Данные удалены</h1>
        {managed && <BotLink />}
        <p>
          История, сводки и настройки удалены на сервере. Чтобы войти снова,
          откройте приложение из чата с ботом.
        </p>
        <p>
          Завершите сессию в Telegram в разделе «Устройства». Уточните у
          оператора срок удаления резервных копий. Доставленные сообщения могут
          остаться у получателей.
        </p>
      </main>
    );
  if (!state)
    return (
      <main className="center">
        {error ? (
          <>
            <h1>{brand}</h1>
            <p role="alert">{error}</p>
            {managed && <BotLink />}
            <button
              className="primary"
              onClick={() => {
                setError("");
                setRetry(retry + 1);
              }}
            >
              Повторить
            </button>
          </>
        ) : (
          <LoaderCircle className="spin" aria-label="Загрузка" />
        )}
      </main>
    );
  const labels: Partial<Record<Page, string>> = {
    Обзор: brand,
    "Выбор чата": "Выбор чатов",
  };
  const heading = labels[route.page] ?? route.page;
  const welcome = route.page === "Обзор" && !state.sources.length;
  const sourceChanged =
    route.page === "Синхронизация" &&
    (!route.selectionVersion ||
      state.sources.find((s) => s.id === route.key)?.selection_version !==
        route.selectionVersion);
  const overlay = route.page === "Сообщение";
  const base = overlay ? stack.at(-2)! : route;
  function validateEvidence(items: { id: string; answer: Answer }[]) {
    const origin = evidenceOrigin.current;
    const message = route.message;
    if (!origin || origin.route !== base || !message) return;
    // Pin the exact clicked object once, then match the same release or turn
    // across fresh JSON. Another item may cite the same message.
    origin.ownerId ??= items.find((item) =>
      item.answer.sources.includes(message),
    )?.id;
    const owner = items.find((item) => item.id === origin.ownerId);
    if (!owner || !cites(owner.answer, message)) {
      setStack((current) =>
        current.at(-1) === route ? current.slice(0, -1) : current,
      );
    }
  }
  return (
    <Session.Provider
      value={{
        state,
        avatars,
        go,
        back,
        validateEvidence: overlay ? validateEvidence : undefined,
        save,
        busy,
        run: (query) => void run(query, "query"),
        dirty: () => {
          dirty.current = true;
        },
      }}
    >
      <main
        className={
          route.page === "Вопрос"
            ? "plain conversation"
            : nested || welcome
              ? "plain"
              : ""
        }
      >
        {!welcome &&
          route.page !== "Вопрос" &&
          (route.page === "Обзор" ? (
            <header className="home-bar">
              <div className="identity">
                <Mark />
                <div>
                  <h1>{brand}</h1>
                  {state.mode === "demo" && <small>Демо</small>}
                </div>
              </div>
              <button
                className="find-pill"
                aria-label="Найти сообщение"
                onClick={() => go("Поиск")}
              >
                <Search size={18} />
                <span>Поиск</span>
              </button>
              <button
                className="glass-circle"
                aria-label="Открыть настройки"
                onClick={() => go("Настройки")}
              >
                <Settings size={22} />
              </button>
            </header>
          ) : (
            <header className="page-bar">
              {nested && (
                <button
                  className="glass-circle"
                  aria-label="Назад"
                  onClick={back}
                >
                  <ChevronLeft />
                </button>
              )}
              <h1>{heading}</h1>
              {state.mode === "demo" && (
                <span className="demo-label">Демо</span>
              )}
            </header>
          ))}
        {busy && (
          <div className="saving" role="status" aria-label="Обработка" />
        )}
        {offline && (
          <button
            className="notice"
            role="alert"
            onClick={() => window.dispatchEvent(new Event("sova:refresh"))}
          >
            Нет связи с Совой. Данные могут устареть. Повторить
          </button>
        )}
        {error && (
          <button role="alert" className="notice" onClick={() => setError("")}>
            {error}
          </button>
        )}
        <section hidden={overlay} inert={busy} key={base.page}>
          {conflict || sourceChanged ? (
            <>
              <p role="alert">
                {conflict ||
                  "Источник изменился или был удалён. Выберите его заново."}
              </p>
              <button
                className="primary"
                onClick={() => {
                  if (route.page === "Настройки") {
                    navigate([{ page: "Настройки" }]);
                    return;
                  }
                  void run(async () => {
                    accept(await api<State>("/state"));
                    navigate(
                      route.page === "Синхронизация" ||
                        route.page === "Папка" ||
                        route.folder
                        ? [{ page: "Источники" }]
                        : [home, { page: "Выбор чата" }],
                    );
                  });
                }}
              >
                Открыть заново
              </button>
            </>
          ) : (
            <Screen route={base} />
          )}
        </section>
        {overlay && (
          <Screen
            key={
              state.sources.find(
                (source) => source.id === route.message?.source_id,
              )?.evidence_version
            }
            route={route}
          />
        )}
        {!nested && !welcome && (
          <nav>
            {(Object.keys(tabs) as Tab[]).map((page) => {
              const Icon = tabs[page];
              return (
                <button
                  key={page}
                  aria-current={page === route.page ? "page" : undefined}
                  onClick={() => go(page)}
                >
                  <Icon
                    size={23}
                    strokeWidth={page === route.page ? 2.45 : 1.9}
                    aria-hidden
                  />
                  {page}
                </button>
              );
            })}
          </nav>
        )}
      </main>
    </Session.Provider>
  );
}
