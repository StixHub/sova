import { managed } from "./Managed";
import { sharing, reviewLine } from "./HomeStatus";
import AccountConnect from "./AccountConnect";
import { useState, useLayoutEffect, useRef, useMemo, useEffect } from "react";
import {
  chatKinds,
  indexCatalog,
  searchCatalog,
  type ChatKind,
} from "./catalog";
import {
  ArrowRight,
  Check,
  FolderPlus,
  SlidersHorizontal,
  Search,
  FolderClosed,
  ChevronRight,
  ShieldCheck,
  CalendarDays,
  Pause,
  Play,
  Pencil,
  MessagesSquare,
  ScanLine,
  TextSearch,
  BookOpen,
} from "lucide-react";
import {
  appBrand,
  type Folder,
  type State,
  providerOrigin,
  topicLimit,
  nameOf,
  count,
  date,
  id,
  toggle,
  type Source,
  type Dialog,
} from "./api";
import { SearchField, Avatar, Row, Choice, useApp, useGet } from "./ui";
import { FolderActions, FolderStrip } from "./Folders";
import { WelcomeArt, ReportArt, ActionIcon } from "./Ribbon";
import { digestPermissions, nextDigest, studySchedule } from "./Digests";
const status = {
  loading: "Загружаем историю",
  indexing: "Индексируем",
  reviewing: "Готовим обзор",
  ready: "Готово",
  paused: "На паузе",
  blocked: "Нет доступа",
  stale: "Нужна сверка",
  error: "Ошибка",
};
function stage(s: Source): Source["status"] {
  if (s.status !== "ready") return s.status;
  if (s.error) return "error";
  if (s.total != null && s.loaded < s.total && !s.retention_since)
    return "loading";
  if (
    s.indexed < s.loaded ||
    (s.semantic_total != null && (s.semantic_indexed ?? 0) < s.semantic_total)
  )
    return "indexing";
  if (s.review_total != null && s.reviewed < s.review_total) return "reviewing";
  return "ready";
}
function Welcome() {
  const { state, go } = useApp();
  const demo = state.mode === "demo";
  return (
    <div className="welcome">
      <div className="intro">
        <WelcomeArt />
        <h1>{appBrand()}</h1>
        <p>Ответы и сводки из ваших чатов</p>
      </div>
      <div className="benefits">
        <Row
          icon={MessagesSquare}
          title="Соберите чаты в папки"
          sub="Выберите темы и период"
        />
        <Row
          icon={TextSearch}
          title="Задайте вопрос"
          sub="Проверяйте ответы по сообщениям"
        />
        <Row
          icon={CalendarDays}
          title="Настройте дайджест"
          sub="Получайте главное по расписанию"
        />
      </div>
      <div className="start">
        <button
          className="primary"
          onClick={() => go(state.connected ? "Выбор чата" : "Приватность")}
        >
          {demo
            ? "Попробовать демо"
            : state.connected
              ? "Выбрать чаты"
              : "Как подключить чаты"}
          <ArrowRight size={20} />
        </button>
        <p>
          {demo
            ? "Вымышленные чаты без доступа к Telegram"
            : state.connected
              ? "Вы сами выбираете источники и период"
              : "Вы вошли в Сову. Чаты ещё не подключены."}
        </p>
        <button className="link" onClick={() => go("Настройки")}>
          Приватность и настройки
        </button>
      </div>
    </div>
  );
}
function CommonSync({ sources, now }: { sources: Source[]; now: string }) {
  if (
    !sources.length ||
    sources.some(
      (s) => !s.last_sync || ["paused", "blocked"].includes(s.status),
    )
  )
    return null;
  const sync = sources.reduce(
    (oldest, s) =>
      Date.parse(s.last_sync!) < Date.parse(oldest) ? s.last_sync! : oldest,
    sources[0].last_sync!,
  );
  const at = new Date(sync);
  const label =
    at.toDateString() === new Date(now).toDateString()
      ? at.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })
      : date(sync);
  return (
    <time dateTime={sync} title={"Все источники проверены к " + date(sync)}>
      Сверка {label}
    </time>
  );
}
export function Overview() {
  const { state, go } = useApp();
  if (!state.sources.length) return <Welcome />;
  const ready = state.sources.filter((s) => stage(s) === "ready").length;
  const catalog = state.account_catalog;
  const interrupted = !!(
    state.home_setup &&
    catalog &&
    ["offline", "revoked", "limited"].includes(catalog.status)
  );
  const all = ready === state.sources.length && !interrupted;
  const background = reviewLine(state, state.sources);
  const paused =
    state.mode === "personal" &&
    state.digests.length > 0 &&
    (!state.connected ||
      (state.home_setup
        ? state.home_scheduler?.active === false
        : !!state.home_notifications && state.home_notifications !== "ready") ||
      (!state.study_archive &&
        (!state.settings.model_enabled || !state.settings.daily_budget_usd)));
  const next =
    !paused &&
    nextDigest(
      state.digests.filter(
        (d) => digestPermissions(d, state.sources).canPreview,
      ),
      state.now,
    );
  const summary = next && studySchedule(state, next.id);
  return (
    <>
      <div className="metric overview-metric">
        <div>Сообщений в поиске</div>
        <strong>
          {count(
            state.sources.reduce(
              (n, s) => n + (s.status === "blocked" ? 0 : s.indexed),
              0,
            ),
          )}
        </strong>
        <div className="readiness">
          <span className={all ? "good" : "pending"}>
            <span className="ready-symbol" aria-hidden>
              {all ? <Check size={11} strokeWidth={3.5} /> : <span />}
            </span>
            {interrupted
              ? catalog?.status === "limited"
                ? "Пауза Telegram" +
                  (catalog.retry_at
                    ? " до " +
                      date(catalog.retry_at, state.home_setup?.timezone)
                    : "")
                : "Сверка приостановлена"
              : all
                ? state.home_setup
                  ? "Поиск готов"
                  : "Все источники готовы"
                : "Готово " + ready + " из " + state.sources.length}
          </span>
          <CommonSync sources={state.sources} now={state.now} />
        </div>
        {background && (
          <div className="review-line" role="status">
            {background}
          </div>
        )}
      </div>
      <div className="actions">
        <button onClick={() => go("Вопрос")}>
          <ActionIcon kind="ask" />
          Спросить
        </button>
        {summary ? (
          <button onClick={() => go("Сводка", { key: summary.id })}>
            <ActionIcon kind="schedule" />
            Сводка
          </button>
        ) : (
          <button onClick={() => go("Выбор чата")}>
            <ActionIcon kind="add" />
            Добавить
          </button>
        )}
        <button onClick={() => go("Выпуски")}>
          <ActionIcon kind="news" />
          Выпуски
        </button>
      </div>
      <button
        className="banner"
        onClick={() => go(next || paused ? "Дайджесты" : "Расписание")}
      >
        <span className="grow">
          <span className="report-title">
            {next
              ? next.title
              : paused
                ? "Выпуски на паузе"
                : "Настроить дайджест"}
          </span>
          <small>
            {next
              ? date(next.at, next.timezone, true)
              : paused
                ? "Открыть дайджесты"
                : "Сводка по чатам"}
            {!next && <ChevronRight size={14} />}
          </small>
        </span>
        <ReportArt />
      </button>
      <Sources compact />
      {!state.settings.model_enabled && !state.study_archive && (
        <p>Доступен поиск по словам</p>
      )}
    </>
  );
}
function FolderShortcuts({ folder }: { folder: Folder }) {
  const { go, state } = useApp();
  const unavailable =
    !state.connected ||
    !folder.source_ids.length ||
    folder.source_ids.some((key) => !state.sources.some((s) => s.id === key));
  return (
    <div className="actions">
      <button onClick={() => go("Выбор чата", { folder })}>
        <ActionIcon kind="add" />
        Добавить
      </button>
      <button disabled={unavailable} onClick={() => go("Вопрос", { folder })}>
        <ActionIcon kind="ask" />
        Спросить
      </button>
      <button
        disabled={unavailable}
        onClick={() => go("Расписание", { folder })}
      >
        <ActionIcon kind="schedule" />
        Дайджест
      </button>
    </div>
  );
}
export function Sources({
  compact = false,
  folderId,
}: {
  compact?: boolean;
  folderId?: string;
}) {
  const { state, go } = useApp();
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState(catalogPage);
  const folder = state.folders?.find((f) => f.id === folderId);
  const membership = folder && new Set(folder.source_ids);
  const term = query.trim().toLowerCase();
  const visible = state.sources.filter(
    (s) =>
      (!membership || membership.has(s.id)) &&
      nameOf(s).toLowerCase().includes(term),
  );
  return (
    <>
      {!compact && <AccountConnect view="sources" />}
      {compact ? (
        <h2 className="source-heading">
          Источники{" "}
          <button onClick={() => go("Источники")}>
            Все{state.study_archive ? " " + count(visible.length) : ""}{" "}
            <ChevronRight size={15} />
          </button>
        </h2>
      ) : folder ? (
        <FolderShortcuts folder={folder} />
      ) : (
        <FolderActions />
      )}
      {!compact && (
        <>
          <FolderStrip
            active={folder?.id ?? ""}
            choose={(f) => {
              setShown(catalogPage);
              go("Источники", { key: f?.id });
              setQuery("");
            }}
          />
          {folder && <FolderActions folder={folder} />}
          {state.sources.length > 5 && (
            <SearchField
              label="Поиск по источникам"
              value={query}
              onChange={(v) => {
                setQuery(v);
                setShown(catalogPage);
              }}
            />
          )}
        </>
      )}
      <div className="group source-list">
        {visible.slice(0, compact ? 5 : shown).map((s) => (
          <Row
            key={s.id}
            leading={<Avatar id={s.id} name={nameOf(s)} />}
            title={nameOf(s)}
            sub={
              s.error ||
              (state.home_setup && stage(s) === "ready"
                ? s.background?.queued
                  ? "К разбору · " + count(s.background.queued)
                  : "В поиске"
                : status[stage(s)])
            }
            action={() =>
              go("Синхронизация", {
                key: s.id,
                selectionVersion: s.selection_version,
              })
            }
            end={
              <span
                className="source-count"
                title={
                  s.status === "blocked"
                    ? "Нет доступа"
                    : "Сообщений в поиске · " + count(s.indexed)
                }
              >
                {s.status === "blocked" ? (
                  "—"
                ) : (
                  <>
                    <span className="visually-hidden">
                      Сообщений в поиске —{" "}
                    </span>
                    {count(s.indexed)}
                  </>
                )}
              </span>
            }
          />
        ))}
      </div>
      {!compact && visible.length > shown && (
        <button
          className="link"
          onClick={() => setShown((n) => n + catalogPage)}
        >
          Показать ещё
        </button>
      )}
      {!compact && !visible.length && (
        <p>
          {query
            ? "Ничего не найдено"
            : folder
              ? "В папке пока нет чатов. Нажмите «Изменить папку», чтобы выбрать их."
              : "Выберите первый чат или канал."}
        </p>
      )}
    </>
  );
}
type Selection = {
  dialog_id: string;
  selection_version: string;
  label: string;
  context: string;
  topic_ids: string[];
  since: string;
};
function defaultSince(now: string, min: string | null) {
  const ordinary = new Date(Date.parse(now) - 30 * 86400000)
    .toISOString()
    .slice(0, 10);
  return min && min > ordinary ? min : ordinary;
}

function catalogDescription(
  d: Dialog,
  item: Selection | undefined,
  today: string,
  stale: boolean,
  available: boolean,
) {
  if (stale) return "Выбор изменился · обновить";
  if (!d.allowed) return d.reason || "Нет разрешения";
  if (d.selected) return "Уже добавлен";
  if (!available) return "Пока недоступен";
  const kind =
    { group: "Группа", channel: "Канал", private: "Личный чат" }[d.kind] ??
    "Чат";
  const topics = item?.topic_ids.length;
  const label = topics
    ? "Темы · " + topics
    : d.topics.length
      ? "Все темы"
      : kind;
  const since = item?.since ?? defaultSince(today, d.min_since);
  if (!item && (d.username || d.saved || d.bot || d.archived)) {
    return [
      d.saved ? "Избранное" : d.bot ? "Бот" : kind,
      d.username && "@" + d.username,
      d.archived && "Архив",
    ]
      .filter(Boolean)
      .join(" · ");
  }
  return label + " · с " + since.split("-").reverse().join(".");
}

const catalogPage = 44;

export function Catalog({ initialFolder }: { initialFolder?: Folder }) {
  const { state } = useApp();
  const info = state.account_catalog;
  return (
    <>
      <AccountConnect view="picker" />
      {(!info || info.status === "ready" || info.updated_at) && (
        <CatalogList initialFolder={initialFolder} />
      )}
    </>
  );
}
function CatalogList({ initialFolder }: { initialFolder?: Folder }) {
  const { state, go, save, dirty } = useApp();
  const [list, loading] = useGet<Dialog[]>(
    "/catalog",
    state.account_catalog?.revision,
  );
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<ChatKind>("Все");
  const [shown, setShown] = useState(catalogPage);
  const index = useMemo(() => indexCatalog(list ?? []), [list]);
  const [newOnly, setNewOnly] = useState(false);
  const matches = useMemo(() => {
    const found = searchCatalog(index, query, kind);
    return newOnly ? found.filter((d) => !d.selected) : found;
  }, [index, query, kind, newOnly]);
  const [chosen, setChosen] = useState(new Map<string, Selection>());
  const [editing, setEditing] = useState<string>();
  const more = useRef<HTMLButtonElement | null>(null);
  const tools = useRef<HTMLDivElement | null>(null);
  function filter(text: string, type: ChatKind) {
    setQuery(text);
    setKind(type);
    setShown(catalogPage);
    // A sticky search field can be several screens away from the first hit.
    const node = tools.current;
    if (node && window.scrollY > node.offsetTop)
      window.scrollTo(0, node.offsetTop);
  }
  useEffect(() => {
    const button = more.current;
    if (!button || !window.IntersectionObserver || editing) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) setShown((n) => n + catalogPage);
      },
      { rootMargin: "500px" },
    );
    observer.observe(button);
    return () => observer.disconnect();
  }, [shown, matches, editing]);
  const opener = useRef<HTMLButtonElement | null>(null);
  const cancel = useRef<HTMLButtonElement | null>(null);
  useLayoutEffect(() => {
    const target = editing ? cancel.current : opener.current;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView?.({ block: editing ? "start" : "center" });
  }, [editing]);
  const [folder, setFolder] = useState<Folder | "new" | undefined>(
    initialFolder,
  );
  const [title, setTitle] = useState("");
  const [today] = useState(state.now);
  if (!state.connected)
    return (
      <button className="primary" onClick={() => go("Приватность")}>
        Как подключить аккаунт
      </button>
    );
  if (!list) return loading;
  const existing = new Map(state.sources.map((s) => [s.id, s]));
  const stale = (d: Dialog) =>
    d.selected !== existing.has(d.id) ||
    (d.selected &&
      existing.get(d.id)?.selection_version !== d.selection_version);
  if (
    state.study_archive &&
    !state.account_catalog &&
    !chosen.size &&
    !editing &&
    list.length > 0 &&
    list.every((d) => d.allowed && d.selected && !stale(d))
  ) {
    const current = state.folders.find((f) => f.id === initialFolder?.id);
    return (
      <>
        <div className="group">
          <Row
            icon={Check}
            color="#25b577"
            title="Все чаты учебного архива уже в Сове"
            sub="Другие чаты Telegram не подключены."
          />
        </div>
        <h2>{current?.title ?? "Папки"}</h2>
        <div className="group">
          {current && (
            <Row
              icon={FolderClosed}
              color="#007aff"
              title="Выбрать чаты для папки"
              action={() => go("Папка", { key: current.id })}
            />
          )}
          <Row
            icon={FolderPlus}
            color="#007aff"
            title="Новая папка"
            action={() => go("Папка")}
          />
          {!current &&
            state.folders.map((f) => (
              <Row
                key={f.id}
                icon={FolderClosed}
                color="#007aff"
                title={f.title}
                action={() => go("Папка", { key: f.id })}
              />
            ))}
        </div>
        <p>
          Один чат можно добавить в несколько папок. Состав уже настроенных
          дайджестов сохранится.
        </p>
      </>
    );
  }
  const available = (d: Dialog) =>
    d.allowed &&
    !d.selected &&
    !stale(d) &&
    !!d.selection_version &&
    (!d.min_since || d.min_since <= today.slice(0, 10));
  const results = matches.filter(available);
  const all = results.length > 0 && results.every((d) => chosen.has(d.id));
  const hiddenSelection =
    chosen.size > results.filter((d) => chosen.has(d.id)).length;
  const collisions = [...chosen.keys()].filter((key) => existing.has(key));
  const remaining = results.filter((d) => !chosen.has(d.id)).length;
  const destination = folder && folder !== "new" ? folder : undefined;
  const outdated =
    destination &&
    state.folders.find((f) => f.id === destination.id)?.version !==
      destination.version;
  const limit = 500 - (destination?.source_ids.length ?? 0);
  function select(rows: Dialog[], remove: boolean) {
    dirty();
    const next = new Map(chosen);
    for (const d of rows) {
      if (remove) next.delete(d.id);
      else if (!next.has(d.id))
        next.set(d.id, {
          dialog_id: d.id,
          selection_version: d.selection_version,
          label: "",
          context: "",
          topic_ids: [],
          since: defaultSince(today, d.min_since),
        });
    }
    setChosen(next);
  }
  return (
    <div className={editing ? "catalog editing" : "catalog"}>
      <div className="destination">
        <label>
          <FolderClosed aria-hidden size={21} />
          <select
            aria-label="Папка"
            value={
              folder === "new"
                ? "new"
                : destination
                  ? "id:" + destination.id
                  : ""
            }
            onChange={(e) => {
              dirty();
              const value = e.target.value;
              setFolder(
                value === "new"
                  ? "new"
                  : state.folders.find((f) => "id:" + f.id === value),
              );
            }}
          >
            <option value="">Все чаты</option>
            {destination &&
              !state.folders.some((f) => f.id === destination.id) && (
                <option disabled value={"id:" + destination.id}>
                  {destination.title} · удалена
                </option>
              )}
            {(state.folders ?? []).map((f) => (
              <option key={f.id} value={"id:" + f.id}>
                {f.title}
              </option>
            ))}
            <option value="new">Новая папка</option>
          </select>
        </label>
        {folder !== "new" && (
          <button
            aria-label="Новая папка"
            onClick={() => {
              dirty();
              setFolder("new");
            }}
          >
            <FolderPlus size={21} />
            <span>Новая</span>
          </button>
        )}
      </div>
      {folder === "new" && (
        <div className="group">
          <label>
            Название папки
            <input
              autoFocus
              maxLength={64}
              placeholder="Например, ВШЭ"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
        </div>
      )}
      {state.account_catalog ? (
        <p className="selection-summary">
          История только выбранных чатов. По умолчанию за 30 дней. Период можно
          изменить. <span>Уже добавлено · {count(existing.size)}</span>
        </p>
      ) : (
        <>
          <p className="selection-summary">
            Все темы за 30 дней или с даты допуска. Период и темы можно
            изменить.
          </p>
          {state.mode === "personal" && <p>{disclosure(state)}</p>}
        </>
      )}
      <div ref={tools} className="catalog-tools" hidden={!!editing}>
        <SearchField
          label="Поиск чатов"
          placeholder={
            state.account_catalog
              ? "Название или @username"
              : "Поиск чатов и каналов"
          }
          value={query}
          onChange={(value) => filter(value, kind)}
          disabled={!!editing}
        />
        {state.account_catalog && (
          <div className="chat-filters" role="group" aria-label="Тип чата">
            {(existing.size > 0 || newOnly) && (
              <button
                aria-pressed={newOnly}
                onClick={() => {
                  setNewOnly(!newOnly);
                  filter(query, kind);
                }}
              >
                Только новые
              </button>
            )}
            {chatKinds.map((type) => (
              <button
                key={type}
                aria-pressed={kind === type}
                onClick={(event) => {
                  filter(query, type);
                  event.currentTarget.scrollIntoView?.({
                    inline: "nearest",
                    block: "nearest",
                  });
                }}
              >
                {type}
              </button>
            ))}
          </div>
        )}
        <div className="folder-tools">
          {state.account_catalog && (
            <span className="catalog-count" aria-live="polite">
              {query || kind !== "Все" || newOnly ? "Найдено" : "Telegram"} ·{" "}
              {count(matches.length)}
            </span>
          )}
          <button
            disabled={
              !!editing ||
              !results.length ||
              (!all && remaining + chosen.size > limit)
            }
            onClick={() => select(results, all)}
          >
            {all
              ? hiddenSelection
                ? "Снять найденные"
                : "Снять все"
              : "Выбрать все"}
          </button>
          {chosen.size > 0 && (!all || hiddenSelection) && (
            <button disabled={!!editing} onClick={() => setChosen(new Map())}>
              Снять все
            </button>
          )}
        </div>
      </div>
      {!all && !editing && remaining + chosen.size > limit && (
        <p>
          {destination
            ? "В папке осталось мест · " + limit + ". "
            : "За раз можно добавить до 500 чатов. "}
          Уточните поиск.
        </p>
      )}
      <div className="group">
        {matches.slice(0, shown).map((d) => {
          const item = chosen.get(d.id);
          const canAdd = available(d);
          return (
            <div
              className="catalog-item"
              key={d.id}
              hidden={!!editing && editing !== d.id}
            >
              <div className="catalog-line">
                <button
                  className="row"
                  role="checkbox"
                  aria-label={d.title}
                  aria-checked={!!item || existing.has(d.id)}
                  aria-describedby={"description-" + d.id}
                  disabled={
                    !!editing ||
                    (!canAdd && !stale(d)) ||
                    (!item && chosen.size >= 500 && !stale(d))
                  }
                  onClick={() =>
                    item
                      ? select([d], true)
                      : stale(d)
                        ? go("Настройка источника", { dialog: d })
                        : select([d], !!item)
                  }
                >
                  <Avatar id={d.id} name={d.title} />
                  <span className="grow">
                    <span>{d.title}</span>
                    <small id={"description-" + d.id}>
                      {catalogDescription(d, item, today, stale(d), canAdd)}
                    </small>
                    {item?.label && item.label !== d.title && (
                      <small>{item.label}</small>
                    )}
                  </span>
                  <span className="tick">
                    {(item || existing.has(d.id)) && (
                      <Check size={16} strokeWidth={3} />
                    )}
                  </span>
                </button>
                {canAdd && (
                  <button
                    className="tune"
                    aria-label={"Настроить " + d.title}
                    aria-expanded={editing === d.id}
                    disabled={!!editing || (!item && chosen.size >= 500)}
                    onClick={(e) => {
                      opener.current = e.currentTarget;
                      setEditing(d.id);
                    }}
                  >
                    <SlidersHorizontal size={19} />
                  </button>
                )}
              </div>
              {editing === d.id && (
                <div className="inline-editor">
                  <button
                    ref={cancel}
                    className="link"
                    onClick={() => setEditing(undefined)}
                  >
                    Отмена
                  </button>
                  {!canAdd ? (
                    <p role="alert">Чат уже добавлен. Закройте настройку.</p>
                  ) : (
                    <Editor
                      dialog={d}
                      draft={item}
                      apply={(value) => {
                        dirty();
                        setChosen(new Map(chosen).set(d.id, value));
                        setEditing(undefined);
                      }}
                    />
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {!matches.length && <p>Доступных чатов не найдено</p>}
      {!editing && matches.length > shown && (
        <button
          ref={more}
          className="link"
          onClick={() => setShown((n) => n + catalogPage)}
        >
          Показать ещё
        </button>
      )}
      <div className="batch-footer" hidden={!!editing}>
        {!!collisions.length && (
          <>
            <p role="alert">
              Уже добавлены в другом окне · {collisions.length}. Остальной выбор
              сохранён.
            </p>
            <button
              className="link"
              onClick={() =>
                setChosen(
                  new Map([...chosen].filter(([key]) => !existing.has(key))),
                )
              }
            >
              Убрать добавленные
            </button>
          </>
        )}
        {outdated ? (
          <p role="alert">Папка изменилась. Выберите папку заново.</p>
        ) : chosen.size > limit ? (
          <p role="alert">В папке осталось мест · {limit}</p>
        ) : null}
        <button
          className="primary"
          disabled={
            !!editing ||
            !chosen.size ||
            !!collisions.length ||
            chosen.size > limit ||
            outdated ||
            (folder === "new" && !title.trim())
          }
          onClick={() =>
            save(
              "/sources/batch",
              {
                selections: [...chosen.values()],
                ...(destination
                  ? {
                      folder_id: destination.id,
                      folder_version: destination.version,
                    }
                  : folder === "new"
                    ? { folder_title: title.trim() }
                    : {}),
              },
              "Обзор",
            )
          }
        >
          Добавить {chosen.size || "чаты"}
        </button>
      </div>
    </div>
  );
}
function disclosure(state: State) {
  if (managed)
    return (
      "История выбранных чатов хранится на сервере Совы. " + sharing(state)
    );
  if (state.home_setup) return sharing(state);
  if (state.study_writer)
    return "Модель получает сообщения выбранных чатов для фонового разбора, а также вопросы и подходящие фрагменты для ответов и дайджестов.";
  if (state.home_notifications)
    return "Сообщения выбранных чатов хранятся на этом компьютере. Модели их не получают. Вопросы из браузера остаются в Сове.";
  if (state.account_catalog)
    return "История выбранных чатов хранится на сервере Совы. Переписка не отправляется модели. Вопросы в приложении видны только здесь.";
  if (state.study_archive)
    return "Учебный архив на сервере. Сова читает копию выбранных чатов и готовые разборы. Telegram видит вашу переписку с ботом. Вопросы из приложения остаются в приложении.";
  return state.mode === "demo"
    ? "Вымышленные данные, без внешних запросов."
    : "Хранение на сервере. Оператор имеет доступ. Telegram видит переписку с ботом. Вопросы из Mini App в чат с ботом не отправляются. Модель — " +
        (state.settings.model_enabled
          ? "включена · " +
            (providerOrigin(state.model_origin) || "нет адреса") +
            (state.settings.semantic_enabled
              ? ". Вся выбранная история будет передана для индексации"
              : "")
          : "выключена") +
        ".";
}
export function Editor({
  dialog: d,
  draft,
  apply,
}: {
  dialog: Dialog;
  draft?: Selection;
  apply?: (value: Selection) => void;
}) {
  const { state, save, dirty } = useApp();
  const [existing] = useState(() => state.sources.find((s) => s.id === d.id));
  const [version] = useState(d.selection_version);
  const min = d.min_since ?? "";
  const [label, setLabel] = useState(
    draft?.label ?? (existing?.label || (apply ? "" : d.title)),
  );
  const [context, setContext] = useState(
    draft?.context ?? existing?.context ?? "",
  );
  const [since, setSince] = useState(
    [
      min,
      draft?.since || existing?.since || defaultSince(state.now, min),
    ].sort()[1],
  );
  const [topics, setTopics] = useState(
    draft?.topic_ids ?? existing?.topic_ids ?? [],
  );
  const [all, setAll] = useState(
    draft?.topic_ids.length === 0 ||
      existing?.topic_ids.length === 0 ||
      (!d.topics.length && !existing),
  );
  const selected = all ? [] : topics;
  const valid =
    all ||
    (topics.length > 0 &&
      topics.length <= topicLimit &&
      topics.every((t) => d.topics.some((x) => x.id === t)));
  return (
    <div className="source-editor" onChange={dirty}>
      <div className="group">
        <Row
          leading={<Avatar id={d.id} name={d.title} />}
          title={d.title}
          sub={state.mode === "demo" ? "Вымышленный чат" : "Личная история"}
        />
      </div>
      {d.topics.length > 0 && (
        <>
          <h2>Темы</h2>
          {d.topics.length > topicLimit && (
            <p className="topic-limit" role="status">
              Выбрано тем · {topics.length} из {topicLimit} допустимых
            </p>
          )}
          <div className="group">
            <Choice
              title="Все темы"
              checked={all}
              onChange={() => {
                dirty();
                setAll(!all);
                setTopics([]);
              }}
            />
            {d.topics.map((t) => (
              <Choice
                key={t.id}
                title={t.title}
                checked={!all && topics.includes(t.id)}
                disabled={topics.length >= topicLimit && !topics.includes(t.id)}
                onChange={() => {
                  dirty();
                  setAll(false);
                  setTopics(toggle(topics, t.id));
                }}
              />
            ))}
          </div>
        </>
      )}
      {min && (
        <p>
          История разрешена с{" "}
          {new Date(min).toLocaleDateString("ru-RU", {
            day: "numeric",
            month: "long",
            year: "numeric",
            timeZone: "UTC",
          })}{" "}
          (UTC).
        </p>
      )}
      <div className="group">
        <label>
          Начиная с (UTC)
          <input
            type="date"
            min={min || undefined}
            max={state.now.slice(0, 10)}
            value={since}
            onChange={(e) => setSince(e.target.value)}
          />
        </label>
        <label>
          Название
          <input
            maxLength={160}
            placeholder={d.title}
            value={label}
            onChange={(e) => setLabel(e.target.value)}
          />
        </label>
        <label>
          Контекст
          <textarea
            maxLength={4000}
            placeholder="О чём здесь пишут"
            value={context}
            onChange={(e) => setContext(e.target.value)}
          />
        </label>
      </div>
      <p>
        {all
          ? "Весь чат"
          : topics.length > 6
            ? "Выбрано тем · " + topics.length
            : d.topics
                .filter((t) => topics.includes(t.id))
                .map((t) => t.title)
                .join(", ") || "Выберите темы"}{" "}
        · {disclosure(state)}
      </p>
      <button
        disabled={
          !version ||
          !valid ||
          !since ||
          since < min ||
          since > state.now.slice(0, 10)
        }
        className="primary"
        onClick={() => {
          const selection = {
            dialog_id: d.id,
            selection_version: version,
            topic_ids: selected,
            label,
            context,
            since,
          };
          if (apply) return apply(selection);
          save(
            "/sources",
            selection,
            "Обзор",
            existing
              ? "Обновить источник? Исключённая история будет удалена."
              : undefined,
          );
        }}
      >
        {apply ? "Применить" : "Сохранить"}
      </button>
    </div>
  );
}
export function Progress({ sourceId }: { sourceId: string }) {
  const { state, save, go } = useApp();
  const [catalog, loading] = useGet<Dialog[]>("/catalog");
  const s = state.sources.find((x) => x.id === sourceId);
  if (!s) return <p>Источник недоступен</p>;
  const d = catalog?.find((x) => x.id === sourceId);
  const base = "/sources/" + id(s.id) + "/";
  // Bind the request before confirmation, independently of future polls.
  const revision = { selection_version: s.selection_version };
  const paused = s.status === "paused";
  const track = (label: string, value: number, total = s.total) =>
    total != null && total > 0 && value <= total ? (
      <progress aria-label={label} max={total} value={value} />
    ) : undefined;
  return (
    <>
      <div className="metric">
        <Avatar id={s.id} name={nameOf(s)} />
        <h3>{nameOf(s)}</h3>
        <span className={stage(s) === "ready" ? "good" : "pending"}>
          {state.home_setup && stage(s) === "ready"
            ? "Поиск готов"
            : status[stage(s)]}
        </span>
      </div>
      <p>
        {s.error} С{" "}
        {new Date(s.since).toLocaleDateString("ru-RU", {
          year: "numeric",
          month: "long",
          day: "numeric",
          timeZone: "UTC",
        })}{" "}
        ·{" "}
        {s.topic_ids.length
          ? s.topic_ids
              .map((t) => d?.topics.find((x) => x.id === t)?.title || t)
              .join(", ")
          : "Весь чат"}
      </p>
      {s.retention_since && s.retention_since.slice(0, 10) > s.since && (
        <p>По сроку хранения доступны сообщения с {date(s.retention_since)}.</p>
      )}
      <div className="group">
        <Row
          icon={ScanLine}
          title="Загружено"
          sub={track("Загружено", s.loaded)}
          end={
            count(s.loaded) + (s.total === null ? "" : " из " + count(s.total))
          }
        />
        <Row
          icon={Search}
          color="#27ad90"
          title="В поиске"
          sub={track("В поиске", s.indexed)}
          end={count(s.indexed)}
        />
        {!paused && s.status !== "blocked" && s.semantic_total != null && (
          <Row
            icon={TextSearch}
            color="#546de5"
            title="Поиск по смыслу"
            sub={track(
              "Поиск по смыслу",
              s.semantic_indexed ?? 0,
              s.semantic_total,
            )}
            end={
              count(s.semantic_indexed ?? 0) + " из " + count(s.semantic_total)
            }
          />
        )}
        {state.home_setup ? (
          <Row
            icon={BookOpen}
            color="#9870ed"
            title="Фоновый разбор"
            sub={
              s.background && !paused && s.status !== "blocked"
                ? track(
                    "Фоновый разбор",
                    s.background.complete,
                    s.background.total,
                  )
                : null
            }
            end={
              !s.background
                ? "Выкл."
                : paused
                  ? "Пауза"
                  : s.status === "blocked"
                    ? "Нет доступа"
                    : count(s.background.complete) +
                      " из " +
                      count(s.background.total)
            }
          />
        ) : (
          <Row
            icon={BookOpen}
            color="#9870ed"
            title="Для сводки"
            sub={
              paused || s.status === "blocked"
                ? null
                : track("Для сводки", s.reviewed, s.review_total)
            }
            end={
              paused
                ? "Пауза"
                : s.review_total === null
                  ? "Выкл."
                  : count(s.reviewed)
            }
          />
        )}
      </div>
      {s.background && <p>{reviewLine(state, [s])}</p>}
      <p>
        {paused && s.paused_at
          ? "На паузе с " + date(s.paused_at)
          : s.last_sync
            ? "Последняя сверка · " + date(s.last_sync)
            : "Первая сверка ещё не завершена"}
        {stage(s) !== "ready" && " · Данные могут быть неполными"}
      </p>
      <div className="group">
        {d?.allowed && (
          <Row
            icon={Pencil}
            title="Изменить источник"
            action={() => go("Настройка источника", { dialog: d })}
          />
        )}
        {s.status !== "blocked" && (
          <Row
            icon={paused ? Play : Pause}
            color="#f49a39"
            title={paused ? "Возобновить" : "Приостановить"}
            action={() =>
              save(
                base + (paused ? "resume" : "pause"),
                revision,
                undefined,
                paused
                  ? undefined
                  : "Остановить загрузку и выпуски? Поиск по загруженной истории останется доступен.",
              )
            }
          />
        )}
        <Row
          icon={ShieldCheck}
          color="#28ae92"
          title="Приватность"
          action={() => go("Приватность")}
        />
      </div>
      {!catalog && loading}
      <button
        className="danger"
        onClick={() =>
          save(
            base + "delete",
            revision,
            "Источники",
            "Удалить источник, его историю и связанные сводки?",
          )
        }
      >
        Удалить источник
      </button>
    </>
  );
}
