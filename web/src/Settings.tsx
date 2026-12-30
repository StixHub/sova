import { managed, BotLink, logout } from "./Managed";
import { sharing, HomeModel } from "./HomeStatus";
import AccountConnect from "./AccountConnect";
import { useAvatar } from "./avatars";
import { useState } from "react";
import { ShieldCheck, Plug, UserRound, LogOut } from "lucide-react";
import { setupOrigin } from "./local";
import {
  api,
  providerOrigin,
  topicLimit,
  id,
  nameOf,
  toggle,
  type Scope,
  type Dialog,
} from "./api";
import { Switch, Row, Choice, useApp, useGet } from "./ui";
import "./panels.css";
export function Settings() {
  const { state } = useApp();
  const provider = JSON.stringify([
    state.model_origin,
    state.model_config_version,
    state.embedding_model,
    state.settings.model_name,
    state.settings.model_enabled,
    state.settings.semantic_enabled,
  ]);
  return <Preferences key={provider} />;
}
function Preferences() {
  const { state, go, save, dirty, avatars } = useApp();
  const profile = useAvatar(avatars, "profile/self");
  const origin = providerOrigin(state.model_origin);
  // This form is remounted for each provider generation. Consent belongs
  // to the version shown when the owner made the selection.
  const [version] = useState(state.model_config_version);
  const [settingsVersion] = useState(state.settings_version);
  const [prefs, set] = useState(state.settings);
  const [budget, setBudget] = useState(String(prefs.daily_budget_usd));
  const [days, setDays] = useState(String(prefs.retention_days));
  const [logoutError, setLogoutError] = useState(false);
  const demo = state.mode === "demo";
  return (
    <div className="vk-panel vk-settings">
      <div className="vk-profile">
        <span ref={profile.ref}>
          {profile.src ? (
            <img
              src={profile.src}
              alt=""
              draggable={false}
              onError={profile.forget}
            />
          ) : (
            <UserRound size={32} strokeWidth={1.8} aria-hidden />
          )}
        </span>
        <strong>{demo ? "Локальный профиль" : state.name || "Владелец"}</strong>
        <small>
          {demo
            ? "Вымышленные чаты"
            : managed
              ? "Облачная Сова"
              : state.home_notifications
                ? "Локальная Сова"
                : state.account_catalog
                  ? state.account_catalog.linked
                    ? "Telegram подключён"
                    : "Telegram не подключён"
                  : state.study_archive && state.connected
                    ? "Учебный архив"
                    : state.connected
                      ? "Аккаунт подключён"
                      : "Аккаунт отключён"}
        </small>
      </div>
      <div className="group">
        <Row
          icon={ShieldCheck}
          color="#25b577"
          title="Приватность"
          action={() => go("Приватность")}
        />
        {managed && (
          <>
            <BotLink>Настроить бота и ИИ в Telegram</BotLink>
            <Row
              icon={LogOut}
              color="#ff613b"
              title="Выйти из Совы"
              sub="Завершить сеанс на этом устройстве, сохранив подключение Telegram"
              action={async () => {
                try {
                  await logout();
                } catch {
                  setLogoutError(true);
                }
              }}
            />
          </>
        )}
        {!managed && state.home_setup && setupOrigin() && (
          <Row
            icon={Plug}
            color="#5781e8"
            title="Модель и бот"
            sub="Подключение, разрешения и лимиты"
            action={() => location.assign(setupOrigin() + "/connect#settings")}
          />
        )}
        {!managed && state.browser_session && (
          <Row
            icon={LogOut}
            color="#ff613b"
            title="Выйти из браузера"
            action={async () => {
              try {
                await api("/browser/logout", {});
                sessionStorage.clear();
                location.replace(
                  setupOrigin()
                    ? setupOrigin() + "/connect#logout"
                    : "/connect",
                );
              } catch {
                setLogoutError(true);
              }
            }}
          />
        )}
        {logoutError && (
          <p role="alert">
            Не удалось выйти. Проверьте соединение и повторите попытку.
          </p>
        )}
        {!managed && !state.study_archive && (
          <Row
            icon={Plug}
            color="#5781e8"
            title="Доступ MCP"
            sub={
              state.grants.length
                ? "Разрешений · " + state.grants.length
                : "Выключен"
            }
            action={() => go("Доступ MCP")}
          />
        )}
      </div>
      <h2>Обработка данных</h2>
      {demo ? (
        <p>Ответы в демо локальные, без внешних запросов и расходов.</p>
      ) : managed || state.home_setup ? (
        <HomeModel state={state} />
      ) : state.home_notifications && !state.study_writer ? (
        <p>
          Поиск и сводки работают на этом компьютере. Только выбранные чаты, без
          внешних моделей и доступа через MCP.
        </p>
      ) : state.study_writer ? (
        <>
          <div className="group">
            <Row title="Ответы и дайджесты" sub={state.study_writer.model} />
            {state.study_writer.effort &&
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
            <Row title="Сервер модели" sub={state.study_writer.origin} />
          </div>
          <p>
            Сова ищет во всей загруженной истории выбранных чатов. Для ответов и
            дайджестов модель получает вопрос или тему, подходящие сообщения и
            сводки. Для уточнений учитывает предыдущий вопрос.
          </p>
          <p>
            В фоне Сова отправляет модели сообщения выбранных чатов, чтобы
            находить сроки и решения. Поставщик может брать плату за запросы.
            Личные заметки и аватарки остаются в Сове.
          </p>
        </>
      ) : state.study_archive ? (
        <p>
          Сова ищет сообщения и использует готовые разборы. Новых запросов к
          модели нет. Доступ через MCP закрыт.
        </p>
      ) : origin && prefs.model_name && version ? (
        <>
          <div className="group">
            <Row title="Получатель" sub={origin} />
            <Row title="Модель ответов" sub={prefs.model_name} />
            <Row
              title="Модель для поиска"
              sub={state.embedding_model || "Не настроена"}
            />
          </div>
          <p>
            Для ответа поставщик получит вопрос и фрагменты переписки. Для
            сводок он обработает разрешённые сообщения в фоне. Переписка с ботом
            видна Telegram.
          </p>
          <p>
            Для поиска по смыслу поставщик получит всю разрешённую историю
            выбранных чатов для индексации, затем новые сообщения и запросы.
            Пауза остановит обработку чата.
          </p>
        </>
      ) : (
        <p>Поставщик не настроен. Доступен поиск по словам.</p>
      )}
      <div className="group vk-options" onChange={dirty}>
        {!managed && !state.study_archive && (
          <>
            <Switch
              title="Анализ моделью"
              checked={prefs.model_enabled}
              disabled={!demo && (!prefs.model_name || !origin || !version)}
              onChange={() => {
                dirty();
                set({
                  ...prefs,
                  model_enabled: !prefs.model_enabled,
                  semantic_enabled: false,
                });
              }}
            />
            <Switch
              title="Поиск по смыслу"
              checked={prefs.semantic_enabled}
              disabled={
                !prefs.model_enabled ||
                (!demo && (!state.embedding_model || !origin || !version))
              }
              onChange={() => {
                dirty();
                set({ ...prefs, semantic_enabled: !prefs.semantic_enabled });
              }}
            />
            {!demo && (
              <label>
                Лимит в день, $
                <input
                  type="number"
                  step="any"
                  min="0"
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                />
              </label>
            )}
          </>
        )}
        <label>
          Хранение, дней
          <input
            type="number"
            min="1"
            value={days}
            onChange={(e) => setDays(e.target.value)}
          />
        </label>
      </div>

      <button
        className="primary"
        disabled={
          !settingsVersion ||
          !budget ||
          +budget < 0 ||
          !Number.isInteger(+days) ||
          +days < 1
        }
        onClick={() =>
          save(
            "/settings",
            {
              ...prefs,
              settings_version: settingsVersion,
              ...(!demo ? { model_config_version: version } : {}),
              daily_budget_usd: Number(budget),
              retention_days: Number(days),
            },
            "Обзор",
            +days < state.settings.retention_days
              ? "Удалить историю за пределами нового срока?"
              : undefined,
          )
        }
      >
        Сохранить
      </button>
      {!managed && (
        <footer className="about-sova">
          <p>
            <a
              href={
                import.meta.env.VITE_SOVA_SOURCE_URL ||
                "https://github.com/StixHub/sova"
              }
              target="_blank"
              rel="noopener noreferrer"
            >
              Исходный код
            </a>
            {" · "}
            <a
              href="https://www.gnu.org/licenses/agpl-3.0.txt"
              target="_blank"
              rel="noopener noreferrer"
            >
              GNU AGPLv3
            </a>
          </p>
          <details>
            <summary>О Сове и лицензии</summary>
            <p>
              Сова — независимое приложение с открытым кодом. Для подключения
              аккаунта оно использует Telegram API.
            </p>
            <p>
              © 2026 Stix и авторы Совы. Программу можно изменять и
              распространять на условиях GNU AGPL версии 3. Сова поставляется
              без гарантий.
            </p>
          </details>
        </footer>
      )}
    </div>
  );
}
export function Privacy() {
  const { state, save } = useApp();
  return (
    <div className="vk-panel vk-privacy">
      <AccountConnect view="privacy" />
      {state.mode === "demo" ? (
        <div className="group">
          <Row
            icon={ShieldCheck}
            color="#25b577"
            title="Вымышленные сообщения"
            sub="Демо работает без доступа к Telegram."
          />
        </div>
      ) : managed || state.study_archive ? (
        <div className="group">
          <Row
            icon={ShieldCheck}
            color="#25b577"
            title={
              managed || state.home_notifications || state.account_catalog
                ? "Личный архив"
                : "Учебный архив"
            }
            sub={
              state.home_setup &&
              (!managed || state.account_catalog) &&
              state.account_catalog?.status !== "ready"
                ? state.account_catalog?.status === "loading"
                  ? "Обновляем список чатов"
                  : "Сверка приостановлена"
                : state.connected
                  ? "Обновление включено"
                  : "Нет соединения"
            }
          />
          <p>
            Сова читает копию выбранных чатов. Ваш личный аккаунт не отправляет
            сообщения через Сову.
          </p>
        </div>
      ) : (
        <>
          <h2>Подключение аккаунта</h2>
          <div className="group">
            {!state.connected && (
              <p>
                Вход в Сову не открывает доступ к переписке. Сначала согласуйте
                с оператором, какие чаты и за какой период можно подключить.
              </p>
            )}
            <p>
              Для подключения отсканируйте QR-код с доверенного экрана оператора
              через раздел «Устройства» в Telegram. Никому не передавайте коды и
              пароль.
            </p>
            <p>
              Сборщик читает только выбранные чаты, хотя у сессии больше прав.
              Для обработки каждого чата нужно отдельное разрешение.
            </p>
          </div>
        </>
      )}
      <h2>Кто видит данные</h2>
      <div className="group">
        <p>
          История хранится{" "}
          {managed
            ? "на сервере Совы"
            : state.home_setup
              ? "в вашей установке Совы"
              : state.home_notifications
                ? "на этом компьютере"
                : "на сервере"}{" "}
          до {state.settings.retention_days} дн.{" "}
          {!managed && state.home_notifications
            ? "Администратор компьютера может читать архив."
            : "У оператора сервера есть привилегированный доступ."}
        </p>
        <p>
          {managed || state.study_archive
            ? "Вопросы из приложения не попадают в чат с ботом."
            : "Включённая модель и клиенты MCP могут получать фрагменты переписки."}{" "}
          Telegram видит переписку с ботом и доставленные выпуски в личном
          режиме.
        </p>
        {state.home_setup ? (
          <p>{sharing(state)}</p>
        ) : (
          state.study_writer && (
            <p>
              Модель получает вопросы, фрагменты для ответов и дайджестов, а
              также сообщения из выбранных чатов для фонового разбора.
            </p>
          )
        )}
      </div>
      <h2>Как отозвать доступ</h2>
      <div className="group">
        {managed ? (
          <p>
            Пауза в боте останавливает загрузку и выпуски и закрывает доступ к
            архиву до возобновления. Зашифрованные копии хранятся на сервере до
            семи дней. При очистке всего архива Сова удаляет и копии.
          </p>
        ) : (
          <p>
            Пауза останавливает загрузку и выпуски. Поиск остаётся доступным.
          </p>
        )}
        {state.home_notifications || state.account_catalog ? (
          <p>
            При отключении Telegram Сова удалит свою копию чатов и завершит
            сеанс Telegram. Оригиналы сообщений в Telegram сохранятся.
          </p>
        ) : managed || state.study_archive ? (
          <p>
            Отключение остановит синхронизацию с Совой. Удаление данных очистит
            копию Совы. Исходный архив и уже доставленные в Telegram сообщения
            сохранятся.
          </p>
        ) : (
          state.mode === "personal" && (
            <>
              <p>
                Отключение блокирует доступ к истории. Завершите сессию в
                Telegram в разделе «Устройства».
              </p>
              <p>
                Чтобы стереть историю, удалите данные. Доставленные копии могут
                остаться у получателей. Срок хранения резервных копий уточните у
                оператора.
              </p>
            </>
          )
        )}
      </div>
      {state.mode === "personal" &&
        state.connected &&
        !state.home_notifications &&
        !state.account_catalog && (
          <button
            className="danger"
            onClick={() =>
              save(
                "/disconnect",
                {},
                "Обзор",
                "Отключить аккаунт и заблокировать доступ к истории?",
              )
            }
          >
            Отключить аккаунт
          </button>
        )}
      {state.mode === "demo" ? (
        <button
          className="danger"
          onClick={() =>
            save(
              "/demo/reset",
              {},
              "Обзор",
              "Сбросить чаты, папки, диалоги, расписания и настройки демо?",
            )
          }
        >
          Сбросить демо
        </button>
      ) : (
        <button
          className="danger"
          onClick={() =>
            save(
              "/erase",
              {},
              "Обзор",
              managed
                ? "Очистить архив, папки, диалоги и расписания на сервере Совы? Для повторного подключения отправьте боту /connect."
                : state.home_setup
                  ? "Очистить архив, папки, диалоги и расписания на этой машине? Потребуется новый вход в Telegram. Ключи подключений и резервные копии останутся."
                  : "Удалить всю историю, папки, диалоги, сводки и настройки? Это действие необратимо.",
            )
          }
        >
          {state.home_setup ? "Очистить архив Совы" : "Удалить все данные"}
        </button>
      )}
    </div>
  );
}
export function Access() {
  const { state, save, dirty } = useApp();
  const [list, loading] = useGet<Dialog[]>("/catalog");
  const [label, set] = useState("");
  const [scopes, select] = useState<Scope[]>([]);
  function suspension(sourceId: string) {
    const s = state.sources.find((x) => x.id === sourceId);
    if (!s || s.status === "blocked" || !state.connected)
      return " · Нет доступа";
    return s.status === "paused" ? " · На паузе" : "";
  }
  function change(source_id: string, topic?: string) {
    dirty();
    select((current) => {
      const before = current.find((x) => x.source_id === source_id)?.topic_ids;
      const rest = current.filter((x) => x.source_id !== source_id);
      if (!topic)
        return before?.length === 0
          ? rest
          : [...rest, { source_id, topic_ids: [] }];
      const ids = toggle(before ?? [], topic);
      if (ids.length > topicLimit) return current;
      return ids.length ? [...rest, { source_id, topic_ids: ids }] : rest;
    });
  }
  return (
    <div className="vk-panel vk-mcp">
      <p>
        Локальный клиент MCP может читать выбранные сообщения и передавать их
        своей модели. Подключение на сервере настраивает оператор.
      </p>
      {state.grants.map((g) => (
        <div key={g.id} className="group">
          <Row title={g.label} sub={"ID · " + g.id} />
          {g.scopes.map((s) => (
            <Row
              key={s.source_id}
              title={
                state.sources.find((x) => x.id === s.source_id)?.title ||
                s.source_id
              }
              sub={
                (s.topic_ids
                  .map(
                    (t) =>
                      list
                        ?.find((x) => x.id === s.source_id)
                        ?.topics.find((x) => x.id === t)?.title || t,
                  )
                  .join(", ") || "Весь чат") + suspension(s.source_id)
              }
            />
          ))}
          <button
            className="danger"
            onClick={() =>
              save(
                "/grants/" + id(g.id) + "/revoke",
                {},
                "Настройки",
                "Отозвать доступ клиента " + g.label + "?",
              )
            }
          >
            Отозвать доступ
          </button>
        </div>
      ))}
      <h2>Новое разрешение</h2>
      <div className="group">
        <label>
          Клиент
          <input
            placeholder="Мой помощник"
            value={label}
            onChange={(e) => {
              dirty();
              set(e.target.value);
            }}
          />
        </label>
      </div>
      {!list
        ? loading
        : state.sources.map((s) => {
            const d = list.find((x) => x.id === s.id);
            if (!d?.allowed || suspension(s.id)) return null;
            const selected = scopes.find((x) => x.source_id === s.id);
            const topics = d.topics.filter(
              (t) => !s.topic_ids.length || s.topic_ids.includes(t.id),
            );
            return (
              <div key={s.id}>
                <h2>{nameOf(s)}</h2>
                {topics.length > topicLimit && (
                  <p className="topic-limit" role="status">
                    Выбрано тем · {selected?.topic_ids.length ?? 0} из{" "}
                    {topicLimit} допустимых
                  </p>
                )}
                <div className="group">
                  {!s.topic_ids.length && (
                    <Choice
                      title="Весь чат"
                      checked={selected?.topic_ids.length === 0}
                      onChange={() => change(s.id)}
                    />
                  )}
                  {topics.map((t) => (
                    <Choice
                      key={t.id}
                      title={t.title}
                      checked={!!selected?.topic_ids.includes(t.id)}
                      disabled={
                        (selected?.topic_ids.length ?? 0) >= topicLimit &&
                        !selected?.topic_ids.includes(t.id)
                      }
                      onChange={() => change(s.id, t.id)}
                    />
                  ))}
                </div>
              </div>
            );
          })}
      {!state.sources.length ? (
        <p>Сначала добавьте источники.</p>
      ) : (
        state.sources.every((s) => suspension(s.id)) && (
          <p>Для нового разрешения нужен активный источник.</p>
        )
      )}
      <button
        className="primary"
        disabled={
          !label.trim() ||
          !scopes.length ||
          scopes.some((s) => !!suspension(s.source_id))
        }
        onClick={() =>
          save(
            "/grants",
            { label, scopes },
            "Настройки",
            "Разрешить клиенту чтение выбранной истории?",
          )
        }
      >
        Выдать доступ
      </button>
    </div>
  );
}
