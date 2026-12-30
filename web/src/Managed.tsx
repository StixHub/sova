import { useEffect, useState, type ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import { tg } from "./api";
import { Mark } from "./Ribbon";

export const managed = import.meta.env.MODE === "managed";
export function botUrl(username: unknown) {
  return typeof username === "string" &&
    /^[a-z][a-z0-9_]{1,28}bot$/i.test(username)
    ? "https://t.me/" + username
    : "";
}
const link = managed ? botUrl(import.meta.env.VITE_SOVA_BOT_USERNAME) : "";
export function BotLink({
  children = "Открыть бота",
  connect = false,
}: {
  children?: ReactNode;
  connect?: boolean;
}) {
  if (!link) return <p>Вернитесь в чат с ботом Совы в Telegram.</p>;
  const href = connect ? link + "?start=connect" : link;
  return (
    <a
      className="primary"
      href={href}
      rel="noreferrer"
      onClick={(event) => {
        const web = tg();
        if (web?.openTelegramLink) {
          event.preventDefault();
          web.openTelegramLink(href);
        }
      }}
    >
      {children}
    </a>
  );
}
export function ConnectSteps() {
  return (
    <>
      <p>
        На компьютере отправьте боту команду /connect и откройте ссылку из
        ответа. После подключения вернитесь в Сову.
      </p>
      <BotLink />
    </>
  );
}
async function cloud(path: string, body?: object) {
  return fetch("/cloud/" + path, {
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(15000),
    ...(body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : { method: "GET" }),
  });
}
export async function logout() {
  const response = await cloud("logout", {});
  if (!response.ok && response.status !== 401) throw new Error();
  window.dispatchEvent(new Event("sova:logout"));
}
const screens = {
  login: [
    "Войдите через Telegram",
    "Откройте Сову заново из личного чата с ботом.",
  ],
  denied: [
    "Доступ ограничен",
    "Проверьте аккаунт и доступ к Сове в чате с ботом.",
  ],
  paused: ["Доступ приостановлен", "Проверьте статус доступа в чате с ботом."],
  limited: [
    "Слишком много попыток",
    "Подождите немного и откройте Сову снова.",
  ],
  offline: [
    "Сова временно недоступна",
    "Проверьте соединение и попробуйте позже.",
  ],
  unconfigured: [
    "Подключение пока недоступно",
    "Оператор ещё не настроил доступ к Telegram. Проверьте статус в боте позже.",
  ],
  reconnecting: [
    "Восстанавливаем связь с Telegram",
    "Ваш сеанс сохранён. Сова повторит подключение автоматически.",
  ],
  throttled: [
    "Telegram попросил подождать",
    "Сова продолжит работу автоматически, когда Telegram снимет ограничение.",
  ],
  connect: [
    "Подключите Telegram",
    "Вы сами выбираете чаты и период. Сова хранит копию выбранных сообщений на сервере. Разрешения для ИИ можно настроить в боте.",
  ],
  out: [
    "Вы вышли из Совы",
    "Сеанс приложения завершён. Выход не отключает Telegram и не удаляет архив.",
  ],
};
type Stage = keyof typeof screens | "loading" | "ready";
async function launch(telegram: boolean): Promise<Stage> {
  if (!["/", "/app", "/app/"].includes(location.pathname)) return "login";
  let response: Response;
  if (telegram) {
    await import("@twa-dev/sdk");
    const web = tg();
    if (!web?.initData) return "login";
    web.ready();
    web.expand();
    response = await cloud("launch", {
      init_data: web.initData,
      embedded: window.self !== window.top,
    });
  } else response = await cloud("me");
  if (!response.ok)
    return response.status === 401
      ? "login"
      : response.status === 403
        ? "denied"
        : response.status === 429
          ? "limited"
          : "offline";
  const owner = await response.json();
  if (owner.access === "paused") return "paused";
  if (owner.access !== "active") return "denied";
  if (owner.available !== true) return "offline";
  if (owner.connected === false && owner.linked === true)
    return owner.phase === "limited" ? "throttled" : "reconnecting";
  if (owner.configured === false) return "unconfigured";
  if (owner.connected === false) return "connect";
  return owner.connected === true ? "ready" : "offline";
}
export function Managed({ children }: { children: ReactNode }) {
  const [stage, set] = useState<Stage>("loading");
  const [logoutError, setLogoutError] = useState(false);
  const [attempt, retry] = useState(0);
  const [telegram] = useState(() =>
    new URLSearchParams(location.hash.slice(1)).has("tgWebAppData"),
  );
  useEffect(() => {
    let active = true;
    const finish = (next: Stage) => {
      if (active) set(next);
    };
    const expire = () => finish("login");
    const exit = () => finish("out");
    window.addEventListener("sova:expired", expire);
    window.addEventListener("sova:logout", exit);
    launch(telegram && attempt === 0).then(finish, () => finish("offline"));
    return () => {
      active = false;
      window.removeEventListener("sova:expired", expire);
      window.removeEventListener("sova:logout", exit);
    };
  }, [attempt, telegram]);
  if (stage === "ready") return children;
  if (stage === "loading")
    return (
      <main className="center">
        <LoaderCircle className="spin" aria-hidden />
        <p role="status">Проверяем доступ…</p>
      </main>
    );
  const [title, detail] = screens[stage];
  const canCheck = [
    "connect",
    "reconnecting",
    "throttled",
    "unconfigured",
  ].includes(stage);
  return (
    <main className="center managed">
      <div className="group">
        <Mark />
        <h1>{title}</h1>
        {stage === "login" && !telegram ? (
          <>
            <p role="status">
              Откройте бота и нажмите «Запустить». Если бот уже открыт,
              отправьте /connect и перейдите по ссылке из ответа.
            </p>
            <BotLink connect>Открыть Telegram</BotLink>
          </>
        ) : (
          <>
            <p role="status">{detail}</p>
            {stage === "connect" ? <ConnectSteps /> : <BotLink />}
          </>
        )}
        {(canCheck || (stage === "offline" && !telegram)) && (
          <button
            className="link"
            onClick={() => {
              setLogoutError(false);
              set("loading");
              retry(attempt + 1);
            }}
          >
            {canCheck ? "Проверить подключение" : "Повторить"}
          </button>
        )}
        {canCheck && (
          <button
            className="link"
            onClick={() => void logout().catch(() => setLogoutError(true))}
          >
            Выйти из Совы
          </button>
        )}
        {logoutError && (
          <p role="alert">Не удалось выйти. Попробуйте ещё раз.</p>
        )}
      </div>
    </main>
  );
}
