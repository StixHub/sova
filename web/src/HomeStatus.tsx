import { managed } from "./Managed";
import { count, date, type State, type Source } from "./api";
import { Row } from "./ui";

export function sharing(state: State) {
  const setup = state.home_setup;
  const model = setup?.model;
  if (!model)
    return managed
      ? "Поиск работает на сервере Совы. Модель не подключена."
      : "Сова ищет сообщения локально. Модель не подключена.";
  const uses =
    model.questions && model.digests
      ? "для ответов и дайджестов"
      : model.questions
        ? "для ответов"
        : model.digests
          ? "для дайджестов"
          : "";
  const send = uses
    ? "Модель получает запрос и подходящие фрагменты выбранных чатов " +
      uses +
      "."
    : "Вопросы и дайджесты не отправляются модели.";
  const review =
    model.background === "off"
      ? "Фоновый разбор выключен."
      : model.background === "all"
        ? "В фоне модель разбирает всю доступную историю выбранных чатов."
        : "Только новые сообщения выбранных чатов отправляются на фоновый разбор" +
          (model.since ? " с " + date(model.since, setup.timezone, true) : "") +
          ".";
  return send + " " + review;
}
const reasons: Record<string, string> = {
  offline: "Нет связи с моделью",
  off: "Выключено",
  background_limit: "Лимит фоновых запросов",
  daily_limit: "Дневной лимит исчерпан",
  priority: "Последний запрос оставлен для чата",
  rate_limit: "Пауза между запросами",
  provider_limit: "Провайдер ограничил частоту",
  provider_error: "Провайдер не отвечает",
  provider_auth: "Проверьте ключ модели",
  provider_config: "Проверьте адрес API и модель",
};
function reason(state: State, review = false) {
  const usage = state.home_usage;
  if (!usage) return "Проверяем состояние";
  if (review && !usage.worker) return "Обработчик не отвечает";
  const status = review ? usage.review_status : usage.status;
  if (status === "ready") return "";
  if (managed && ["provider_auth", "provider_config"].includes(status))
    return "ИИ Совы временно недоступен";
  const next = review ? usage.review_retry_at : usage.retry_at;
  return (
    (reasons[status] ?? "Статус неизвестен") +
    (next ? " · до " + date(next, state.home_setup?.timezone, true) : "")
  );
}
export function reviewLine(
  state: State,
  sources: Source[],
  showService = true,
) {
  const rows = sources.filter((s) => s.background);
  if (!rows.length) return "";
  const live = rows.filter(
    (s) => s.status !== "paused" && s.status !== "blocked",
  );
  const queued = rows.reduce((n, s) => n + s.background!.queued, 0);
  const waiting = live.reduce((n, s) => n + s.background!.queued, 0);
  const deferred = live.reduce((n, s) => n + s.background!.retrying, 0);
  const held = queued - waiting;
  const active = live.reduce((n, s) => n + s.background!.in_flight, 0);
  if (!queued) {
    if (!live.length) return "Фоновый разбор на паузе";
    if (live.some((s) => s.status !== "ready"))
      return "Разобраны загруженные сообщения";
    if (!live.some((s) => s.background!.total))
      return "Нет сообщений для разбора";
    return "Разбор завершён";
  }
  const completed = rows.reduce((n, s) => n + s.background!.complete, 0);
  const next = live
    .map((s) => s.background!.retry_at)
    .filter((d): d is string => !!d)
    .sort()[0];
  const status =
    waiting &&
    (showService ||
      !state.home_usage?.worker ||
      state.home_usage?.review_status !== state.home_usage?.status)
      ? reason(state, true)
      : "";
  return [
    "Разобрано " + count(completed) + " из " + count(completed + queued),
    "В очереди " + count(queued),
    active ? "в работе " + count(active) : "",
    held ? "на паузе " + count(held) : "",
    status ||
      (deferred && next
        ? "повтор " + date(next, state.home_setup?.timezone)
        : ""),
  ]
    .filter(Boolean)
    .join(" · ");
}
export function HomeModel({ state }: { state: State }) {
  const model = state.home_setup?.model;
  const usage = state.home_usage;
  if (!model && managed)
    return <p>{sharing(state)} Настроить ИИ можно в боте.</p>;
  if (!model)
    return (
      <p>
        Модель можно подключить в любой момент. Пока доступны поиск по словам и
        локальные выборки.
      </p>
    );
  const progress = reviewLine(state, state.sources, false);
  const tokens = usage?.tokens ?? 0;
  const noun = new Intl.PluralRules("ru").select(tokens);
  return (
    <>
      <div className="group">
        <Row
          title="Модель"
          sub={managed ? "ИИ Совы" : state.study_writer?.model}
        />
        {!managed && (
          <Row title="Сервер модели" sub={state.study_writer?.origin} />
        )}
        {!managed &&
          state.study_writer?.effort &&
          state.study_writer.effort !== "none" && (
            <Row
              title="Глубина рассуждения"
              sub={
                state.study_writer.effort === "high"
                  ? "Высокая"
                  : state.study_writer.effort === "medium"
                    ? "Средняя"
                    : "Низкая"
              }
            />
          )}
        <Row title="Текущий статус" sub={reason(state) || "Лимит доступен"} />
        {usage?.used != null && (
          <>
            <Row
              title="Запросы за сутки"
              end={count(usage.used) + " из " + count(model.daily)}
            />
            {model.background !== "off" && (
              <Row
                title="Из них фоновые"
                end={
                  count(usage.background_used ?? 0) +
                  " из " +
                  count(model.background_daily)
                }
              />
            )}
          </>
        )}
      </div>
      {progress && <p>{progress}</p>}
      {usage?.used != null && (
        <p>
          {usage.used > 0 && (
            <>
              {count(tokens)}{" "}
              {noun === "one" ? "токен" : noun === "few" ? "токена" : "токенов"}{" "}
              по данным провайдера
              {usage.missing_usage
                ? " · запросов без данных о токенах " +
                  count(usage.missing_usage)
                : ""}
              .{" "}
            </>
          )}
          {usage.unconfirmed
            ? "Без подтверждения результата · " +
              count(usage.unconfirmed) +
              ". "
            : ""}
          Один вопрос может потребовать несколько запросов. Учитываются и
          неудачные попытки.
          {usage.resets_at &&
            " Лимит обновится " +
              date(usage.resets_at, state.home_setup?.timezone, true) +
              "."}
        </p>
      )}
      <p>{sharing(state)}</p>
    </>
  );
}
export function localReason(state: State) {
  if (!state.home_setup) return "";
  const fallback = managed
    ? "Доступен поиск по словам."
    : "Доступен локальный поиск.";
  if (!state.home_setup.model?.questions)
    return "Ответы модели выключены. " + fallback;
  const message = reason(state);
  return message ? message + ". " + fallback : "";
}
