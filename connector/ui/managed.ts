const token = (value: unknown): value is string =>
  typeof value === "string" && /^[a-zA-Z0-9_-]{43}$/.test(value);
const username = import.meta.env.VITE_SOVA_BOT_USERNAME;
const get = (id: string) => document.getElementById(id)!;
const bot = () => get("managed-bot") as HTMLAnchorElement;
class CloudError extends Error {
  constructor(readonly status: number) {
    super();
  }
}
async function cloud(path: string, body?: object) {
  const response = await fetch("/cloud/" + path, {
    method: body ? "POST" : "GET",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(16000),
  });
  if (!response.ok) throw new CloudError(response.status);
  if (path !== "logout") return response.json();
}

export function managedLogin(ui: {
  view: (id: string, title: string, lead?: string) => void;
  claim: (grant: string) => Promise<void>;
  call: (action: string) => Promise<{ active: boolean }>;
  forget: () => void;
  start: () => void;
  cancel: () => void;
}) {
  const { view } = ui;
  const again = get("again"),
    leave = get("leave");
  const pair = get("pair"),
    digits = get("digits");
  let signedIn = false;
  let claimed = false;
  let deadline = 0,
    timer = 0,
    expiry = 0;
  let waiting = "";
  let retry = resume;

  if (
    typeof username === "string" &&
    /^[a-z][a-z0-9_]{1,28}bot$/i.test(username)
  )
    bot().href = "https://t.me/" + username;
  get("context").textContent = "Не отправляйте боту код входа или пароль";
  const facts = document.querySelectorAll(".facts p");
  facts[0].replaceChildren(
    Object.assign(document.createElement("b"), {
      textContent: "Доступ к аккаунту",
    }),
    "Приложение бота Совы получит доступ к вашему Telegram через отдельный сеанс на сервере оператора.",
  );
  facts[1].replaceChildren(
    Object.assign(document.createElement("b"), {
      textContent: "Вы выбираете источники",
    }),
    "Сова увидит список чатов. Сеанс и история выбранных чатов будут храниться на сервере оператора.",
  );
  get("disclosure").textContent =
    "Чтобы отозвать доступ, завершите сеанс Совы в Telegram в разделе «Устройства».";
  document.querySelector("#linked .note")!.textContent =
    "Вы сможете изменить выбор в настройках Совы.";

  function clearPair() {
    clearTimeout(timer);
    clearTimeout(expiry);
    waiting = "";
    digits.textContent = "";
    pair.hidden = true;
  }
  window.addEventListener("pagehide", clearPair);
  function back(title = "Войдите через Telegram") {
    clearPair();
    ui.forget();
    signedIn = claimed = false;
    retry = resume;
    view(
      "locked",
      title,
      "Отправьте боту Совы команду /connect и откройте новую ссылку на компьютере.",
    );
    bot().hidden = !bot().href;
  }
  function loading(title = "Проверяем доступ…") {
    view("loading", title);
    leave.hidden = true;
    bot().hidden = true;
  }
  function issue(error: unknown, next = resume) {
    const status = error instanceof CloudError ? error.status : 0;
    if ([400, 401, 403, 404, 409, 410, 422].includes(status))
      return back(
        waiting
          ? "Запрос отклонён или устарел"
          : "Ссылка или сеанс недействительны",
      );
    const detail =
      status === 429
        ? "Слишком много запросов. Повторите попытку позже."
        : "Нет связи с Совой. Проверьте подключение и повторите попытку.";
    retry = next;
    if (waiting) {
      get("waiting").textContent = detail;
      again.hidden = false;
    } else {
      view("error", "Не удалось продолжить", detail);
      leave.hidden = !signedIn;
    }
  }
  function expired() {
    back("Время подтверждения истекло");
  }
  async function check() {
    if (!waiting || Date.now() >= deadline) return expired();
    again.hidden = true;
    get("waiting").textContent = "Ждём подтверждения в Telegram…";
    try {
      const answer = await cloud("pair/check", { waiting });
      if (!waiting) return;
      if (Date.now() >= deadline) return expired();
      if (answer.approved === true) {
        clearPair();
        await resume();
      } else if (
        answer.approved === false &&
        !answer.rejected &&
        !answer.expired
      ) {
        timer = window.setTimeout(check, 1500);
      } else back("Запрос отклонён или устарел");
    } catch (error) {
      if (waiting) issue(error, check);
    }
  }
  async function exchange(grant: string) {
    loading();
    retry = resume;
    try {
      const result = await cloud("pair", { grant });
      if (
        !token(result.waiting) ||
        typeof result.code !== "string" ||
        !/^\d{4}$/.test(result.code)
      )
        return back("Ссылка недействительна");
      waiting = result.waiting;
      deadline = Date.now() + 180000;
      expiry = window.setTimeout(expired, 180000);
      view("pair", "Сверьте цифры", "Откройте чат с ботом Совы в Telegram.");
      leave.hidden = true;
      digits.textContent = result.code;
      pair.hidden = false;
      get("waiting").textContent = "Ждём подтверждения в Telegram…";
      timer = window.setTimeout(check, 1500);
    } catch (error) {
      issue(error, () => exchange(grant));
    }
  }
  async function resume() {
    loading();
    retry = resume;
    try {
      const me = await cloud("me");
      if (me.access !== "active") return back("Доступ к Сове закрыт");
      signedIn = true;
      if (me.connected === true) {
        if (me.available !== true) throw new CloudError(503);
        view(
          "linked",
          "Telegram подключён",
          "Перейдите к выбору источников для Совы.",
        );
        return;
      }
      if (me.connected !== false || me.available !== true)
        throw new CloudError(503);
      if (me.linked === true || me.configured === false) {
        const limited = me.phase === "limited";
        const [title, detail] =
          me.linked === true
            ? [
                limited
                  ? "Telegram попросил подождать"
                  : "Восстанавливаем связь с Telegram",
                "Сеанс сохранён. Сова повторит подключение автоматически. Проверьте статус чуть позже.",
              ]
            : [
                "Подключение пока недоступно",
                "Оператор ещё не настроил доступ к Telegram. Проверьте статус в боте позже.",
              ];
        view("error", title, detail);
        leave.hidden = false;
        return;
      }
      if (claimed) {
        try {
          claimed = (await ui.call("check")).active === true;
        } catch {
          claimed = false;
        }
      }
      if (!claimed) {
        const result = await cloud("reader", {});
        if (!token(result.grant)) throw new CloudError(503);
        await ui.claim(result.grant);
        claimed = true;
      }
      ui.start();
    } catch (error) {
      issue(error);
    }
  }
  async function logout() {
    ui.cancel();
    loading("Выходим из Совы…");
    if (claimed) await ui.call("logout").catch(() => {});
    claimed = false;
    ui.forget();
    try {
      await cloud("logout", {});
      back("Вы вышли из Совы");
    } catch (error) {
      if (error instanceof CloudError && error.status === 401)
        return back("Вы вышли из Совы");
      view(
        "error",
        "Выход не подтверждён",
        "Проверьте подключение и повторите выход из Совы.",
      );
      leave.hidden = true;
      retry = logout;
    }
  }
  return {
    open(grant: string) {
      if (
        !isSecureContext ||
        location.protocol !== "https:" ||
        window.top !== window ||
        location.pathname !== "/connect"
      ) {
        view(
          "locked",
          "Откройте защищённую ссылку",
          "Откройте ссылку из бота в отдельной вкладке браузера.",
        );
        return;
      }
      if (!grant) return resume();
      if (!token(grant)) return back("Ссылка недействительна");
      return exchange(grant);
    },
    retry: () => retry(),
    logout,
  };
}
