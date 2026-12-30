import { useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  LoaderCircle,
  Plus,
  ChevronRight,
  BookOpen,
  Bell,
  Eye,
  Clock3,
  History as HistoryIcon,
} from "lucide-react";
import {
  scope,
  errorText,
  type State,
  api,
  id,
  toggle,
  nameOf,
  date,
  type Folder,
  type Digest,
  type Source,
  type DigestInput,
  type Answer,
  type Release,
} from "./api";
import { Switch, Row, Choice, useApp } from "./ui";
import { FilteredActions, FolderStrip } from "./Folders";
import { Result } from "./Explore";
import "./panels.css";
const days = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
// Resolve local wall time against the schedule's own time zone, including offset changes.
function wall(time: number, fmt: Intl.DateTimeFormat) {
  const [month, day, year, hour, minute] = fmt
    .format(time)
    .match(/\d+/g)!
    .map(Number);
  return Date.UTC(year, month - 1, day, hour, minute);
}
function zoneLabel(zone: string, instant: string) {
  if (zone === "UTC") return "UTC";
  if (zone === "Europe/Moscow") return "Москва · МСК";
  try {
    const fmt = new Intl.DateTimeFormat("ru-RU", {
      timeZone: zone,
      timeZoneName: "longGeneric",
    });
    return (
      fmt
        .formatToParts(new Date(instant))
        .find((p) => p.type === "timeZoneName")?.value || zone
    );
  } catch {
    return zone.replaceAll("_", " ");
  }
}
function zoneOptions(current: string) {
  return [
    ...new Set([
      current,
      "UTC",
      "Europe/Moscow",
      ...(Intl.supportedValuesOf?.("timeZone") ?? []),
    ]),
  ];
}
export function nextDigest(items: Digest[], now: string) {
  let best:
    { id: string; title: string; at: string; timezone: string } | undefined;
  for (const d of items.filter((x) => x.enabled)) {
    let fmt: Intl.DateTimeFormat;
    try {
      fmt = new Intl.DateTimeFormat("en-US", {
        timeZone: d.timezone,
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      });
    } catch {
      continue;
    }
    const start = Date.parse(now);
    const day = new Date(wall(start, fmt));
    const [h, m] = d.time.split(":").map(Number);
    day.setUTCHours(h, m, 0, 0);
    for (
      let offset = 0;
      offset <= 14;
      offset++, day.setUTCDate(day.getUTCDate() + 1)
    ) {
      if (!d.days.includes(day.getUTCDay() || 7)) continue;
      // Both offsets are possible during a clock change. Match Python's fold=0
      // and skip a nonexistent clock time instead of shifting the release.
      const target = day.getTime();
      const time = [target - 86400000, target + 86400000]
        .map((sample) => target + (sample - wall(sample, fmt)))
        .filter((candidate) => wall(candidate, fmt) === target)
        .sort((a, b) => a - b)[0];
      if (time === undefined || time <= start) continue;
      const at = new Date(time).toISOString();
      if (!best || at < best.at)
        best = { id: d.id, title: d.title, at, timezone: d.timezone };
      break;
    }
  }
  return best;
}
export function digestPermissions(input: DigestInput, sources: Source[]) {
  const selected = input.source_ids.map((id) =>
    sources.find((s) => s.id === id),
  );
  const blocked = selected.some((s) => !s || s.status === "blocked");
  const paused = selected.some((s) => s?.status === "paused");
  const archive = selected.length > 0 && selected.every((s) => s?.archive);
  const noModel =
    !archive && selected.some((s) => !s?.model_allowed || s.archive);
  const noDelivery = selected.some((s) => !s?.delivery_allowed);
  const textDenied = input.delivery === "text" && noDelivery;
  return {
    paused,
    blocked,
    noModel,
    noDelivery,
    textDenied,
    canSave: !blocked && !textDenied && (!input.enabled || !noModel),
    canPreview: !blocked && !textDenied && !noModel && !paused,
  };
}
function permissionLabel(s: Source, state: State) {
  if (s.status === "blocked") return "Нет доступа";
  return [
    s.status === "paused" ? "На паузе" : null,
    s.live
      ? aiDigest(state)
        ? "Telegram · С ИИ"
        : "Telegram · Без ИИ"
      : s.archive
        ? "Учебный архив"
        : s.model_allowed
          ? "Анализ разрешён"
          : "Анализ запрещён",
    state.mode === "demo"
      ? null
      : s.delivery_allowed
        ? "Текст разрешён"
        : "Только уведомления",
  ]
    .filter(Boolean)
    .join(" · ");
}
function aiDigest(state: State) {
  return state.home_setup
    ? state.home_setup.model?.digests === true
    : !!state.study_writer;
}
function homePause(state: State) {
  if (state.home_setup)
    return state.home_scheduler?.active === false
      ? "Планировщик не отвечает"
      : null;
  if (state.home_notifications === "off")
    return "Бот не подключён. Доступен предпросмотр. Для выпусков по расписанию подключите бота в локальной установке";
  if (state.home_notifications === "start")
    return "Отправьте боту /start со своего аккаунта, чтобы получать выпуски";
  return null;
}
function deliveryLabel(state: State, delivery: DigestInput["delivery"]) {
  if (delivery === "local")
    return "Только в истории Совы. В Telegram ничего не отправится.";
  if (state.home_setup && state.home_notifications !== "ready")
    return state.home_notifications === "start"
      ? "Отправьте боту @" +
          state.home_setup.bot?.username +
          " команду /start. Выпуски сохраняются в Сове."
      : "Бот недоступен. Выпуски сохраняются в Сове.";
  if (state.home_setup)
    return delivery === "text"
      ? "Полный текст в боте и в истории Совы."
      : "Уведомление в боте. Полный текст в истории Совы.";
  if (state.home_notifications)
    return delivery === "text"
      ? "Полный текст в боте и в истории на этом компьютере."
      : "Уведомление в боте. Полный текст в истории на этом компьютере.";
  if (state.mode === "demo")
    return "Выпуск в Mini App → «История выпусков». Без отправки в Telegram.";
  return delivery === "text"
    ? "Полный текст в личном чате с ботом и в Mini App."
    : "В боте — только уведомление с кнопкой. Полный текст в Mini App.";
}
function repeatLabel(d: Digest) {
  if (d.days.length === 7) return "Ежедневно";
  if (d.days.length === 5 && d.days.every((day) => day <= 5))
    return "По будням";
  return d.days.map((x) => days[x - 1]).join(", ");
}
export function Digests() {
  const { state, go } = useApp();
  const demo = state.mode === "demo";
  const schedules = state.digests.map((d) => ({
    d,
    access: digestPermissions(d, state.sources),
  }));
  const unavailable = !state.connected
    ? "Аккаунт отключён"
    : (homePause(state) ??
      (!demo && !state.study_archive && !state.settings.model_enabled
        ? "Анализ моделью выключен"
        : !demo && !state.study_archive && !state.settings.daily_budget_usd
          ? "Дневной лимит равен нулю"
          : null));
  const next =
    !unavailable &&
    nextDigest(
      schedules.filter(({ access }) => access.canPreview).map(({ d }) => d),
      state.now,
    );
  const featured = next && state.digests.find((d) => d.id === next.id);
  const rest = schedules.filter(({ d }) => !featured || d !== featured);
  return (
    <div className="vk-panel">
      {next && featured ? (
        <>
          <button
            className="vk-next"
            onClick={() => go("Расписание", { key: featured.id })}
          >
            <span>
              {demo ? "Пример расписания" : "Ближайший выпуск"} ·{" "}
              {new Date(next.at).toLocaleDateString("ru-RU", {
                timeZone: next.timezone,
                day: "numeric",
                month: "short",
              })}
            </span>
            <time dateTime={next.at}>{featured.time}</time>
            <small>
              {repeatLabel(featured)} · {zoneLabel(next.timezone, state.now)}
            </small>
            <span className="vk-edit">
              <span>{featured.title}</span>
              <ChevronRight size={17} aria-hidden />
            </span>
          </button>
          <p className="vk-destination">
            {deliveryLabel(state, featured.delivery)}
          </p>
        </>
      ) : (
        !schedules.length && (
          <div className="vk-empty">
            <svg viewBox="0 0 96 84" width="88" aria-hidden="true">
              <g transform="rotate(-13 44 43)">
                <rect
                  x="11"
                  y="12"
                  width="58"
                  height="62"
                  rx="13"
                  fill="currentColor"
                  opacity=".23"
                />
              </g>
              <g transform="rotate(8 53 41)" fill="currentColor">
                <rect x="22" y="8" width="60" height="67" rx="14" />
                <g fill="white">
                  <rect x="33" y="21" width="19" height="18" rx="4" />
                  <path
                    d="M60 24h10m-10 11h10M34 49h36M34 60h24"
                    stroke="white"
                    strokeWidth="4"
                    strokeLinecap="round"
                  />
                </g>
              </g>
            </svg>
            <strong>Главное из чатов</strong>
            <p>Выберите чаты и время для первой сводки.</p>
          </div>
        )
      )}
      <div className="vk-shortcuts">
        <button onClick={() => go("Расписание")}>
          <span>
            <Plus size={19} strokeWidth={2.6} />
          </span>
          Создать дайджест
        </button>
        <button onClick={() => go("Выпуски")}>
          <span>
            <HistoryIcon size={18} />
          </span>
          История выпусков
        </button>
      </div>
      {!!state.home_scheduler?.preparing && (
        <p role="status">Готовлю выпуск…</p>
      )}
      {!!state.home_scheduler?.waiting && (
        <p role="status">
          В очереди на отправку в Telegram · {state.home_scheduler.waiting}.
          Если за сутки отправить не получится, выпуски останутся в Сове.
        </p>
      )}
      {!rest.length && homePause(state) && <p>{homePause(state)}.</p>}
      {!!rest.length && (
        <>
          {unavailable && <p>{unavailable}. Выпуски приостановлены.</p>}
          <h2>{featured ? "Другие расписания" : "Расписания"}</h2>
          <div className="group">
            {rest.map(({ d, access }) => (
              <Row
                key={d.id}
                icon={Clock3}
                color={
                  !unavailable && d.enabled && access.canPreview
                    ? "var(--button)"
                    : "var(--muted)"
                }
                title={d.title}
                sub={
                  <>
                    {!access.canSave
                      ? "Проверьте доступ"
                      : !d.enabled
                        ? "На паузе"
                        : access.paused
                          ? "Источник на паузе"
                          : repeatLabel(d)}{" "}
                    · {d.time} · {zoneLabel(d.timezone, state.now)}
                    <br />
                    {deliveryLabel(state, d.delivery)}
                  </>
                }
                action={() => go("Расписание", { key: d.id })}
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
export function Schedule({
  digestId,
  initialFolder,
}: {
  digestId?: string;
  initialFolder?: Folder;
}) {
  const { state, dirty, save, run } = useApp();
  const original = state.digests.find((x) => x.id === digestId);
  const [input, set] = useState<DigestInput>(() => {
    if (original) {
      const { id, ...rest } = original;
      return rest;
    }
    return {
      title: initialFolder
        ? initialFolder.title + " · Утренняя сводка"
        : "Утренняя сводка",
      source_ids: initialFolder ? [...initialFolder.source_ids] : [],
      days: [1, 2, 3, 4, 5],
      time: "09:00",
      timezone:
        state.home_setup?.timezone ||
        Intl.DateTimeFormat().resolvedOptions().timeZone ||
        "Europe/Moscow",
      prompt: state.study_archive
        ? ""
        : "Что изменилось и какие вопросы остались открытыми?",
      delivery: state.home_setup && !state.home_setup.bot ? "local" : "notice",
      enabled: true,
    };
  });
  const currentVersions = new Map(
    state.sources.map((s) => [s.id, s.selection_version]),
  );
  const [chosenVersions, setChosenVersions] = useState(currentVersions);
  const replaced = input.source_ids.some(
    (key) =>
      !chosenVersions.get(key) ||
      currentVersions.get(key) !== chosenVersions.get(key),
  );
  const [picked, setPicked] = useState(initialFolder?.id);
  const pickedIds =
    picked === ""
      ? state.sources.map((s) => s.id)
      : state.folders?.find((f) => f.id === picked)?.source_ids;
  const stillMatches =
    pickedIds?.length === input.source_ids.length &&
    pickedIds.every((key) => input.source_ids.includes(key));
  const [query, setQuery] = useState("");
  const shown = state.sources.filter((s) =>
    nameOf(s).toLowerCase().includes(query.trim().toLowerCase()),
  );
  const [preview, setPreview] = useState<
    { scope: string; draft: DigestInput; answer: Answer } | "stale"
  >();
  const previewHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const heading = previewHeading.current;
    const viewport = window.visualViewport;
    const bottom = viewport
      ? viewport.offsetTop + viewport.height
      : window.innerHeight;
    if (heading && heading.getBoundingClientRect().bottom > bottom)
      heading.scrollIntoView?.({ block: "start" });
  }, [preview]);
  const selected = new Set(input.source_ids);
  const sources = state.sources.filter((s) => selected.has(s.id));
  const live = sources.some((s) => s.live);
  const permissions = JSON.stringify([
    scope(state, sources),
    sources.map((s) => s.evidence_version),
  ]);
  useEffect(() => {
    if (!preview || preview === "stale") return;
    if (preview.draft !== input) setPreview(undefined);
    else if (preview.scope !== permissions) setPreview("stale");
  }, [input, permissions, preview]);
  function edit(change: Partial<DigestInput>) {
    dirty();
    setPreview(undefined);
    set({ ...input, ...change });
  }
  const payload = {
    ...input,
    selection_versions: Object.fromEntries(
      input.source_ids.map((key) => [key, chosenVersions.get(key)]),
    ),
  };
  function updateSources(next: string[]) {
    const versions = new Map(chosenVersions);
    for (const key of next) {
      const version = currentVersions.get(key);
      if (!selected.has(key) && version) versions.set(key, version);
    }
    setPicked(undefined);
    setChosenVersions(versions);
    edit({ source_ids: next });
  }
  const eligible = (s: Source) =>
    !!s.selection_version &&
    s.status !== "blocked" &&
    (!input.enabled || s.model_allowed || !!s.archive);
  const path = "/digests" + (digestId ? "/" + id(digestId) : "");
  const access = digestPermissions(input, state.sources);
  const invalid =
    !state.connected ||
    replaced ||
    !input.title.trim() ||
    !input.source_ids.length ||
    input.source_ids.length > 500 ||
    !input.days.length ||
    !input.time ||
    !input.timezone;
  if (digestId && !original) return <p>Расписание недоступно</p>;
  return (
    <div className="vk-panel vk-schedule">
      <div className="group">
        <label>
          Название
          <input
            maxLength={160}
            value={input.title}
            onChange={(e) => edit({ title: e.target.value })}
          />
        </label>
        <Switch
          title="Выпускать по расписанию"
          checked={input.enabled}
          onChange={() => edit({ enabled: !input.enabled })}
        />
      </div>
      <h2>Дни недели</h2>
      <div className="vk-week" role="group" aria-label="Дни недели">
        {days.map((day, i) => (
          <button
            key={day}
            aria-pressed={input.days.includes(i + 1)}
            onClick={() => edit({ days: toggle(input.days, i + 1).sort() })}
          >
            {day}
          </button>
        ))}
      </div>
      <div className="group vk-time">
        <label>
          Время
          <input
            type="time"
            value={input.time}
            onChange={(e) => edit({ time: e.target.value })}
          />
        </label>
        <label>
          Часовой пояс
          <select
            value={input.timezone}
            onChange={(e) => edit({ timezone: e.target.value })}
          >
            {zoneOptions(input.timezone).map((z) => (
              <option key={z} value={z}>
                {z === "Europe/Moscow"
                  ? "Москва · МСК"
                  : z.replaceAll("_", " ").replaceAll("/", " / ")}
              </option>
            ))}
          </select>
        </label>
      </div>
      <h2>Куда придёт выпуск</h2>
      {homePause(state) && (
        <p>{homePause(state)}. Расписание можно сохранить заранее.</p>
      )}
      <div className="group">
        <Row
          icon={
            state.mode === "demo" || input.delivery === "local"
              ? BookOpen
              : Bell
          }
          color="var(--button)"
          title={
            state.mode === "demo"
              ? "Только в приложении"
              : input.delivery === "local"
                ? "Только в Сове"
                : input.delivery === "text"
                  ? "Бот и приложение"
                  : "Уведомление в боте"
          }
          sub={deliveryLabel(state, input.delivery)}
        />
        {state.home_setup?.bot && (
          <Switch
            title="Отправлять в Telegram"
            checked={input.delivery !== "local"}
            onChange={() =>
              edit({
                delivery: input.delivery === "local" ? "notice" : "local",
              })
            }
          />
        )}
        {input.delivery !== "local" &&
          (state.mode === "personal" || input.delivery === "text") && (
            <Switch
              title="Присылать полный текст"
              disabled={access.noDelivery && input.delivery !== "text"}
              checked={input.delivery === "text"}
              onChange={() =>
                edit({
                  delivery: input.delivery === "text" ? "notice" : "text",
                })
              }
            />
          )}
      </div>
      {state.mode === "demo" && (
        <p>
          В личном режиме бот пришлёт уведомление с кнопкой. Текст — по выбору.
        </p>
      )}
      {state.mode === "personal" &&
        (input.delivery === "text" ? (
          <p>
            Текст увидит Telegram. В приложении выпуск останется в «Истории
            выпусков».
          </p>
        ) : (
          access.noDelivery && (
            <p>
              Разрешите доставку текста для каждого выбранного чата в
              «Источниках».
            </p>
          )
        ))}
      <h2>
        Источники <span className="muted">{input.source_ids.length} / 500</span>
      </h2>
      {!!state.sources.length && (
        <>
          <FolderStrip
            limit={500}
            active={stillMatches && !replaced ? picked : undefined}
            choose={(f) => {
              setPicked(f?.id ?? "");
              setChosenVersions(currentVersions);
              setQuery("");
              edit({
                source_ids: f
                  ? [...f.source_ids]
                  : state.sources.map((s) => s.id),
              });
            }}
          />
          {!!state.folders?.length && (
            <p>
              Папка заменит выбор. Новые чаты из неё не добавятся автоматически.
            </p>
          )}
          {state.sources.length > 5 && (
            <div className="digest-tools">
              <input
                type="search"
                aria-label="Поиск чатов"
                placeholder="Поиск чатов"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <FilteredActions
                shown={shown}
                ids={input.source_ids}
                allowed={(s) =>
                  eligible(s) &&
                  (input.delivery !== "text" || s.delivery_allowed)
                }
                update={updateSources}
              />
            </div>
          )}
        </>
      )}
      {replaced && (
        <p role="alert">
          Источники изменились. Выберите папку заново или снимите отметки с
          изменённых чатов.
        </p>
      )}
      {!!state.sources.length && !shown.length && (
        <p role="status">Чаты не найдены</p>
      )}
      <div className="group digest-sources">
        {shown.map((s) => (
          <Choice
            key={s.id}
            title={nameOf(s)}
            description={
              input.source_ids.includes(s.id) &&
              chosenVersions.get(s.id) !== s.selection_version
                ? "Источник изменился"
                : permissionLabel(s, state)
            }
            disabled={
              !selected.has(s.id) && (!eligible(s) || selected.size >= 500)
            }
            checked={selected.has(s.id)}
            onChange={() => updateSources(toggle(input.source_ids, s.id))}
          />
        ))}
      </div>
      {(access.blocked || input.source_ids.length > 500) && (
        <button
          className="link"
          onClick={() => {
            setPicked(undefined);
            edit({ source_ids: [] });
          }}
        >
          Сбросить выбор
        </button>
      )}
      {input.source_ids.length > 500 && (
        <p role="alert">Выберите не более 500 чатов.</p>
      )}
      {!state.sources.length && (
        <p>Сначала добавьте источник на вкладке «Источники».</p>
      )}
      <div className="group">
        <label>
          {state.study_archive ? "Темы выпуска" : "Инструкция"}
          <textarea
            placeholder={
              live
                ? "Например, оплата и встречи"
                : state.study_archive
                  ? "Например, практика и ВКР"
                  : undefined
            }
            value={input.prompt}
            onChange={(e) => edit({ prompt: e.target.value })}
          />
        </label>
      </div>
      {state.study_archive && (
        <p>
          {aiDigest(state)
            ? "Оставьте тему пустой, чтобы собрать всё важное из выбранных чатов."
            : live
              ? "Для чатов Telegram Сова подберёт фрагменты сообщений со ссылками на источники. Можно указать темы через запятую или оставить поле пустым."
              : "Оставьте поле пустым, чтобы получать всё важное из выбранных чатов. Сова использует готовые разборы без дополнительных запросов к модели."}
        </p>
      )}
      {access.blocked ? (
        <p>Исключите недоступные источники.</p>
      ) : (
        <>
          {access.noModel && (
            <p>
              Анализ запрещён. Уберите источник или приостановите расписание.
              Предпросмотр недоступен.
            </p>
          )}
          {access.textDenied && (
            <p>
              Доставка текста запрещена. Отключите полный текст или уберите
              источник.
            </p>
          )}
          {access.paused && (
            <p>
              Выпуски и предпросмотр будут доступны после возобновления
              источника.
            </p>
          )}
        </>
      )}
      <button
        className="link vk-preview"
        disabled={invalid || !access.canPreview}
        onClick={() =>
          run(async () => {
            setPreview(undefined);
            const answer = await api<Answer>("/preview", payload);
            setPreview({ scope: permissions, draft: input, answer });
          })
        }
      >
        <Eye size={19} aria-hidden /> Предпросмотр
      </button>
      {preview === "stale" && (
        <p role="status">
          Данные чатов изменились. Запустите предпросмотр заново.
        </p>
      )}
      {preview &&
        preview !== "stale" &&
        preview.scope === permissions &&
        preview.draft === input && (
          <div
            className="vk-reader"
            role="region"
            aria-label="Предпросмотр дайджеста"
          >
            <h2 className="preview-heading" ref={previewHeading}>
              Пример выпуска
            </h2>
            <Result digest answer={preview.answer} />
          </div>
        )}
      <button
        disabled={invalid || !access.canSave}
        className="primary"
        onClick={() => {
          setPreview(undefined);
          save(path, payload, "Дайджесты");
        }}
      >
        Сохранить
      </button>
      {digestId && (
        <button
          className="danger"
          onClick={() =>
            save(path + "/delete", {}, "Дайджесты", "Удалить расписание?")
          }
        >
          Удалить дайджест
        </button>
      )}
    </div>
  );
}
function historyVersion(state: State) {
  // Demo releases are generated from the current messages on every read.
  const sourceIds = new Set(state.digests.flatMap((d) => d.source_ids));
  const sources = state.sources.filter((s) => sourceIds.has(s.id));
  return JSON.stringify([
    state.releases_version,
    state.digests,
    scope(state, sources),
    state.mode === "demo" &&
      sources.map((s) => [
        s.id,
        s.status,
        s.loaded,
        s.total,
        s.indexed,
        s.reviewed,
        s.review_total,
      ]),
  ]);
}

// The owner starts a brief with a tap. When a study writer is present,
// opening the brief can incur a model charge. Never regenerate it on poll.
export function studySchedule(state: State, digestId: string) {
  if (state.mode !== "personal" || !state.study_archive || !state.connected)
    return;
  const d = state.digests.find((item) => item.id === digestId && item.enabled);
  if (!d?.source_ids.length || !digestPermissions(d, state.sources).canPreview)
    return;
  const available = new Map(state.sources.map((s) => [s.id, s]));
  if (
    d.source_ids.every(
      (id) =>
        available.get(id)?.archive && available.get(id)?.selection_version,
    )
  )
    return d;
}

function briefRequest(state: State, digestId: string) {
  const schedule = studySchedule(state, digestId);
  if (!schedule) return;
  const { id, ...draft } = schedule;
  const selected = new Set(draft.source_ids);
  const sources = state.sources.filter((s) => selected.has(s.id));
  const version = JSON.stringify([
    id,
    draft,
    state.study_writer,
    scope(state, sources),
    sources.map((s) => s.evidence_version),
  ]);
  const payload = {
    ...draft,
    selection_versions: Object.fromEntries(
      sources.map((s) => [s.id, s.selection_version]),
    ),
  };
  return { version, payload };
}

export function StudyBrief({ digestId }: { digestId: string }) {
  const { state, go, validateEvidence } = useApp();
  const current = briefRequest(state, digestId);
  const [request, setRequest] = useState(current);
  const [answer, setAnswer] = useState<Answer>();
  const [error, setError] = useState("");
  const changed = !current || current.version !== request?.version;
  const visible = changed ? undefined : answer;
  useEffect(() => {
    validateEvidence?.(visible ? [{ id: digestId, answer: visible }] : []);
  }, [visible, validateEvidence, digestId]);
  useEffect(() => {
    if (changed || !request) {
      setRequest(undefined);
      setAnswer(undefined);
      return;
    }
    const controller = new AbortController();
    const signal = controller.signal;
    api<Answer>("/preview", request.payload, signal)
      .then((data) => {
        if (data.mode !== "archive") throw new Error();
        if (!signal.aborted) setAnswer(data);
      })
      .catch((e) => {
        if (!signal.aborted) setError(errorText(e));
      });
    return () => controller.abort();
  }, [request, changed]);
  if (!current)
    return (
      <p role="status">
        Расписание или чаты недоступны. Проверьте раздел «Дайджесты».
      </p>
    );
  if (changed || error)
    return (
      <div className="vk-panel vk-empty">
        <p role="status">
          {changed ? "Расписание или данные чатов изменились." : error}
        </p>
        <button
          className="link"
          onClick={() => {
            setError("");
            setRequest(current);
          }}
        >
          Обновить сводку
        </button>
      </div>
    );
  if (!visible)
    return (
      <div className="vk-panel vk-empty" role="status">
        <LoaderCircle className="spin" aria-hidden />
        {aiDigest(state) &&
        state.sources.some(
          (s) => current.payload.source_ids.includes(s.id) && s.archive,
        )
          ? "Собираю сводку с ИИ…"
          : "Собираю сводку…"}
      </div>
    );
  return (
    <div className="vk-panel vk-reader">
      <p className="vk-destination">
        Главное за неделю и ближайшие даты. Без отправки в Telegram.
      </p>
      <Result digest answer={visible} />
      <button
        className="link"
        onClick={() => go("Расписание", { key: digestId })}
      >
        Открыть расписание
      </button>
    </div>
  );
}

function EmptyHistory() {
  const { state, go } = useApp();
  const next =
    state.study_archive &&
    !homePause(state) &&
    nextDigest(
      state.digests.filter((d) => studySchedule(state, d.id)),
      state.now,
    );
  const item = next && state.digests.find((d) => d.id === next.id);
  return (
    <div className="vk-panel vk-empty">
      <BookOpen size={42} aria-hidden />
      <strong>Выпусков пока нет</strong>
      {next && item && (
        <>
          <p className="vk-first-release">
            Ближайший выпуск
            <time dateTime={next.at}>{date(next.at, next.timezone, true)}</time>
            {deliveryLabel(state, item.delivery)}
          </p>
          <button
            className="link"
            onClick={() => go("Сводка", { key: next.id })}
          >
            Посмотреть сводку
          </button>
        </>
      )}
    </div>
  );
}

export function History() {
  const { state, validateEvidence } = useApp();
  const version = historyVersion(state);
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<{ history?: Release[]; error?: string }>(
    {},
  );
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    // Keep keyed details in place during refresh, but never fall back to
    // previously visible evidence if revalidation fails.
    setResult((current) => (current.error ? {} : current));
    api<Release[]>("/history", undefined, signal)
      .then((history) => {
        if (!signal.aborted) setResult({ history });
      })
      .catch((error) => {
        if (!signal.aborted) setResult({ error: errorText(error) });
      });
    return () => controller.abort();
  }, [version, retry]);
  // A deleted schedule is already known to be invalid while /history is pending.
  const scheduled = new Set(state.digests.map((d) => d.id));
  const history = (result.history ?? []).filter(
    (h) => !h.digest_id || scheduled.has(h.digest_id),
  );
  useEffect(() => {
    validateEvidence?.(history);
  }, [validateEvidence, history]);
  if (result.error)
    return (
      <button className="notice" onClick={() => setRetry((n) => n + 1)}>
        {result.error} Повторить
      </button>
    );
  if (!result.history)
    return <LoaderCircle className="spin" aria-label="Загрузка" />;
  return history.length ? (
    <div className="vk-panel vk-reader">
      {history.map((h) => (
        <details key={h.id}>
          <summary>
            <span className="vk-book">
              <BookOpen size={19} aria-hidden />
            </span>
            <span className="grow">
              {h.status === "demo"
                ? h.title.replace(/^Демо · пример без отправки · /, "")
                : h.title}
              <small>
                {date(h.created_at)} ·{" "}
                {
                  {
                    demo: "Без отправки",
                    pending: "В очереди",
                    local: "В Сове",
                    checked: "Без новых пунктов",
                    failed: "В Сове · не доставлено",
                    sent: "Отправлено",
                    uncertain: "Проверьте доставку",
                  }[h.status]
                }
              </small>
            </span>
            <ChevronDown size={19} aria-hidden="true" />
          </summary>
          <Result digest answer={h.answer} />
        </details>
      ))}
    </div>
  ) : (
    <EmptyHistory />
  );
}
